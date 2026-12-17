"""Bounded synthetic journeys for explicitly authorized staging storefronts."""

import http.client
from html import escape
import json
import os
import re
import ssl
from time import monotonic
from urllib.parse import parse_qs, urljoin, urlsplit

from playwright.sync_api import Error, TimeoutError, sync_playwright

STEPS = ("home", "product", "cart", "checkout", "links")
MAX_REQUESTS = 48
MAX_RESPONSE = 1024 * 1024
MAX_POST = 8192
TIME_BUDGET = 35
PATH = re.compile(r"^/[A-Za-z0-9_./~-]*$")
LINK_PREFIXES = ("/products/", "/collections/", "/pages/", "/policies/")


def safe_path(path):
    return bool(PATH.fullmatch(path)) and "//" not in path and ".." not in path.split("/")


def load_journeys(tenants):
    raw = json.loads(os.environ.get("D2C_WEB_JOURNEYS", "{}"))
    if not isinstance(raw, dict) or set(raw) - set(tenants):
        raise ValueError("Invalid staging journey tenant configuration.")
    required = {"origin", "product_link", "add_to_cart", "cart_confirmation", "checkout_link",
                "checkout_confirmation", "cart_post_path", "staging"}
    for entry in raw.values():
        if not isinstance(entry, dict) or set(entry) != required or entry["staging"] is not True:
            raise ValueError("A journey requires explicit staging authorization and all selectors.")
        if not all(isinstance(entry[key], str) and 0 < len(entry[key]) <= 200 for key in required - {"staging"}):
            raise ValueError("Invalid journey selector or origin.")
        origin = urlsplit(entry["origin"])
        if (origin.scheme != "https" or not origin.hostname or origin.netloc != origin.hostname
                or not re.fullmatch(r"[a-z0-9.-]+", origin.hostname)
                or origin.path or origin.query or origin.fragment
                or entry["origin"] != f"https://{origin.hostname}"):
            raise ValueError("Journey origin must be an exact public HTTPS origin.")
        if entry["cart_post_path"] not in ("/cart/add", "/cart/add.js"):
            raise ValueError("Only Shopify cart-add POST paths are supported.")
    return raw


