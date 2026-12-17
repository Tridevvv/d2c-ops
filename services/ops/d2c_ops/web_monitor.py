"""Read-only storefront checks with durable, tenant-scoped incident history."""

import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
from time import monotonic, time
from urllib.parse import urlsplit
from uuid import uuid4

from .storage import MissingCase
from .storefront_journey import run_journey
from .shopify_storefront import TENANT as SHOPIFY_TENANT, run_shopify_journey

KINDS = {"home", "product", "cart", "checkout", "api", "link"}
IDENTIFIER = re.compile(r"^[a-zA-Z0-9_-]{1,40}$")
SCHEMA = """
CREATE TABLE IF NOT EXISTS web_checks (
    task_id TEXT NOT NULL, tenant TEXT NOT NULL, target TEXT NOT NULL,
    kind TEXT NOT NULL, result TEXT NOT NULL, http_status INTEGER,
    latency_ms INTEGER NOT NULL, checked_at REAL NOT NULL,
    PRIMARY KEY (task_id, target)
);
CREATE TABLE IF NOT EXISTS web_incidents (
    id TEXT PRIMARY KEY, tenant TEXT NOT NULL, target TEXT NOT NULL,
    kind TEXT NOT NULL, result TEXT NOT NULL, opened_at REAL NOT NULL,
    recovered_at REAL, acknowledged_at REAL, acknowledged_by TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS web_open_incident
ON web_incidents(tenant, target) WHERE recovered_at IS NULL;
"""


def load_targets(tenants):
    """Only deployment configuration can authorize outbound requests."""
    raw = json.loads(os.environ.get("D2C_WEB_TARGETS", "{}"))
    if not isinstance(raw, dict) or set(raw) - set(tenants):
        raise ValueError("Invalid web monitor tenant configuration.")
    targets = {}
    for tenant, entries in raw.items():
        if not isinstance(entries, list) or len(entries) > 6:
            raise ValueError("Configure up to six web checks per store.")
        labels = set()
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {"id", "kind", "url"}:
                raise ValueError("Invalid web monitor target.")
            label, kind, url = entry["id"], entry["kind"], entry["url"]
            if not isinstance(label, str) or not IDENTIFIER.fullmatch(label) or label in labels or kind not in KINDS:
                raise ValueError("Invalid or duplicate web monitor target.")
            parsed = urlsplit(url)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                    or parsed.port not in (None, 443) or parsed.query or parsed.fragment
                    or not re.fullmatch(r"[a-zA-Z0-9.-]+", parsed.hostname)
                    or any(ord(char) < 33 or ord(char) > 126 for char in url)):
                raise ValueError("Web targets must be public HTTPS URLs without credentials or query strings.")
            labels.add(label)
        targets[tenant] = entries
    return targets


class PublicHTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        # Resolve once and connect to that exact validated address. No proxy or redirect.
        addresses = socket.getaddrinfo(self.host, 443, type=socket.SOCK_STREAM)
        ips = [ipaddress.ip_address(item[4][0]) for item in addresses]
        if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
            raise OSError("Non-public web target.")
        family, socktype, proto, _, address = addresses[0]
        connection = socket.socket(family, socktype, proto)
        try:
            connection.settimeout(self.timeout)
            connection.connect(address)
            self.sock = self._context.wrap_socket(connection, server_hostname=self.host)
        except BaseException:
            connection.close()
            raise


def probe(target):
    parsed = urlsplit(target["url"])
    started = monotonic()
    status = None
    result = "unreachable"
    connection = PublicHTTPSConnection(parsed.hostname, timeout=3, context=ssl.create_default_context())
    try:
        connection.request("GET", parsed.path or "/", headers={"User-Agent": "D2C-Ops-Monitor", "Connection": "close"})
        response = connection.getresponse()
        status = response.status
        elapsed = monotonic() - started
        if status >= 500:
            result = "server_error"
        elif status >= 400:
            result = "client_error"
        elif status >= 300:
            result = "redirect"
        elif 200 <= status < 300:
            result = "slow" if elapsed >= 2 else "healthy"
        else:
            result = "unexpected_status"
    except (OSError, http.client.HTTPException):
        pass
    finally:
        connection.close()
    return result, status, round((monotonic() - started) * 1000)


