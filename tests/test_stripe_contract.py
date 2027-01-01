"""Stripe の公式の模擬サーバー（stripe-mock）で、送る内容が API の仕様に合うかを確かめる。

STRIPE_MOCK_URL があるときだけ動く。例: STRIPE_MOCK_URL=http://localhost:12111 pytest
模擬サーバーは決まった見本を返すだけなので、支払いの成り行きまでは確かめられない。
"""

import os

import pytest

from booking import services as bookings
from payments.gateway import get_gateway
from payments.models import Payment

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.skipif(not os.environ.get("STRIPE_MOCK_URL"), reason="stripe-mock がない"),
]


def test_requests_match_the_api(settings, shop, user, start):
    settings.STRIPE_SECRET_KEY = "sk_test_123"
    settings.STRIPE_WEBHOOK_SECRET = "whsec_123"
    settings.STRIPE_API_BASE = os.environ["STRIPE_MOCK_URL"]
    booking = bookings.hold(user, shop, start)
    gateway = get_gateway()
    session = gateway.create(booking, "https://example.com/done/", "https://example.com/back/")
    assert session.id.startswith("cs_")
    assert gateway.retrieve(session.id).status in ("open", "complete", "expired")
    gateway.expire(session.id)
    payment = Payment(booking=booking, session_id=session.id, amount=1800, payment_intent="pi_123")
    gateway.refund(payment)
    assert gateway._refunded_amount("pi_123") >= 0
