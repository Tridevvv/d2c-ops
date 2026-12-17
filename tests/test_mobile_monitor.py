import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from d2c_ops.api import create_app
from d2c_ops.mobile_monitor import MobileMonitor, load_fixtures
from d2c_ops.runtime import TaskQueue
from d2c_ops.storage import MissingCase, Storage


def observation(platform, **changes):
    return {
        "app": "d2c-storefront",
        "platform": platform,
        "version": "1.2.0",
        "available": True,
        "crash_count": 0,
        "api_failures": 0,
        "p95_latency_ms": 240,
        "availability_percent": 99.95,
        **changes,
    }


class MobileMonitorTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.storage = Storage(Path(self.directory.name) / "ops.sqlite")
        self.fixtures = {"northstar": [observation("android"), observation("ios")]}
        self.monitor = MobileMonitor(self.storage, self.fixtures)

    def test_android_and_ios_metrics_incident_recovery_and_acknowledgement(self):
        healthy = self.monitor.scan("northstar", "healthy")
        self.assertEqual({row["platform"] for row in healthy["checks"]}, {"android", "ios"})
        self.assertEqual({row["source"] for row in healthy["checks"]}, {"synthetic_fixture"})
        self.assertTrue(all(row["observed_at"] > 0 for row in healthy["checks"]))
        self.assertEqual(healthy["incidents"], [])

        self.fixtures["northstar"][0]["crash_count"] = 2
        degraded = self.monitor.scan("northstar", "degraded")
        incident = next(row for row in degraded["incidents"] if row["platform"] == "android")
        self.assertEqual(incident["result"], "crashes")
        self.monitor.scan("northstar", "degraded-again")
        self.assertEqual(len(self.monitor.snapshot("northstar")["incidents"]), 1)

        self.monitor.acknowledge("northstar", incident["id"], "operator")
        self.fixtures["northstar"][0]["crash_count"] = 0
        recovered = self.monitor.scan("northstar", "recovered")["incidents"][0]
        self.assertIsNotNone(recovered["recovered_at"])
        self.assertEqual(recovered["acknowledged_by"], "operator")

    def test_unavailable_source_opens_incident_without_fabricated_metrics(self):
        self.fixtures["northstar"] = [{
            "app": "d2c-storefront", "platform": "ios", "version": "1.2.0",
            "available": False, "crash_count": None, "api_failures": None,
            "p95_latency_ms": None, "availability_percent": None,
        }]
        first = self.monitor.scan("northstar", "unavailable")
        self.assertEqual(first["checks"][0]["result"], "unavailable")
        self.assertIsNone(first["checks"][0]["crash_count"])
        self.assertEqual(first["incidents"][0]["result"], "telemetry_unavailable")
        self.assertIsNone(self.monitor.scan("northstar", "still-unavailable")["incidents"][0]["recovered_at"])
        self.fixtures["northstar"] = [observation("ios")]
        recovered = self.monitor.scan("northstar", "available-again")["incidents"][0]
        self.assertIsNotNone(recovered["recovered_at"])

    def test_latency_and_availability_thresholds_are_normalized(self):
        self.fixtures["northstar"] = [
            observation("android", p95_latency_ms=2000),
            observation("ios", availability_percent=98.99),
        ]
        incidents = self.monitor.scan("northstar", "thresholds")["incidents"]
        self.assertEqual({row["platform"]: row["result"] for row in incidents}, {
            "android": "high_latency", "ios": "low_availability",
        })

    def test_empty_configuration_and_tenant_isolation(self):
        self.fixtures["daymark"] = []
        self.assertFalse(self.monitor.snapshot("daymark")["configured"])
        self.assertEqual(self.monitor.scan("daymark", "empty")["checks"], [])
        self.assertEqual(self.monitor.snapshot("daymark")["incidents"], [])
        self.fixtures["northstar"][0]["crash_count"] = 1
        incident = self.monitor.scan("northstar", "degraded")["incidents"][0]
        self.assertEqual(self.monitor.snapshot("daymark")["incidents"], [])
        with self.assertRaises(MissingCase):
            self.monitor.acknowledge("daymark", incident["id"], "operator")

    def test_open_incidents_and_pending_count_are_not_limited_by_history(self):
        for version in range(61):
            self.fixtures["northstar"] = [
                observation("android", version=str(version), crash_count=1),
            ]
            self.monitor.scan("northstar", f"scan-{version}")
        snapshot = self.monitor.snapshot("northstar")
        self.assertEqual(len(snapshot["incidents"]), 60)
        self.assertEqual(snapshot["pending_count"], 61)
        open_incidents = self.monitor.open_incidents("northstar")
        self.assertEqual(len(open_incidents), 61)
        self.assertEqual(self.monitor.open_incidents("daymark"), [])
        self.monitor.acknowledge("northstar", open_incidents[0]["id"], "operator")
        self.assertEqual(self.monitor.snapshot("northstar")["pending_count"], 60)

    def test_configuration_rejects_malformed_or_identifying_data(self):
        invalid_entries = [
            {"device_id": "not-allowed"},
            {**observation("android"), "device_id": "not-allowed"},
            observation("windows"),
            observation("ios", crash_count=True),
            observation("android", crash_count=-1),
            observation("android", availability_percent=float("nan")),
            observation("ios", availability_percent=101),
        ]
        for entry in invalid_entries:
            with self.subTest(entry=entry), patch.dict(
                os.environ, {"D2C_MOBILE_FIXTURES": json.dumps({"northstar": [entry]})}
            ), self.assertRaises(ValueError):
                load_fixtures(("northstar", "daymark"))

    def test_configuration_rejects_duplicate_platform_versions(self):
        with patch.dict(os.environ, {
            "D2C_MOBILE_FIXTURES": json.dumps({"northstar": [observation("android"), observation("android")]})
        }), self.assertRaises(ValueError):
            load_fixtures(("northstar", "daymark"))

    def test_mobile_scan_tasks_use_durable_retry_and_completion(self):
        queue = TaskQueue(self.storage)
        queue.enqueue("northstar", "mobile:test", "mobile", "mobile_scan")
        first = queue.claim("mobile")
        queue.finish(first, "Temporary mobile source failure.", failed=True)
        with self.storage.connection() as db:
            db.execute("UPDATE runtime_tasks SET available_at=? WHERE id=?", (time.time() - 1, first["id"]))
        retry = queue.claim("mobile")
        self.assertEqual(retry["attempts"], 2)
        queue.finish(retry, "Recorded Android and iOS observations.")
        with self.storage.connection() as db:
            saved = db.execute("SELECT status, attempts FROM runtime_tasks WHERE id=?", (first["id"],)).fetchone()
        self.assertEqual((saved["status"], saved["attempts"]), ("succeeded", 2))


