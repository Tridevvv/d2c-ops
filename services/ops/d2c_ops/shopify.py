"""Read-only Shopify development-store adapter and webhook evidence parser."""

import base64
import hmac
import json
import os
import re
from dataclasses import dataclass, field
from hashlib import sha256
from threading import Lock
from time import monotonic

import httpx

from .workflow import ShopifyEvidence

API_VERSION = "2026-10"
ORDER_QUERY = """
query ReadFulfillmentStatus($id: ID!) {
  order(id: $id) {
    id
    displayFulfillmentStatus
  }
}
"""
ORDER_ID = re.compile(r"[1-9][0-9]{0,19}")
SHOP = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.myshopify\.com")
WEBHOOK_FAILURE = {"error", "failure"}
READ_SCOPE = "read_orders"


@dataclass(frozen=True)
class ShopifyConfig:
    shop: str
    client_id: str
    client_secret: str = field(repr=False)

    @classmethod
    def from_env(cls):
        shop = os.getenv("D2C_SHOPIFY_SHOP", "").strip().lower()
        client_id = os.getenv("D2C_SHOPIFY_CLIENT_ID", "").strip()
        secret = os.getenv("D2C_SHOPIFY_CLIENT_SECRET", "").strip()
        if not any((shop, client_id, secret)):
            return None
        if not SHOP.fullmatch(shop) or not client_id or not secret:
            raise ValueError("Set the exact *.myshopify.com host, Shopify Client ID, and Client Secret.")
        return cls(shop, client_id, secret)


class ShopifyError(Exception):
    def __init__(self, status: int, summary: str):
        self.status = status
        super().__init__(summary)


class ShopifyClient:
    def __init__(self, config: ShopifyConfig, client: httpx.Client):
        self.config = config
        self.client = client
        self._token = ""
        self._refresh_after = 0.0
        self._lock = Lock()

    def _request(self, path: str, **kwargs) -> httpx.Response:
        try:
            response = self.client.post(f"https://{self.config.shop}{path}", **kwargs)
        except httpx.RequestError:
            raise ShopifyError(502, "Could not reach the configured Shopify store.") from None
        return response

    @staticmethod
    def _body(response: httpx.Response, operation: str) -> dict:
        if response.status_code == 429:
            raise ShopifyError(503, "Shopify is limiting requests. Try again shortly.")
        if not response.is_success:
            raise ShopifyError(502, f"Shopify declined {operation}. Check the app installation and access.")
        try:
            body = response.json()
        except ValueError:
            raise ShopifyError(502, f"Shopify returned an invalid {operation} response.") from None
        if not isinstance(body, dict):
            raise ShopifyError(502, f"Shopify returned an invalid {operation} response.")
        return body

    def _access_token(self, expired_token: str | None = None) -> str:
        with self._lock:
            now = monotonic()
            if now < self._refresh_after and expired_token != self._token:
                return self._token
            response = self._request(
                "/admin/oauth/access_token",
                data={"grant_type": "client_credentials", "client_id": self.config.client_id,
                      "client_secret": self.config.client_secret},
            )
            body = self._body(response, "token")
            token, scopes, lifetime = (body.get(key) for key in ("access_token", "scope", "expires_in"))
            if (not isinstance(token, str) or not token or not isinstance(scopes, str)
                    or type(lifetime) is not int or lifetime <= 0):
                raise ShopifyError(502, "Shopify returned incomplete app credentials.")
            granted = {scope.strip() for scope in scopes.split(",")}
            if READ_SCOPE not in granted or any(scope.startswith("write_") for scope in granted):
                raise ShopifyError(502, "Install the development app with read_orders and remove write scopes.")
            self._token = token
            self._refresh_after = now + max(lifetime - 60, 0)
            return token

    def _graphql(self, payload: dict) -> dict:
        token = self._access_token()
        path = f"/admin/api/{API_VERSION}/graphql.json"
        response = self._request(path, json=payload, headers={"X-Shopify-Access-Token": token})
        if response.status_code == 401:
            token = self._access_token(expired_token=token)
            response = self._request(path, json=payload, headers={"X-Shopify-Access-Token": token})
        body = self._body(response, "order lookup")
        if body.get("errors"):
            errors = body["errors"]
            if isinstance(errors, list) and any(
                isinstance(error, dict) and isinstance(error.get("extensions"), dict)
                and error["extensions"].get("code") == "THROTTLED" for error in errors
            ):
                raise ShopifyError(503, "Shopify is limiting requests. Try again shortly.")
            raise ShopifyError(502, "Shopify rejected the order query. Check the read_orders scope.")
        return body

    def recent_orders(self) -> list[ShopifyEvidence]:
        body = self._graphql({"query": """
            query RecentFulfillmentStatuses {
              orders(first: 20, sortKey: UPDATED_AT, reverse: true) {
                nodes { id displayFulfillmentStatus }
              }
            }
        """})
        data = body.get("data")
        orders = data.get("orders") if isinstance(data, dict) else None
        nodes = orders.get("nodes") if isinstance(orders, dict) else None
        if not isinstance(nodes, list) or len(nodes) > 20:
            raise ShopifyError(502, "Shopify returned invalid recent order evidence.")
        evidence = []
        for node in nodes:
            gid = node.get("id") if isinstance(node, dict) else None
            prefix = "gid://shopify/Order/"
            order_id = gid[len(prefix):] if isinstance(gid, str) and gid.startswith(prefix) else ""
            status = node.get("displayFulfillmentStatus") if isinstance(node, dict) else None
            if not ORDER_ID.fullmatch(order_id) or not isinstance(status, str) or not re.fullmatch(r"[A-Z_]{1,40}", status):
                raise ShopifyError(502, "Shopify returned invalid recent order evidence.")
            evidence.append({"shop": self.config.shop, "order_id": order_id, "via": "admin_graphql", "status": status})
        return evidence

    def read_order(self, order_id: str) -> ShopifyEvidence:
        expected_id = f"gid://shopify/Order/{order_id}"
        body = self._graphql({"query": ORDER_QUERY, "variables": {"id": expected_id}})
        data = body.get("data")
        if isinstance(data, dict) and "order" in data and data["order"] is None:
            raise ShopifyError(404, "Order not found in this development store or outside the app's order access.")
        order = data.get("order") if isinstance(data, dict) else None
        status = order.get("displayFulfillmentStatus") if isinstance(order, dict) else None
        if (not isinstance(order, dict) or order.get("id") != expected_id
                or not isinstance(status, str) or not re.fullmatch(r"[A-Z_]{1,40}", status)):
            raise ShopifyError(502, "Shopify returned invalid fulfillment data for the requested order.")
        return {"shop": self.config.shop, "order_id": order_id, "via": "admin_graphql", "status": status}


