import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

from fastapi.testclient import TestClient

from d2c_ops.api import create_app
from d2c_ops.shopify_storefront import load_shopify_journey, run_shopify_journey, StorefrontSession
from d2c_ops.storage import Storage
from d2c_ops.web_monitor import WebMonitor

CONFIG = {
    "origin": "https://qa-store.myshopify.com",
    "staging": True,
    "product_handle": "qa-only",
    "variant_id": "123",
}
ORIGIN = CONFIG["origin"]
PASSWORD = "fixture-secret-only"
PRODUCT = "/products/qa-only"


class FixtureShop:
    def __init__(self, *, protected=True, wrong_password=False, no_product=False,
                 wrong_variant=False, unavailable=False, blocked_checkout=True,
                 foreign_checkout=False, cart_initial_count=0, cart_wrong_variant=False,
                 auth_redirect=None, bad_links=False):
        self.protected = protected
        self.wrong_password = wrong_password
        self.no_product = no_product
        self.wrong_variant = wrong_variant
        self.unavailable = unavailable
        self.blocked_checkout = blocked_checkout
        self.foreign_checkout = foreign_checkout
        self.cart_initial_count = cart_initial_count
        self.cart_wrong_variant = cart_wrong_variant
        self.auth_redirect = auth_redirect
        self.bad_links = bad_links
        self.calls = []
        self.cart_added = False

    def __call__(self, origin, path, method, headers, body):
        self.calls.append((origin, path, method))
        assert origin == ORIGIN
        cookie = headers.get("Cookie", "")
        if path == "/password" and method == "POST":
            assert parse_qs(body.decode())["password"] == [PASSWORD]
            if self.wrong_password:
                return 200, {}, b'<form action="/password">Wrong password</form>'
            return 302, {"location": self.auth_redirect or "/",
                         "set-cookie": "storefront_digest=fixture; Path=/; Secure; HttpOnly"}, b""
        if self.protected and "storefront_digest=fixture" not in cookie:
            return 302, {"location": "/password"}, b""
        if path == "/":
            return 200, {}, b'<a href="/collections/all">Catalog</a><a href="/pages/contact">Contact</a>'
        if path == "/collections/all":
            return 200, {}, b"" if self.no_product else b'<a href="/products/qa-only?variant=123">Test product</a>'
        if path == "/pages/contact":
            return (404 if self.bad_links else 200), {}, b"Contact"
        if path == PRODUCT:
            return 200, {}, b"QA page"
        if path == PRODUCT + ".js":
            return 200, {}, json.dumps({"title": "D2C Ops Test Product — QA Only", "variants": [
                {"id": 999 if self.wrong_variant else 123, "available": not self.unavailable}
            ]}).encode()
        if path == "/cart.js":
            count = 1 if self.cart_added else self.cart_initial_count
            items = [{"variant_id": 999 if self.cart_wrong_variant else 123, "quantity": 1}] if count else []
            return 200, {}, json.dumps({"item_count": count, "items": items}).encode()
        if path == "/cart/add.js":
            assert method == "POST"
            assert json.loads(body) == {"items": [{"id": 123, "quantity": 1}]}
            self.cart_added = True
            return 200, {"set-cookie": "cart=synthetic; Path=/; Secure"}, b"{}"
        if path == "/checkout":
            if self.foreign_checkout:
                return 302, {"location": "https://other.example/checkout"}, b""
            return 302, {"location": "/checkouts/qa-token?key=fixture"}, b""
        if path == "/checkouts/qa-token?key=fixture":
            if self.blocked_checkout:
                return 403, {}, "This store isn’t set up to receive orders yet.".encode()
            return 200, {}, b"<title>Checkout</title><p>Contact and shipping information</p>"
        raise AssertionError(f"Unexpected fixture route: {path}")


