import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from d2c_ops.api import create_app
from d2c_ops.storage import MissingCase, Storage
from d2c_ops.web_monitor import WebMonitor, load_targets, probe


class WebMonitorTest(unittest.TestCase):
    def test_incident_lifecycle_and_tenant_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            storage = Storage(Path(directory) / "ops.sqlite")
            monitor = WebMonitor(storage, {"northstar": [{"id": "home", "kind": "home", "url": "https://example.com/"}]})
            with patch("d2c_ops.web_monitor.probe", side_effect=[
                ("server_error", 503, 25), ("server_error", 503, 30), ("healthy", 200, 20)
            ]) as check:
                first = monitor.scan("northstar", "task1")
                incident = first["incidents"][0]
                monitor.scan("northstar", "task1")
                second = monitor.scan("northstar", "task2")
                self.assertEqual(len(second["incidents"]), 1)
                self.assertEqual(len(second["checks"]), 2)
                self.assertEqual(monitor.snapshot("daymark")["incidents"], [])
                with self.assertRaises(MissingCase):
                    monitor.acknowledge("daymark", incident["id"], "operator")
                monitor.acknowledge("northstar", incident["id"], "operator")
                result = monitor.scan("northstar", "task3")
                self.assertIsNotNone(result["incidents"][0]["recovered_at"])
                self.assertIsNotNone(result["incidents"][0]["acknowledged_at"])
                self.assertEqual(check.call_count, 3)

    def test_private_dns_is_blocked_before_connecting(self):
        with patch("d2c_ops.web_monitor.socket.getaddrinfo", return_value=[
            (2, 1, 6, "", ("127.0.0.1", 443))
        ]), patch("d2c_ops.web_monitor.socket.socket") as connect:
            result, status, _ = probe({"url": "https://example.com/"})
            self.assertEqual((result, status), ("unreachable", None))
            connect.assert_not_called()

    def test_configuration_rejects_credentials_and_query(self):
        for url in ("https://user:password@example.com/", "https://example.com/?token=secret", "http://example.com/"):
            with patch.dict("os.environ", {"D2C_WEB_TARGETS": json.dumps({"northstar": [
                {"id": "home", "kind": "home", "url": url}
            ]})}):
                with self.assertRaises(ValueError):
                    load_targets(("northstar",))

    def test_worker_escalates_and_operator_acknowledges(self):
        config = {"northstar": [{"id": "home", "kind": "home", "url": "https://example.com/"}]}
        headers = {"Authorization": "Bearer northstar-operator-demo"}
        other = {"Authorization": "Bearer daymark-operator-demo"}
        viewer = {"Authorization": "Bearer northstar-viewer-demo"}
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "D2C_WEB_TARGETS": json.dumps(config)
        }), patch("d2c_ops.web_monitor.probe", return_value=("server_error", 503, 100)):
            with TestClient(create_app(Path(directory), runtime_enabled=True)) as client:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    runtime = client.get("/runtime", headers=headers).json()
                    if any(event["kind"] == "web_incident_review" and event["status"] == "succeeded"
                           for event in runtime["events"]):
                        break
                    time.sleep(.1)
                else:
                    self.fail("Supervisor did not review the storefront incident.")
                incident = runtime["web"]["incidents"][0]
                url = f"/web-monitor/incidents/{incident['id']}/acknowledge"
                self.assertEqual(client.post(url, headers=viewer).status_code, 403)
                self.assertEqual(client.post(url, headers=other).status_code, 404)
                self.assertEqual(client.get("/web-monitor", headers=other).json()["incidents"], [])
                response = client.post(url, headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertIsNotNone(response.json()["incidents"][0]["acknowledged_at"])