def fulfillment_webhook(config: ShopifyConfig, headers, body: bytes) -> tuple[str, ShopifyEvidence | None]:
    expected = base64.b64encode(hmac.digest(config.client_secret.encode(), body, "sha256"))
    if not hmac.compare_digest(expected, headers.get("x-shopify-hmac-sha256", "").encode()):
        raise ShopifyError(401, "Invalid Shopify webhook signature.")
    if headers.get("x-shopify-shop-domain") != config.shop:
        raise ShopifyError(403, "Webhook shop does not match the configured development store.")
    if headers.get("x-shopify-topic") not in {"fulfillments/create", "fulfillments/update"}:
        raise ShopifyError(422, "Unsupported Shopify webhook topic.")
    delivery = headers.get("x-shopify-webhook-id", "")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", delivery):
        raise ShopifyError(422, "Invalid Shopify webhook delivery ID.")
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError):
        raise ShopifyError(422, "Invalid Shopify webhook body.") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("status"), str):
        raise ShopifyError(422, "Missing Shopify webhook status.")
    if payload["status"] not in WEBHOOK_FAILURE:
        return delivery, None
    order_id = str(payload.get("order_id"))
    fulfillment_id = str(payload.get("id"))
    if not ORDER_ID.fullmatch(order_id) or not ORDER_ID.fullmatch(fulfillment_id):
        raise ShopifyError(422, "Missing Shopify order or fulfillment ID.")
    return delivery, {
        "shop": config.shop, "order_id": order_id, "via": "signed_webhook",
        "status": payload["status"].upper(), "fulfillment_id": fulfillment_id,
    }


def evidence_ref(evidence: ShopifyEvidence) -> str:
    canonical = json.dumps(evidence, sort_keys=True, separators=(",", ":"))
    return "SHOP-" + sha256(canonical.encode()).hexdigest()