class WebMonitor:
    def __init__(self, storage, targets, journeys=None, shopify_journey=None):
        self.storage = storage
        self.targets = targets
        self.journeys = journeys or {}
        self.shopify_journey = shopify_journey
        self.shopify_auth_retry_at = 0
        with storage.connection() as db:
            db.executescript(SCHEMA)

    def configured(self, tenant):
        return bool(self.targets.get(tenant) or tenant in self.journeys
                    or (tenant == SHOPIFY_TENANT and self.shopify_journey))

    def recorded(self, tenant, task_id, target):
        with self.storage.connection() as db:
            return db.execute(
                "SELECT 1 FROM web_checks WHERE tenant=? AND task_id=? AND target=?",
                (tenant, task_id, target),
            ).fetchone() is not None

    def record(self, db, tenant, task_id, target, kind, observation):
        result, status, latency = observation
        now = time()
        inserted = db.execute(
            "INSERT OR IGNORE INTO web_checks VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (task_id, tenant, target, kind, result, status, latency, now),
        )
        if not inserted.rowcount:
            return
        if result == "healthy":
            db.execute("UPDATE web_incidents SET recovered_at=? WHERE tenant=? AND target=? AND recovered_at IS NULL",
                       (now, tenant, target))
        elif result != "skipped":
            db.execute("INSERT OR IGNORE INTO web_incidents (id,tenant,target,kind,result,opened_at) VALUES (?,?,?,?,?,?)",
                       (str(uuid4()), tenant, target, kind, result, now))

    def scan(self, tenant, task_id):
        for target in self.targets.get(tenant, []):
            if self.recorded(tenant, task_id, target["id"]):
                continue
            observation = probe(target)
            with self.storage.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                self.record(db, tenant, task_id, target["id"], target["kind"], observation)
        if tenant in self.journeys and not self.recorded(tenant, task_id, "journey:home"):
            observations = run_journey(self.journeys[tenant])
            # Persist all five observations atomically so a restarted task cannot replay a completed cart.
            with self.storage.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                for step, observation in observations.items():
                    self.record(db, tenant, task_id, f"journey:{step}", "browser", observation)
        if (tenant == SHOPIFY_TENANT and self.shopify_journey
                and not self.recorded(tenant, task_id, "shopify-journey:access")
                and time() >= self.shopify_auth_retry_at):
            observations = run_shopify_journey(self.shopify_journey)
            with self.storage.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                for step, observation in observations.items():
                    self.record(db, tenant, task_id, f"shopify-journey:{step}", "shopify_storefront", observation)
            if observations["access"][0] == "storefront_access_rejected":
                self.shopify_auth_retry_at = time() + 900
        return self.snapshot(tenant)

    def snapshot(self, tenant):
        with self.storage.connection() as db:
            checks = [dict(row) for row in db.execute(
                "SELECT target,kind,result,http_status,latency_ms,checked_at FROM web_checks WHERE tenant=? ORDER BY checked_at DESC LIMIT 60",
                (tenant,))]
            incidents = [dict(row) for row in db.execute(
                "SELECT * FROM web_incidents WHERE tenant=? ORDER BY recovered_at IS NOT NULL, opened_at DESC LIMIT 60", (tenant,))]
        return {"configured": len(self.targets.get(tenant, [])), "journey_configured": tenant in self.journeys,
                "shopify_journey_configured": tenant == SHOPIFY_TENANT and self.shopify_journey is not None,
                "checks": checks, "incidents": incidents}

    def acknowledge(self, tenant, incident_id, actor):
        with self.storage.connection() as db:
            changed = db.execute(
                "UPDATE web_incidents SET acknowledged_at=COALESCE(acknowledged_at,?), acknowledged_by=COALESCE(acknowledged_by,?) WHERE tenant=? AND id=?",
                (time(), actor, tenant, incident_id))
            if not changed.rowcount:
                raise MissingCase()
