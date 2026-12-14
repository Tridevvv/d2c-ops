from hashlib import sha256
import json
from typing import Literal, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

Scenario = Literal["outage", "order_issue", "missing_signal", "fulfilled"]
Decision = Literal["approve", "reject"]


class Finding(TypedDict):
    agent: str
    code: str
    summary: str


class Proposal(TypedDict):
    operation: Literal["create_simulated_ticket"]
    order_ref: str
    category: str
    digest: str
    incident_ref: NotRequired[str]


class ShopifyEvidence(TypedDict):
    shop: str
    order_id: str
    via: Literal["admin_graphql", "signed_webhook"]
    status: str
    fulfillment_id: NotRequired[str]


class FulfillmentState(TypedDict, total=False):
    order_ref: str
    scenario: Scenario
    incident_ref: str | None
    source: ShopifyEvidence | None
    supervisor: Finding
    shopify: Finding
    backend: Finding
    order_management: Finding
    proposal: Proposal
    decision: Decision


def supervisor(state: FulfillmentState) -> dict:
    source = state.get("source")
    if source:
        return {"supervisor": {
            "agent": "Supervisor", "code": "triage",
            "summary": f"Routed Shopify order {source['order_id']} for fulfillment review.",
        }}
    scope = f" for incident {state['incident_ref']}" if state.get("incident_ref") else ""
    return {"supervisor": {
        "agent": "Supervisor", "code": "triage",
        "summary": f"Requested order {state['order_ref']} and fulfillment service evidence{scope}.",
    }}


def shopify(state: FulfillmentState) -> dict:
    source = state.get("source")
    if source:
        via = "Admin GraphQL" if source["via"] == "admin_graphql" else "Signed Shopify webhook"
        return {"shopify": {
            "agent": "Shopify",
            "code": "fulfilled" if state["scenario"] == "fulfilled" else "shopify_status",
            "summary": f"{via} reported {source['status']} for Shopify order {source['order_id']}.",
        }}
    fulfilled = state["scenario"] == "fulfilled"
    return {"shopify": {
        "agent": "Shopify",
        "code": "fulfilled" if fulfilled else "fulfillment_failed",
        "summary": ("The simulator confirms this order is fulfilled." if fulfilled
                    else f"The simulator confirms fulfillment failed for {state['order_ref']}."),
    }}


def backend(state: FulfillmentState) -> dict:
    if state.get("source"):
        return {"backend": {
            "agent": "Backend Monitoring", "code": "unavailable",
            "summary": "Fulfillment-service telemetry is unavailable for this development store.",
        }}
    scenario = state["scenario"]
    health = {
        "outage": ("degraded", "The simulated fulfillment service reports elevated failures."),
        "missing_signal": ("unavailable", "No fulfillment service health signal is available."),
    }
    code, summary = health.get(scenario, ("healthy", "The simulated fulfillment service is healthy."))
    return {"backend": {"agent": "Backend Monitoring", "code": code, "summary": summary}}


def order_management(state: FulfillmentState) -> dict:
    shop_code = state["shopify"]["code"]
    health_code = state["backend"]["code"]
    category, summary = {
        "degraded": ("service_outage", "Route the fulfillment failure to incident response."),
        "healthy": ("order_issue", "Route the order-specific failure to fulfillment operations."),
        "unavailable": ("manual_review", "Service evidence is missing. Investigate before creating a ticket."),
    }[health_code]
    if shop_code == "fulfilled":
        category, summary = "no_action", "The order has already been fulfilled."
    elif state.get("source"):
        summary = "Review the Shopify evidence manually. Service telemetry is unavailable to confirm an outage."
    incident_ref = state.get("incident_ref")
    if incident_ref:
        summary = "Escalate this service incident as one ticket for its affected orders."
    updates = {"order_management": {"agent": "Order Management", "code": category, "summary": summary}}
    if category in {"order_issue", "service_outage"}:
        parameters = {
            "operation": "create_simulated_ticket",
            "order_ref": state["order_ref"],
            "category": category,
        }
        if incident_ref:
            parameters["incident_ref"] = incident_ref
        canonical = json.dumps(parameters, sort_keys=True, separators=(",", ":"))
        updates["proposal"] = {**parameters, "digest": sha256(canonical.encode()).hexdigest()}
    return updates


def review_route(state: FulfillmentState) -> Literal["review", "__end__"]:
    return "review" if "proposal" in state else END


def review(state: FulfillmentState) -> dict:
    proposal = state["proposal"]
    response = interrupt(proposal)
    if response["digest"] != proposal["digest"] or response["decision"] not in {"approve", "reject"}:
        raise ValueError("Decision does not match the pending proposal.")
    return {"decision": response["decision"]}


def compile_workflow(checkpointer):
    graph = StateGraph(FulfillmentState)
    graph.add_node("supervisor", supervisor)
    graph.add_node("shopify", shopify)
    graph.add_node("backend", backend)
    graph.add_node("order_management", order_management)
    graph.add_node("review", review)
    graph.add_edge(START, "supervisor")
    graph.add_edge("supervisor", "shopify")
    graph.add_edge("supervisor", "backend")
    graph.add_edge(["shopify", "backend"], "order_management")
    graph.add_conditional_edges("order_management", review_route)
    graph.add_edge("review", END)
    return graph.compile(checkpointer=checkpointer)
