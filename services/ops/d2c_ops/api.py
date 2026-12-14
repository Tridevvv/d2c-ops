import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from typing import Annotated, NamedTuple

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from .storage import Conflict, MissingCase, Storage
from .workflow import Decision, Scenario, compile_workflow

logger = logging.getLogger(__name__)
Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,80}$")]


class Actor(NamedTuple):
    tenant: str
    name: str
    can_write: bool


DEMO_ACTORS = {
    "northstar-operator-demo": Actor("northstar", "Northstar operator", True),
    "daymark-operator-demo": Actor("daymark", "Daymark operator", True),
    "northstar-viewer-demo": Actor("northstar", "Northstar viewer", False),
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


def current_actor(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Actor:
    if request.client and request.client.host not in {"127.0.0.1", "::1", "testclient"}:
        raise HTTPException(403, "This simulator accepts local connections only.")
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

    def advance(self, tenant: str, case_id: str) -> dict:
        case = self.storage.view(tenant, case_id)
        if case["status"] == "awaiting_approval" and not case["review"]:
            return case
        if case["status"] in {"ticket_created", "rejected", "manual_review", "no_action"}:
            return case
        config = {"configurable": {"thread_id": f"{tenant}/{case_id}"}}
        snapshot = self.graph.get_state(config)
        if not snapshot.values:
            self.graph.invoke(
                {"order_ref": case["order_ref"], "scenario": case["scenario"], "incident_ref": case["incident_ref"]},
                config, durability="sync",
            )
            snapshot = self.graph.get_state(config)
        elif snapshot.next and not any(task.interrupts for task in snapshot.tasks):
            self.graph.invoke(None, config, durability="sync")
            snapshot = self.graph.get_state(config)
        if case["review"] and any(task.interrupts for task in snapshot.tasks):
            review = case["review"]
            self.graph.invoke(
                Command(resume={"decision": review["decision"], "digest": review["digest"]}),
                config, durability="sync",
            )
            snapshot = self.graph.get_state(config)
        self.storage.project(tenant, case_id, snapshot.values)
        return self.storage.view(tenant, case_id)


def create_app(directory: Path | None = None) -> FastAPI:
    data_dir = directory or Path(os.environ.get("D2C_DATA_DIR", ".runtime"))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        data_dir.mkdir(parents=True, exist_ok=True)
        storage = Storage(data_dir / "ops.sqlite")
        with SqliteSaver.from_conn_string(str(data_dir / "checkpoints.sqlite")) as checkpointer:
            triage = Triage(storage, checkpointer)
            for tenant, case_id in storage.pending_work():
                try:
                    triage.advance(tenant, case_id)
                except Exception:
                    logger.exception("Could not recover simulated case %s", case_id)
            app.state.triage = triage
            yield

    app = FastAPI(title="D2C Ops Simulator", lifespan=lifespan)

    @app.exception_handler(MissingCase)
    async def missing_case(_request: Request, _error: MissingCase):
        return JSONResponse({"detail": "Case not found."}, status_code=404)

    @app.exception_handler(Conflict)
    async def conflict(_request: Request, error: Conflict):
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.get("/health")
    def health():
        return {"status": "ok", "mode": "simulator"}

    @app.get("/cases")
    def list_cases(request: Request, actor: Annotated[Actor, Depends(current_actor)]):
        return request.app.state.triage.storage.list_cases(actor.tenant)

    @app.get("/cases/{case_id}")
    def get_case(case_id: str, request: Request, actor: Annotated[Actor, Depends(current_actor)]):
        return request.app.state.triage.storage.view(actor.tenant, case_id)

    @app.post("/events")
    def intake(body: SimulatedEvent, request: Request, actor: Annotated[Actor, Depends(operator)]):
        triage = request.app.state.triage
        with triage.lock:
            case_id = triage.storage.ingest(
                actor.tenant, body.delivery_id, body.order_ref, body.scenario, body.incident_ref
            )
            return triage.advance(actor.tenant, case_id)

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
