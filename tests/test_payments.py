import json
import threading
from datetime import timedelta
from types import SimpleNamespace

import pytest
import stripe
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.utils import timezone

from booking import services as bookings
from booking.models import Booking, Mail, SlotClaim
from payments import services as payments
from payments.checks import stripe_keys
from payments.gateway import DemoGateway, RefundRefused, StripeGateway, get_gateway
from payments.models import DemoCheckout, Payment, WebhookEvent
from payments.views import signed_event
from payments.webhook import Rejected, receive

from .helpers import completed, messages, notify_paid, pay

pytestmark = pytest.mark.django_db


def state(booking):
    booking = Booking.objects.get(pk=booking.pk)
    return booking.status, booking.payment.status


def expire_hold(booking):
    Booking.objects.filter(pk=booking.pk).update(hold_until=timezone.now() - timedelta(minutes=1))


def break_once(monkeypatch, method):
    """決済サービスとの通信を1回だけ失敗させる。"""
    original, calls = getattr(DemoGateway, method), []

    def broken(self, *args):
        calls.append(args)
        if len(calls) == 1:
            raise ConnectionError
        return original(self, *args)

    monkeypatch.setattr(DemoGateway, method, broken)
    return calls


def refund_event(event_type, booking):
    """Stripe が送る返金の通知。中身の金額や状態は使わないので載せない。"""
    checkout = DemoCheckout.objects.get(booking=booking)
    item = {"payment_intent": f"pi_{checkout.session_id}", "metadata": {}}
    if event_type == "charge.refunded":
        item["metadata"] = {"id": str(booking.public_id)}
    return signed_event(event_type, item)


def test_payment_confirms_booking(booking):
    pay(booking)
    assert notify_paid(booking) == "done"
    assert state(booking) == ("confirmed", "paid")
    assert Mail.objects.filter(booking=booking, kind="confirmed").count() == 1


def test_same_notice_twice_is_handled_once(booking):
    pay(booking)
    notice = completed(booking)
    assert [receive(*notice), receive(*notice)] == ["done", "duplicate"]
    assert WebhookEvent.objects.get().deliveries == 2
    assert Mail.objects.count() == 1
    assert messages(booking).count("予約を確定しました") == 1


