"""Durable task scheduling and independent local agent workers."""

import json
import logging
from threading import Event, Thread
from time import time
from uuid import uuid4

from .customer_support import DraftUnavailable, draft_reply
from .shopify import ShopifyError, evidence_ref
from .storage import Conflict, MissingCase
from .web_monitor import WebMonitor, load_targets
from .mobile_monitor import MobileMonitor, load_fixtures
from .storefront_journey import load_journeys
from .shopify_storefront import load_shopify_journey

logger = logging.getLogger(__name__)

AGENTS = {
    "supervisor": ("Supervisor", "Discover and coordinate pending case work"),
    "shopify": ("Shopify", "Read recent development-store orders"),
    "backend": ("Backend Monitoring", "Check local persistence and pending cases"),
    "order": ("Order Management", "Run fulfillment triage"),
    "support": ("Customer Support", "Prepare order-status replies for approval"),
    "web": ("Web Application", "Monitor configured storefront endpoints and escalate incidents"),
    "mobile": ("Mobile Application", "Monitor aggregate Android and iOS app health"),
}
TENANTS = ("northstar", "daymark", "shopify-dev")
MAX_ATTEMPTS = 3
INTERVALS = {"supervisor": 30, "shopify": 120, "backend": 60, "web": 120, "mobile": 120}
SCHEMA = """
CREATE TABLE IF NOT EXISTS runtime_tasks (
    id TEXT PRIMARY KEY,
    tenant TEXT NOT NULL,
    task_key TEXT NOT NULL,
    agent TEXT NOT NULL,
    kind TEXT NOT NULL,
    parent_agent TEXT,
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0,
    available_at REAL NOT NULL,
    created_at REAL NOT NULL,
    started_at REAL,
    completed_at REAL,
    summary TEXT,
    UNIQUE (tenant, task_key)
);
CREATE INDEX IF NOT EXISTS runtime_ready ON runtime_tasks(agent, status, available_at);
CREATE TABLE IF NOT EXISTS runtime_events (
    id INTEGER PRIMARY KEY,
    tenant TEXT NOT NULL,
    task_id TEXT NOT NULL,
    agent TEXT NOT NULL,
    status TEXT NOT NULL,
    recorded_at REAL NOT NULL,
    FOREIGN KEY(task_id) REFERENCES runtime_tasks(id)
);
CREATE TABLE IF NOT EXISTS runtime_workers (
    agent TEXT PRIMARY KEY,
    heartbeat REAL NOT NULL,
    task_id TEXT,
    FOREIGN KEY(task_id) REFERENCES runtime_tasks(id)
);
CREATE TABLE IF NOT EXISTS runtime_orders (
    tenant TEXT NOT NULL,
    order_ref TEXT NOT NULL,
    evidence TEXT NOT NULL,
    observed_at REAL NOT NULL,
    PRIMARY KEY (tenant, order_ref)
);
"""