class MobileRuntimeAPITest(unittest.TestCase):
    def test_mobile_worker_escalates_and_operator_acknowledges_tenant_scoped_incident(self):
        fixtures = {
            "northstar": [
                observation("android", crash_count=1),
                observation("ios", api_failures=2),
            ]
        }
        operator = {"Authorization": "Bearer northstar-operator-demo"}
        viewer = {"Authorization": "Bearer northstar-viewer-demo"}
        other_tenant = {"Authorization": "Bearer daymark-operator-demo"}
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "D2C_MOBILE_FIXTURES": json.dumps(fixtures),
        }):
            with TestClient(create_app(Path(directory), runtime_enabled=True)) as client:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    runtime = client.get("/runtime", headers=operator).json()
                    if any(task["kind"] == "mobile_evidence_review" and task["status"] == "succeeded"
                           for task in runtime["tasks"]):
                        break
                    time.sleep(.1)
                else:
                    self.fail("Supervisor did not dispatch mobile evidence to Backend Monitoring.")

                workers = {worker["id"]: worker for worker in runtime["workers"]}
                self.assertNotEqual(workers["mobile"]["status"], "unavailable")
                self.assertEqual(len(runtime["mobile"]["checks"]), 2)
                self.assertNotIn("device_id", str(runtime["mobile"]))
                incident = runtime["mobile"]["incidents"][0]
                self.assertEqual(client.get("/mobile-monitor", headers=other_tenant).json()["incidents"], [])
                url = f"/mobile-monitor/incidents/{incident['id']}/acknowledge"
                self.assertEqual(client.post(url, headers=viewer).status_code, 403)
                self.assertEqual(client.post(url, headers=other_tenant).status_code, 404)
                response = client.post(url, headers=operator)
                self.assertEqual(response.status_code, 200)
                acknowledged = next(row for row in response.json()["incidents"] if row["id"] == incident["id"])
                self.assertIsNotNone(acknowledged["acknowledged_at"])
                self.assertEqual(response.json()["pending_count"], 1)


if __name__ == "__main__":
    unittest.main()
