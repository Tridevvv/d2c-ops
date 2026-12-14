import base64
import hmac
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from d2c_ops.api import create_app
from d2c_ops.shopify import API_VERSION, ShopifyClient, ShopifyConfig, ShopifyError

CONFIG = ShopifyConfig("demo-shop.myshopify.com", "demo-id", "demo-secret")
ENVIRONMENT = {
    "D2C_SHOPIFY_SHOP": CONFIG.shop,
    "D2C_SHOPIFY_CLIENT_ID": CONFIG.client_id,
    "D2C_SHOPIFY_CLIENT_SECRET": CONFIG.client_secret,
}
SHOPIFY_OPERATOR = {"Authorization": "Bearer shopify-dev-operator-demo"}
SIM_OPERATOR = {"Authorization": "Bearer northstar-operator-demo"}


class ShopifyIntegrationTest(unittest.TestCase):
    def test_graphql_is_read_only_and_token_is_reused(self):
        paths = []

        def mock_shopify(request):
            self.assertEqual(request.url.host, CONFIG.shop)
            paths.append(request.url.path)
            if request.url.path == "/admin/oauth/access_token":
                self.assertIn(b"grant_type=client_credentials", request.content)
                return httpx.Response(200, json={
                    "access_token": "fixture-token", "scope": "read_orders", "expires_in": 3600,
                })
            self.assertEqual(request.url.path, f"/admin/api/{API_VERSION}/graphql.json")
            self.assertEqual(request.headers["X-Shopify-Access-Token"], "fixture-token")
            query = json.loads(request.content)
            self.assertTrue(query["query"].lstrip().startswith("query "))
            self.assertNotIn("customer", query["query"])
            self.assertEqual(query["variables"]["id"], "gid://shopify/Order/123")
            return httpx.Response(200, json={"data": {"order": {
                "id": "gid://shopify/Order/123", "displayFulfillmentStatus": "FULFILLED",
            }}})

        with httpx.Client(transport=httpx.MockTransport(mock_shopify)) as transport:
            shopify = ShopifyClient(CONFIG, transport)
            self.assertEqual(shopify.read_order("123")["status"], "FULFILLED")
            self.assertEqual(shopify.read_order("123")["status"], "FULFILLED")
        self.assertEqual(paths.count("/admin/oauth/access_token"), 1)

    def test_write_scoped_credentials_are_rejected_before_order_lookup(self):
        def respond(request):
            self.assertEqual(request.url.path, "/admin/oauth/access_token")
            return httpx.Response(200, json={
                "access_token": "fixture-token", "scope": "read_orders,write_orders", "expires_in": 3600,
            })

        with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
            with self.assertRaises(ShopifyError):
                ShopifyClient(CONFIG, transport).read_order("123")

    def test_signed_fulfillment_is_deduplicated_minimized_and_tenant_scoped(self):
        payload = b'{"id":456,"order_id":123,"status":"failure","email":"example@invalid.test"}'
        signature = base64.b64encode(hmac.digest(CONFIG.client_secret.encode(), payload, "sha256")).decode()
        headers = {
            "X-Shopify-Hmac-Sha256": signature, "X-Shopify-Shop-Domain": CONFIG.shop,
            "X-Shopify-Topic": "fulfillments/update", "X-Shopify-Webhook-Id": "delivery-1",
        }
        url = "/shopify/fulfillment-webhook"
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, ENVIRONMENT):
            with TestClient(create_app(Path(directory))) as client:
                self.assertEqual(client.post(url, headers=headers, content=payload + b" ").status_code, 401)
                self.assertEqual(client.post(url, headers={
                    **headers, "X-Shopify-Shop-Domain": "another.myshopify.com",
                }, content=payload).status_code, 403)
                first = client.post(url, headers=headers, content=payload)
                self.assertEqual(first.status_code, 200, first.text)
                self.assertEqual(client.post(url, headers=headers, content=payload).json(), first.json())
                case_url = f"/cases/{first.json()['case_id']}"
                self.assertEqual(client.get(case_url, headers=SIM_OPERATOR).status_code, 404)
                case = client.get(case_url, headers=SHOPIFY_OPERATOR).json()
                self.assertEqual(case["status"], "manual_review")
                self.assertIsNone(case["proposal"])
                self.assertIsNone(case["ticket"])
                self.assertEqual(case["source"]["status"], "FAILURE")
                self.assertNotIn("email", case["source"])
                self.assertEqual({event["node"] for event in case["activity"]},
                                 {"supervisor", "shopify", "backend", "order_management"})
                self.assertEqual(len(client.get("/cases", headers=SHOPIFY_OPERATOR).json()), 1)

    def test_inspection_routes_authoritative_evidence_without_mutating_shopify(self):
        evidence = {"shop": CONFIG.shop, "order_id": "123", "status": "FULFILLED", "via": "admin_graphql"}

        def mock_shopify(request):
            if request.url.path == "/admin/oauth/access_token":
                return httpx.Response(200, json={
                    "access_token": "fixture-token", "scope": "read_orders", "expires_in": 3600,
                })
            self.assertEqual(request.url.path, f"/admin/api/{API_VERSION}/graphql.json")
            payload = json.loads(request.content)
            self.assertEqual(payload["variables"], {"id": "gid://shopify/Order/123"})
            return httpx.Response(200, json={"data": {"order": {
                "id": "gid://shopify/Order/123", "displayFulfillmentStatus": "FULFILLED",
            }}})

        upstream = httpx.Client(transport=httpx.MockTransport(mock_shopify))
        with (tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, ENVIRONMENT),
              patch("d2c_ops.api.httpx.Client", return_value=upstream),
              TestClient(create_app(Path(directory))) as client):
            url = "/shopify/orders/inspect"
            self.assertEqual(client.post(url, headers=SIM_OPERATOR, json={"order_id": "123"}).status_code, 403)
            self.assertEqual(client.post(url, headers=SHOPIFY_OPERATOR, json={"order_id": "invalid"}).status_code, 422)
            response = client.post(url, headers=SHOPIFY_OPERATOR, json={"order_id": "123"})
            self.assertEqual(response.status_code, 200, response.text)
            case = response.json()
            self.assertEqual(case["status"], "no_action")
            self.assertEqual(case["source"], evidence)
            self.assertIsNone(case["ticket"])
            saved_response = client.get(f"/cases/{case['id']}", headers=SHOPIFY_OPERATOR)
            self.assertEqual(saved_response.status_code, 200)
            saved = saved_response.json()
            self.assertEqual(saved["source"], evidence)
            self.assertIn({
                "agent": "Shopify",
                "code": "fulfilled",
                "summary": "Admin GraphQL reported FULFILLED for Shopify order 123.",
            }, saved["findings"])
            nodes = [event["node"] for event in saved["activity"]]
            self.assertEqual(nodes.count("shopify"), 1)
            self.assertLess(nodes.index("supervisor"), nodes.index("shopify"))
            self.assertLess(nodes.index("shopify"), nodes.index("order_management"))
            legacy = client.post("/shopify/orders/123/inspect", headers=SHOPIFY_OPERATOR)
            self.assertEqual(legacy.status_code, 200)
            self.assertEqual(legacy.json()["id"], case["id"])