class TaskQueue:
    def __init__(self, storage):
        self.storage = storage
        with storage.connection() as db:
            db.executescript(SCHEMA)

    @staticmethod
    def record(db, task, status):
        db.execute(
            "INSERT INTO runtime_events (tenant, task_id, agent, status, recorded_at) VALUES (?, ?, ?, ?, ?)",
            (task["tenant"], task["id"], task["agent"], status, time()),
        )

    def enqueue(self, tenant, key, agent, kind, payload=None, parent=None):
        now = time()
        task_id = str(uuid4())
        with self.storage.connection() as db:
            result = db.execute(
                """INSERT OR IGNORE INTO runtime_tasks
                   (id, tenant, task_key, agent, kind, parent_agent, payload, available_at, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (task_id, tenant, key, agent, kind, parent, json.dumps(payload or {}), now, now),
            )
            if result.rowcount:
                self.record(db, {"id": task_id, "tenant": tenant, "agent": agent}, "queued")
                return True
        return False

    def has_pending(self, tenant, kind):
        with self.storage.connection() as db:
            return db.execute(
                "SELECT 1 FROM runtime_tasks WHERE tenant = ? AND kind = ? AND status IN ('queued', 'running') LIMIT 1",
                (tenant, kind),
            ).fetchone() is not None

    def recover(self):
        with self.storage.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            for task in db.execute("SELECT * FROM runtime_tasks WHERE status = 'running'").fetchall():
                status = "failed" if task["attempts"] >= MAX_ATTEMPTS else "queued"
                db.execute(
                    """UPDATE runtime_tasks SET status = ?, available_at = ?, summary = ?,
                       completed_at = ? WHERE id = ?""",
                    (status, time(), "Recovered interrupted work", time() if status == "failed" else None, task["id"]),
                )
                self.record(db, task, status)
            db.execute("DELETE FROM runtime_workers")

    def retry(self, tenant, task_id):
        with self.storage.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            task = db.execute(
                "SELECT * FROM runtime_tasks WHERE tenant = ? AND id = ?", (tenant, task_id),
            ).fetchone()
            if task is None:
                raise MissingCase()
            if task["status"] != "failed":
                raise Conflict("Only failed runtime tasks can be retried.")
            db.execute(
                """UPDATE runtime_tasks SET status = 'queued', attempts = 0,
                   available_at = ?, completed_at = NULL, started_at = NULL, summary = NULL WHERE id = ?""",
                (time(), task_id),
            )
            self.record(db, task, "queued")

    def heartbeat(self, agent, task_id=None):
        with self.storage.connection() as db:
            db.execute(
                """INSERT INTO runtime_workers (agent, heartbeat, task_id) VALUES (?, ?, ?)
                   ON CONFLICT(agent) DO UPDATE SET heartbeat = excluded.heartbeat, task_id = excluded.task_id""",
                (agent, time(), task_id),
            )

    def claim(self, agent):
        now = time()
        with self.storage.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT * FROM runtime_tasks WHERE agent = ? AND status = 'queued' AND available_at <= ?
                   ORDER BY created_at, id LIMIT 1""", (agent, now),
            ).fetchone()
            if row is None:
                return None
            task = dict(row)
            task["attempts"] += 1
            db.execute(
                """UPDATE runtime_tasks SET status = 'running', attempts = ?, started_at = ?,
                   completed_at = NULL, summary = NULL WHERE id = ?""",
                (task["attempts"], now, task["id"]),
            )
            self.record(db, task, "running")
            task["payload"] = json.loads(task["payload"])
            return task

    def finish(self, task, summary, failed=False):
        retry = failed and task["attempts"] < MAX_ATTEMPTS
        status = "queued" if retry else "failed" if failed else "succeeded"
        now = time()
        with self.storage.connection() as db:
            db.execute(
                """UPDATE runtime_tasks SET status = ?, summary = ?, available_at = ?, completed_at = ?,
                   payload = ? WHERE id = ? AND status = 'running'""",
                (status, summary, now + 15 * task["attempts"] if retry else now,
                 None if retry else now, json.dumps(task["payload"]), task["id"]),
            )
            self.record(db, task, "retry_scheduled" if retry else status)

    def observe(self, tenant, evidence):
        with self.storage.connection() as db:
            db.execute(
                """INSERT INTO runtime_orders VALUES (?, ?, ?, ?)
                   ON CONFLICT(tenant, order_ref) DO UPDATE SET
                   evidence = excluded.evidence, observed_at = excluded.observed_at""",
                (tenant, evidence_ref(evidence), json.dumps(evidence), time()),
            )

    def current_evidence(self, tenant, order_ref):
        with self.storage.connection() as db:
            row = db.execute(
                "SELECT evidence FROM runtime_orders WHERE tenant = ? AND order_ref = ?",
                (tenant, order_ref),
            ).fetchone()
        return json.loads(row["evidence"]) if row else None

    def snapshot(self, tenant, enabled, shopify_configured=False, web_configured=False,
                 mobile_configured=False):
        with self.storage.connection() as db:
            counts = {row["status"]: row["total"] for row in db.execute(
                "SELECT status, COUNT(*) AS total FROM runtime_tasks WHERE tenant = ? GROUP BY status", (tenant,),
            )}
            approvals = db.execute(
                "SELECT COUNT(*) FROM support_replies WHERE tenant = ? AND decision IS NULL", (tenant,)
            ).fetchone()[0]
            escalations = db.execute(
                "SELECT COUNT(*) FROM support_inquiries WHERE tenant = ? AND category != 'order_status'", (tenant,)
            ).fetchone()[0]
            workers = []
            for agent, (name, responsibility) in AGENTS.items():
                heartbeat = db.execute(
                    "SELECT heartbeat FROM runtime_workers WHERE agent = ?", (agent,)
                ).fetchone()
                running = db.execute(
                    "SELECT kind FROM runtime_tasks WHERE agent = ? AND tenant = ? AND status = 'running'",
                    (agent, tenant),
                ).fetchone()
                queued = db.execute(
                    "SELECT COUNT(*) FROM runtime_tasks WHERE agent = ? AND tenant = ? AND status = 'queued'",
                    (agent, tenant),
                ).fetchone()[0]
                last = db.execute(
                    """SELECT summary, completed_at FROM runtime_tasks
                       WHERE agent = ? AND tenant = ? AND completed_at IS NOT NULL
                       ORDER BY completed_at DESC LIMIT 1""", (agent, tenant),
                ).fetchone()
                online = enabled and heartbeat is not None and time() - heartbeat["heartbeat"] < 45
                available = (agent != "shopify" or (shopify_configured and tenant == "shopify-dev"))
                if agent == "web":
                    available = web_configured
                if agent == "mobile":
                    available = mobile_configured
                workers.append({
                    "id": agent, "name": name, "responsibility": responsibility,
                    "status": "offline" if not online else "unavailable" if not available else "working" if running else "idle",
                    "task": running["kind"] if running else None, "queued": queued,
                    "heartbeat": heartbeat["heartbeat"] if heartbeat else None,
                    "last_result": dict(last) if last else None,
                })
            tasks = [dict(row) for row in db.execute(
                """SELECT id, agent, kind, parent_agent, status, attempts, created_at, started_at,
                          completed_at, summary, json_extract(payload, '$.case_id') AS case_id
                   FROM runtime_tasks WHERE tenant = ? ORDER BY created_at DESC, id LIMIT 50""", (tenant,),
            )]
            events = [dict(row) for row in db.execute(
                """SELECT e.id, e.task_id, e.agent, e.status, e.recorded_at, t.kind, t.parent_agent
                   FROM runtime_events e JOIN runtime_tasks t ON t.id = e.task_id
                   WHERE e.tenant = ? ORDER BY e.id DESC LIMIT 40""", (tenant,),
            )]
            observed = db.execute("SELECT COUNT(*) FROM runtime_orders WHERE tenant = ?", (tenant,)).fetchone()[0]
        return {"enabled": enabled, "workers": workers, "counts": counts, "tasks": tasks,
                "events": events, "observed_orders": observed, "approvals": approvals, "escalations": escalations}


