import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from d2c_ops.api import create_app

NORTHSTAR = {"Authorization": "Bearer northstar-operator-demo"}
DAYMARK = {"Authorization": "Bearer daymark-operator-demo"}
VIEWER = {"Authorization": "Bearer northstar-viewer-demo"}


class FulfillmentTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory)

    def client(self, **options):
        return TestClient(create_app(self.path), **options)

    def simulate(self, client, scenario="outage", delivery="evt-1", order="ORD-1", headers=NORTHSTAR):
        response = client.post(
            "/events", headers=headers,
            json={"delivery_id": delivery, "order_ref": order, "scenario": scenario},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def decide(self, client, case, decision="approve", headers=NORTHSTAR, digest=None):
        return client.post(
            f"/cases/{case['id']}/decision", headers=headers,
            json={"decision": decision, "digest": digest or case["proposal"]["digest"], "reason": "Reviewed"},
        )

    def test_approval_after_restart_and_delivery_retries(self):
        with self.client() as client:
            case = self.simulate(client)
            self.assertEqual(case["status"], "awaiting_approval")
            self.assertEqual(len(case["findings"]), 4)
            self.assertIsNone(case["ticket"])
            self.assertEqual(self.simulate(client)["id"], case["id"])
            self.assertEqual(self.simulate(client, delivery="evt-2")["id"], case["id"])
        with self.client() as client:
            approved = self.decide(client, case)
            self.assertEqual(approved.status_code, 200, approved.text)
            result = approved.json()
            self.assertEqual(result["status"], "ticket_created")
            self.assertEqual(result["ticket"]["category"], "service_outage")
            self.assertEqual(self.decide(client, case).json()["ticket"], result["ticket"])
            self.assertEqual(self.decide(client, case, "reject").status_code, 409)
            self.assertEqual(self.simulate(client)["ticket"], result["ticket"])

    def test_tenant_and_role_boundaries_and_stale_reviews(self):
        with self.client() as client:
            case = self.simulate(client)
            self.assertEqual(client.get("/cases").status_code, 401)
            self.assertEqual(client.get("/cases", headers=DAYMARK).json(), [])
            self.assertEqual(client.get(f"/cases/{case['id']}", headers=DAYMARK).status_code, 404)
            self.assertEqual(self.decide(client, case, headers=DAYMARK).status_code, 404)
            self.assertEqual(self.decide(client, case, headers=VIEWER).status_code, 403)
            self.assertEqual(self.decide(client, case, digest="f" * 64).status_code, 409)
            self.assertNotEqual(self.simulate(client, headers=DAYMARK)["id"], case["id"])
            rejected = self.decide(client, case, "reject").json()
            self.assertEqual(rejected["status"], "rejected")
            self.assertIsNone(rejected["ticket"])

    def test_missing_signal_and_fulfilled_order_have_no_action(self):
        with self.client() as client:
            missing = self.simulate(client, scenario="missing_signal")
            fulfilled = self.simulate(client, scenario="fulfilled", delivery="evt-2", order="ORD-2")
            issue = self.simulate(client, scenario="order_issue", delivery="evt-3", order="ORD-3")
            self.assertEqual(missing["status"], "manual_review")
            self.assertEqual(fulfilled["status"], "no_action")
            self.assertIsNone(missing["proposal"])
            self.assertIsNone(fulfilled["proposal"])
            self.assertEqual(issue["proposal"]["category"], "order_issue")
            self.assertEqual(self.decide(client, missing, digest="f" * 64).status_code, 409)

    def test_restart_after_graph_resumes_before_ticket_commit(self):
        with self.client(raise_server_exceptions=False) as client:
            case = self.simulate(client)
            with patch("d2c_ops.storage.Storage.project", side_effect=RuntimeError("interrupted")):
                self.assertEqual(self.decide(client, case).status_code, 500)
        with self.client() as client:
            result = client.get(f"/cases/{case['id']}", headers=NORTHSTAR).json()
            self.assertEqual(result["status"], "ticket_created")
            self.assertEqual(self.decide(client, case).json()["ticket"], result["ticket"])

    def test_restart_after_event_commit_before_case_projection(self):
        with self.client(raise_server_exceptions=False) as client:
            body = {"delivery_id": "evt-1", "order_ref": "ORD-1", "scenario": "outage"}
            with patch("d2c_ops.storage.Storage.project", side_effect=RuntimeError("interrupted")):
                self.assertEqual(client.post("/events", headers=NORTHSTAR, json=body).status_code, 500)
        with self.client() as client:
            self.assertEqual(client.get("/cases", headers=NORTHSTAR).json()[0]["status"], "awaiting_approval")
            body["order_ref"] = "ORD-2"
            self.assertEqual(client.post("/events", headers=NORTHSTAR, json=body).status_code, 409)
