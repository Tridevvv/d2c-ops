"""Authenticated, anonymous QA cart journey for a Shopify-hosted staging store."""

import http.client
import json
import os
import re
from email.message import Message
from html import unescape
from html.parser import HTMLParser
from http.cookiejar import CookieJar, DefaultCookiePolicy
from time import monotonic
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import Request

from .storefront_journey import safe_path, transport

TENANT = "shopify-dev"
STEPS = ("access", "home", "catalog", "product", "cart", "checkout", "links")
MAX_REQUESTS = 24
TIME_BUDGET = 45


def load_shopify_journey():
    raw = os.environ.get("D2C_WEB_SHOPIFY_JOURNEY")
    if not raw:
        return None
    config = json.loads(raw)
    if (not isinstance(config, dict) or set(config) != {"origin", "staging", "product_handle", "variant_id"}
            or config["staging"] is not True):
        raise ValueError("Shopify QA monitoring requires an explicitly authorized staging storefront.")
    if (not isinstance(config["origin"], str)
            or not re.fullmatch(r"https://[a-z0-9][a-z0-9-]{0,62}\.myshopify\.com", config["origin"])
            or not isinstance(config["product_handle"], str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,100}", config["product_handle"])
            or not isinstance(config["variant_id"], str)
            or not re.fullmatch(r"[1-9][0-9]{0,19}", config["variant_id"])):
        raise ValueError("Invalid Shopify QA storefront configuration.")
    return config


class CookieResponse:
    def __init__(self, headers):
        self.headers = Message()
        for value in headers.get("set-cookie", "").splitlines():
            self.headers.add_header("Set-Cookie", value)

    def info(self):
        return self.headers


class StorefrontSession:
    """One fresh cookie jar; no admin session, ambient proxies or external redirects."""
    def __init__(self, origin, fetch):
        self.origin = origin
        self.fetch = fetch
        self.cookies = CookieJar(DefaultCookiePolicy(
            allowed_domains=[urlsplit(origin).hostname, "." + urlsplit(origin).hostname],
            strict_ns_domain=DefaultCookiePolicy.DomainStrict,
        ))
        self.started = monotonic()
        self.requests = 0

    def request(self, path, method="GET", fields=None):
        if self.requests >= MAX_REQUESTS or monotonic() - self.started >= TIME_BUDGET:
            raise OSError("Storefront request budget exhausted.")
        if not path.startswith("/") or path.startswith("//"):
            raise OSError("Invalid storefront path.")
        target = self.origin + path
        checked = urlsplit(target)
        if not safe_path(checked.path) or checked.fragment or any(ord(char) < 33 or ord(char) > 126 for char in path):
            raise OSError("Invalid storefront path.")
        if method != "GET" and (method != "POST" or path not in ("/password", "/cart/add.js")):
            raise OSError("Unsupported storefront action.")
        if method == "POST" and path == "/password":
            body = urlencode(fields).encode()
            content_type = "application/x-www-form-urlencoded"
        elif method == "POST":
            body = json.dumps(fields, separators=(",", ":")).encode()
            content_type = "application/json"
        else:
            body = None
            content_type = None
        headers = {"Accept-Encoding": "identity", "User-Agent": "D2C-Ops-Shopify-QA"}
        if content_type:
            headers.update({"Content-Type": content_type, "Origin": self.origin})
        request = Request(target, headers=headers)
        self.cookies.add_cookie_header(request)
        self.requests += 1
        status, response_headers, content = self.fetch(
            self.origin, path, method, dict(request.header_items()), body)
        self.cookies.extract_cookies(CookieResponse(response_headers), request)
        return status, response_headers, content


class StorefrontHTML(HTMLParser):
    def __init__(self, content):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.password_form = False
        self.feed(content.decode("utf-8", errors="replace"))

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "a" and attributes.get("href") and len(self.links) < 200:
            self.links.append(attributes["href"])
        if tag == "form" and attributes.get("action", "").split("?", 1)[0] == "/password":
            self.password_form = True
        if tag == "input" and attributes.get("name") == "form_type" and attributes.get("value") == "storefront_password":
            self.password_form = True


def storefront_path(origin, location, *, checkout=False):
    try:
        parsed = urlsplit(urljoin(origin + "/", location))
    except ValueError:
        return None
    if (parsed.scheme != "https" or parsed.netloc != urlsplit(origin).netloc
            or parsed.fragment or not safe_path(parsed.path or "/")):
        return None
    if checkout:
        if parsed.path != "/checkout" and not parsed.path.startswith("/checkouts/"):
            return None
        if len(parsed.query) > 2048 or any(ord(char) < 33 or ord(char) > 126 for char in parsed.query):
            return None
        return parsed.path + ("?" + parsed.query if parsed.query else "")
    return parsed.path or "/"


def password_required(origin, response):
    status, headers, body = response
    if 300 <= status < 400:
        return storefront_path(origin, headers.get("location", "")) == "/password"
    return status == 200 and StorefrontHTML(body).password_form


def json_object(response):
    try:
        value = json.loads(response[2])
        return value if isinstance(value, dict) else {}
    except (UnicodeError, ValueError):
        return {}