class AgentRuntime:
    def __init__(self, triage, shopify, enabled=True, poll_interval=1):
        self.triage = triage
        self.shopify = shopify
        self.enabled = enabled
        self.queue = TaskQueue(triage.storage)
        self.web = WebMonitor(triage.storage, load_targets(TENANTS), load_journeys(TENANTS), load_shopify_journey())
        self.mobile = MobileMonitor(triage.storage, load_fixtures(TENANTS))
        self.stop_event = Event()
        self.poll_interval = poll_interval
        self.threads = []
        self.scheduled_buckets = {}

    def start(self):
        if not self.enabled:
            return
        self.queue.recover()
        for agent in AGENTS:
            thread = Thread(target=self.worker, args=(agent,), name=f"d2c-{agent}", daemon=True)
            thread.start()
            self.threads.append(thread)

    def stop(self):
        self.stop_event.set()
        for thread in self.threads:
            thread.join()

    def schedule(self):
        for agent, interval in INTERVALS.items():
            tenants = ("shopify-dev",) if agent == "shopify" else TENANTS
            if agent == "shopify" and self.shopify is None:
                continue
            bucket = int(time() // interval)
            if self.scheduled_buckets.get(agent) == bucket:
                continue
            for tenant in tenants:
                if agent == "web" and not self.web.configured(tenant):
                    continue
                if agent == "mobile" and not self.mobile.configured(tenant):
                    continue
                kind = f"{agent}_scan"
                if not self.queue.has_pending(tenant, kind):
                    self.queue.enqueue(tenant, f"{agent}:{bucket}", agent, kind,
                                       parent=None if agent == "supervisor" else "supervisor")
            self.scheduled_buckets[agent] = bucket

    def worker(self, agent):
        while not self.stop_event.is_set():
            try:
                self.queue.heartbeat(agent)
                if agent == "supervisor":
                    self.schedule()
                task = self.queue.claim(agent)
                if task:
                    self.queue.heartbeat(agent, task["id"])
                    try:
                        summary = self.execute(task)
                    except (DraftUnavailable, ShopifyError) as error:
                        self.queue.finish(task, str(error), failed=True)
                    except Exception:
                        # Upstream exceptions may contain request data; use a fixed summary.
                        self.queue.finish(task, "Task failed; see agent configuration and retry status.", failed=True)
                    else:
                        self.queue.finish(task, summary)
                    continue
            except Exception:
                logger.warning("Runtime worker %s could not access the task queue", agent)
            self.stop_event.wait(self.poll_interval)

    def execute(self, task):
        tenant = task["tenant"]
        kind = task["kind"]
        storage = self.triage.storage
        if kind == "supervisor_scan":
            pending = [case_id for owner, case_id in storage.pending_work() if owner == tenant]
            for case_id in pending:
                self.queue.enqueue(tenant, f"triage:{case_id}", "order", "advance_case",
                                   {"case_id": case_id}, "supervisor")
            if tenant == "shopify-dev":
                for row in storage.list_cases(tenant):
                    if row["status"] == "manual_review":
                        self.enqueue_support(tenant, row["id"], "supervisor")
            return f"Checked pending workflow; {len(pending)} cases need triage."
        if kind == "web_scan":
            snapshot = self.web.scan(tenant, task["id"])
            for incident in snapshot["incidents"]:
                if incident["recovered_at"] is None:
                    self.queue.enqueue(tenant, f"web-incident:{incident['id']}", "supervisor",
                                       "web_incident_review", {"incident_id": incident["id"]}, "web")
            summary = f"Checked {snapshot['configured']} storefront endpoints"
            if snapshot["journey_configured"]:
                summary += " and a staging browser journey"
            if snapshot["shopify_journey_configured"]:
                summary += " and Shopify QA journey schedule"
            return summary + "."
        if kind == "web_incident_review":
            self.queue.enqueue(tenant, f"web-backend:{task['payload']['incident_id']}", "backend",
                               "backend_scan", parent="supervisor")
            if tenant == "shopify-dev" and self.shopify is not None:
                self.queue.enqueue(tenant, f"web-shopify:{task['payload']['incident_id']}", "shopify",
                                   "shopify_scan", parent="supervisor")
            return "Storefront incident recorded; operator review requested and evidence checks dispatched."
        if kind == "mobile_scan":
            self.mobile.scan(tenant, task["id"])
            for incident in self.mobile.open_incidents(tenant):
                self.queue.enqueue(
                    tenant, f"mobile-incident:{incident['id']}", "supervisor",
                    "mobile_incident_review", {"incident_id": incident["id"]}, "mobile",
                )
            return f"Recorded {len(self.mobile.fixtures.get(tenant, []))} aggregate mobile health observations."
        if kind == "mobile_incident_review":
            incident = self.mobile.incident(tenant, task["payload"]["incident_id"])
            if incident["recovered_at"] is not None:
                return "Mobile incident recovered before escalation."
            self.queue.enqueue(
                tenant, f"mobile-backend:{incident['id']}", "backend",
                "mobile_evidence_review", {"incident_id": incident["id"]}, "supervisor",
            )
            return "Mobile incident reviewed; aggregate evidence sent to Backend Monitoring and operator review requested."
        if kind == "mobile_evidence_review":
            incident = self.mobile.incident(tenant, task["payload"]["incident_id"])
            if incident["recovered_at"] is not None:
                return "Mobile incident recovered before backend review."
            return (f"Reviewed {incident['platform']} {incident['app']} {incident['version']} "
                    f"mobile evidence ({incident['result']}); no device identifiers or logs received.")
        if kind == "backend_scan":
            return f"Local case storage available; {len(storage.list_cases(tenant))} cases recorded."
        if kind == "shopify_scan":
            evidence_list = self.shopify.recent_orders()
            for evidence in evidence_list:
                self.queue.observe(tenant, evidence)
                if evidence["status"] in {"UNFULFILLED", "PARTIALLY_FULFILLED"}:
                    self.queue.enqueue(tenant, f"discover:{evidence_ref(evidence)}:{evidence['status']}", "order",
                                       "inspect_discovered_order", {"evidence": evidence}, "shopify")
            return f"Read {len(evidence_list)} recent Shopify orders."
        if kind == "advance_case":
            with self.triage.lock:
                case = self.triage.advance(tenant, task["payload"]["case_id"])
            return f"Fulfillment case outcome: {case['status']}."
        if kind == "inspect_discovered_order":
            evidence = task["payload"]["evidence"]
            current = self.queue.current_evidence(tenant, evidence_ref(evidence))
            if current and current["status"] != evidence["status"]:
                return "Order status changed; latest observation retained for manual review."
            existing = next((row for row in storage.list_cases(tenant)
                             if row["order_ref"] == evidence_ref(evidence)), None)
            case = storage.view(tenant, existing["id"]) if existing else self.triage.ingest_shopify(evidence)
            task["payload"]["case_id"] = case["id"]
            self.enqueue_support(tenant, case["id"], "order")
            return f"Shopify case outcome: {case['status']}."
        if kind == "draft_support":
            with self.triage.lock:
                case_id = task["payload"]["case_id"]
                case = storage.view(tenant, case_id)
                if case["support_reply"] or (case["support_inquiry"] and case["support_inquiry"]["category"] != "order_status"):
                    return "Existing support outcome preserved."
                latest = self.queue.current_evidence(tenant, case["order_ref"])
                if latest is None or latest["status"] != case["source"]["status"]:
                    return "Latest order status differs from case evidence; manual review required."
                if case["support_inquiry"] is None:
                    storage.record_support_inquiry(tenant, case_id, "order_status")
                reply, generator = draft_reply(case)
                storage.save_support_reply(tenant, case_id, reply, generator)
            return "Customer reply prepared; awaiting human approval."
        raise ValueError("Unknown task kind")

    def enqueue_support(self, tenant, case_id, parent):
        case = self.triage.storage.view(tenant, case_id)
        latest = self.queue.current_evidence(tenant, case["order_ref"])
        if (latest and case["status"] == "manual_review" and case["source"]
                and latest["status"] == case["source"]["status"]
                and case["source"]["status"] in {"UNFULFILLED", "PARTIALLY_FULFILLED"}
                and not case["support_reply"]
                and (not case["support_inquiry"] or case["support_inquiry"]["category"] == "order_status")):
            self.queue.enqueue(tenant, f"support:{case_id}", "support", "draft_support",
                               {"case_id": case_id}, parent)
