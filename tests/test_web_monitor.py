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


class BrowserPersistenceTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)
        self.storage = Storage(self.path / "ops.sqlite")
        self.journey = {
            "origin": "https://staging.example.com", "staging": True,
            "product_link": "#product", "add_to_cart": "#add",
            "cart_confirmation": "#added", "checkout_link": "#checkout",
            "checkout_confirmation": "#ready", "cart_post_path": "/cart/add",
        }
        self.monitor = WebMonitor(self.storage, {}, {"northstar": self.journey})
        self.healthy = {key: ("healthy", 200, 30) for key in ("home", "product", "cart", "checkout", "links")}

    @patch("d2c_ops.web_monitor.run_journey")
    def test_journey_only_configuration(self, journey):
        journey.return_value = self.healthy
        self.assertTrue(self.monitor.configured("northstar"))
        self.assertFalse(self.monitor.configured("daymark"))
        result = self.monitor.scan("northstar", "task-one")
        self.assertEqual(result["configured"], 0)
        self.assertTrue(result["journey_configured"])
        self.assertEqual(len(result["checks"]), 5)
        self.assertFalse(result["incidents"])

    @patch("d2c_ops.web_monitor.run_journey")
    def test_completed_journey_is_idempotent_after_restart(self, journey):
        journey.return_value = self.healthy
        self.monitor.scan("northstar", "task-one")
        restored = WebMonitor(Storage(self.path / "ops.sqlite"), {}, {"northstar": self.journey})
        self.assertEqual(len(restored.scan("northstar", "task-one")["checks"]), 5)
        journey.assert_called_once()

    @patch("d2c_ops.web_monitor.run_journey")
    def test_skipped_step_preserves_existing_incident(self, journey):
        journey.side_effect = [
            {**self.healthy, "cart": ("cart_request_failed", 500, 70), "checkout": ("skipped", None, 0)},
            {**self.healthy, "home": ("http_error", 503, 40), "cart": ("skipped", None, 0),
             "product": ("skipped", None, 0), "checkout": ("skipped", None, 0)},
        ]
        self.monitor.scan("northstar", "task-one")
        result = self.monitor.scan("northstar", "task-two")
        cart = next(row for row in result["incidents"] if row["target"] == "journey:cart")
        self.assertIsNone(cart["recovered_at"])
        self.assertEqual(len(result["incidents"]), 2)

    @patch("d2c_ops.web_monitor.run_journey")
    def test_repeated_failure_recovers_then_new_incident(self, journey):
        failed = {**self.healthy, "checkout": ("http_error", 503, 30)}
        journey.side_effect = [failed, failed, self.healthy, failed]
        first = self.monitor.scan("northstar", "one")["incidents"][0]
        second = self.monitor.scan("northstar", "two")["incidents"]
        self.assertEqual(len(second), 1)
        self.monitor.scan("northstar", "three")
        fourth = self.monitor.scan("northstar", "four")["incidents"]
        self.assertEqual(len(fourth), 2)
        self.assertNotEqual(fourth[0]["id"], first["id"])
        self.assertIsNotNone(fourth[1]["recovered_at"])

    @patch("d2c_ops.web_monitor.run_journey")
    def test_tenant_isolation_and_fixed_observations(self, journey):
        journey.return_value = {**self.healthy, "product": ("missing_product", None, 0)}
        result = self.monitor.scan("northstar", "one")
        other = self.monitor.snapshot("daymark")
        self.assertFalse(other["checks"])
        self.assertFalse(other["incidents"])
        self.assertNotIn(self.journey["origin"], str(result))
        self.assertNotIn(self.journey["product_link"], str(result))

    @patch("d2c_ops.web_monitor.run_journey")
    def test_browser_unavailable_is_observed(self, journey):
        journey.return_value = {key: ("skipped", None, 0) for key in self.healthy}
        journey.return_value["home"] = ("browser_unavailable", None, 0)
        result = self.monitor.scan("northstar", "one")
        self.assertEqual(len(result["incidents"]), 1)
        self.assertEqual(result["incidents"][0]["result"], "browser_unavailable")

    @patch("d2c_ops.web_monitor.run_journey")
    def test_worker_runs_journey_without_http_targets_and_escalates_once(self, journey):
        journey.return_value = {**self.healthy, "checkout": ("http_error", 500, 30)}
        headers = {"Authorization": "Bearer northstar-operator-demo"}
        with patch.dict(os.environ, {"D2C_WEB_JOURNEYS": json.dumps({"northstar": self.journey})}):
            with TestClient(create_app(self.path, runtime_enabled=True)) as client:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    runtime = client.get("/runtime", headers=headers).json()
                    if any(event["kind"] == "web_incident_review" and event["status"] == "succeeded"
                           for event in runtime["events"]):
                        break
                    time.sleep(.1)
                else:
                    self.fail("Supervisor did not review browser evidence.")
                self.assertTrue(runtime["web"]["journey_configured"])
                self.assertEqual(len(runtime["web"]["incidents"]), 1)
                self.assertEqual(len(runtime["web"]["checks"]), 5)
                workers = {worker["id"]: worker for worker in runtime["workers"]}
                self.assertNotEqual(workers["web"]["status"], "unavailable")
                other = client.get("/runtime", headers={"Authorization": "Bearer daymark-operator-demo"}).json()
                self.assertFalse(other["web"]["journey_configured"])
                self.assertFalse(other["web"]["incidents"])

    @patch("d2c_ops.web_monitor.run_journey")
    def test_acknowledgement_preserves_first_actor(self, journey):
        journey.return_value = {**self.healthy, "checkout": ("http_error", 500, 30)}
        incident = self.monitor.scan("northstar", "one")["incidents"][0]
        self.monitor.acknowledge("northstar", incident["id"], "first")
        self.monitor.acknowledge("northstar", incident["id"], "second")
        saved = self.monitor.snapshot("northstar")["incidents"][0]
        self.assertEqual(saved["acknowledged_by"], "first")


