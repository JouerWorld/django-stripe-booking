"""決済サービスとの境目。

呼び出す側は、Stripe のテスト環境でも模擬画面でも同じ手順で動く。
"""

import secrets
from dataclasses import dataclass

import stripe
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.urls import reverse

from .checks import key_problem
from .models import DemoCheckout

REFUND_FAILED = ("failed", "canceled")
# templates/payments/_test_card.html と同じ内容を、Stripe の画面にも出す
TEST_CARD_NOTE = (
    "これは見本です。本物のカードは使わないでください。カード番号は 4242 4242 4242 4242、"
    "有効期限は先の年月（12 / 34 など）、セキュリティコードは好きな3桁、名前は何でもかまいません。"
)


@dataclass(frozen=True)
class Session:
    id: str
    url: str
    status: str  # open / complete / expired
    paid: bool
    refunded: bool  # 全額が返金済みか。支払いの状態は、返金しても「支払い済み」のまま変わらない
    amount: int
    currency: str
    payment_intent: str


class RefundRefused(Exception):
    """決済サービスが、返金しなかったとはっきり答えた。通信の失敗では使わない。"""


class StripeGateway:
    def __init__(self):
        # 既定の80秒では、Stripe が遅いときに画面が止まったままになる
        options = {"max_network_retries": 1, "http_client": stripe.RequestsClient(timeout=8)}
        if settings.STRIPE_API_BASE:
            options["base_addresses"] = {"api": settings.STRIPE_API_BASE}
        self.api = stripe.StripeClient(settings.STRIPE_SECRET_KEY, **options).v1
        self.webhook_secret = settings.STRIPE_WEBHOOK_SECRET

    def create(self, booking, success_url, cancel_url):
        session = self.api.checkout.sessions.create(
            {
                "mode": "payment",
                # 席を押さえている間に結果が決まる支払い方法に限る
                "allowed_payment_method_types": ["card"],
                "line_items": [
                    {
                        "quantity": 1,
                        "price_data": {
                            "currency": "jpy",
                            "unit_amount": booking.price,
                            "product_data": {"name": booking.service_name},
                        },
                    }
                ],
                "customer_email": booking.user.email,
                "client_reference_id": str(booking.public_id),
                "metadata": {"booking": booking.number},
                "payment_intent_data": {
                    "metadata": {"booking": booking.number, "id": str(booking.public_id)}
                },
                "expires_at": int(booking.hold_until.timestamp()),
                "locale": "ja",
                "branding_settings": {
                    "display_name": f"{settings.SHOP_NAME}（見本）",
                    "button_color": "#6d1b28",
                },
                "custom_text": {"submit": {"message": TEST_CARD_NOTE}},
                "wallet_options": {"link": {"display": "never"}},
                "success_url": success_url + "?session_id={CHECKOUT_SESSION_ID}",
                "cancel_url": cancel_url,
            },
            {"idempotency_key": f"checkout-{booking.public_id}"},
        )
        return self._session(session)

    def retrieve(self, session_id):
        return self._session(self.api.checkout.sessions.retrieve(session_id))

    def expire(self, session_id):
        return self._session(self.api.checkout.sessions.expire(session_id))

    def refund(self, payment):
        try:
            refund = self.api.refunds.create(
                {"payment_intent": payment.payment_intent},
                # 結果が分からないやり直しでは同じキーを使い、二重に返金しない。
                # 失敗と分かった回数だけキーを変え、新しい返金として出し直す
                {"idempotency_key": f"refund-{payment.booking.public_id}-{payment.failed_refunds}"},
            )
            # 同じキーのやり直しには、最初の結果がそのまま返る。そのあとで失敗していないかを聞き直す
            refund = self.api.refunds.retrieve(refund.id)
        except stripe.InvalidRequestError as error:
            if error.code == "charge_already_refunded":
                return
            raise RefundRefused(error.code or "invalid_request") from error
        if refund.status in REFUND_FAILED:
            raise RefundRefused(refund.status)

    def _session(self, s):
        paid = s.payment_status == "paid"
        intent = getattr(s.payment_intent, "id", s.payment_intent) or ""
        return Session(
            id=s.id,
            url=s.url or "",
            status=s.status,
            paid=paid,
            refunded=bool(paid and intent) and self._refunded_amount(intent) >= s.amount_total,
            amount=s.amount_total,
            currency=s.currency,
            payment_intent=intent,
        )

    def _refunded_amount(self, intent):
        rows = self.api.refunds.list({"payment_intent": intent, "limit": 100}).data
        return sum(r.amount for r in rows if r.status not in REFUND_FAILED)


class DemoGateway:
    webhook_secret = f"whsec_demo_{settings.SECRET_KEY}"

    def create(self, booking, success_url, cancel_url):
        row = DemoCheckout.objects.create(
            session_id=f"demo_{secrets.token_urlsafe(24)}",
            booking=booking,
            amount=booking.price,
            success_url=success_url,
            cancel_url=cancel_url,
        )
        return self._session(row)

    def retrieve(self, session_id):
        return self._session(DemoCheckout.objects.get(session_id=session_id))

    def expire(self, session_id):
        DemoCheckout.objects.filter(session_id=session_id, status="open").update(status="expired")
        return self.retrieve(session_id)

    def refund(self, payment):
        DemoCheckout.objects.filter(session_id=payment.session_id).update(refunded=True)

    @staticmethod
    def _session(row):
        return Session(
            id=row.session_id,
            url=reverse("demo_checkout", args=[row.session_id]),
            status=row.status,
            paid=row.status == "complete",
            refunded=row.refunded,
            amount=row.amount,
            currency="jpy",
            payment_intent=f"pi_{row.session_id}",
        )


def get_gateway():
    if problem := key_problem():
        raise ImproperlyConfigured(problem)
    return StripeGateway() if settings.STRIPE_SECRET_KEY else DemoGateway()


def gateway_for(payment):
    """支払いを始めたときと同じ相手を選ぶ。

    模擬の支払いや見本のデータが残ったまま Stripe の鍵を設定しても、Stripe には問い合わせない。
    """
    if payment.session_id.startswith(("demo_", "seed_")):
        return DemoGateway()
    return get_gateway()
