import re
import time
from typing import TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph

from .schemas import Confirmation
from .security import APIError, Principal

ORDER = re.compile(r"\bORD-\d{1,16}\b", re.I)
PRODUCT = re.compile(r"\bproduct\s+#?(\d{1,10})\b", re.I)
TICKET = re.compile(r"\bTKT-[0-9a-f]{1,32}\b", re.I)
EXPLICIT_ACTIONS = (
    ("refunds", r"^(?:please\s+)?(?:i (?:want|would like) (?:a refund|to request a refund)|refund (?:my|the|order|ord-)|request a refund)"),
    ("returns", r"^(?:please\s+)?(?:i (?:want|would like) to return|start (?:a|my) return|return (?:my|the|order|ord-))"),
    ("cancellation", r"^(?:please\s+)?(?:i (?:want|would like) to cancel|cancel (?:my|the|order|ord-))"),
)
POLICIES = {
    "check_refunds": ["REF-001"], "check_returns": ["RET-001"], "check_cancellation": ["ORD-001"],
    "get_refunds": ["REF-007"], "wrong_item": ["DMG-001"],
}
ACTIONS = {"refunds": "refund", "returns": "return", "cancellation": "cancellation", "ticket": "support ticket"}


class Flow(TypedDict, total=False):
    actor: Principal
    message: str
    recent: list[dict]
    run_id: str
    request_id: str
    intent: str
    order_number: str | None
    reference: str | None
    action: str | None
    articles: list
    result: object
    answer: str
    confirmation: Confirmation | None


def plan(message, recent):
    query = message.lower()
    orders = list(dict.fromkeys(match.upper() for match in ORDER.findall(message)))
    order = orders[0] if len(orders) == 1 else None
    if len(orders) > 1:
        return "clarify", None, None, None
    if not order and recent and not re.search(r"\b(?:latest|most recent|another|different)\b", query):
        order = recent[0]["order_number"]

    def route(intent, action=None, reference=None):
        return intent, order, action, reference

    if match := PRODUCT.search(message):
        return route("get_product", reference=match[1])
    if re.search(r"\b(?:what products|product catalog|what do you sell)\b", query):
        return route("list_products")
    if match := TICKET.search(message):
        return route("get_ticket", reference=match[0])
    if re.search(r"\b(?:my account|my profile|my loyalty tier)\b", query) and "order" not in query:
        return route("get_customer")
    if re.search(r"\b(?:my|saved) address(?:es)?\b", query) and "order" not in query:
        return route("get_addresses")
    if re.search(r"\b(?:wrong item|wrong product|missing item|broken item|damaged item|defective item)\b", query):
        return route("wrong_item", "ticket")
    for action, pattern in EXPLICIT_ACTIONS:
        if re.match(pattern, query) and "?" not in query and not re.search(r"\b(?:not|don't|never|if)\b", query):
            return route(f"check_{action}", action)
    if re.search(r"\b(?:refund|return|cancellation|shipping|delivery) policy\b|"
                 r"\b(?:return window|refund window|how long (?:do i have|does a refund take))\b", query):
        return route("knowledge")
    if "refund" in query:
        if re.search(r"\b(?:rejected|denied|status|where|received|processed|pending)\b", query):
            return route("get_refunds")
        return route("check_refunds")
    if re.search(r"\b(?:return|returns)\b", query):
        return route("get_returns" if "status" in query else "check_returns")
    if "cancel" in query:
        return route("check_cancellation")
    if "invoice" in query or "receipt" in query:
        return route("get_invoice")
    if "payment" in query or "charged" in query:
        return route("get_payment")
    if "order" in query or re.search(r"\b(?:shipment|tracking|package)\b", query):
        if re.search(r"\b(?:estimate|arrive|arrival|expected)\b", query):
            return route("get_delivery")
        if re.search(r"\b(?:track|tracking|where|shipment|package)\b", query):
            return route("get_tracking")
        if "item" in query:
            return route("get_items")
        if "history" in query or "timeline" in query:
            return route("get_history")
        if "status" in query:
            return route("get_status")
        return route("get_order")
    return route("knowledge")


