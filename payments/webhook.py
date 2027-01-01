"""Stripe からの通知を受け取る。"""

import logging
from contextlib import suppress
from uuid import UUID

import stripe
from django.db.models import F, Q
from django.utils import timezone

from booking.models import BookingLog
from booking.services import log

from .gateway import get_gateway
from .models import Payment, WebhookEvent
from .services import check_refund, sync

logger = logging.getLogger(__name__)

SESSION_EVENTS = {
    "checkout.session.completed",
    "checkout.session.async_payment_succeeded",
    "checkout.session.async_payment_failed",
    "checkout.session.expired",
}
# 返金は、受け付けられたあとで失敗することがある
REFUND_EVENTS = {"charge.refunded", "refund.failed", "refund.updated", "charge.refund.updated"}


class Rejected(Exception):
    pass


def receive(payload, signature):
    """通知を1件処理する。処理に失敗したら例外を出し、Stripe に再送してもらう。"""
    try:
        event = stripe.Webhook.construct_event(payload, signature, get_gateway().webhook_secret)
    except (ValueError, stripe.SignatureVerificationError) as error:
        raise Rejected("署名を確かめられませんでした") from error
    if event.livemode:
        raise Rejected("本番環境の通知は受け付けません")

    payment = _payment_for(event)
    if not payment:
        # 同じ Stripe を使う、ほかのサイトの通知。店舗の画面に並べない
        logger.info("相手の予約がない通知 type=%s event=%s", event.type, event.id)
        return "ignored"
    record, _ = WebhookEvent.objects.get_or_create(event_id=event.id, defaults={"type": event.type})
    WebhookEvent.objects.filter(pk=record.pk).update(deliveries=F("deliveries") + 1)
    if record.status == WebhookEvent.Status.DONE:
        log(
            payment.booking,
            "同じ通知がもう一度届きました。処理済みのため、何もしていません",
            BookingLog.Level.GUARD,
        )
        return "duplicate"
    try:
        _apply(event, payment)
    except Exception as error:
        WebhookEvent.objects.filter(pk=record.pk).update(
            status=WebhookEvent.Status.FAILED, error=type(error).__name__
        )
        raise
    WebhookEvent.objects.filter(pk=record.pk).update(
        status=WebhookEvent.Status.DONE, error="", done_at=timezone.now()
    )
    return "done"


def _payment_for(event):
    item = event.data.object
    if event.type in SESSION_EVENTS:
        return Payment.objects.filter(session_id=item.id).select_related("booking").first()
    if event.type in REFUND_EVENTS and item.payment_intent:
        # 支払いの確認より先に届くと PaymentIntent をまだ知らない。支払いに付けた予約のIDでも探す
        match = Q(payment_intent=item.payment_intent)
        with suppress(KeyError, TypeError, ValueError):
            match |= Q(booking__public_id=UUID(item["metadata"]["id"]))
        return Payment.objects.filter(match).select_related("booking").first()
    return None


def _apply(event, payment):
    if event.type in SESSION_EVENTS:
        sync(payment, "Stripeからの通知")
        return
    check_refund(payment)
    payment.refresh_from_db()
    if event.type == "charge.refunded" and payment.status == Payment.Status.PAID:
        log(payment.booking, "Stripeの管理画面で一部だけ返金されました。予約はそのままです")
