import json
from hashlib import sha256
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
CREATE TABLE IF NOT EXISTS case_orders (
    tenant TEXT NOT NULL,
    order_ref TEXT NOT NULL,
    case_id TEXT NOT NULL,
    PRIMARY KEY (tenant, order_ref),
    FOREIGN KEY (tenant, case_id) REFERENCES cases (tenant, id)
);
CREATE INDEX IF NOT EXISTS case_orders_by_case ON case_orders (tenant, case_id);
CREATE TABLE IF NOT EXISTS case_sources (
    tenant TEXT NOT NULL,
    case_id TEXT NOT NULL,
    evidence TEXT NOT NULL,
    PRIMARY KEY (tenant, case_id),
    FOREIGN KEY (tenant, case_id) REFERENCES cases (tenant, id)
);
CREATE TABLE IF NOT EXISTS case_activity (
    sequence INTEGER PRIMARY KEY,
    tenant TEXT NOT NULL,
    case_id TEXT NOT NULL,
    node TEXT NOT NULL,
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (tenant, case_id, node),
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
CREATE TABLE IF NOT EXISTS support_inquiries (
    tenant TEXT NOT NULL,
    case_id TEXT NOT NULL,
    category TEXT NOT NULL,
    PRIMARY KEY (tenant, case_id),
    FOREIGN KEY (tenant, case_id) REFERENCES cases (tenant, id)
);
CREATE TABLE IF NOT EXISTS support_replies (
    tenant TEXT NOT NULL,
    case_id TEXT NOT NULL,
    reply TEXT NOT NULL,
    generator TEXT NOT NULL,
    digest TEXT NOT NULL,
    reviewer TEXT,
    decision TEXT CHECK (decision IN ('approve', 'reject')),
    decided_at TEXT,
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
            db.execute("BEGIN IMMEDIATE")
            # Upgrade existing local simulator databases without changing their case or graph IDs.
            if "incident_ref" not in {column["name"] for column in db.execute("PRAGMA table_info(cases)")}:
                db.execute("ALTER TABLE cases ADD COLUMN incident_ref TEXT")
            if "order_ref" not in {column["name"] for column in db.execute("PRAGMA table_info(deliveries)")}:
                db.execute("ALTER TABLE deliveries ADD COLUMN order_ref TEXT")
            db.execute(
                """CREATE UNIQUE INDEX IF NOT EXISTS cases_by_incident ON cases (tenant, incident_ref)
                   WHERE incident_ref IS NOT NULL"""
            )
            db.execute("INSERT OR IGNORE INTO case_orders SELECT tenant, order_ref, id FROM cases")
            # Existing drafts predate inquiry classification and handoff collection.
            db.execute(
                """INSERT OR IGNORE INTO support_inquiries
                   SELECT tenant, case_id, 'order_status' FROM support_replies"""
            )
            for node in ("support_intake", "support_draft"):
                db.execute(
                    """INSERT OR IGNORE INTO case_activity (tenant, case_id, node)
                       SELECT tenant, case_id, ? FROM support_replies""", (node,)
                )
            db.execute(
                """INSERT OR IGNORE INTO case_activity (tenant, case_id, node)
                   SELECT tenant, case_id, 'support_review' FROM support_replies WHERE decision IS NOT NULL"""
            )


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

    def ingest(
        self, tenant: str, delivery: str, order: str, scenario: str, incident_ref: str | None = None,
        source: dict | None = None,
    ) -> str:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            delivered = db.execute(
                """SELECT cases.id, cases.scenario, cases.incident_ref,
                          COALESCE(deliveries.order_ref, cases.order_ref) AS order_ref
                   FROM deliveries JOIN cases
                   ON deliveries.tenant = cases.tenant AND deliveries.case_id = cases.id
                   WHERE deliveries.tenant = ? AND deliveries.delivery_id = ?""",
                (tenant, delivery),
            ).fetchone()
            if delivered:
                if (delivered["order_ref"], delivered["scenario"], delivered["incident_ref"]) != (
                    order, scenario, incident_ref
                ):
                    raise Conflict("This delivery ID already refers to a different event.")
                return delivered["id"]
            existing_order = db.execute(
                """SELECT c.id, c.scenario, c.incident_ref FROM case_orders o JOIN cases c
                   ON c.tenant = o.tenant AND c.id = o.case_id
                   WHERE o.tenant = ? AND o.order_ref = ?""",
                (tenant, order),
            ).fetchone()
            if existing_order and (existing_order["scenario"], existing_order["incident_ref"]) != (
                scenario, incident_ref
            ):
                raise Conflict("This simulated order already belongs to a different case.")
            existing_case = existing_order
            if existing_case is None and incident_ref is not None:
                existing_case = db.execute(
                    "SELECT id FROM cases WHERE tenant = ? AND incident_ref = ?", (tenant, incident_ref)
                ).fetchone()
            case_id = existing_case["id"] if existing_case else str(uuid4())
            if existing_case is None:
                db.execute(
                    "INSERT INTO cases (id, tenant, order_ref, scenario, incident_ref) VALUES (?, ?, ?, ?, ?)",
                    (case_id, tenant, order, scenario, incident_ref),
                )
                if source:
                    db.execute("INSERT INTO case_sources VALUES (?, ?, ?)", (tenant, case_id, json.dumps(source)))
            if existing_order is None:
                db.execute(
                    "INSERT INTO case_orders (tenant, order_ref, case_id) VALUES (?, ?, ?)",
                    (tenant, order, case_id),
                )
            db.execute(
                "INSERT INTO deliveries (tenant, delivery_id, case_id, order_ref) VALUES (?, ?, ?, ?)",
                (tenant, delivery, case_id, order),
            )
        return case_id

    def view(self, tenant: str, case_id: str) -> dict:
        with self.connection() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT * FROM cases WHERE tenant = ? AND id = ?", (tenant, case_id)).fetchone()
            if row is None:
                raise MissingCase()
            case = dict(row)
            case["findings"] = json.loads(case["findings"])
            case["proposal"] = json.loads(case["proposal"]) if case["proposal"] else None
            case["affected_orders"] = [
                item["order_ref"]
                for item in db.execute(
                    "SELECT order_ref FROM case_orders WHERE tenant = ? AND case_id = ? ORDER BY order_ref",
                    (tenant, case_id),
                )
            ]
            case["affected_order_count"] = len(case["affected_orders"])
            source = db.execute(
                "SELECT evidence FROM case_sources WHERE tenant = ? AND case_id = ?", (tenant, case_id)
            ).fetchone()
            case["source"] = json.loads(source["evidence"]) if source else None
            case["shopify_order_id"] = case["source"]["order_id"] if case["source"] else None
            case["activity"] = [
                dict(item) for item in db.execute(
                    """SELECT sequence, node, recorded_at FROM case_activity
                       WHERE tenant = ? AND case_id = ? ORDER BY sequence""", (tenant, case_id)
                )
            ]
            for key, query in (
                ("review", "SELECT * FROM reviews WHERE tenant = ? AND case_id = ?"),
                ("ticket", "SELECT * FROM tickets WHERE tenant = ? AND case_id = ?"),
                ("support_reply", "SELECT * FROM support_replies WHERE tenant = ? AND case_id = ?"),
                ("support_inquiry", "SELECT * FROM support_inquiries WHERE tenant = ? AND case_id = ?"),
            ):
                item = db.execute(query, (tenant, case_id)).fetchone()
                case[key] = dict(item) if item else None
        return case

    def record_support_inquiry(self, tenant: str, case_id: str, category: str) -> None:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                """INSERT INTO support_inquiries (tenant, case_id, category)
                   VALUES (?, ?, ?) ON CONFLICT (tenant, case_id) DO NOTHING""",
                (tenant, case_id, category),
            )
            db.execute(
                "INSERT OR IGNORE INTO case_activity (tenant, case_id, node) VALUES (?, ?, 'support_intake')",
                (tenant, case_id),
            )
            if category != "order_status":
                db.execute(
                    "INSERT OR IGNORE INTO case_activity (tenant, case_id, node) VALUES (?, ?, 'support_escalation')",
                    (tenant, case_id),
                )

    def save_support_reply(self, tenant: str, case_id: str, reply: str, generator: str) -> None:
        digest = sha256(json.dumps([tenant, case_id, reply, generator]).encode()).hexdigest()
        with self.connection() as db:
            db.execute(
                """INSERT INTO support_replies (tenant, case_id, reply, generator, digest)
                   VALUES (?, ?, ?, ?, ?) ON CONFLICT (tenant, case_id) DO NOTHING""",
                (tenant, case_id, reply, generator, digest),
            )
            db.execute(
                "INSERT OR IGNORE INTO case_activity (tenant, case_id, node) VALUES (?, ?, 'support_draft')",
                (tenant, case_id),
            )

    def review_support_reply(
        self, tenant: str, case_id: str, reviewer: str, decision: str, digest: str,
    ) -> None:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM cases WHERE tenant = ? AND id = ?", (tenant, case_id)).fetchone():
                raise MissingCase()
            row = db.execute(
                "SELECT * FROM support_replies WHERE tenant = ? AND case_id = ?", (tenant, case_id)
            ).fetchone()
            if row is None or row["digest"] != digest:
                raise Conflict("The reply is stale or unavailable for review.")
            if row["decision"] is not None:
                if (row["reviewer"], row["decision"]) == (reviewer, decision):
                    return
                raise Conflict("A decision has already been recorded for this reply.")
            db.execute(
                """UPDATE support_replies SET reviewer = ?, decision = ?, decided_at = CURRENT_TIMESTAMP
                   WHERE tenant = ? AND case_id = ?""",
                (reviewer, decision, tenant, case_id),
            )
            db.execute(
                "INSERT OR IGNORE INTO case_activity (tenant, case_id, node) VALUES (?, ?, 'support_review')",
                (tenant, case_id),
            )

    def record_activity(self, tenant: str, case_id: str, node: str) -> None:
        with self.connection() as db:
            db.execute(
                """INSERT INTO case_activity (tenant, case_id, node) VALUES (?, ?, ?)
                   ON CONFLICT (tenant, case_id, node) DO NOTHING""", (tenant, case_id, node)
            )

    def list_cases(self, tenant: str) -> list[dict]:
        with self.connection() as db:
            rows = db.execute(
                """SELECT c.id, c.order_ref, c.scenario, c.status, c.created_at, c.incident_ref,
                          json_extract(s.evidence, '$.order_id') AS shopify_order_id,
                          EXISTS (SELECT 1 FROM support_replies r
                                  WHERE r.tenant = c.tenant AND r.case_id = c.id
                                  AND r.decision IS NULL) AS support_reply_pending,
                          (SELECT COUNT(*) FROM case_orders o
                           WHERE o.tenant = c.tenant AND o.case_id = c.id) AS affected_order_count
                   FROM cases c LEFT JOIN case_sources s ON s.tenant = c.tenant AND s.case_id = c.id
                   WHERE c.tenant = ? ORDER BY c.created_at DESC, c.rowid DESC""", (tenant,)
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
                target = db.execute(
                    "SELECT incident_ref, order_ref FROM cases WHERE tenant = ? AND id = ?", (tenant, case_id)
                ).fetchone()
                review = db.execute(
                    "SELECT decision, digest FROM reviews WHERE tenant = ? AND case_id = ?",
                    (tenant, case_id),
                ).fetchone()
                if (not target or not review or review["decision"] != "approve"
                        or review["digest"] != proposal["digest"]
                        or target["incident_ref"] != proposal.get("incident_ref")
                        or target["order_ref"] != proposal["order_ref"]
                        or proposal["operation"] != "create_simulated_ticket"):
                    raise Conflict("Ticket creation requires approval of this exact simulation proposal.")
                db.execute(
                    """INSERT INTO tickets (id, tenant, case_id, order_ref, category)
                       VALUES (?, ?, ?, ?, ?) ON CONFLICT (tenant, case_id) DO NOTHING""",
                    (f"SIM-{case_id}", tenant, case_id, proposal["order_ref"], proposal["category"]),
                )
                db.execute(
                    """INSERT INTO case_activity (tenant, case_id, node) VALUES (?, ?, 'ticket')
                       ON CONFLICT (tenant, case_id, node) DO NOTHING""", (tenant, case_id)
                )
            db.execute(
                "UPDATE cases SET status = ?, findings = ?, proposal = ? WHERE tenant = ? AND id = ?",
                (status, json.dumps(findings), json.dumps(proposal) if proposal else None, tenant, case_id),
            )
