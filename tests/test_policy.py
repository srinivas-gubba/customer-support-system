from datetime import date

import pytest

from support.agent import plan
from support.commerce import eligibility


class RulesFixture:
    async def order_rows(self, order, section):
        data = {
            "tracking": [{"status": "delivered", "delivered_at": "2026-11-01"}],
            "payment": [{"txn_type": "capture", "status": "settled", "amount_cents": 12500}],
        }
        return data.get(section, [])

    async def policy_items(self, order):
        return [{"is_returnable": 1, "default_returnable": 1, "is_final_sale": 0,
                 "is_perishable": 0, "hygiene_restricted": 0, "requires_data_wipe": 0, "is_bulky": 0,
                 "is_hazmat": 0}]


@pytest.mark.asyncio
async def test_holiday_and_approval_threshold():
    order = {"status": "delivered", "placed_at": "2026-10-31", "subtotal_cents": 12500,
             "discount_cents": 0}
    valid = await eligibility(RulesFixture(), order, "refunds", today=date(2027, 1, 31))
    assert valid.eligible and valid.requires_review
    assert valid.deadline == "2027-01-31"
    assert "RET-008" in valid.policy_ids
    expired = await eligibility(RulesFixture(), order, "refunds", today=date(2027, 2, 1))
    assert not expired.eligible


def test_refund_inquiry_and_negation_do_not_request_action():
    assert plan("Can I get a refund for ORD-100001?", [])[2] is None
    assert plan("I want a refund, but do not submit it", [])[2] is None
    assert plan("I want a refund for ORD-100001", [])[2] == "refunds"
