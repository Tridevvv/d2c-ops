import json
import os
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from time import time
from unittest.mock import patch

from fastapi.testclient import TestClient

from d2c_ops.api import create_app
from d2c_ops.auth import AuthConfig, IDLE_TTL, hash_password

ORIGIN = "https://ops.example.test"
PASSWORD = "a-long-test-password-123"
EVENT = {"delivery_id": "security-test", "order_ref": "ORD-SECURITY", "scenario": "missing_signal"}
DEMO = {"Authorization": "Bearer northstar-operator-demo"}


class SecurityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password_hash = hash_password(PASSWORD)

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name)
        self.accounts = self.path / "users.json"
        self.accounts.write_text(json.dumps([
            {"username": "operator", "password_hash": self.password_hash, "stores": {"northstar": "operator"}},
            {"username": "viewer", "password_hash": self.password_hash, "stores": {"northstar": "viewer"}},
            {"username": "multi", "password_hash": self.password_hash, "stores": {"northstar": "operator", "daymark": "viewer"}},
        ]))
        self.environment = patch.dict(os.environ, {
            "D2C_AUTH_MODE": "secure", "D2C_PUBLIC_ORIGIN": ORIGIN,
            "D2C_AUTH_USERS_FILE": str(self.accounts), "D2C_WEBHOOKS_ENABLED": "0",
        })
        self.environment.start()

    def tearDown(self):
        self.environment.stop()
        self.directory.cleanup()

    def client(self):
        return TestClient(create_app(self.path), base_url=ORIGIN)

    def login(self, client, username="operator"):
        response = client.post("/auth/login", headers={"Origin": ORIGIN},
                               json={"username": username, "password": PASSWORD})
        self.assertEqual(response.status_code, 200, response.text)
        return response

    def headers(self, login, tenant="northstar"):
        return {"Origin": ORIGIN, "X-D2C-Tenant": tenant, "X-D2C-CSRF": login.json()["csrf"]}

    def test_secure_mode_disables_demo_credentials_docs_and_unconfigured_webhooks(self):
        with self.client() as client:
            for headers in (DEMO, {"X-D2C-Tenant": "northstar"}, {}):
                self.assertEqual(client.get("/cases", headers=headers).status_code, 401)
            self.assertFalse(client.get("/auth/session").json()["authenticated"])
            self.assertEqual(client.get("/docs").status_code, 404)
            self.assertEqual(client.get("/openapi.json").status_code, 404)
            self.assertEqual(client.post("/shopify/fulfillment-webhook", content=b"{}").status_code, 404)
            health = client.get("/health")
            self.assertEqual(health.headers["x-content-type-options"], "nosniff")
            self.assertEqual(health.headers["cache-control"], "no-store")
            self.assertIn("max-age=", health.headers["strict-transport-security"])

    def test_session_cookie_csrf_tenant_and_role_authorization(self):
        with self.client() as client:
            denied = client.post("/auth/login", headers={"Origin": "https://foreign.example"},
                                 json={"username": "operator", "password": PASSWORD})
            self.assertEqual(denied.status_code, 403)
            login = self.login(client)
            cookie = login.headers["set-cookie"].lower()
            self.assertIn("__host-d2c_session=", cookie)
            self.assertIn("httponly", cookie)
            self.assertIn("secure", cookie)
            self.assertIn("samesite=strict", cookie)
            self.assertNotIn("domain=", cookie)
            self.assertNotIn("password", login.text)
            self.assertTrue(client.get("/auth/session").json()["authenticated"])
            self.assertEqual(client.get("/cases", headers={"X-D2C-Tenant": "daymark"}).status_code, 403)
            self.assertEqual(client.post("/events", headers={"X-D2C-Tenant": "northstar", "Origin": ORIGIN}, json=EVENT).status_code, 403)
            wrong_origin = {**self.headers(login), "Origin": "https://foreign.example"}
            self.assertEqual(client.post("/events", headers=wrong_origin, json=EVENT).status_code, 403)
            self.assertEqual(client.post("/events", headers=self.headers(login), json=EVENT).status_code, 200)
            rows = client.get("/security/audit", headers=self.headers(login)).json()
            self.assertTrue(any(row["action"] == "POST /events" and row["status"] == 200 for row in rows))
            self.assertNotIn(EVENT["order_ref"], json.dumps(rows))
            self.assertNotIn(PASSWORD, json.dumps(rows))
            self.assertEqual(client.get("/security/audit", headers=self.headers(login, "daymark")).status_code, 403)

            viewer = self.login(client, "viewer")
            self.assertEqual(client.get("/cases", headers=self.headers(viewer)).status_code, 200)
            self.assertEqual(client.post("/events", headers=self.headers(viewer), json=EVENT).status_code, 403)
            self.assertEqual(client.get("/security/audit", headers=self.headers(viewer)).status_code, 403)

    def test_cross_tenant_case_id_and_role_are_enforced_for_multi_store_account(self):
        with self.client() as client:
            login = self.login(client, "multi")
            case = client.post("/events", headers=self.headers(login), json=EVENT).json()
            viewer_headers = self.headers(login, "daymark")
            self.assertEqual(client.get(f"/cases/{case['id']}", headers=viewer_headers).status_code, 404)
            self.assertEqual(client.post("/events", headers=viewer_headers, json=EVENT).status_code, 403)
            self.assertEqual(client.get(f"/cases/{case['id']}", headers=self.headers(login)).status_code, 200)

    def test_password_and_session_tokens_are_not_stored_in_plaintext_and_logout_revokes(self):
        with self.client() as client:
            login = self.login(client)
            token = client.cookies.get("__Host-d2c_session")
            store = client.app.state.auth
            with store.connection() as db:
                row = db.execute("SELECT * FROM sessions").fetchone()
                self.assertEqual(row["token_hash"], sha256(token.encode()).hexdigest())
                self.assertNotIn(token, str(dict(row)))
            self.assertNotIn(PASSWORD, self.accounts.read_text())
            self.assertEqual(client.post("/auth/logout", headers=self.headers(login)).status_code, 200)
            self.assertFalse(client.get("/auth/session").json()["authenticated"])
            client.cookies.set("__Host-d2c_session", token)
            self.assertEqual(client.get("/cases", headers={"X-D2C-Tenant": "northstar"}).status_code, 401)

    def test_idle_expiration_and_restart_preserve_valid_sessions(self):
        with self.client() as client:
            self.login(client)
            token = client.cookies.get("__Host-d2c_session")
        with self.client() as client:
            client.cookies.set("__Host-d2c_session", token)
            self.assertTrue(client.get("/auth/session").json()["authenticated"])
            with client.app.state.auth.connection() as db:
                db.execute("UPDATE sessions SET last_seen = ?", (int(time()) - IDLE_TTL - 1,))
            self.assertFalse(client.get("/auth/session").json()["authenticated"])

    def test_login_throttle_validation_redaction_and_body_limit(self):
        with self.client() as client:
            for _ in range(5):
                response = client.post("/auth/login", headers={"Origin": ORIGIN},
                                       json={"username": "operator", "password": "wrong-password"})
                self.assertEqual(response.status_code, 401)
            response = client.post("/auth/login", headers={"Origin": ORIGIN},
                                   json={"username": "operator", "password": PASSWORD})
            self.assertEqual(response.status_code, 429)
            secret = "sensitive-validation-input" * 30
            bad = client.post("/auth/login", headers={"Origin": ORIGIN}, json={"username": "operator", "password": secret})
            self.assertEqual(bad.status_code, 422)
            self.assertNotIn(secret, bad.text)
            oversized = client.post("/auth/login", content=b"x" * 65_001)
            self.assertEqual(oversized.status_code, 413)

    def test_public_origin_requires_secure_mode_and_http_must_be_loopback(self):
        with patch.dict(os.environ, {"D2C_AUTH_MODE": "demo"}):
            with self.assertRaises(ValueError):
                AuthConfig.from_env()
        with patch.dict(os.environ, {"D2C_PUBLIC_ORIGIN": "http://ops.example.test"}):
            with self.assertRaises(ValueError):
                AuthConfig.from_env()

    def test_demo_denies_external_forwarded_host_and_origin(self):
        with patch.dict(os.environ, {"D2C_AUTH_MODE": "demo", "D2C_PUBLIC_ORIGIN": ""}):
            with TestClient(create_app(self.path)) as client:
                self.assertEqual(client.get("/auth/session", headers={"X-Forwarded-Host": "public.example"}).status_code, 403)
                self.assertEqual(client.post("/events", headers={**DEMO, "Origin": "https://public.example"}, json=EVENT).status_code, 403)
                self.assertEqual(client.get("/cases", headers=DEMO).status_code, 200)
