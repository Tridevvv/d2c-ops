import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from d2c_ops.api import create_app
from d2c_ops.customer_support import DraftUnavailable, classify_inquiry, draft_reply

OPERATOR = {"Authorization": "Bearer shopify-dev-operator-demo"}
OTHER_STORE = {"Authorization": "Bearer northstar-operator-demo"}
EVIDENCE = {"shop": "demo.myshopify.com", "order_id": "1001", "status": "UNFULFILLED", "via": "admin_graphql"}


class CustomerSupportTest(unittest.TestCase):
    def test_reply_review_lifecycle(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "D2C_SUPPORT_PROVIDER": "openai", "D2C_SUPPORT_OPENAI_API_KEY": "", "D2C_SUPPORT_MODEL": "",
        }):
            path = Path(directory)
            with TestClient(create_app(path)) as client:
                case = client.app.state.triage.ingest_shopify(EVIDENCE)
                url = f"/cases/{case['id']}/support"
                self.assertEqual(client.post(f"{url}/draft", headers=OTHER_STORE).status_code, 404)
                response = client.post(f"{url}/draft", headers=OPERATOR)
                self.assertEqual(response.status_code, 200, response.text)
                draft = response.json()["support_reply"]
                self.assertIn("not yet been marked fulfilled", draft["reply"])
                self.assertEqual(draft["generator"], "template")
                self.assertIsNone(draft["decision"])
                listed = client.get("/cases", headers=OPERATOR).json()
                self.assertEqual(next(row for row in listed if row["id"] == case["id"])["support_reply_pending"], 1)
                self.assertFalse(any(row["id"] == case["id"] for row in client.get("/cases", headers=OTHER_STORE).json()))
                self.assertEqual(client.post(f"{url}/draft", headers=OPERATOR).json()["support_reply"], draft)
                approval = {"digest": draft["digest"], "decision": "approve"}
                self.assertEqual(client.post(f"{url}/decision", headers=OPERATOR, json={
                    **approval, "digest": "0" * 64,
                }).status_code, 409)
                self.assertEqual(client.post(f"{url}/decision", headers=OTHER_STORE, json=approval).status_code, 404)
                result = client.post(f"{url}/decision", headers=OPERATOR, json=approval)
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["status"], "manual_review")
                self.assertIsNone(result.json()["ticket"])
                self.assertEqual(result.json()["support_reply"]["decision"], "approve")
                listed = client.get("/cases", headers=OPERATOR).json()
                self.assertEqual(next(row for row in listed if row["id"] == case["id"])["support_reply_pending"], 0)
                self.assertEqual([event["node"] for event in result.json()["activity"] if event["node"].startswith("support_")],
                                 ["support_intake", "support_draft", "support_review"])
                self.assertEqual(client.post(f"{url}/decision", headers=OPERATOR, json=approval).status_code, 200)
                self.assertEqual(client.post(f"{url}/decision", headers=OPERATOR, json={
                    **approval, "decision": "reject",
                }).status_code, 409)
            with TestClient(create_app(path)) as client:
                saved = client.get(f"/cases/{case['id']}", headers=OPERATOR).json()
                self.assertEqual(saved["support_reply"]["decision"], "approve")

    def test_model_gets_only_fulfillment_fact(self):
        with patch.dict(os.environ, {
            "D2C_SUPPORT_PROVIDER": "openai", "D2C_SUPPORT_OPENAI_API_KEY": "test-key", "D2C_SUPPORT_MODEL": "test-model",
        }), patch("d2c_ops.customer_support.httpx.post") as post:
            post.return_value = httpx.Response(200, request=httpx.Request("POST", "https://api.openai.com"),
                json={"choices": [{"message": {"content": "Thank you for your patience."}}]})
            result = draft_reply({"source": EVIDENCE, "status": "manual_review"})
            self.assertEqual(result, ("Thank you for your patience.", "model"))
            payload = str(post.call_args.kwargs["json"])
            self.assertNotIn(EVIDENCE["order_id"], payload)
            self.assertNotIn(EVIDENCE["shop"], payload)

    def test_groq_uses_its_own_key_and_endpoint(self):
        with patch.dict(os.environ, {
            "D2C_SUPPORT_PROVIDER": "groq", "D2C_SUPPORT_GROQ_API_KEY": "groq-test-key",
            "D2C_SUPPORT_OPENAI_API_KEY": "openai-test-key", "D2C_SUPPORT_MODEL": "openai/gpt-oss-20b",
        }), patch("d2c_ops.customer_support.httpx.post") as post:
            endpoint = "https://api.groq.com/openai/v1/chat/completions"
            post.return_value = httpx.Response(200, request=httpx.Request("POST", endpoint),
                json={"choices": [{"message": {"content": "Thank you for your patience."}}]})
            self.assertEqual(draft_reply({"source": EVIDENCE, "status": "manual_review"}),
                             ("Thank you for your patience.", "model"))
            self.assertEqual(post.call_args.args[0], endpoint)
            self.assertEqual(post.call_args.kwargs["headers"], {"Authorization": "Bearer groq-test-key"})
            self.assertNotIn(EVIDENCE["order_id"], str(post.call_args.kwargs["json"]))
            post.return_value = httpx.Response(429, request=httpx.Request("POST", endpoint),
                json={"error": {"message": "private upstream detail"}})
            with self.assertRaisesRegex(DraftUnavailable, "HTTP 429"):
                draft_reply({"source": EVIDENCE, "status": "manual_review"})


    def test_complex_inquiries_escalate_without_calling_model(self):
        examples = {
            "Where is my order?": "order_status",
            "My package never arrived": "delivery_problem",
            "Can I track my refund?": "refund_return",
            "Please cancel it": "cancellation",
            "Can you change my address?": "other",
        }
        for message, category in examples.items():
            self.assertEqual(classify_inquiry(message), category)
        with tempfile.TemporaryDirectory() as directory, patch("d2c_ops.api.draft_reply") as generate:
            path = Path(directory)
            with TestClient(create_app(path)) as client:
                case = client.app.state.triage.ingest_shopify(EVIDENCE)
                url = f"/cases/{case['id']}/support/draft"
                message = "Can I get a refund? My email is private@example.test"
                response = client.post(url, headers=OPERATOR, json={"message": message})
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()
                self.assertEqual(result["support_inquiry"]["category"], "refund_return")
                self.assertIsNone(result["support_reply"])
                self.assertNotIn("private@example.test", response.text)
                self.assertEqual([event["node"] for event in result["activity"] if event["node"].startswith("support_")],
                                 ["support_intake", "support_escalation"])
                self.assertEqual(client.post(url, headers=OPERATOR, json={"message": message}).json(), result)
                generate.assert_not_called()
            with TestClient(create_app(path)) as client:
                saved = client.get(f"/cases/{case['id']}", headers=OPERATOR).json()
                self.assertEqual(saved["support_inquiry"]["category"], "refund_return")
                self.assertEqual(saved["activity"], result["activity"])

    def test_existing_approved_reply_backfills_city_handoffs(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "D2C_SUPPORT_PROVIDER": "openai", "D2C_SUPPORT_OPENAI_API_KEY": "", "D2C_SUPPORT_MODEL": "",
        }):
            path = Path(directory)
            with TestClient(create_app(path)) as client:
                triage = client.app.state.triage
                case = triage.ingest_shopify(EVIDENCE)
                url = f"/cases/{case['id']}/support"
                draft = client.post(f"{url}/draft", headers=OPERATOR).json()["support_reply"]
                client.post(f"{url}/decision", headers=OPERATOR, json={
                    "decision": "approve", "digest": draft["digest"],
                })
                with triage.storage.connection() as db:
                    db.execute("DELETE FROM support_inquiries")
                    db.execute("DELETE FROM case_activity WHERE node LIKE 'support_%'")
            with TestClient(create_app(path)) as client:
                saved = client.get(f"/cases/{case['id']}", headers=OPERATOR).json()
                self.assertEqual(saved["support_reply"]["decision"], "approve")
                self.assertEqual(saved["support_inquiry"]["category"], "order_status")
                self.assertEqual([event["node"] for event in saved["activity"] if event["node"].startswith("support_")],
                                 ["support_intake", "support_draft", "support_review"])
