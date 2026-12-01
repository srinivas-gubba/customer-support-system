from datetime import date, datetime, timedelta, timezone

from .schemas import Eligibility

APPROVAL_LIMIT_CENTS = 10_000


async def eligibility(repo, order, action, *, today=None):
    today = today or datetime.now(timezone.utc).date()
    value = order["subtotal_cents"] - order["discount_cents"]
    review = value > APPROVAL_LIMIT_CENTS
    shipments = await repo.order_rows(order, "tracking")

    if action == "cancellation":
        eligible = order["status"] in {"pending", "processing"} and all(
            row["status"] == "label_created" and not row["shipped_at"] for row in shipments
        )
        return Eligibility(
            eligible=eligible, requires_review=eligible and (review or order["status"] == "processing"),
            reasons=["The order has no shipment in transit." if eligible
                     else "The order is no longer in a cancellable state."],
            policy_ids=["ORD-001"],
        )

    policies = ["REF-001", "REF-003", "RET-002"] if action == "refunds" else ["RET-001", "RET-002"]
    if action == "refunds":
        refunds = await repo.order_rows(order, "refunds")
        if refunds:
            return Eligibility(eligible=False, requires_review=True,
                               reasons=["A refund record already exists."], policy_ids=policies)
    elif await repo.order_rows(order, "returns"):
        return Eligibility(eligible=False, requires_review=True,
                           reasons=["A return record already exists. Support can review the remaining items."],
                           policy_ids=policies)

    if order["status"] != "delivered" or not shipments or any(
        row["status"] != "delivered" or not row["delivered_at"] for row in shipments
    ):
        return Eligibility(eligible=False, requires_review=True,
                           reasons=["Carrier-confirmed delivery is incomplete or unavailable."],
                           policy_ids=policies)
    delivered = max(date.fromisoformat(row["delivered_at"][:10]) for row in shipments)
    if delivered > today:
        return Eligibility(eligible=False, requires_review=True,
                           reasons=["The recorded delivery date is in the future."], policy_ids=policies)
    deadline = delivered + timedelta(days=30)
    placed = date.fromisoformat(order["placed_at"][:10])
    if placed.month >= 10:
        holiday_deadline = date(placed.year + 1, 1, 31)
        if holiday_deadline > deadline:
            deadline = holiday_deadline
            policies.append("RET-008")

    items = await repo.policy_items(order)
    returnable = [
        item for item in items if item["is_returnable"] and item["default_returnable"]
        and not item["is_final_sale"] and not item["is_perishable"] and not item["is_hazmat"]
    ]
    reasons = []
    if today > deadline:
        reasons.append("The standard or holiday window has ended.")
    if not returnable:
        reasons.append("The order has no items eligible for a standard return.")
    if reasons:
        return Eligibility(eligible=False, requires_review=True, reasons=reasons,
                           policy_ids=policies, deadline=deadline.isoformat())

    if action == "refunds":
        payments = await repo.order_rows(order, "payment")
        captured = sum(p["amount_cents"] for p in payments
                       if p["txn_type"] == "capture" and p["status"] == "settled")
        if captured <= 0:
            return Eligibility(eligible=False, requires_review=True,
                               reasons=["No settled payment capture is available."],
                               policy_ids=policies, deadline=deadline.isoformat())

    reasons.append("The delivery is within the policy window. Item condition must be verified.")
    if len(returnable) != len(items):
        reasons.append("Some items are excluded from the standard policy.")
    if review:
        reasons.append("The merchandise value exceeds the $100 automatic approval limit.")
        if action == "refunds":
            policies.append("REF-002")
    special = any(item["hygiene_restricted"] or item["requires_data_wipe"] or item["is_bulky"]
                  for item in returnable)
    return Eligibility(eligible=True, requires_review=review or special or len(returnable) != len(items),
                       reasons=reasons, policy_ids=policies, deadline=deadline.isoformat())
