import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from typing import Annotated, NamedTuple

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator
from starlette.concurrency import run_in_threadpool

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
    if request.client and request.client.host not in {"127.0.0.1", "::1", "testclient"}:
        raise HTTPException(403, "This simulator accepts local connections only.")


def current_actor(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Actor:
    require_local(request)
    actor = DEMO_ACTORS.get(credentials.credentials) if credentials else None
    if actor is None:
        raise HTTPException(401, "A demo credential is required.", {"WWW-Authenticate": "Bearer"})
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

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        data_dir.mkdir(parents=True, exist_ok=True)
        storage = Storage(data_dir / "ops.sqlite")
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

    app = FastAPI(title="D2C Ops Simulator", lifespan=lifespan)

    @app.exception_handler(MissingCase)
    async def missing_case(_request: Request, _error: MissingCase):
        return JSONResponse({"detail": "Case not found."}, status_code=404)

    @app.exception_handler(Conflict)
    async def conflict(_request: Request, error: Conflict):
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(ShopifyError)
    async def shopify_error(_request: Request, error: ShopifyError):
        return JSONResponse({"detail": str(error)}, status_code=error.status)

    @app.get("/health")
    def health():
        return {"status": "ok", "mode": "simulator"}

    @app.get("/runtime")
    def runtime_status(request: Request, actor: Annotated[Actor, Depends(current_actor)]):
        runtime = request.app.state.runtime
        return runtime.queue.snapshot(actor.tenant, runtime.enabled, runtime.shopify is not None)

    @app.post("/runtime/tasks/{task_id}/retry")
    def retry_runtime_task(task_id: str, request: Request, actor: Annotated[Actor, Depends(operator)]):
        runtime = request.app.state.runtime
        if not runtime.enabled:
            raise HTTPException(409, "The agent runtime is disabled.")
        runtime.queue.retry(actor.tenant, task_id)
        return runtime.queue.snapshot(actor.tenant, runtime.enabled, runtime.shopify is not None)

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