class ProbeSecurityTest(unittest.TestCase):
    def test_mixed_public_private_dns_blocked(self):
        addresses = [(2, 1, 6, "", ("93.184.216.34", 443)), (2, 1, 6, "", ("10.0.0.1", 443))]
        with patch("d2c_ops.web_monitor.socket.getaddrinfo", return_value=addresses), patch(
            "d2c_ops.web_monitor.socket.socket"
        ) as connect:
            self.assertEqual(probe({"url": "https://example.com/"})[:2], ("unreachable", None))
            connect.assert_not_called()

    def test_ipv6_loopback_link_local_and_multicast_blocked(self):
        for address in ("::1", "fe80::1", "ff02::1", "::ffff:127.0.0.1"):
            with self.subTest(address=address), patch(
                "d2c_ops.web_monitor.socket.getaddrinfo", return_value=[(10, 1, 6, "", (address, 443, 0, 0))]
            ), patch("d2c_ops.web_monitor.socket.socket") as connect:
                self.assertEqual(probe({"url": "https://example.com/"})[:2], ("unreachable", None))
                connect.assert_not_called()

    def test_public_address_is_pinned_with_original_tls_hostname(self):
        from unittest.mock import Mock
        from d2c_ops.web_monitor import PublicHTTPSConnection

        context = Mock()
        context.verify_mode = 2
        context.check_hostname = True
        address = ("93.184.216.34", 443)
        with patch("d2c_ops.web_monitor.socket.getaddrinfo", return_value=[(2, 1, 6, "", address)]) as dns, patch(
            "d2c_ops.web_monitor.socket.socket"
        ) as socket_factory:
            connection = PublicHTTPSConnection("example.com", timeout=3, context=context)
            connection.connect()
            dns.assert_called_once()
            socket_factory.return_value.connect.assert_called_once_with(address)
            context.wrap_socket.assert_called_once_with(socket_factory.return_value, server_hostname="example.com")

    def test_dns_failure_reported_without_exception(self):
        with patch("d2c_ops.web_monitor.socket.getaddrinfo", side_effect=OSError("private details")):
            result = probe({"url": "https://example.com/"})
        self.assertEqual(result[:2], ("unreachable", None))

    def test_http_status_categories_and_no_response_body(self):
        for status, expected in ((200, "healthy"), (204, "healthy"), (301, "redirect"), (404, "client_error"),
                                 (429, "client_error"), (500, "server_error"), (503, "server_error"),
                                 (101, "unexpected_status")):
            with self.subTest(status=status), patch("d2c_ops.web_monitor.PublicHTTPSConnection") as connection:
                response = connection.return_value.getresponse.return_value
                response.status = status
                result = probe({"url": "https://example.com/test"})
                self.assertEqual(result[:2], (expected, status))
                response.read.assert_not_called()
                connection.return_value.close.assert_called_once()

    def test_slow_success_distinguished_from_outage(self):
        with patch("d2c_ops.web_monitor.PublicHTTPSConnection") as connection, patch(
            "d2c_ops.web_monitor.monotonic", side_effect=[10, 12.5, 12.5]
        ):
            connection.return_value.getresponse.return_value.status = 200
            self.assertEqual(probe({"url": "https://example.com/"}), ("slow", 200, 2500))