class ShopifyJourneyTests(unittest.TestCase):
    def run_shop(self, **options):
        shop = FixtureShop(**options)
        return run_shopify_journey(CONFIG, fetch=shop, password=PASSWORD), shop

    def test_password_protected_store_and_trial_checkout(self):
        result, shop = self.run_shop()
        self.assertEqual(result["checkout"][:2], ("checkout_unavailable", 403))
        for step in ("access", "home", "catalog", "product", "cart", "links"):
            self.assertEqual(result[step][0], "healthy")
        self.assertEqual(shop.calls.count((ORIGIN, "/cart/add.js", "POST")), 1)
        self.assertNotIn(PASSWORD, str(result))
        self.assertNotIn("qa-token", str(result))
        self.assertNotIn("fixture", str(result))

    def test_checkout_ready(self):
        result, _ = self.run_shop(blocked_checkout=False)
        self.assertEqual(result["checkout"][:2], ("healthy", 200))

    def test_public_store_does_not_send_password(self):
        result, shop = self.run_shop(protected=False)
        self.assertEqual(result["cart"][0], "healthy")
        self.assertNotIn((ORIGIN, "/password", "POST"), shop.calls)

    def test_password_required_without_secret(self):
        shop = FixtureShop()
        result = run_shopify_journey(CONFIG, fetch=shop, password="")
        self.assertEqual(result["access"][0], "storefront_password_required")
        self.assertEqual(result["cart"][0], "skipped")
        self.assertEqual(shop.calls, [(ORIGIN, "/", "GET")])

    def test_wrong_password_skips_cart_and_never_retries(self):
        result, shop = self.run_shop(wrong_password=True)
        self.assertEqual(result["access"][0], "storefront_access_rejected")
        self.assertEqual(result["cart"][0], "skipped")
        self.assertEqual(shop.calls.count((ORIGIN, "/password", "POST")), 1)

    def test_external_auth_redirect_never_followed(self):
        result, shop = self.run_shop(auth_redirect="https://evil.example/")
        self.assertEqual(result["access"][0], "storefront_access_rejected")
        self.assertEqual(len(shop.calls), 2)

    def test_catalog_missing_product(self):
        result, shop = self.run_shop(no_product=True)
        self.assertEqual(result["catalog"][0], "missing_product")
        self.assertNotIn((ORIGIN, "/cart/add.js", "POST"), shop.calls)

    def test_wrong_variant_prevents_cart_add(self):
        result, shop = self.run_shop(wrong_variant=True)
        self.assertEqual(result["product"][0], "qa_variant_missing")
        self.assertNotIn((ORIGIN, "/cart/add.js", "POST"), shop.calls)

    def test_unavailable_variant(self):
        result, _ = self.run_shop(unavailable=True)
        self.assertEqual(result["product"][0], "qa_variant_unavailable")
        self.assertEqual(result["cart"][0], "skipped")

    def test_existing_cart_prevents_mutation(self):
        result, shop = self.run_shop(cart_initial_count=1)
        self.assertEqual(result["cart"][0], "cart_not_empty_or_unavailable")
        self.assertNotIn((ORIGIN, "/cart/add.js", "POST"), shop.calls)

    def test_wrong_cart_variant_blocks_checkout(self):
        result, shop = self.run_shop(cart_wrong_variant=True)
        self.assertEqual(result["cart"][0], "cart_confirmation_failed")
        self.assertNotIn((ORIGIN, "/checkout", "GET"), shop.calls)

    def test_checkout_external_redirect_blocked(self):
        result, shop = self.run_shop(foreign_checkout=True)
        self.assertEqual(result["checkout"][0], "checkout_redirect_blocked")
        self.assertTrue(all(call[0] == ORIGIN for call in shop.calls))

    def test_broken_link_independent_of_cart(self):
        result, _ = self.run_shop(bad_links=True)
        self.assertEqual(result["links"][:2], ("broken_link", 404))
        self.assertEqual(result["cart"][0], "healthy")

    def test_network_failure_returns_fixed_labels(self):
        def failure(*_):
            raise OSError("fake sensitive request text")
        result = run_shopify_journey(CONFIG, fetch=failure, password=PASSWORD)
        self.assertEqual(result["access"][:2], ("unreachable", None))
        self.assertNotIn("fake sensitive", str(result))

    def test_checkout_post_is_rejected_at_transport_boundary(self):
        session = StorefrontSession(ORIGIN, FixtureShop())
        with self.assertRaises(OSError):
            session.request("/checkout", "POST", {"pay": "test"})

    def test_invalid_configuration_rejected(self):
        for config in ({**CONFIG, "staging": False}, {**CONFIG, "origin": "https://evil.example"},
                       {**CONFIG, "origin": ORIGIN + "/password"}, {**CONFIG, "variant_id": 123},
                       {**CONFIG, "product_handle": "../cart"}, {**CONFIG, "password": PASSWORD}):
            with self.subTest(config=config), patch.dict(os.environ, {"D2C_WEB_SHOPIFY_JOURNEY": json.dumps(config)}):
                with self.assertRaises(ValueError):
                    load_shopify_journey()

    def test_valid_configuration_without_secret(self):
        with patch.dict(os.environ, {"D2C_WEB_SHOPIFY_JOURNEY": json.dumps(CONFIG)}):
            self.assertEqual(load_shopify_journey(), CONFIG)


