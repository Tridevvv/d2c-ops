"""Tenant-scoped aggregate mobile health observations and incidents."""

import json
import os
import re
from time import time
from uuid import uuid4

from .storage import MissingCase

PLATFORMS = {"android", "ios"}
APP_LABEL = re.compile(r"^[a-zA-Z0-9_-]{1,40}$")
VERSION = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9.+_-]{0,39}$")
FIELDS = {
    "app", "platform", "version", "available", "crash_count", "api_failures",
    "p95_latency_ms", "availability_percent",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS mobile_checks (
    task_id TEXT NOT NULL, tenant TEXT NOT NULL, app TEXT NOT NULL,
    platform TEXT NOT NULL, version TEXT NOT NULL, source TEXT NOT NULL,
    result TEXT NOT NULL, crash_count INTEGER, api_failures INTEGER,
    p95_latency_ms INTEGER, availability_percent REAL, observed_at REAL NOT NULL,
    checked_at REAL NOT NULL,
    PRIMARY KEY (task_id, tenant, app, platform, version)
);
CREATE TABLE IF NOT EXISTS mobile_incidents (
    id TEXT PRIMARY KEY, tenant TEXT NOT NULL, app TEXT NOT NULL,
    platform TEXT NOT NULL, version TEXT NOT NULL, result TEXT NOT NULL,
    opened_at REAL NOT NULL, recovered_at REAL, acknowledged_at REAL,
    acknowledged_by TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS mobile_open_incident
ON mobile_incidents(tenant, app, platform, version) WHERE recovered_at IS NULL;
"""


def _validate_entry(entry):
    if not isinstance(entry, dict) or set(entry) != FIELDS:
        raise ValueError("Invalid mobile telemetry fixture.")
    if (not isinstance(entry["app"], str) or not APP_LABEL.fullmatch(entry["app"])
            or not isinstance(entry["platform"], str) or entry["platform"] not in PLATFORMS
            or not isinstance(entry["version"], str) or not VERSION.fullmatch(entry["version"])
            or not isinstance(entry["available"], bool)):
        raise ValueError("Invalid mobile telemetry fixture.")
    metrics = ("crash_count", "api_failures", "p95_latency_ms", "availability_percent")
    if not entry["available"]:
        if any(entry[field] is not None for field in metrics):
            raise ValueError("Unavailable mobile telemetry must not include metrics.")
        return dict(entry)
    if (any(type(entry[field]) is not int or entry[field] < 0 or entry[field] > 100000
            for field in metrics[:3])
            or isinstance(entry["availability_percent"], bool)
            or not isinstance(entry["availability_percent"], (int, float))
            or not 0 <= entry["availability_percent"] <= 100):
        raise ValueError("Invalid mobile telemetry metrics.")
    return dict(entry)


def _synthetic_entries():
    return [
        {"app": "d2c-storefront", "platform": platform, "version": "1.0.0",
         "available": True, "crash_count": 0, "api_failures": 0,
         "p95_latency_ms": 240, "availability_percent": 99.95}
        for platform in ("android", "ios")
    ]


def load_fixtures(tenants):
    """Load bounded aggregate fixtures; no device IDs or log payloads are accepted."""
    fixtures = {tenant: _synthetic_entries() for tenant in tenants}
    raw = os.environ.get("D2C_MOBILE_FIXTURES")
    if raw is None:
        return fixtures
    try:
        configured = json.loads(raw)
    except json.JSONDecodeError:
        raise ValueError("Invalid mobile telemetry configuration.") from None
    if not isinstance(configured, dict) or set(configured) - set(tenants):
        raise ValueError("Invalid mobile telemetry configuration.")
    for tenant, entries in configured.items():
        if not isinstance(entries, list) or len(entries) > 8:
            raise ValueError("Configure up to eight mobile app/platform observations per store.")
        validated = [_validate_entry(entry) for entry in entries]
        identities = {(entry["app"], entry["platform"], entry["version"]) for entry in validated}
        if len(identities) != len(validated):
            raise ValueError("Duplicate mobile app/platform/version observation.")
        fixtures[tenant] = validated
    return fixtures


def _result(entry):
    if not entry["available"]:
        return "unavailable", ["telemetry_unavailable"]
    signals = []
    if entry["crash_count"] > 0:
        signals.append("crashes")
    if entry["api_failures"] > 0:
        signals.append("api_failures")
    if entry["p95_latency_ms"] >= 2000:
        signals.append("high_latency")
    if entry["availability_percent"] < 99:
        signals.append("low_availability")
    return ("degraded", signals) if signals else ("healthy", [])


class MobileMonitor:
    def __init__(self, storage, fixtures):
        self.storage = storage
        self.fixtures = fixtures
        with storage.connection() as db:
            db.executescript(SCHEMA)

    def configured(self, tenant):
        return bool(self.fixtures.get(tenant))

    def record(self, db, tenant, task_id, entry, now):
        result, signals = _result(entry)
        inserted = db.execute(
            """INSERT OR IGNORE INTO mobile_checks
               (task_id,tenant,app,platform,version,source,result,crash_count,api_failures,
                p95_latency_ms,availability_percent,observed_at,checked_at)
               VALUES (?,?,?,?,?,'synthetic_fixture',?,?,?,?,?,?,?)""",
            (task_id, tenant, entry["app"], entry["platform"], entry["version"], result,
             entry["crash_count"], entry["api_failures"], entry["p95_latency_ms"],
             entry["availability_percent"], now, now),
        )
        if not inserted.rowcount:
            return
        identity = (tenant, entry["app"], entry["platform"], entry["version"])
        if result == "healthy":
            db.execute(
                """UPDATE mobile_incidents SET recovered_at=?
                   WHERE tenant=? AND app=? AND platform=? AND version=? AND recovered_at IS NULL""",
                (now, *identity),
            )
        else:
            db.execute(
                """INSERT INTO mobile_incidents
                   (id,tenant,app,platform,version,result,opened_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT DO NOTHING""",
                (str(uuid4()), *identity, ",".join(signals), now),
            )
            db.execute(
                """UPDATE mobile_incidents SET result=?
                   WHERE tenant=? AND app=? AND platform=? AND version=? AND recovered_at IS NULL""",
                (",".join(signals), *identity),
            )

    def scan(self, tenant, task_id):
        entries = self.fixtures.get(tenant, [])
        now = time()
        with self.storage.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            for entry in entries:
                self.record(db, tenant, task_id, entry, now)
        return self.snapshot(tenant)

    def open_incidents(self, tenant):
        with self.storage.connection() as db:
            return [dict(row) for row in db.execute(
                """SELECT id FROM mobile_incidents
                   WHERE tenant=? AND recovered_at IS NULL ORDER BY opened_at""",
                (tenant,),
            )]

    def snapshot(self, tenant):
        with self.storage.connection() as db:
            checks = [dict(row) for row in db.execute(
                """SELECT app,platform,version,source,result,crash_count,api_failures,
                          p95_latency_ms,availability_percent,observed_at,checked_at
                   FROM mobile_checks WHERE tenant=? ORDER BY checked_at DESC LIMIT 60""",
                (tenant,),
            )]
            incidents = [dict(row) for row in db.execute(
                """SELECT id,app,platform,version,result,opened_at,recovered_at,
                          acknowledged_at,acknowledged_by
                   FROM mobile_incidents WHERE tenant=?
                   ORDER BY recovered_at IS NOT NULL, acknowledged_at IS NOT NULL, opened_at DESC LIMIT 60""",
                (tenant,),
            )]
            pending_count = db.execute(
                """SELECT COUNT(*) FROM mobile_incidents
                   WHERE tenant=? AND recovered_at IS NULL AND acknowledged_at IS NULL""",
                (tenant,),
            ).fetchone()[0]
        return {
            "pending_count": pending_count,
            "configured": self.configured(tenant),
            "source": "synthetic_fixture",
            "checks": checks,
            "incidents": incidents,
        }

    def incident(self, tenant, incident_id):
        with self.storage.connection() as db:
            row = db.execute(
                """SELECT id,app,platform,version,result,recovered_at
                   FROM mobile_incidents WHERE tenant=? AND id=?""",
                (tenant, incident_id),
            ).fetchone()
        if row is None:
            raise MissingCase()
        return dict(row)

    def acknowledge(self, tenant, incident_id, actor):
        with self.storage.connection() as db:
            changed = db.execute(
                """UPDATE mobile_incidents
                   SET acknowledged_at=COALESCE(acknowledged_at,?),
                       acknowledged_by=COALESCE(acknowledged_by,?)
                   WHERE tenant=? AND id=?""",
                (time(), actor, tenant, incident_id),
            )
            if not changed.rowcount:
                raise MissingCase()
