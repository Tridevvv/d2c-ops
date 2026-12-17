import http.client
import json
import os
import unittest
from unittest.mock import Mock, patch

from playwright.sync_api import Error, sync_playwright

from d2c_ops.storefront_journey import (
    MAX_POST, MAX_REQUESTS, MAX_RESPONSE, RequestGate, browser_env, launch_browser,
    load_journeys, run_journey, safe_cart_payload, same_origin_path, transport,
)

ORIGIN = "https://store.example"
JOURNEY = {
    "origin": ORIGIN, "staging": True, "product_link": "#product",
    "add_to_cart": "#add", "cart_confirmation": "#cart-added",
    "checkout_link": "#checkout", "checkout_confirmation": "#checkout-ready",
    "cart_post_path": "/cart/add",
}


def make_route(path="/products/test", method="GET", body=None):
    route = Mock()
    route.request.url = ORIGIN + path if path.startswith("/") else path
    route.request.method = method
    route.request.post_data_buffer = body
    route.request.all_headers.return_value = {
        "accept": "text/html", "authorization": "private", "cookie": "synthetic=1",
        "content-type": "application/x-www-form-urlencoded",
        "x-api-key": "private",
    }
    return route


class ConfigurationTest(unittest.TestCase):
    def load(self, data):
        with patch.dict(os.environ, {"D2C_WEB_JOURNEYS": json.dumps(data)}):
            return load_journeys(("northstar", "daymark"))

    def test_valid_staging_configuration(self):
        self.assertEqual(self.load({"northstar": JOURNEY}), {"northstar": JOURNEY})

    def test_empty_configuration(self):
        self.assertEqual(self.load({}), {})

    def test_unknown_tenant(self):
        with self.assertRaises(ValueError):
            self.load({"outside": JOURNEY})

    def test_staging_must_be_explicit_true(self):
        for value in (False, None, 1, "true"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.load({"northstar": {**JOURNEY, "staging": value}})

    def test_missing_selector(self):
        with self.assertRaises(ValueError):
            self.load({"northstar": {k: v for k, v in JOURNEY.items() if k != "product_link"}})

    def test_extra_property(self):
        with self.assertRaises(ValueError):
            self.load({"northstar": {**JOURNEY, "password": "secret"}})

    def test_unsafe_origins(self):
        for origin in ("http://store.example", "https://store.example:443", "https://store.example/",
                       "https://store.example?token=x", "https://user:pass@store.example",
                       "https://store.example#fragment", "https://store.example/path"):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                self.load({"northstar": {**JOURNEY, "origin": origin}})

    def test_arbitrary_post_endpoint_rejected(self):
        for path in ("/checkout", "/orders", "/cart/clear", "/cart/add/../checkout", "/cart/add?foo=1"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.load({"northstar": {**JOURNEY, "cart_post_path": path}})

    def test_selector_length_and_types(self):
        for selector in ("", "a" * 201, 1, None):
            with self.subTest(selector=selector), self.assertRaises(ValueError):
                self.load({"northstar": {**JOURNEY, "product_link": selector}})

    def test_secret_environment_excluded(self):
        with patch.dict(os.environ, {"D2C_SHOPIFY_CLIENT_SECRET": "secret", "GROQ_API_KEY": "secret"}):
            self.assertNotIn("D2C_SHOPIFY_CLIENT_SECRET", browser_env())
            self.assertNotIn("GROQ_API_KEY", browser_env())


class RequestGateTest(unittest.TestCase):
    def setUp(self):
        self.fetch = Mock(return_value=(200, {"content-type": "text/html"}, b"ok"))
        self.gate = RequestGate(JOURNEY, self.fetch)

    def denied(self, route):
        self.gate.handle(route)
        route.abort.assert_called_once()
        route.fulfill.assert_not_called()

    def test_same_origin_request_fulfilled(self):
        route = make_route()
        self.gate.handle(route)
        route.fulfill.assert_called_once()
        self.assertEqual(self.fetch.call_args.args[:3], (ORIGIN, "/products/test", "GET"))

    def test_head_request_allowed(self):
        route = make_route(method="HEAD")
        self.gate.handle(route)
        route.fulfill.assert_called_once()

    def test_sensitive_headers_stripped(self):
        self.gate.handle(make_route())
        headers = self.fetch.call_args.args[3]
        self.assertNotIn("authorization", headers)
        self.assertNotIn("x-api-key", headers)
        self.assertEqual(headers["cookie"], "synthetic=1")

    def test_cross_origin_private_and_non_https_blocked(self):
        for url in ("https://other.example/page", "http://store.example/",
                    "https://127.0.0.1/", "https://169.254.169.254/", "file:///etc/passwd",
                    "https://store.example:8443/", "https://user@store.example/", "data:text/html,test"):
            with self.subTest(url=url):
                self.denied(make_route(url))
        self.fetch.assert_not_called()

    def test_query_fragment_encoded_path_and_traversal_blocked(self):
        for path in ("/a?secret=1", "/a#fragment", "/../checkout", "/a/%2e%2e/b", "//checkout", "/a\\b"):
            with self.subTest(path=path):
                self.denied(make_route(path))
        self.fetch.assert_not_called()

    def test_malformed_url_fails_closed(self):
        self.assertIsNone(same_origin_path(ORIGIN, "https://[invalid"))

    def test_non_cart_mutations_denied(self):
        self.gate.cart_allowed = True
        for method in ("PUT", "DELETE", "PATCH", "OPTIONS"):
            self.denied(make_route(method=method))
        self.denied(make_route("/checkout", "POST", b"order"))
        self.fetch.assert_not_called()

    def test_cart_post_before_click_denied(self):
        self.denied(make_route("/cart/add", "POST", b"id=1"))
        self.fetch.assert_not_called()

    def test_one_cart_post_only(self):
        self.gate.cart_allowed = True
        route = make_route("/cart/add", "POST", b"id=1")
        self.gate.handle(route)
        route.fulfill.assert_called_once()
        self.denied(make_route("/cart/add", "POST", b"id=1"))
        self.assertEqual(self.fetch.call_count, 1)
        self.assertEqual(self.gate.cart_status, 200)

    def test_empty_and_overlarge_cart_post_denied(self):
        self.gate.cart_allowed = True
        for body in (None, b"", b"x" * (MAX_POST + 1)):
            self.denied(make_route("/cart/add", "POST", body))
        self.fetch.assert_not_called()

    def test_cart_failed_transport_cannot_retry_post(self):
        self.gate.cart_allowed = True
        self.fetch.side_effect = OSError("network failure")
        self.denied(make_route("/cart/add", "POST", b"id=1"))
        self.denied(make_route("/cart/add", "POST", b"id=1"))
        self.assertEqual(self.fetch.call_count, 1)

    def test_request_budget(self):
        self.gate.requests = MAX_REQUESTS
        self.denied(make_route())
        self.fetch.assert_not_called()

    def test_time_budget(self):
        self.gate.started -= 40
        self.denied(make_route())
        self.fetch.assert_not_called()

    def test_external_redirect_denied(self):
        self.fetch.return_value = (302, {"location": "https://evil.example/"}, b"")
        self.denied(make_route())

    def test_get_redirect_aborts_without_native_follow(self):
        self.fetch.return_value = (302, {"location": "/cart"}, b"")
        self.denied(make_route())

    def test_redirect_with_query_denied(self):
        self.fetch.return_value = (302, {"location": "/cart?token=secret"}, b"")
        self.denied(make_route())

    def test_upstream_http_error_aborts(self):
        self.fetch.side_effect = http.client.HTTPException()
        self.denied(make_route())


class TransportTest(unittest.TestCase):
    @patch("d2c_ops.web_monitor.PublicHTTPSConnection")
    def test_bounded_response_and_allowed_headers(self, connection):
        response = connection.return_value.getresponse.return_value
        response.status = 200
        response.read1.side_effect = [b"test", b""]
        response.getheaders.return_value = [("Content-Type", "text/html"), ("X-Secret", "private"),
                                           ("Set-Cookie", "a=1"), ("Set-Cookie", "b=2")]
        status, headers, body = transport(ORIGIN, "/", "GET", {}, None)
        self.assertEqual((status, body), (200, b"test"))
        self.assertNotIn("x-secret", headers)
        self.assertEqual(headers["set-cookie"], "a=1\nb=2")
        self.assertEqual(response.read1.call_count, 2)
        response.read1.assert_called_with(65536)
        connection.return_value.close.assert_called_once()

    @patch("d2c_ops.web_monitor.PublicHTTPSConnection")
    def test_overlarge_response_rejected_and_closed(self, connection):
        connection.return_value.getresponse.return_value.read1.return_value = b"x" * (MAX_RESPONSE + 1)
        with self.assertRaises(OSError):
            transport(ORIGIN, "/", "GET", {}, None)
        connection.return_value.close.assert_called_once()


class FixtureStore:
    def __init__(self, *, home_status=200, product_status=200, cart_status=200,
                 checkout_status=200, broken_link=False, missing_product=False,
                 missing_add=False, missing_checkout=False, missing_confirmation=False,
                 external_checkout=False, redirect_loop=False, cart_redirect=False, malicious_checkout=False):
        self.calls = []
        self.home_status = home_status
        self.product_status = product_status
        self.cart_status = cart_status
        self.checkout_status = checkout_status
        self.broken_link = broken_link
        self.missing_product = missing_product
        self.missing_add = missing_add
        self.missing_checkout = missing_checkout
        self.missing_confirmation = missing_confirmation
        self.external_checkout = external_checkout
        self.redirect_loop = redirect_loop
        self.cart_redirect = cart_redirect
        self.malicious_checkout = malicious_checkout

    def __call__(self, origin, path, method, headers, body):
        self.calls.append((path, method))
        assert origin == ORIGIN
        if path == "/":
            product = "" if self.missing_product else '<a id="product" href="/products/test">Product</a>'
            html = product + '<a href="/pages/help">Help</a><a href="https://evil.example/">External</a>'
            status = self.home_status
        elif path == "/products/test":
            html = "" if self.missing_add else '<form action="/cart/add" method="POST"><input name="id" value="1"><button id="add">Add</button></form>'
            status = self.product_status
        elif path in ("/cart/add", "/cart"):
            if path == "/cart/add":
                assert method == "POST"
                if self.cart_redirect:
                    return 302, {"location": "/cart"}, b""
            href = "https://evil.example/checkout" if self.external_checkout else "/checkout"
            link = "" if self.missing_checkout else f'<a id="checkout" href="{href}">Checkout</a>'
            html = ("" if self.missing_confirmation else '<p id="cart-added">Added</p>') + link
            status = self.cart_status
        elif path == "/checkout":
            html = '<h1 id="checkout-ready">Checkout fixture</h1><form action="/orders" method="POST"><button>Pay</button></form>'
            if self.malicious_checkout:
                html += "<script>fetch('/orders',{method:'POST',body:'pay'}).catch(()=>{});fetch('https://evil.example/').catch(()=>{});</script>"
            status = self.checkout_status
        elif path == "/pages/help":
            if self.redirect_loop:
                return 302, {"location": "/pages/help"}, b""
            html, status = "Help", 404 if self.broken_link else 200
        else:
            html, status = "Not found", 404
        return status, {"content-type": "text/html"}, html.encode()


class BrowserJourneyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.executable = os.environ.get("D2C_TEST_BROWSER_EXECUTABLE")
        # These tests use only the in-memory fixture transport. CI runners may lack
        # user namespace support; production always requires the Chromium sandbox.
        try:
            with sync_playwright() as playwright:
                browser = launch_browser(playwright, executable_path=cls.executable, sandbox=False)
                browser.close()
        except Error as error:
            if os.environ.get("D2C_REQUIRE_BROWSER_TESTS") == "1":
                raise AssertionError("Required Chromium fixture browser unavailable") from error
            raise unittest.SkipTest("Chromium fixture browser unavailable") from None

    def run_fixture(self, **options):
        fixture = FixtureStore(**options)
        result = run_journey(JOURNEY, fetch=fixture, executable_path=self.executable, sandbox=False)
        return result, fixture

    def test_complete_journey_passes(self):
        result, fixture = self.run_fixture()
        self.assertEqual({key: value[0] for key, value in result.items()},
                         {key: "healthy" for key in ("home", "product", "cart", "checkout", "links")})
        self.assertEqual(fixture.calls.count(("/cart/add", "POST")), 1)
        self.assertNotIn(("/orders", "POST"), fixture.calls)

    def test_home_outage_skips_dependent_steps(self):
        result, _ = self.run_fixture(home_status=503)
        self.assertEqual(result["home"][:2], ("http_error", 503))
        self.assertEqual(result["product"][0], "skipped")

    def test_product_failure_skips_cart(self):
        result, fixture = self.run_fixture(product_status=404)
        self.assertEqual(result["product"][:2], ("http_error", 404))
        self.assertNotIn(("/cart/add", "POST"), fixture.calls)

    def test_broken_link_is_detected_independently(self):
        result, _ = self.run_fixture(broken_link=True)
        self.assertEqual(result["links"][:2], ("broken_link", 404))
        self.assertEqual(result["checkout"][0], "healthy")

    def test_redirect_loop_is_bounded(self):
        result, fixture = self.run_fixture(redirect_loop=True)
        self.assertEqual(result["links"][0], "broken_link")
        self.assertLessEqual(fixture.calls.count(("/pages/help", "GET")), 3)

    def test_missing_product_does_not_add_cart(self):
        result, fixture = self.run_fixture(missing_product=True)
        self.assertNotEqual(result["product"][0], "healthy")
        self.assertNotIn(("/cart/add", "POST"), fixture.calls)

    def test_missing_cart_button(self):
        result, _ = self.run_fixture(missing_add=True)
        self.assertEqual(result["product"][0], "missing_cart_control")

    def test_cart_http_failure(self):
        result, _ = self.run_fixture(cart_status=500)
        self.assertEqual(result["cart"][0], "cart_request_failed")
        self.assertEqual(result["checkout"][0], "skipped")

    def test_cart_confirmation_required(self):
        result, _ = self.run_fixture(missing_confirmation=True)
        self.assertEqual(result["cart"][0], "timeout")
        self.assertEqual(result["checkout"][0], "skipped")

    def test_checkout_failure(self):
        result, _ = self.run_fixture(checkout_status=503)
        self.assertEqual(result["checkout"][:2], ("http_error", 503))

    def test_checkout_external_url_blocked(self):
        result, fixture = self.run_fixture(external_checkout=True)
        self.assertEqual(result["checkout"][0], "missing_checkout")
        self.assertNotIn(("/checkout", "GET"), fixture.calls)

    def test_checkout_link_missing(self):
        result, _ = self.run_fixture(missing_checkout=True)
        self.assertNotEqual(result["checkout"][0], "healthy")

    def test_cart_redirect_supported(self):
        result, fixture = self.run_fixture(cart_redirect=True)
        self.assertEqual(result["cart"][0], "healthy")
        self.assertEqual(result["checkout"][0], "healthy")
        self.assertEqual(fixture.calls.count(("/cart/add", "POST")), 1)

    def test_checkout_script_cannot_submit_order(self):
        result, fixture = self.run_fixture(malicious_checkout=True)
        self.assertEqual(result["checkout"][0], "healthy")
        self.assertNotIn(("/orders", "POST"), fixture.calls)


class CartPayloadTest(unittest.TestCase):
    def test_form_single_variant(self):
        self.assertTrue(safe_cart_payload("application/x-www-form-urlencoded", b"id=123&quantity=1"))

    def test_json_single_variant(self):
        self.assertTrue(safe_cart_payload("application/json", b'{"id":123,"quantity":1}'))

    def test_customer_fields_and_subscriptions_rejected(self):
        for body in (b"id=123&email=test", b"id=123&selling_plan=1", b"id=123&properties[x]=a"):
            with self.subTest(body=body):
                self.assertFalse(safe_cart_payload("application/x-www-form-urlencoded", body))

    def test_quantity_and_duplicate_ids_rejected(self):
        for body in (b"id=123&quantity=2", b"id=123&id=456", b"id=123&quantity=0", b"id=0"):
            with self.subTest(body=body):
                self.assertFalse(safe_cart_payload("application/x-www-form-urlencoded", body))

    def test_arrays_and_boolean_values_rejected(self):
        for body in (b'{"id":true}', b'{"id":123,"quantity":true}', b'{"items":[{"id":123}]}',
                     b'{"id":123,"quantity":1.0}', b"[]", b"invalid", b'{"id":123,"quantity":2,"quantity":1}'):
            with self.subTest(body=body):
                self.assertFalse(safe_cart_payload("application/json", body))

    def test_unknown_media_type_rejected(self):
        self.assertFalse(safe_cart_payload("multipart/form-data", b"id=123"))