def run_shopify_journey(config, *, fetch=transport, password=None):
    """Record fixed outcomes, never credentials, cookies, URLs or response contents."""
    if password is None:
        password = os.environ.get("D2C_WEB_STOREFRONT_PASSWORD", "")
    session = StorefrontSession(config["origin"], fetch)
    origin = config["origin"]
    product_path = "/products/" + config["product_handle"]
    variant_id = config["variant_id"]
    results = {step: ("skipped", None, 0) for step in STEPS}

    def check(step, action):
        start = monotonic()
        try:
            result, status = action()
        except (OSError, http.client.HTTPException, ValueError):
            result, status = "unreachable", None
        results[step] = (result, status, round((monotonic() - start) * 1000))
        return result == "healthy"

    def access():
        nonlocal home_response
        home_response = session.request("/")
        if not password_required(origin, home_response):
            return ("healthy" if home_response[0] == 200 else "http_error"), home_response[0]
        if not password:
            return "storefront_password_required", home_response[0]
        # Password supplied only to the configured Shopify storefront's password form.
        auth = session.request("/password", "POST", {
            "form_type": "storefront_password", "utf8": "✓", "password": password,
        })
        if auth[0] >= 400:
            return "storefront_access_rejected", auth[0]
        if 300 <= auth[0] < 400:
            if storefront_path(origin, auth[1].get("location", "")) not in ("/", "/password"):
                return "storefront_access_rejected", auth[0]
        home_response = session.request("/")
        if password_required(origin, home_response) or home_response[0] != 200:
            return "storefront_access_rejected", home_response[0]
        return "healthy", home_response[0]

    home_response = None
    if not check("access", access):
        return results

    def home():
        status, _, content = home_response
        links = StorefrontHTML(content).links
        if "/collections/all" not in {storefront_path(origin, link) for link in links}:
            return "catalog_link_missing", status
        return "healthy", status

    check("home", home)

    def links():
        paths = []
        for link in StorefrontHTML(home_response[2]).links:
            path = storefront_path(origin, link)
            if path and path.startswith(("/collections/", "/pages/", "/policies/")) and path not in paths:
                paths.append(path)
            if len(paths) == 5:
                break
        if not paths:
            return "missing_links", None
        for path in paths:
            response = session.request(path)
            if response[0] != 200 or password_required(origin, response):
                return "broken_link", response[0]
        return "healthy", None

    check("links", links)

    def catalog():
        response = session.request("/collections/all")
        if response[0] != 200 or password_required(origin, response):
            return "http_error", response[0]
        paths = {storefront_path(origin, link) for link in StorefrontHTML(response[2]).links}
        return ("healthy" if product_path in paths else "missing_product"), response[0]

    if not check("catalog", catalog):
        return results

    def product():
        response = session.request(product_path)
        if response[0] != 200 or password_required(origin, response):
            return "http_error", response[0]
        details = session.request(product_path + ".js")
        if details[0] != 200:
            return "http_error", details[0]
        data = json_object(details)
        variants = data.get("variants", [])
        if not isinstance(variants, list):
            return "qa_variant_missing", details[0]
        # The explicitly configured variant must exist and be available before cart activity.
        matched = next((variant for variant in variants if isinstance(variant, dict)
                        and str(variant.get("id")) == variant_id), None)
        if (matched is None or not isinstance(data.get("title"), str)
                or "QA Only" not in data["title"]):
            return "qa_variant_missing", details[0]
        if matched.get("available") is not True:
            return "qa_variant_unavailable", details[0]
        return "healthy", details[0]

    if not check("product", product):
        return results

    def cart():
        before = session.request("/cart.js")
        data = json_object(before)
        if before[0] != 200 or data.get("item_count") != 0 or data.get("items") != []:
            return "cart_not_empty_or_unavailable", before[0]
        added = session.request("/cart/add.js", "POST", {
            "items": [{"id": int(variant_id), "quantity": 1}]
        })
        if added[0] not in (200, 201):
            return "cart_request_failed", added[0]
        after = session.request("/cart.js")
        data = json_object(after)
        items = data.get("items")
        if (after[0] != 200 or data.get("item_count") != 1 or not isinstance(items, list)
                or len(items) != 1 or not isinstance(items[0], dict)
                or str(items[0].get("variant_id")) != variant_id or items[0].get("quantity") != 1):
            return "cart_confirmation_failed", after[0]
        return "healthy", after[0]

    if not check("cart", cart):
        return results

    def checkout():
        path = "/checkout"
        for _ in range(3):
            response = session.request(path)
            status, headers, content = response
            if "isn't set up to receive orders yet" in unescape(content.decode("utf-8", errors="replace")).replace("’", "'").lower():
                return "checkout_unavailable", status
            if 300 <= status < 400:
                path = storefront_path(origin, headers.get("location", ""), checkout=True)
                if path is None:
                    return "checkout_redirect_blocked", status
                continue
            if status != 200 or password_required(origin, response):
                return "http_error", status
            # A 200 alone is insufficient evidence of checkout availability.
            text = content.decode("utf-8", errors="replace").lower()
            if "checkout" not in text or not any(marker in text for marker in ("payment", "shipping", "contact")):
                return "checkout_unverified", status
            return "healthy", status
        return "checkout_redirect_limit", status

    check("checkout", checkout)
    return results
