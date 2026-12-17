"""Draft customer replies using only recorded fulfillment evidence."""

import os

import httpx

from .storage import Conflict


class DraftUnavailable(Exception):
    pass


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

    key = os.environ.get("D2C_SUPPORT_OPENAI_API_KEY")
    model = os.environ.get("D2C_SUPPORT_MODEL")
    if not key and not model:
        return fallback, "template"
    if not key or not model:
        raise DraftUnavailable("Configure both support model settings on the backend.")
    try:
        response = httpx.post(
            "https://api.openai.com/v1/chat/completions",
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
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, AttributeError):
        raise DraftUnavailable("The support model could not generate a reply. Check backend configuration.") from None
    return reply, "model"