class SupportAgent:
    def __init__(self, tools, knowledge, state):
        self.tools = tools
        self.knowledge = knowledge
        self.state = state
        graph = StateGraph(Flow)
        graph.add_node("plan", self.plan_node)
        graph.add_node("knowledge", self.knowledge_node)
        graph.add_node("commerce", self.commerce_node)
        graph.add_node("answer", self.answer_node)
        graph.add_edge(START, "plan")
        graph.add_conditional_edges("plan", self.first_node,
                                    {"knowledge": "knowledge", "commerce": "commerce", "answer": "answer"})
        graph.add_conditional_edges("knowledge", lambda flow: "answer" if flow["intent"] == "knowledge" else "commerce",
                                    {"answer": "answer", "commerce": "commerce"})
        graph.add_edge("commerce", "answer")
        graph.add_edge("answer", END)
        self.graph = graph.compile()

    @staticmethod
    def first_node(flow):
        intent = flow["intent"]
        if intent == "clarify":
            return "answer"
        return "knowledge" if intent == "knowledge" or intent in POLICIES else "commerce"

    async def plan_node(self, flow):
        intent, order, action, reference = plan(flow["message"], flow["recent"])
        await self.state.event(flow["run_id"], "decision", intent)
        return {"intent": intent, "order_number": order, "action": action, "reference": reference}

    async def knowledge_node(self, flow):
        articles = self.knowledge.search(flow["message"], POLICIES.get(flow["intent"], ()))
        await self.state.event(flow["run_id"], "retrieval", "knowledge_search",
                               "ok" if articles else "no_match", policy_ids=[a.citation.policy_id for a in articles])
        return {"articles": articles}

    async def invoke(self, flow, name, identifier=None, **kwargs):
        started = time.monotonic()
        status = "error"
        try:
            result = await self.tools.invoke(name, flow["actor"], flow["request_id"], identifier, **kwargs)
            status = "ok"
            return result
        finally:
            await self.state.event(flow["run_id"], "tool", name, status,
                                   round((time.monotonic() - started) * 1000))

    async def commerce_node(self, flow):
        intent, order = flow["intent"], flow["order_number"]
        try:
            if intent in {"get_customer", "get_addresses"}:
                return {"result": await self.invoke(flow, intent), "order_number": None}
            if intent == "list_products":
                result = await self.invoke(flow, intent, params={"limit": 5})
                return {"result": result, "order_number": None}
            if flow["reference"]:
                return {"result": await self.invoke(flow, intent, flow["reference"]), "order_number": None}
            if not order:
                orders = await self.invoke(flow, "get_customer_orders", params={"limit": 2})
                if not orders:
                    return {"answer": "I couldn't find an order on your account."}
                if len(orders) > 1 and not re.search(r"\b(?:latest|most recent)\b", flow["message"], re.I):
                    choices = " or ".join(item.order_number for item in orders)
                    return {"answer": f"Which order do you mean? Your two latest are {choices}."}
                order = orders[0].order_number

            if intent.startswith("check_") or intent == "wrong_item":
                await self.invoke(flow, "get_order", order)
            result = await self.invoke(flow, "get_items" if intent == "wrong_item" else intent, order)
            if intent.startswith("check_"):
                await self.state.event(flow["run_id"], "validation", intent,
                                       "eligible" if result.eligible else "ineligible", policy_ids=result.policy_ids)
                articles = self.knowledge.search("", result.policy_ids)
                return {"result": result, "order_number": order, "articles": articles}
            return {"result": result, "order_number": order}
        except APIError as error:
            if error.status != 404:
                raise
            return {"answer": "I couldn't find that resource on your account.", "order_number": None}

    async def answer_node(self, flow):
        if flow.get("answer"):
            return {}
        intent = flow["intent"]
        order = flow.get("order_number")
        result = flow.get("result")
        articles = flow.get("articles", [])
        action = flow.get("action")
        confirmation = None
        if intent == "clarify":
            answer = "Which one of those orders should I check first?"
        elif intent == "knowledge":
            answer = "\n\n".join(article.summary for article in articles) or (
                "I couldn't find a matching policy. What product or support topic would you like help with?"
            )
        elif intent.startswith("check_"):
            answer = f"For {order}, " + " ".join(result.reasons)
            if result.deadline:
                answer += f" The policy deadline is {result.deadline}."
            if result.requires_review:
                answer += " A support specialist will need to review the details."
            if not result.eligible:
                action = None
        elif intent == "get_tracking":
            details = [f"{item.carrier or 'Shipment'}: {item.status.replace('_', ' ')}"
                       + (f", tracking {item.tracking_number}" if item.tracking_number else "")
                       + (f", estimated {item.estimated_delivery_date}" if item.estimated_delivery_date else "")
                       for item in result]
            answer = f"{order}: " + ("; ".join(details) or "No shipment tracking is available yet.")
        elif intent == "get_delivery":
            estimates = [item.estimated_delivery_date for item in result.shipments if item.estimated_delivery_date]
            answer = f"{order}: estimated delivery " + (
                ", ".join(estimates) if estimates else result.promised_delivery_date or "is not available yet"
            ) + "."
        elif intent in {"get_order", "get_status", "get_invoice"}:
            answer = f"{order} is {result.status.replace('_', ' ')}."
            if intent in {"get_order", "get_invoice"}:
                answer += f" Total: {money(result.currency, result.grand_total_cents)}."
            if intent == "get_invoice":
                answer += " Items: " + ", ".join(f"{item.quantity} × {item.title}" for item in result.items) + "."
        elif intent == "get_product":
            answer = f"{result.title} costs {money(result.currency, result.price_cents)}."
            if result.description:
                answer += " " + result.description
        elif intent == "get_customer":
            answer = f"Your account is {result.status.replace('_', ' ')}. Your loyalty tier is {result.loyalty_tier}."
        elif intent == "get_addresses":
            answer = "Your saved addresses are " + "; ".join(
                f"{item.line1}, {item.city}, {item.state} {item.postal_code}" for item in result
            ) + "." if result else "Your account has no saved addresses."
        elif intent == "get_history":
            changes = "; ".join(f"{item.status.replace('_', ' ')} on {item.changed_at[:10]}" for item in result)
            answer = f"{order}: " + (changes or "No status changes are on record.")
        elif intent == "list_products":
            answer = "A few products in the catalog are " + ", ".join(
                f"{item.title} (product {item.product_id})" for item in result
            ) + "." if result else "The catalog has no active products."
        elif intent == "get_ticket":
            answer = f"Ticket {result.ticket_id} is {result.status.replace('_', ' ')}."
        elif intent == "get_payment":
            answer = f"{order}: " + ("; ".join(
                f"{item.txn_type} {item.status} ({money(item.currency, item.amount_cents)})" for item in result
            ) or "No payment events are recorded.")
        elif intent == "get_refunds":
            answer = f"{order}: " + ("; ".join(
                f"Refund {item.refund_id} is {item.status.replace('_', ' ')} via {item.method}" for item in result
            ) or "No refund record was found.")
            if articles:
                answer += " " + articles[0].summary
        elif intent == "get_returns":
            answer = f"{order}: " + ("; ".join(
                f"Return {item.rma_number} is {item.status.replace('_', ' ')}" for item in result
            ) or "No return record was found.")
        else:
            answer = f"{order} items: " + (", ".join(
                f"{item.quantity} × {item.title}" for item in result
            ) or "No items are recorded.")
            if intent == "wrong_item":
                answer += " Support can help verify which item you received and review the available remedies."
        if action:
            confirmation = Confirmation(confirmation_id=uuid4().hex, action=action, order_number=order,
                                        expires_at=int(time.time()) + 600)
            answer += f" Would you like to confirm a {ACTIONS[action]} request for {order}?"
        return {"answer": answer, "confirmation": confirmation}


def money(currency, cents):
    return f"{currency} {cents // 100}.{cents % 100:02d}"
