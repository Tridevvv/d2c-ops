import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY,
    tenant TEXT NOT NULL,
    order_ref TEXT NOT NULL,
    scenario TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'processing',
    findings TEXT NOT NULL DEFAULT '[]',
    proposal TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (tenant, order_ref),
    UNIQUE (tenant, id)
);
CREATE TABLE IF NOT EXISTS deliveries (
    tenant TEXT NOT NULL,
    delivery_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    PRIMARY KEY (tenant, delivery_id),
    FOREIGN KEY (tenant, case_id) REFERENCES cases (tenant, id)
);
CREATE TABLE IF NOT EXISTS reviews (
    tenant TEXT NOT NULL,
    case_id TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('approve', 'reject')),
    digest TEXT NOT NULL,
    reason TEXT NOT NULL,
    decided_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (tenant, case_id),
    FOREIGN KEY (tenant, case_id) REFERENCES cases (tenant, id)
);
CREATE TABLE IF NOT EXISTS tickets (
    id TEXT PRIMARY KEY,
    tenant TEXT NOT NULL,
    case_id TEXT NOT NULL,
    order_ref TEXT NOT NULL,
    category TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (tenant, case_id),
    FOREIGN KEY (tenant, case_id) REFERENCES reviews (tenant, case_id)
);
"""


class Conflict(Exception):
    pass


class MissingCase(Exception):
    pass


class Storage:
    def __init__(self, path: Path):
        self.path = path
        with self.connection() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def ingest(self, tenant: str, delivery: str, order: str, scenario: str) -> str:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            delivered = db.execute(
                """SELECT cases.* FROM deliveries JOIN cases
                   ON deliveries.tenant = cases.tenant AND deliveries.case_id = cases.id
                   WHERE deliveries.tenant = ? AND delivery_id = ?""",
                (tenant, delivery),
            ).fetchone()
            if delivered:
                if (delivered["order_ref"], delivered["scenario"]) != (order, scenario):
                    raise Conflict("This delivery ID already refers to a different event.")
                return delivered["id"]
            existing = db.execute(
                "SELECT id, scenario FROM cases WHERE tenant = ? AND order_ref = ?", (tenant, order)
            ).fetchone()
            if existing and existing["scenario"] != scenario:
                raise Conflict("This simulated order already belongs to a different scenario.")
            case_id = existing["id"] if existing else str(uuid4())
            if not existing:
                db.execute(
                    "INSERT INTO cases (id, tenant, order_ref, scenario) VALUES (?, ?, ?, ?)",
                    (case_id, tenant, order, scenario),
                )
            db.execute("INSERT INTO deliveries VALUES (?, ?, ?)", (tenant, delivery, case_id))
        return case_id

    def view(self, tenant: str, case_id: str) -> dict:
        with self.connection() as db:
            row = db.execute("SELECT * FROM cases WHERE tenant = ? AND id = ?", (tenant, case_id)).fetchone()
            if row is None:
                raise MissingCase()
            case = dict(row)
            case["findings"] = json.loads(case["findings"])
            case["proposal"] = json.loads(case["proposal"]) if case["proposal"] else None
            for key, query in (
                ("review", "SELECT * FROM reviews WHERE tenant = ? AND case_id = ?"),
                ("ticket", "SELECT * FROM tickets WHERE tenant = ? AND case_id = ?"),
            ):
                item = db.execute(query, (tenant, case_id)).fetchone()
                case[key] = dict(item) if item else None
        return case

    def list_cases(self, tenant: str) -> list[dict]:
        with self.connection() as db:
            rows = db.execute(
                """SELECT id, order_ref, scenario, status, created_at FROM cases
                   WHERE tenant = ? ORDER BY created_at DESC, rowid DESC""", (tenant,)
            ).fetchall()
        return [dict(row) for row in rows]

    def pending_work(self) -> list[tuple[str, str]]:
        with self.connection() as db:
            return [
                (row["tenant"], row["id"])
                for row in db.execute(
                    """SELECT c.tenant, c.id FROM cases c WHERE c.status = 'processing'
                       OR (c.status = 'awaiting_approval' AND EXISTS (
                           SELECT 1 FROM reviews r WHERE r.tenant = c.tenant AND r.case_id = c.id
                       ))"""
                )
            ]

    def record_review(
        self, tenant: str, case_id: str, reviewer: str, decision: str, digest: str, reason: str
    ) -> None:
        case = self.view(tenant, case_id)
        if case["review"]:
            saved = case["review"]
            if (saved["reviewer"], saved["decision"], saved["digest"], saved["reason"]) == (
                reviewer, decision, digest, reason
            ):
                return
            raise Conflict("A decision has already been recorded for this proposal.")
        if case["status"] != "awaiting_approval" or case["proposal"]["digest"] != digest:
            raise Conflict("The proposal is stale or unavailable for review.")
        with self.connection() as db:
            db.execute(
                "INSERT INTO reviews (tenant, case_id, reviewer, decision, digest, reason) VALUES (?, ?, ?, ?, ?, ?)",
                (tenant, case_id, reviewer, decision, digest, reason),
            )

    def project(self, tenant: str, case_id: str, state: dict) -> None:
        findings = [state[key] for key in ("supervisor", "shopify", "backend", "order_management")]
        proposal = state.get("proposal")
        status = {"approve": "ticket_created", "reject": "rejected", None: "awaiting_approval"}[
            state.get("decision")
        ] if proposal else state["order_management"]["code"]
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if status == "ticket_created":
                review = db.execute(
                    "SELECT decision, digest FROM reviews WHERE tenant = ? AND case_id = ?",
                    (tenant, case_id),
                ).fetchone()
                if (not review or review["decision"] != "approve"
                        or review["digest"] != proposal["digest"]
                        or proposal["operation"] != "create_simulated_ticket"):
                    raise Conflict("Ticket creation requires approval of this exact simulation proposal.")
                db.execute(
                    """INSERT INTO tickets (id, tenant, case_id, order_ref, category)
                       VALUES (?, ?, ?, ?, ?) ON CONFLICT (tenant, case_id) DO NOTHING""",
                    (f"SIM-{case_id}", tenant, case_id, proposal["order_ref"], proposal["category"]),
                )
            db.execute(
                "UPDATE cases SET status = ?, findings = ?, proposal = ? WHERE tenant = ? AND id = ?",
                (status, json.dumps(findings), json.dumps(proposal) if proposal else None, tenant, case_id),
            )
