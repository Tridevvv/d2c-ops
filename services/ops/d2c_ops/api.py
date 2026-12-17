import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from hmac import compare_digest
from urllib.parse import urlsplit
from threading import Lock
from typing import Annotated, NamedTuple

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator
from starlette.concurrency import run_in_threadpool

from .auth import AuthConfig, AuthStore, SESSION_TTL, TENANTS
from .security_middleware import SecurityMiddleware
from .customer_support import DraftUnavailable, classify_inquiry, draft_reply
from .runtime import AgentRuntime
from .shopify import ShopifyClient, ShopifyConfig, ShopifyError, evidence_ref, fulfillment_webhook
from .storage import Conflict, MissingCase, Storage
from .workflow import Decision, Scenario, ShopifyEvidence, compile_workflow

logger = logging.getLogger(__name__)
Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,80}$")]
ShopifyOrderID = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,19}$")]
SHOPIFY_TENANT = "shopify-dev"


class Actor(NamedTuple):
    tenant: str
    name: str
    can_write: bool


DEMO_ACTORS = {
    "northstar-operator-demo": Actor("northstar", "Northstar operator", True),
    "daymark-operator-demo": Actor("daymark", "Daymark operator", True),
    "northstar-viewer-demo": Actor("northstar", "Northstar viewer", False),
    "shopify-dev-operator-demo": Actor(SHOPIFY_TENANT, "Shopify dev-store operator", True),
}
bearer = HTTPBearer(auto_error=False)


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_.@-]{3,80}$")]
    password: Annotated[str, StringConstraints(min_length=1, max_length=256)]


class SimulatedEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    delivery_id: Identifier
    order_ref: Identifier
    scenario: Scenario
    incident_ref: Identifier | None = None

    @model_validator(mode="after")
    def validate_incident(self):
        if self.incident_ref is not None and self.scenario != "outage":
            raise ValueError("Only service outage events can join an incident.")
        return self


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Decision
    digest: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""


class SupportInquiry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""


class SupportDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Decision
    digest: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class ShopifyInspection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: ShopifyOrderID


def require_local(request: Request) -> None:
    if not request.client or request.client.host not in {"127.0.0.1", "::1", "testclient"}:
        raise HTTPException(403, "This simulator accepts local connections only.")
    allowed = {"localhost", "127.0.0.1", "::1"}
    if request.client.host == "testclient":
        allowed.add("testserver")
    # A local reverse proxy alone must not make an externally addressed demo request local.
    forwarded_host = request.headers.get("x-forwarded-host")
    origin = request.headers.get("origin")
    try:
        hosts = [request.url.hostname]
        if forwarded_host:
            hosts.extend(urlsplit("//" + value.strip()).hostname for value in forwarded_host.split(","))
        if origin:
            hosts.append(urlsplit(origin).hostname)
    except ValueError:
        raise HTTPException(403, "This simulator accepts local connections only.") from None
    if any(host not in allowed for host in hosts):
        raise HTTPException(403, "This simulator accepts local connections only.")


def require_origin(request: Request, auth: AuthStore) -> None:
    if request.headers.get("origin") != auth.config.origin:
        raise HTTPException(403, "The request origin is not allowed.")


def authenticated_session(request: Request):
    auth = request.app.state.auth
    session = auth.session(request.cookies.get(auth.config.cookie_name))
    if session is None:
        raise HTTPException(401, "Sign in to continue.")
    return session


def require_csrf(request: Request, auth: AuthStore, csrf: str) -> None:
    require_origin(request, auth)
    if not compare_digest(request.headers.get("x-d2c-csrf", "").encode(), csrf.encode()):
        raise HTTPException(403, "The request security token is invalid.")


