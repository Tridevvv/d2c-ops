import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
from fastapi.testclient import TestClient

from d2c_ops.api import create_app
from d2c_ops.runtime import TaskQueue
from d2c_ops.shopify import ShopifyClient, ShopifyConfig
from d2c_ops.storage import Conflict, MissingCase, Storage

SHOPIFY_OPERATOR = {"Authorization": "Bearer shopify-dev-operator-demo"}
OTHER_OPERATOR = {"Authorization": "Bearer northstar-operator-demo"}
EVIDENCE = {"shop": "demo.myshopify.com", "order_id": "12345", "status": "UNFULFILLED", "via": "admin_graphql"}


class RuntimeTest(unittest.TestCase):
    def test_background_workers_discover_and_draft_without_user_dispatch(self):
        connection = Mock()
        connection.recent_orders.return_value = [EVIDENCE]
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "D2C_SHOPIFY_SHOP": EVIDENCE["shop"], "D2C_SHOPIFY_CLIENT_ID": "fake-id",
            "D2C_SHOPIFY_CLIENT_SECRET": "fake-secret",
        }), patch("d2c_ops.api.ShopifyClient", return_value=connection), patch(
            "d2c_ops.runtime.draft_reply", return_value=("Your order awaits fulfillment.", "model"),
        ) as generate:
            path = Path(directory)
            with TestClient(create_app(path, runtime_enabled=True)) as client:
                # No request dispatches an order or a support draft.
                deadline = time.monotonic() + 12
                while time.monotonic() < deadline:
                    snapshot = client.get("/runtime", headers=SHOPIFY_OPERATOR).json()
                    if snapshot["approvals"] == 1 and any(
                        task["kind"] == "draft_support" and task["status"] == "succeeded"
                        for task in snapshot["tasks"]
                    ):
                        break
                    time.sleep(.1)
                else:
                    self.fail(f"Background workers did not finish: {snapshot}")
                self.assertEqual(snapshot["observed_orders"], 1)
                self.assertEqual(len(snapshot["workers"]), 7)
                self.assertIn("mobile", {worker["id"] for worker in snapshot["workers"]})
                self.assertTrue(all(worker["heartbeat"] is not None for worker in snapshot["workers"]))
                self.assertEqual(snapshot["counts"].get("failed", 0), 0)
                self.assertTrue(any(event["parent_agent"] == "shopify" and event["agent"] == "order"
                                    for event in snapshot["events"]))
                case = client.get("/cases", headers=SHOPIFY_OPERATOR).json()[0]
                detail = client.get(f"/cases/{case['id']}", headers=SHOPIFY_OPERATOR).json()
                self.assertEqual(detail["support_reply"]["generator"], "model")
                self.assertIsNone(detail["support_reply"]["decision"])
                other = client.get("/runtime", headers=OTHER_OPERATOR).json()
                self.assertEqual(other["approvals"], 0)
                self.assertFalse(any(task["kind"] == "draft_support" for task in other["tasks"]))
                self.assertNotIn(EVIDENCE["order_id"], str(snapshot))
            with TestClient(create_app(path, runtime_enabled=True)) as client:
                saved = client.get("/runtime", headers=SHOPIFY_OPERATOR).json()
                self.assertEqual(saved["approvals"], 1)
                self.assertEqual(sum(task["kind"] == "draft_support" for task in saved["tasks"]), 1)
            generate.assert_called_once()

    def test_queue_retry_restart_and_tenant_deduplication(self):
        with tempfile.TemporaryDirectory() as directory:
            storage = Storage(Path(directory) / "ops.sqlite")
            queue = TaskQueue(storage)
            self.assertTrue(queue.enqueue("northstar", "one", "order", "advance_case"))
            self.assertFalse(queue.enqueue("northstar", "one", "order", "advance_case"))
            self.assertTrue(queue.enqueue("daymark", "one", "order", "advance_case"))
            task = queue.claim("order")
            self.assertEqual(task["attempts"], 1)
            queue.finish(task, "temporary failure", failed=True)
            self.assertEqual(queue.snapshot(task["tenant"], True)["counts"]["queued"], 1)
            other = queue.claim("order")
            self.assertNotEqual(task["tenant"], other["tenant"])
            queue.recover()
            recovered = queue.claim("order")
            self.assertEqual(recovered["id"], other["id"])
            self.assertEqual(recovered["attempts"], 2)
            queue.finish(recovered, "done")
            self.assertEqual(queue.snapshot(other["tenant"], True)["counts"]["succeeded"], 1)

    def test_operator_retry_only_failed_tasks_and_preserves_events(self):
        with tempfile.TemporaryDirectory() as directory:
            queue = TaskQueue(Storage(Path(directory) / "ops.sqlite"))
            queue.enqueue("northstar", "one", "order", "advance_case")
            task = queue.claim("order")
            with self.assertRaises(Conflict):
                queue.retry("northstar", task["id"])
            # Simulate the third failed attempt without waiting through retry delays.
            task["attempts"] = 3
            queue.finish(task, "Permanent failure", failed=True)
            with self.assertRaises(MissingCase):
                queue.retry("daymark", task["id"])
            queue.retry("northstar", task["id"])
            snapshot = queue.snapshot("northstar", True)
            self.assertEqual(snapshot["counts"], {"queued": 1})
            self.assertEqual([event["status"] for event in snapshot["events"]],
                             ["queued", "failed", "running", "queued"])

    def test_recent_shopify_lookup_reads_allowlisted_fields(self):
        config = ShopifyConfig(EVIDENCE["shop"], "fake-id", "fake-secret")
        def respond(request):
            if request.url.path == "/admin/oauth/access_token":
                return httpx.Response(200, json={"access_token": "token", "scope": "read_orders", "expires_in": 3600})
            body = request.read().decode()
            self.assertIn("RecentFulfillmentStatuses", body)
            self.assertNotIn("email", body)
            self.assertNotIn("customer", body)
            return httpx.Response(200, json={"data": {"orders": {"nodes": [{
                "id": f"gid://shopify/Order/{EVIDENCE['order_id']}",
                "displayFulfillmentStatus": EVIDENCE["status"],
                "email": "ignored@example.test",
            }]}}})
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            self.assertEqual(ShopifyClient(config, client).recent_orders(), [EVIDENCE])