class ShopifyRuntimeTests(unittest.TestCase):
    def test_persistence_retry_isolation_and_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            storage = Storage(Path(directory) / "ops.sqlite")
            monitor = WebMonitor(storage, {}, shopify_journey=CONFIG)
            failed = run_shopify_journey(CONFIG, fetch=FixtureShop(), password=PASSWORD)
            healthy = run_shopify_journey(CONFIG, fetch=FixtureShop(blocked_checkout=False), password=PASSWORD)
            with patch("d2c_ops.web_monitor.run_shopify_journey", side_effect=[failed, healthy]) as run:
                first = monitor.scan("shopify-dev", "one")
                self.assertEqual(len(first["checks"]), 7)
                self.assertEqual(first["incidents"][0]["target"], "shopify-journey:checkout")
                monitor.scan("shopify-dev", "one")
                second = monitor.scan("shopify-dev", "two")
                self.assertIsNotNone(second["incidents"][0]["recovered_at"])
                self.assertFalse(monitor.snapshot("northstar")["checks"])
                self.assertEqual(run.call_count, 2)
                self.assertNotIn(PASSWORD, str(second))

    def test_rejected_password_is_cooled_down(self):
        with tempfile.TemporaryDirectory() as directory:
            monitor = WebMonitor(Storage(Path(directory) / "ops.sqlite"), {}, shopify_journey=CONFIG)
            denied = run_shopify_journey(CONFIG, fetch=FixtureShop(wrong_password=True), password=PASSWORD)
            with patch("d2c_ops.web_monitor.run_shopify_journey", return_value=denied) as run:
                monitor.scan("shopify-dev", "one")
                monitor.scan("shopify-dev", "two")
                self.assertEqual(run.call_count, 1)
                self.assertEqual(len(monitor.snapshot("shopify-dev")["incidents"]), 1)

    def test_background_worker_escalates_checkout_restriction(self):
        result = run_shopify_journey(CONFIG, fetch=FixtureShop(), password=PASSWORD)
        headers = {"Authorization": "Bearer shopify-dev-operator-demo"}
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "D2C_WEB_SHOPIFY_JOURNEY": json.dumps(CONFIG)
        }), patch("d2c_ops.web_monitor.run_shopify_journey", return_value=result):
            with TestClient(create_app(Path(directory), runtime_enabled=True)) as client:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    snapshot = client.get("/runtime", headers=headers).json()
                    if any(event["kind"] == "web_incident_review" and event["status"] == "succeeded"
                           for event in snapshot["events"]):
                        break
                    time.sleep(.1)
                else:
                    self.fail("Supervisor did not process the Shopify checkout incident.")
                self.assertTrue(snapshot["web"]["shopify_journey_configured"])
                self.assertEqual(snapshot["web"]["incidents"][0]["result"], "checkout_unavailable")
                other = client.get("/runtime", headers={"Authorization": "Bearer northstar-operator-demo"}).json()
                self.assertFalse(other["web"]["shopify_journey_configured"])
                self.assertFalse(other["web"]["incidents"])