def current_actor(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Actor:
    auth = request.app.state.auth
    if auth.config.mode == "demo":
        require_local(request)
        if credentials:
            actor = DEMO_ACTORS.get(credentials.credentials)
        else:
            tenant = request.headers.get("x-d2c-tenant")
            actor = DEMO_ACTORS.get(f"{tenant}-operator-demo")
        if actor is None:
            raise HTTPException(401, "A demo credential is required.", {"WWW-Authenticate": "Bearer"})
    else:
        account, csrf = authenticated_session(request)
        request.state.security_username = account.username
        tenant = request.headers.get("x-d2c-tenant", "")
        role = account.stores.get(tenant)
        if role is None:
            raise HTTPException(403, "This account has no access to the selected store.")
        actor = Actor(tenant, account.username, role == "operator")
        request.state.security_actor = actor
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            require_csrf(request, auth, csrf)
    request.state.security_actor = actor
    return actor


def operator(actor: Annotated[Actor, Depends(current_actor)]) -> Actor:
    if not actor.can_write:
        raise HTTPException(403, "This account can view cases. An operator must submit changes.")
    return actor


class Triage:
    def __init__(self, storage: Storage, checkpointer: SqliteSaver):
        self.storage = storage
        self.graph = compile_workflow(checkpointer)
        self.lock = Lock()

    def run(self, tenant: str, case_id: str, graph_input, config) -> None:
        for part in self.graph.stream(graph_input, config, stream_mode="updates", durability="sync", version="v2"):
            for node in part["data"]:
                if node == "__interrupt__":
                    self.storage.record_activity(tenant, case_id, "approval_requested")
                elif node in {"supervisor", "shopify", "backend", "order_management", "review"}:
                    self.storage.record_activity(tenant, case_id, node)

    def advance(self, tenant: str, case_id: str) -> dict:
        case = self.storage.view(tenant, case_id)
        if case["status"] == "awaiting_approval" and not case["review"]:
            return case
        if case["status"] in {"ticket_created", "rejected", "manual_review", "no_action"}:
            return case
        config = {"configurable": {"thread_id": f"{tenant}/{case_id}"}}
        snapshot = self.graph.get_state(config)
        if not snapshot.values:
            self.run(
                tenant, case_id, {"order_ref": case["order_ref"], "scenario": case["scenario"],
                                  "incident_ref": case["incident_ref"], "source": case["source"]}, config,
            )
            snapshot = self.graph.get_state(config)
        elif snapshot.next and not any(task.interrupts for task in snapshot.tasks):
            self.run(tenant, case_id, None, config)
            snapshot = self.graph.get_state(config)
        if case["review"] and any(task.interrupts for task in snapshot.tasks):
            review = case["review"]
            self.run(
                tenant, case_id, Command(resume={"decision": review["decision"], "digest": review["digest"]}),
                config,
            )
            snapshot = self.graph.get_state(config)
        self.storage.project(tenant, case_id, snapshot.values)
        return self.storage.view(tenant, case_id)

    def ingest_shopify(self, evidence: ShopifyEvidence, delivery: str | None = None) -> dict:
        order = evidence_ref(evidence)
        scenario = "fulfilled" if evidence["status"] == "FULFILLED" else "missing_signal"
        with self.lock:
            case_id = self.storage.ingest(
                SHOPIFY_TENANT, delivery or order, order, scenario, source=evidence
            )
            return self.advance(SHOPIFY_TENANT, case_id)


def create_app(directory: Path | None = None, runtime_enabled: bool | None = None) -> FastAPI:
    data_dir = directory or Path(os.environ.get("D2C_DATA_DIR", ".runtime"))
    if runtime_enabled is None:
        runtime_enabled = directory is None and os.environ.get("D2C_RUNTIME_ENABLED", "1") != "0"
    auth_config = AuthConfig.from_env()
    secure_mode = auth_config.mode == "secure"
    webhooks_enabled = os.environ.get("D2C_WEBHOOKS_ENABLED", "0") == "1"

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        data_dir.mkdir(parents=True, exist_ok=True)
        storage = Storage(data_dir / "ops.sqlite")
        app.state.auth = AuthStore(data_dir / "auth.sqlite", auth_config)
        config = ShopifyConfig.from_env()
        with (SqliteSaver.from_conn_string(str(data_dir / "checkpoints.sqlite")) as checkpointer,
              httpx.Client(timeout=8, follow_redirects=False, trust_env=False) as http_client):
            triage = Triage(storage, checkpointer)
            for tenant, case_id in storage.pending_work():
                try:
                    triage.advance(tenant, case_id)
                except Exception:
                    logger.exception("Could not recover simulated case %s", case_id)
            app.state.triage = triage
            app.state.shopify = ShopifyClient(config, http_client) if config else None
            runtime = AgentRuntime(triage, app.state.shopify, enabled=runtime_enabled)
            app.state.runtime = runtime
            runtime.start()
            try:
                yield
            finally:
                await run_in_threadpool(runtime.stop)

    app = FastAPI(title="D2C Ops", lifespan=lifespan,
                  docs_url=None if secure_mode else "/docs",
                  redoc_url=None if secure_mode else "/redoc",
                  openapi_url=None if secure_mode else "/openapi.json")

    @app.middleware("http")
    async def audit_mutations(request: Request, call_next):
        response = await call_next(request)
        if request.method not in {"GET", "HEAD", "OPTIONS"} and not request.url.path.startswith("/auth/"):
            actor = getattr(request.state, "security_actor", None)
            username = actor.name if actor else getattr(request.state, "security_username", None)
            if username:
                # Use the route template rather than request paths, IDs or payloads.
                route = request.scope.get("route")
                action = f"{request.method} {route.path}" if route else request.method
                try:
                    await run_in_threadpool(request.app.state.auth.audit, username,
                                            actor.tenant if actor else None, action, response.status_code)
                except Exception:
                    logger.warning("Unable to record a security audit event.")
        return response

    app.add_middleware(SecurityMiddleware, https=auth_config.secure_cookie)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _error: RequestValidationError):
        return JSONResponse({"detail": "Invalid request."}, status_code=422)


    @app.exception_handler(MissingCase)
    async def missing_case(_request: Request, _error: MissingCase):
        return JSONResponse({"detail": "Case not found."}, status_code=404)

    @app.exception_handler(Conflict)
    async def conflict(_request: Request, error: Conflict):
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(ShopifyError)
    async def shopify_error(_request: Request, error: ShopifyError):
        return JSONResponse({"detail": str(error)}, status_code=error.status)

    @app.get("/auth/session")
    def auth_session(request: Request):
        auth = request.app.state.auth
        if auth.config.mode == "demo":
            require_local(request)
            return {"mode": "demo", "authenticated": True, "username": "Demo operator",
                    "stores": {tenant: "operator" for tenant in TENANTS}, "csrf": None}
        session = auth.session(request.cookies.get(auth.config.cookie_name))
        if session is None:
            return {"mode": "secure", "authenticated": False, "username": None, "stores": {}, "csrf": None}
        account, csrf = session
        return {"mode": "secure", "authenticated": True, "username": account.username,
                "stores": account.stores, "csrf": csrf}

    @app.post("/auth/login")
    def login(body: Login, request: Request, response: Response):
        auth = request.app.state.auth
        if auth.config.mode != "secure":
            raise HTTPException(404, "Account login is unavailable in demo mode.")
        require_origin(request, auth)
        if not auth.allow_login(body.username):
            raise HTTPException(429, "Too many login attempts. Try again later.", {"Retry-After": "300"})
        account = auth.authenticate(body.username, body.password)
        if account is None:
            known = auth.config.accounts.get(body.username.lower())
            auth.audit(known.username if known else None, None, "auth.login_failed", 401)
            raise HTTPException(401, "Invalid username or password.")
        token, csrf = auth.create_session(account, request.cookies.get(auth.config.cookie_name))
        response.set_cookie(auth.config.cookie_name, token, max_age=SESSION_TTL, httponly=True,
                            secure=auth.config.secure_cookie, samesite="strict", path="/")
        auth.audit(account.username, None, "auth.login", 200)
        return {"mode": "secure", "authenticated": True, "username": account.username,
                "stores": account.stores, "csrf": csrf}

    @app.post("/auth/logout")
    def logout(request: Request, response: Response):
        auth = request.app.state.auth
        if auth.config.mode != "secure":
            raise HTTPException(404, "Account login is unavailable in demo mode.")
        account, csrf = authenticated_session(request)
        require_csrf(request, auth, csrf)
        auth.revoke(request.cookies.get(auth.config.cookie_name))
        response.delete_cookie(auth.config.cookie_name, path="/", secure=auth.config.secure_cookie,
                               httponly=True, samesite="strict")
        auth.audit(account.username, None, "auth.logout", 200)
        return {"status": "signed_out"}

    @app.get("/security/audit")
    def security_audit(request: Request, actor: Annotated[Actor, Depends(operator)]):
        return request.app.state.auth.events(actor.name, actor.tenant)

    @app.get("/health")
    def health():
        return {"status": "ok", "mode": "secure" if secure_mode else "simulator"}

    @app.get("/runtime")
    def runtime_status(request: Request, actor: Annotated[Actor, Depends(current_actor)]):
        runtime = request.app.state.runtime
        snapshot = runtime.queue.snapshot(
            actor.tenant, runtime.enabled, runtime.shopify is not None,
            runtime.web.configured(actor.tenant), runtime.mobile.configured(actor.tenant),
        )
        snapshot["web"] = runtime.web.snapshot(actor.tenant)
        snapshot["mobile"] = runtime.mobile.snapshot(actor.tenant)
        return snapshot

    @app.post("/runtime/tasks/{task_id}/retry")
    def retry_runtime_task(task_id: str, request: Request, actor: Annotated[Actor, Depends(operator)]):
        runtime = request.app.state.runtime
        if not runtime.enabled:
            raise HTTPException(409, "The agent runtime is disabled.")
        runtime.queue.retry(actor.tenant, task_id)
        snapshot = runtime.queue.snapshot(
            actor.tenant, runtime.enabled, runtime.shopify is not None,
            runtime.web.configured(actor.tenant), runtime.mobile.configured(actor.tenant),
        )
        snapshot["web"] = runtime.web.snapshot(actor.tenant)
        snapshot["mobile"] = runtime.mobile.snapshot(actor.tenant)
        return snapshot

    @app.get("/web-monitor")
    def web_monitor(request: Request, actor: Annotated[Actor, Depends(current_actor)]):
        return request.app.state.runtime.web.snapshot(actor.tenant)

    @app.post("/web-monitor/incidents/{incident_id}/acknowledge")
    def acknowledge_web_incident(incident_id: str, request: Request, actor: Annotated[Actor, Depends(operator)]):
        monitor = request.app.state.runtime.web
        monitor.acknowledge(actor.tenant, incident_id, actor.name)
        return monitor.snapshot(actor.tenant)

    @app.get("/mobile-monitor")
    def mobile_monitor(request: Request, actor: Annotated[Actor, Depends(current_actor)]):
        return request.app.state.runtime.mobile.snapshot(actor.tenant)

    @app.post("/mobile-monitor/incidents/{incident_id}/acknowledge")
    def acknowledge_mobile_incident(incident_id: str, request: Request, actor: Annotated[Actor, Depends(operator)]):
        monitor = request.app.state.runtime.mobile
        monitor.acknowledge(actor.tenant, incident_id, actor.name)
        return monitor.snapshot(actor.tenant)

    @app.get("/cases")
    def list_cases(request: Request, actor: Annotated[Actor, Depends(current_actor)]):
        return request.app.state.triage.storage.list_cases(actor.tenant)

    @app.get("/cases/{case_id}")
    def get_case(case_id: str, request: Request, actor: Annotated[Actor, Depends(current_actor)]):
        return request.app.state.triage.storage.view(actor.tenant, case_id)

    @app.post("/events")
    def intake(body: SimulatedEvent, request: Request, actor: Annotated[Actor, Depends(operator)]):
        if actor.tenant == SHOPIFY_TENANT:
            raise HTTPException(403, "Use a simulator store for synthetic events.")
        triage = request.app.state.triage
        with triage.lock:
            case_id = triage.storage.ingest(
                actor.tenant, body.delivery_id, body.order_ref, body.scenario, body.incident_ref
            )
            return triage.advance(actor.tenant, case_id)

    @app.post("/shopify/orders/{order_id}/inspect")
    def inspect_order(order_id: ShopifyOrderID, request: Request, actor: Annotated[Actor, Depends(operator)]):
        if actor.tenant != SHOPIFY_TENANT:
            raise HTTPException(403, "Switch to the Shopify development store.")
        shopify = request.app.state.shopify
        if shopify is None:
            raise HTTPException(503, "Configure the Shopify dev-store credentials on the backend to inspect orders.")
        return request.app.state.triage.ingest_shopify(shopify.read_order(order_id))

    @app.post("/shopify/orders/inspect")
    def inspect_order_from_body(
        body: ShopifyInspection, request: Request, actor: Annotated[Actor, Depends(operator)]
    ):
        return inspect_order(body.order_id, request, actor)

    @app.post("/shopify/fulfillment-webhook")
    async def ingest_shopify_webhook(request: Request):
        if secure_mode:
            if not webhooks_enabled:
                raise HTTPException(404, "Shopify webhook intake is disabled.")
        else:
            require_local(request)
        shopify = request.app.state.shopify
        if shopify is None:
            raise HTTPException(503, "Shopify dev-store credentials are not configured.")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 2_000_000:
                raise HTTPException(413, "Shopify webhook is too large.")
            body.extend(chunk)
        delivery, evidence = fulfillment_webhook(shopify.config, request.headers, bytes(body))
        if evidence is None:
            return {"status": "ignored"}
        # Scope webhook delivery IDs to the configured shop, without persisting headers.
        case = await run_in_threadpool(
            request.app.state.triage.ingest_shopify, evidence, f"{shopify.config.shop}/{delivery}"
        )
        return {"status": "recorded", "case_id": case["id"]}

    @app.post("/cases/{case_id}/support/draft")
    def support_draft(
        case_id: str, request: Request, actor: Annotated[Actor, Depends(operator)],
        body: SupportInquiry | None = None,
    ):
        triage = request.app.state.triage
        with triage.lock:
            case = triage.storage.view(actor.tenant, case_id)
            if not case["source"] or case["status"] == "processing":
                raise Conflict("Recorded Shopify evidence is required for a customer inquiry.")
            if case["support_inquiry"] is None:
                category = classify_inquiry(body.message if body else "")
                triage.storage.record_support_inquiry(actor.tenant, case_id, category)
                case = triage.storage.view(actor.tenant, case_id)
            if case["support_inquiry"]["category"] != "order_status":
                return case
            if case["support_reply"] is None:
                try:
                    reply, generator = draft_reply(case)
                except DraftUnavailable as error:
                    raise HTTPException(503, str(error)) from None
                triage.storage.save_support_reply(actor.tenant, case_id, reply, generator)
            return triage.storage.view(actor.tenant, case_id)

    @app.post("/cases/{case_id}/support/decision")
    def support_decision(
        case_id: str, body: SupportDecision, request: Request, actor: Annotated[Actor, Depends(operator)]
    ):
        triage = request.app.state.triage
        with triage.lock:
            triage.storage.review_support_reply(
                actor.tenant, case_id, actor.name, body.decision, body.digest
            )
            return triage.storage.view(actor.tenant, case_id)

    @app.post("/cases/{case_id}/decision")
    def decide(case_id: str, body: Approval, request: Request, actor: Annotated[Actor, Depends(operator)]):
        triage = request.app.state.triage
        with triage.lock:
            triage.storage.record_review(
                actor.tenant, case_id, actor.name, body.decision, body.digest, body.reason
            )
            return triage.advance(actor.tenant, case_id)

    return app


app = create_app()