def same_origin_path(origin, url):
    try:
        parsed = urlsplit(url)
        expected = urlsplit(origin)
    except ValueError:
        return None
    if (parsed.scheme != "https" or parsed.netloc != expected.netloc or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        return None
    path = parsed.path or "/"
    return path if safe_path(path) else None


def transport(origin, path, method, headers, body):
    """Use the existing validated public-IP TLS transport, with bounded response data."""
    from .web_monitor import PublicHTTPSConnection

    connection = PublicHTTPSConnection(urlsplit(origin).hostname, timeout=3, context=ssl.create_default_context())
    try:
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        content = bytearray()
        deadline = monotonic() + 4
        while True:
            if monotonic() >= deadline:
                raise OSError("Response exceeds journey time limit.")
            chunk = response.read1(min(65536, MAX_RESPONSE + 1 - len(content)))
            if not chunk:
                break
            content.extend(chunk)
            if len(content) > MAX_RESPONSE:
                raise OSError("Response exceeds journey size limit.")
        # Keep only headers needed for rendering, same-origin navigation and session cookies.
        allowed = {"content-type", "location", "set-cookie", "content-security-policy"}
        response_headers = {}
        for name, value in response.getheaders():
            name = name.lower()
            if name not in allowed:
                continue
            response_headers[name] = response_headers.get(name, "") + ("\n" if name in response_headers else "") + value
        return response.status, response_headers, bytes(content)
    finally:
        connection.close()


def unique_json_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate JSON fields.")
    return fields


def safe_cart_payload(content_type, body):
    """Allow one anonymous Shopify variant, quantity one, without customer properties."""
    if not body or len(body) > MAX_POST:
        return False
    media = content_type.split(";", 1)[0].strip().lower()
    try:
        if media == "application/x-www-form-urlencoded":
            values = parse_qs(body.decode("utf-8"), strict_parsing=True, max_num_fields=8, keep_blank_values=True)
            if any(len(items) != 1 for items in values.values()):
                return False
            fields = {key: items[0] for key, items in values.items()}
        elif media == "application/json":
            fields = json.loads(body, object_pairs_hook=unique_json_fields)
        else:
            return False
    except (ValueError, UnicodeError):
        return False
    if not isinstance(fields, dict) or set(fields) - {"id", "quantity", "form_type", "utf8", "product-id", "section-id"}:
        return False
    if fields.get("form_type", "product") != "product" or fields.get("utf8", "✓") != "✓":
        return False
    for key in ("product-id", "section-id"):
        if key in fields and (not isinstance(fields[key], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", fields[key])):
            return False
    variant = fields.get("id")
    quantity = fields.get("quantity", 1)
    if type(variant) not in (str, int) or type(quantity) not in (str, int):
        return False
    return bool(re.fullmatch(r"[1-9][0-9]{0,19}", str(variant))) and str(quantity) == "1"


class RequestGate:
    def __init__(self, journey, fetch=transport):
        self.journey = journey
        self.fetch = fetch
        self.started = monotonic()
        self.requests = 0
        self.cart_allowed = False
        self.cart_attempted = False
        self.cart_status = None

    def handle(self, route):
        request = route.request
        path = same_origin_path(self.journey["origin"], request.url)
        method = request.method
        if not path or self.requests >= MAX_REQUESTS or monotonic() - self.started >= TIME_BUDGET:
            route.abort()
            return
        # Browser POSTs are denied except one explicitly enabled synthetic cart addition.
        allowed = {"accept", "accept-language", "content-type", "cookie", "origin", "referer"}
        headers = {key: value for key, value in request.all_headers().items() if key in allowed}
        body = None
        if method == "POST":
            if (not self.cart_allowed or self.cart_attempted
                    or path != self.journey["cart_post_path"]):
                route.abort()
                return
            body = request.post_data_buffer
            if not safe_cart_payload(headers.get("content-type", ""), body):
                route.abort()
                return
            self.cart_attempted = True
        elif method not in ("GET", "HEAD"):
            route.abort()
            return
        self.requests += 1
        headers["User-Agent"] = "D2C-Ops-Staging-Journey"
        headers["Accept-Encoding"] = "identity"
        try:
            status, response_headers, content = self.fetch(
                self.journey["origin"], path, method, headers, body)
        except (OSError, http.client.HTTPException):
            route.abort()
            return
        if method == "POST":
            self.cart_status = status
        if 300 <= status < 400:
            location = response_headers.get("location", "")
            redirected_path = same_origin_path(self.journey["origin"], urljoin(request.url, location))
            if not redirected_path:
                route.abort()
                return
            if method == "POST":
                # Playwright HTTP redirect chains can bypass subsequent route handlers.
                # Convert only a cart redirect to a new, intercepted GET navigation.
                if status not in (301, 302, 303) or redirected_path != "/cart":
                    route.abort()
                    return
                content = f'<meta http-equiv="refresh" content="0;url={escape(redirected_path)}">'.encode()
                response_headers = {key: value for key, value in response_headers.items() if key == "set-cookie"}
                response_headers["content-type"] = "text/html"
                status = 200
            else:
                # Do not allow the browser to follow a native redirect outside the gate.
                route.abort()
                return
        route.fulfill(status=status, headers=response_headers, body=content)


def browser_env():
    # Keep service credentials out of child process environment.
    keys = ("PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR",
            "LOCALAPPDATA", "LD_LIBRARY_PATH", "DISPLAY", "XDG_RUNTIME_DIR", "LANG")
    return {key: os.environ[key] for key in keys if key in os.environ}


def launch_browser(playwright, *, executable_path=None, sandbox=True):
    return playwright.chromium.launch(
        headless=True, chromium_sandbox=sandbox, timeout=8000,
        executable_path=executable_path, env=browser_env(),
        proxy={"server": "http://127.0.0.1:1", "bypass": "<-loopback>"},
        args=["--disable-quic", "--host-resolver-rules=MAP * ~NOTFOUND",
              "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
    )


def run_journey(journey, *, fetch=transport, executable_path=None, sandbox=True):
    """Return fixed step labels and results; never persist DOM, URLs or cookies."""
    results = {step: ("skipped", None, 0) for step in STEPS}
    gate = RequestGate(journey, fetch)

    def check(step, action):
        started = monotonic()
        try:
            result, status = action()
        except TimeoutError:
            result, status = "timeout", None
        except Error:
            result, status = "browser_error", None
        results[step] = (result, status, round((monotonic() - started) * 1000))
        return result == "healthy"

    def navigate(page, url):
        response = page.goto(url, wait_until="domcontentloaded", timeout=4500)
        status = response.status if response else None
        return ("healthy" if status and 200 <= status < 300 else "http_error", status)

    try:
        with sync_playwright() as playwright:
            browser = launch_browser(playwright, executable_path=executable_path, sandbox=sandbox)
            try:
                context = browser.new_context(service_workers="block", accept_downloads=False)
                context.set_default_timeout(2500)
                context.route("**/*", gate.handle)
                context.route_web_socket("**/*", lambda ws: ws.close())
                page = context.new_page()
                origin = journey["origin"]

                if not check("home", lambda: navigate(page, origin + "/")):
                    return results

                def discover_links():
                    # Limit discovery to storefront content paths, strip no query tokens.
                    links = page.locator("a[href]").evaluate_all(
                        "(links) => links.slice(0, 100).map(a => a.href)")
                    paths = []
                    for url in links:
                        path = same_origin_path(origin, url)
                        if path and path.startswith(LINK_PREFIXES) and path not in paths:
                            paths.append(path)
                        if len(paths) == 5:
                            break
                    if not paths:
                        return "missing_links", None
                    for path in paths:
                        for _ in range(3):
                            if gate.requests >= MAX_REQUESTS or monotonic() - gate.started >= TIME_BUDGET:
                                return "request_budget_exhausted", None
                            gate.requests += 1
                            try:
                                status, headers, _ = fetch(origin, path, "GET", {"Accept-Encoding": "identity"}, None)
                            except (OSError, http.client.HTTPException):
                                return "broken_link", None
                            if 200 <= status < 300:
                                break
                            if not 300 <= status < 400:
                                return "broken_link", status
                            path = same_origin_path(origin, urljoin(origin + path, headers.get("location", "")))
                            if not path or not path.startswith(LINK_PREFIXES):
                                return "broken_link", status
                        else:
                            return "broken_link", status
                    return "healthy", None

                check("links", discover_links)

                def product():
                    link = page.locator(journey["product_link"]).first
                    href = link.get_attribute("href")
                    path = same_origin_path(origin, urljoin(page.url, href or ""))
                    if not path or not path.startswith("/products/"):
                        return "missing_product", None
                    result, status = navigate(page, origin + path)
                    if result == "healthy" and not page.locator(journey["add_to_cart"]).first.is_visible():
                        return "missing_cart_control", status
                    return result, status

                if not check("product", product):
                    return results

                def cart():
                    if page.locator(journey["cart_confirmation"]).first.is_visible():
                        return "cart_confirmation_already_visible", None
                    gate.cart_allowed = True
                    try:
                        page.locator(journey["add_to_cart"]).first.click()
                        page.locator(journey["cart_confirmation"]).first.wait_for(state="visible")
                    finally:
                        gate.cart_allowed = False
                    if gate.cart_status is None or not 200 <= gate.cart_status < 400:
                        return "cart_request_failed", gate.cart_status
                    return "healthy", gate.cart_status

                if not check("cart", cart):
                    return results

                def checkout():
                    # Navigate to checkout only via a same-origin explicit link; no form submissions.
                    href = page.locator(journey["checkout_link"]).first.get_attribute("href")
                    path = same_origin_path(origin, urljoin(page.url, href or ""))
                    if path != "/checkout":
                        return "missing_checkout", None
                    result, status = navigate(page, origin + path)
                    if result == "healthy":
                        page.locator(journey["checkout_confirmation"]).first.wait_for(state="visible")
                    return result, status

                check("checkout", checkout)
            finally:
                browser.close()
    except Error:
        # Missing browser, sandbox or startup failure is operational evidence, not a storefront outage.
        results["home"] = ("browser_unavailable", None, 0)
    return results