def test_two_different_notices_for_one_payment(booking):
    pay(booking)
    notify_paid(booking)
    notify_paid(booking)
    assert WebhookEvent.objects.count() == 2
    assert Mail.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_simultaneous_settling_confirms_once(booking):
    pay(booking)
    errors = []

    def run():
        try:
            payments.sync(Payment.objects.get(booking=booking), "照合")
        except Exception as error:
            errors.append(error)
        finally:
            connection.close()

    threads = [threading.Thread(target=run) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert state(booking) == ("confirmed", "paid")
    assert messages(booking).count("予約を確定しました") == 1


def test_notice_that_failed_is_handled_on_redelivery(booking, monkeypatch, client):
    pay(booking)
    break_once(monkeypatch, "retrieve")
    payload, signature = completed(booking)

    def deliver():
        return client.post(
            "/webhooks/stripe/",
            payload,
            content_type="application/json",
            headers={"Stripe-Signature": signature},
        ).status_code

    assert deliver() == 500
    assert state(booking) == ("pending", "created")
    assert WebhookEvent.objects.get().status == "failed"
    assert deliver() == 200
    assert state(booking) == ("confirmed", "paid")


def test_notice_that_is_too_large_is_refused(client, db, settings):
    settings.DATA_UPLOAD_MAX_MEMORY_SIZE = 10
    response = client.post("/webhooks/stripe/", "x" * 11, content_type="application/json")
    assert response.status_code == 400


def test_notice_claiming_payment_is_checked_with_the_service(booking):
    assert notify_paid(booking) == "done"
    assert state(booking) == ("pending", "created")


def test_lost_notice_is_recovered_by_periodic_check(booking):
    pay(booking)
    Booking.objects.update(created_at=timezone.now() - timedelta(minutes=4))
    payments.reconcile()
    assert state(booking) == ("confirmed", "paid")


def test_unpaid_hold_is_released_after_deadline(booking):
    expire_hold(booking)
    payments.reconcile()
    assert state(booking) == ("expired", "closed")
    assert not SlotClaim.objects.exists()
    assert DemoCheckout.objects.get().status == "expired"


def test_paid_hold_is_kept_after_deadline(booking):
    pay(booking)
    expire_hold(booking)
    payments.reconcile()
    assert state(booking) == ("confirmed", "paid")


def test_late_payment_takes_the_seat_again_if_free(booking):
    bookings.release(booking, "expired", "期限切れ")
    pay(booking)
    notify_paid(booking)
    assert state(booking) == ("confirmed", "paid")
    assert SlotClaim.objects.filter(booking=booking).count() == 4


def test_late_payment_is_refunded_if_seat_is_gone(booking, shop, user, start):
    bookings.release(booking, "expired", "期限切れ")
    other = bookings.hold(user, shop, start)
    pay(booking)
    notify_paid(booking)
    assert state(booking) == ("expired", "refunded")
    assert set(SlotClaim.objects.values_list("booking", flat=True)) == {other.pk}


def test_wrong_amount_waits_for_the_shop(booking):
    pay(booking)
    DemoCheckout.objects.update(amount=1)
    notify_paid(booking)
    assert state(booking) == ("pending", "review")
    assert "1 jpy）が予約と違う" in messages(booking)
    expire_hold(booking)
    payments.reconcile()
    assert state(booking) == ("pending", "review")
    booking.refresh_from_db()
    assert payments.cancel(booking, "店舗") is True
    assert state(booking) == ("cancelled", "refunded")


def test_payments_on_review_do_not_block_cleanup(shop, user, start):
    """画面を開いたときの片づけは少しずつ行う。確認待ちが順番の先頭をふさがない。"""
    held = []
    for hours in range(3):
        booking = bookings.hold(user, shop, start + timedelta(hours=hours))
        payments.start_checkout(booking, "/", "/")
        held.append(booking)
    for booking in held[:2]:
        pay(booking)
        DemoCheckout.objects.filter(booking=booking).update(amount=1)
        notify_paid(booking)
    Booking.objects.update(hold_until=timezone.now() - timedelta(minutes=1))
    payments.close_expired(limit=2)
    assert state(held[2]) == ("expired", "closed")


def test_cancel_refunds_once(booking, monkeypatch):
    pay(booking)
    notify_paid(booking)
    calls = []
    monkeypatch.setattr(DemoGateway, "refund", lambda self, payment: calls.append(payment))
    booking.refresh_from_db()
    assert payments.cancel(booking, "お客様") is True
    assert payments.cancel(booking, "お客様") is False
    assert len(calls) == 1
    assert state(booking) == ("cancelled", "refunded")
    assert not SlotClaim.objects.exists()


def test_failed_refund_is_retried(booking, monkeypatch):
    pay(booking)
    notify_paid(booking)
    calls = break_once(monkeypatch, "refund")
    booking.refresh_from_db()
    payments.cancel(booking, "お客様")
    assert state(booking) == ("cancelled", "refunding")
    payments.reconcile()
    assert state(booking) == ("cancelled", "refunded")
    assert len(calls) == 2


def test_giving_up_after_paying_keeps_the_booking(booking):
    pay(booking)
    payments.abandon(booking)
    assert state(booking) == ("confirmed", "paid")


@pytest.mark.parametrize(
    "full, expected", [(True, ("cancelled", "refunded")), (False, ("confirmed", "paid"))]
)
def test_refund_made_in_stripe_dashboard(booking, full, expected):
    pay(booking)
    notify_paid(booking)
    DemoCheckout.objects.update(refunded=full)
    receive(*refund_event("charge.refunded", booking))
    assert state(booking) == expected
    assert ("一部だけ返金" in messages(booking)) is not full
    assert SlotClaim.objects.exists() is not full


def test_refund_notice_before_the_payment_is_known(booking):
    """返金の通知が先に届いても、返金済みの予約を確定しない。"""
    pay(booking)
    DemoCheckout.objects.update(refunded=True)
    assert receive(*refund_event("charge.refunded", booking)) == "done"
    assert state(booking) == ("cancelled", "refunded")
    notify_paid(booking)
    assert state(booking) == ("cancelled", "refunded")
    assert not SlotClaim.objects.exists()


def test_payment_refunded_before_any_notice_is_not_confirmed(booking):
    pay(booking)
    DemoCheckout.objects.update(refunded=True)
    notify_paid(booking)
    assert state(booking) == ("cancelled", "refunded")


def cancelled_with_refund(booking):
    pay(booking)
    notify_paid(booking)
    booking.refresh_from_db()
    payments.cancel(booking, "お客様")
    assert state(booking) == ("cancelled", "refunded")


@pytest.mark.parametrize("event", ["refund.failed", "refund.updated", "charge.refund.updated"])
def test_refund_that_fails_later_is_left_to_the_shop(booking, event):
    """Stripe は、受け付けたあとで失敗した支払いに2度目の返金を受け付けないので、出し直さない。"""
    cancelled_with_refund(booking)
    DemoCheckout.objects.update(refunded=False)
    for _ in range(2):
        receive(*refund_event(event, booking))
        payments.reconcile()
        assert state(booking) == ("cancelled", "review")
    assert messages(booking).count("返金がStripeで失敗しました") == 1
    booking.refresh_from_db()
    assert payments.cancel(booking, "店舗") is True
    assert state(booking) == ("cancelled", "refunded")


def refuse_refunds(monkeypatch):
    def refuse(self, payment):
        raise RefundRefused("invalid_request")

    monkeypatch.setattr(DemoGateway, "refund", refuse)


def test_refund_that_keeps_being_refused_is_left_to_the_shop(booking, monkeypatch):
    pay(booking)
    notify_paid(booking)
    booking.refresh_from_db()
    refuse_refunds(monkeypatch)
    payments.cancel(booking, "お客様")
    for _ in range(payments.MAX_FAILED_REFUNDS - 1):
        assert state(booking) == ("cancelled", "refunding")
        payments.reconcile()
    assert state(booking) == ("cancelled", "review")


def test_shop_retry_refused_after_a_late_failure_returns_to_the_shop(booking, monkeypatch):
    cancelled_with_refund(booking)
    DemoCheckout.objects.update(refunded=False)
    receive(*refund_event("refund.failed", booking))
    refuse_refunds(monkeypatch)
    booking.refresh_from_db()
    payments.cancel(booking, "店舗")
    assert state(booking) == ("cancelled", "review")


def test_refund_key_changes_only_after_a_definite_failure(booking, monkeypatch):
    """結果が分からないやり直しでキーを変えると、二重に返金するおそれがある。"""
    cancelled_with_refund(booking)
    Payment.objects.update(status="refunding")
    refused = stripe.InvalidRequestError("残高不足", None, code="balance_insufficient")
    answers = [stripe.APIConnectionError("切断"), stripe.APIError("500"), refused, "failed", "pending"]
    keys = []

    def retrieve(refund_id):
        return SimpleNamespace(status=refund_id)

    def create(params, options):
        keys.append(options["idempotency_key"])
        answer = answers[len(keys) - 1]
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(id=answer)

    gateway = StripeGateway.__new__(StripeGateway)
    gateway.api = SimpleNamespace(refunds=SimpleNamespace(create=create, retrieve=retrieve))
    monkeypatch.setattr(payments, "gateway_for", lambda payment: gateway)
    for _ in answers:
        payments.refund(Payment.objects.get())
    assert [key.rsplit("-", 1)[1] for key in keys] == ["0", "0", "0", "1", "2"]
    assert state(booking) == ("cancelled", "refunded")


def test_retry_learns_that_the_first_refund_failed_meanwhile(booking, monkeypatch):
    """同じキーのやり直しには最初の「成功」が返る。そのまま信じると、返っていない代金を返金済みにする。"""
    cancelled_with_refund(booking)
    Payment.objects.update(status="refunding")
    refunds = SimpleNamespace(
        create=lambda params, options: SimpleNamespace(id="re_1", status="succeeded"),
        retrieve=lambda refund_id: SimpleNamespace(id=refund_id, status="failed"),
    )
    gateway = StripeGateway.__new__(StripeGateway)
    gateway.api = SimpleNamespace(refunds=refunds)
    monkeypatch.setattr(payments, "gateway_for", lambda payment: gateway)
    payments.refund(Payment.objects.get())
    assert state(booking) == ("cancelled", "refunding")
    assert "返金が成立しませんでした（failed）" in messages(booking)


@pytest.mark.parametrize("refunds, expected", [(["succeeded"], True), (["failed"], False), ([], False)])
def test_stripe_session_knows_whether_it_was_refunded(refunds, expected):
    rows = SimpleNamespace(data=[SimpleNamespace(amount=1800, status=s) for s in refunds])
    gateway = StripeGateway.__new__(StripeGateway)
    gateway.api = SimpleNamespace(refunds=SimpleNamespace(list=lambda params: rows))
    raw = SimpleNamespace(
        id="cs_test_1",
        url=None,
        status="complete",
        payment_status="paid",
        amount_total=1800,
        currency="jpy",
        payment_intent="pi_1",
    )
    assert gateway._session(raw).refunded is expected


def test_crash_while_closing_does_not_keep_the_seat(booking, monkeypatch):
    expire_hold(booking)
    original = bookings.release

    def crash(*args):
        raise ConnectionError

    monkeypatch.setattr(bookings, "release", crash)
    payments.reconcile()
    assert state(booking) == ("pending", "created")
    monkeypatch.setattr(bookings, "release", original)
    payments.reconcile()
    assert state(booking) == ("expired", "closed")
    assert not SlotClaim.objects.exists()


def test_shop_cancelling_an_unpaid_booking_closes_the_checkout(booking):
    assert payments.cancel(booking, "店舗") is True
    assert state(booking) == ("cancelled", "closed")
    assert DemoCheckout.objects.get().status == "expired"


def test_shop_cancelling_just_after_payment_refunds(booking):
    pay(booking)
    assert payments.cancel(booking, "店舗") is True
    assert state(booking) == ("cancelled", "refunded")


def test_payment_left_on_a_cancelled_booking_is_refunded(booking):
    """支払いの状態で照会するので、予約が先に終わっていても代金が残らない。"""
    bookings.release(booking, "cancelled", "取り消し")
    pay(booking)
    Booking.objects.update(created_at=timezone.now() - timedelta(minutes=4))
    payments.reconcile()
    assert state(booking) == ("cancelled", "refunded")


def test_sample_payments_do_not_reach_stripe_after_switching(booking, shop, user, start, settings):
    paid = bookings.hold(user, shop, start + timedelta(hours=2))
    payments.start_checkout(paid, "/", "/")
    pay(paid)
    notify_paid(paid)
    settings.STRIPE_SECRET_KEY, settings.STRIPE_WEBHOOK_SECRET = "sk_test_x", "whsec_x"
    settings.STRIPE_API_BASE = "http://127.0.0.1:9"
    expire_hold(booking)
    assert payments.reconcile()["失敗"] == 0
    assert state(booking) == ("expired", "closed")
    paid.refresh_from_db()
    payments.cancel(paid, "店舗")
    assert state(paid) == ("cancelled", "refunded")


def test_late_payment_after_the_start_is_refunded(booking):
    bookings.release(booking, "expired", "期限切れ")
    now = timezone.now()
    Booking.objects.update(starts_at=now - timedelta(minutes=5), ends_at=now + timedelta(minutes=55))
    pay(booking)
    notify_paid(booking)
    assert state(booking) == ("expired", "refunded")


def test_forged_and_live_notices_are_refused(booking):
    pay(booking)
    payload, signature = completed(booking)
    with pytest.raises(Rejected):
        receive(payload.replace("checkout.session.completed", "charge.refunded"), signature)
    with pytest.raises(Rejected):
        receive(payload, "")
    body = json.loads(payload) | {"livemode": True}
    import time

    text, at = json.dumps(body), int(time.time())
    sig = stripe.WebhookSignature._compute_signature(f"{at}.{text}", DemoGateway.webhook_secret)
    with pytest.raises(Rejected):
        receive(text, f"t={at},v1={sig}")
    assert state(booking) == ("pending", "created")


@pytest.mark.parametrize(
    "event_type, item",
    [
        ("customer.created", {"id": "cus_1"}),
        ("checkout.session.completed", {"id": "cs_other", "mode": "subscription"}),
        ("charge.refunded", {"id": "ch_other", "payment_intent": "pi_other", "metadata": {}}),
        ("charge.refunded", {"id": "ch_other", "payment_intent": None, "metadata": {}}),
    ],
)
def test_notice_for_another_site_is_ignored_without_a_record(booking, event_type, item):
    """同じ Stripe を使うほかのサイトの通知は、受け取るだけで、店舗の画面に並べない。"""
    notice = signed_event(event_type, item)
    assert [receive(*notice), receive(*notice)] == ["ignored", "ignored"]
    assert not WebhookEvent.objects.exists()
    assert state(booking) == ("pending", "created")


@pytest.mark.parametrize(
    "key, secret", [("sk_live_x", "whsec_x"), ("pk_test_x", "whsec_x"), ("sk_test_x", "")]
)
def test_unsafe_keys_stop_the_app(settings, key, secret):
    settings.STRIPE_SECRET_KEY, settings.STRIPE_WEBHOOK_SECRET = key, secret
    assert stripe_keys(None)
    with pytest.raises(ImproperlyConfigured):
        get_gateway()


def test_visitors_are_told_which_card_to_use_before_stripe_opens(client, shop, user, start, settings):
    client.force_login(user)
    at = timezone.localtime(start).strftime("%Y-%m-%dT%H:%M")
    page = f"/menu/{shop.pk}/confirm/?at={at}"
    assert "4242 4242 4242 4242" not in client.get(page).content.decode()
    settings.STRIPE_SECRET_KEY = "sk_test_123"
    assert "4242 4242 4242 4242" in client.get(page).content.decode()
    assert "4000 0000 0000 5126" in client.get("/about/").content.decode()


def test_stripe_page_shows_the_shop_and_the_test_card(shop, user, start):
    sent = {}

    def create(params, options):
        sent.update(params)
        return SimpleNamespace(
            id="cs_test_1",
            url="https://checkout.stripe.com/x",
            status="open",
            payment_status="unpaid",
            amount_total=1800,
            currency="jpy",
            payment_intent=None,
        )

    gateway = StripeGateway.__new__(StripeGateway)
    gateway.api = SimpleNamespace(checkout=SimpleNamespace(sessions=SimpleNamespace(create=create)))
    gateway.create(bookings.hold(user, shop, start), "https://example.com/done/", "https://example.com/back/")
    assert sent["branding_settings"]["display_name"] == "坂道くつみがき店（見本）"
    assert "4242 4242 4242 4242" in sent["custom_text"]["submit"]["message"]
    assert "本物のカードは使わないで" in sent["custom_text"]["submit"]["message"]
