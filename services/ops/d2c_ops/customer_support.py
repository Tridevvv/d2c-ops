"""Draft customer replies using only recorded fulfillment evidence."""

import os
import re

import httpx

from .storage import Conflict


class DraftUnavailable(Exception):
    pass


def classify_inquiry(message: str) -> str:
    """Route only clearly identified order-status requests to drafting."""
    if not message.strip():
        return "order_status"
    categories = (
        ("refund_return", r"\b(refund|return|exchange|money back)\w*\b"),
        ("cancellation", r"\b(cancel|cancellation)\w*\b"),
        ("delivery_problem", r"\b(damaged|broken|missing|lost|wrong|stolen|never arrived|not received|not delivered)\b"),
        ("order_status", r"\b(status|tracking|track|shipped|shipping|where is|when will|dispatch|fulfill)\w*\b"),
    )
    for category, pattern in categories:
        if re.search(pattern, message, re.IGNORECASE):
            return category
    return "other"


def draft_reply(case: dict) -> tuple[str, str]:
    source = case["source"]
    if not source or case["status"] == "processing":
        raise Conflict("Recorded Shopify evidence is required for a customer reply.")

    # Map raw evidence to a small, non-identifying set of verified facts.
    status = source["status"]
    if source["via"] == "admin_graphql":
        fact = {
            "FULFILLED": "Your order has been marked fulfilled.",
            "UNFULFILLED": "Your order has not yet been marked fulfilled.",
            "PARTIALLY_FULFILLED": "Your order has been partially fulfilled.",
        }.get(status, "We need to confirm your order's current fulfillment status.")
    else:
        fact = "A fulfillment issue has been reported for your order."
    fallback = (
        f"Hello, thank you for checking in. {fact} "
        "We appreciate your patience while our team reviews the available details."
    )

    provider = os.environ.get("D2C_SUPPORT_PROVIDER", "openai").lower()
    providers = {
        "openai": ("https://api.openai.com/v1/chat/completions", "D2C_SUPPORT_OPENAI_API_KEY"),
        "groq": ("https://api.groq.com/openai/v1/chat/completions", "D2C_SUPPORT_GROQ_API_KEY"),
    }
    if provider not in providers:
        raise DraftUnavailable("Choose openai or groq as the support model provider.")
    endpoint, key_variable = providers[provider]
    key = os.environ.get(key_variable)
    model = os.environ.get("D2C_SUPPORT_MODEL")
    if not key and not model:
        return fallback, "template"
    if not key or not model:
        raise DraftUnavailable("Configure both support model settings on the backend.")
    try:
        response = httpx.post(
            endpoint,
            headers={"Authorization": f"Bearer {key}"},
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": (
                        "Draft a concise, friendly customer support reply using only the supplied "
                        "fulfillment fact. Do not invent dates, tracking, refunds, shipping or "
                        "delivery claims, or promise future actions. Return only the reply."
                    )},
                    {"role": "user", "content": fact},
                ],
            },
            timeout=20,
            follow_redirects=False,
        )
        response.raise_for_status()
        reply = response.json()["choices"][0]["message"]["content"].strip()
        if not reply or len(reply) > 2000:
            raise ValueError("Invalid reply length")
    except httpx.HTTPStatusError as error:
        status = error.response.status_code
        message = {
            401: "The support model API rejected its credential.",
            403: "The support model API denied access.",
            404: "The support model is unavailable.",
            429: "The support model API quota or rate limit was reached.",
        }.get(status, "The support model API returned an error.")
        raise DraftUnavailable(f"{message} (HTTP {status})") from None
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, AttributeError):
        raise DraftUnavailable("The support model could not generate a reply. Check backend configuration.") from None
    return reply, "model"
