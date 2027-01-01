"""支払いと予約をつなぐ処理。

守っていること
- 支払いの有無は、通知の中身を信じず、毎回決済サービスに問い合わせて決める。
  通知が遅れたり順番が入れ替わったりしても、結果は同じになる。
- 状態は「まだ変わっていないときだけ変える」更新で進める。
  同じ処理が何度走っても、同時に走っても、確定と返金は一度だけになる。
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from booking import services as bookings
from booking.models import Booking, BookingLog, Mail

from .gateway import RefundRefused, gateway_for, get_gateway
from .models import Payment

logger = logging.getLogger(__name__)
Paid = Payment.Status
Level = BookingLog.Level
MAX_FAILED_REFUNDS = 3


def start_checkout(booking, success_url, cancel_url):
    session = get_gateway().create(booking, success_url, cancel_url)
    payment = Payment.objects.create(
        booking=booking, session_id=session.id, checkout_url=session.url, amount=booking.price
    )
    bookings.log(booking, "支払い画面を用意しました")
    return payment


def sync(payment, source):
    """決済サービスに問い合わせて、予約の状態を合わせる。"""
    if payment.status != Paid.CREATED:
        return payment
    session = gateway_for(payment).retrieve(payment.session_id)
    if session.paid:
        _settle(payment, session, source)
    elif session.status == "expired":
        _close(payment, "支払いの期限が過ぎたため、席を空けました", Booking.Status.EXPIRED)
    payment.refresh_from_db()
    return payment


def _settle(payment, session, source):
    booking = payment.booking
    waiting = Payment.objects.filter(pk=payment.pk, status=Paid.CREATED)
    if session.refunded:
        with transaction.atomic():
            if waiting.update(
                status=Paid.REFUNDED,
                payment_intent=session.payment_intent,
                paid_at=timezone.now(),
                refunded_at=timezone.now(),
            ):
                _cancel_refunded(booking, "支払いはすでに返金されていたため、予約を確定しませんでした")
        return
    if (session.amount, session.currency) != (payment.amount, "jpy"):
        # 自動では決めず、席を押さえたまま店舗の確認を待つ
        if waiting.update(status=Paid.REVIEW, payment_intent=session.payment_intent):
            bookings.log(
                booking,
                f"支払われた金額（{session.amount} {session.currency}）が予約と違うため、確定を止めました",
                Level.ERROR,
            )
            logger.error("金額の不一致 booking=%s", booking.number)
        return
    needs_refund = False
    with transaction.atomic():
        if not waiting.update(
            status=Paid.PAID, payment_intent=session.payment_intent, paid_at=timezone.now()
        ):
            return
        bookings.log(booking, f"{source}で支払いを確認しました")
        confirmed = Booking.objects.filter(pk=booking.pk, status=Booking.Status.PENDING).update(
            status=Booking.Status.CONFIRMED
        )
        booking.refresh_from_db()
        in_time = booking.status == Booking.Status.EXPIRED and booking.starts_at > timezone.now()
        if not confirmed and in_time and bookings.claim_seat(booking):
            # 期限切れにしたあとで支払いが分かった。席がまだ空いていれば取り直す
            booking.status = Booking.Status.CONFIRMED
            booking.save(update_fields=["status"])
            bookings.log(booking, "期限切れの予約に支払いがあったため、席を取り直しました", Level.GUARD)
            confirmed = True
        if confirmed:
            bookings.log(booking, "予約を確定しました")
            bookings.notify(booking, Mail.Kind.CONFIRMED)
        else:
            Payment.objects.filter(pk=payment.pk).update(status=Paid.REFUND_PENDING)
            bookings.log(booking, "席を用意できないため、返金します", Level.GUARD)
            needs_refund = True
    if needs_refund:
        refund(payment)


def _close(payment, message, status):
    """支払いの終了と席の解放を、必ず一緒に残す。片方だけで止まると、席が空かなくなる。"""
    with transaction.atomic():
        if Payment.objects.filter(pk=payment.pk, status__in=[Paid.CREATED, Paid.CLOSED]).update(
            status=Paid.CLOSED
        ):
            bookings.release(payment.booking, status, message)


def abandon(booking, message="お客様が予約をやめたため、席を空けました", status=Booking.Status.CANCELLED):
    """支払い前の予約を終わらせる。

    先に支払い画面を閉じる。閉じる直前に支払われていたら、終わらせずに確定する。
    """
    payment = Payment.objects.filter(booking=booking).first()
    if not payment:
        bookings.release(booking, status, message)
        return
    if payment.status not in (Paid.CREATED, Paid.CLOSED):
        booking.refresh_from_db()
        return
    gateway = gateway_for(payment)
    session = gateway.retrieve(payment.session_id)
    if session.status == "open":
        try:
            session = gateway.expire(payment.session_id)
        except Exception:
            session = gateway.retrieve(payment.session_id)
            if session.status == "open":
                raise
    if session.paid:
        _settle(payment, session, "取りやめ前の照会")
    elif session.status == "expired":
        _close(payment, message, status)
    booking.refresh_from_db()


def cancel(booking, by):
    """予約を取り消し、受け取った代金を全額返金する。

    確認待ちの支払いや、返金できずに止まった支払いも、店舗がここから返金できる。
    """
    message = f"{by}が予約を取り消しました"
    payment = Payment.objects.filter(booking=booking).first()
    if payment and payment.status == Paid.CREATED:
        # 支払い画面が開いたままだと、取り消したあとに支払われてしまう。先に閉じる
        abandon(booking, message)
        payment.refresh_from_db()
        if payment.status in (Paid.CREATED, Paid.CLOSED):
            return payment.status == Paid.CLOSED
    with transaction.atomic():
        released = bookings.release(booking, Booking.Status.CANCELLED, message)
        owed = Payment.objects.filter(booking=booking, status__in=[Paid.PAID, Paid.REVIEW]).update(
            status=Paid.REFUND_PENDING
        )
        if released:
            bookings.notify(booking, Mail.Kind.CANCELLED)
    if owed:
        refund(payment)
    return bool(released or owed)


def refund(payment):
    """返金する。結果が分からないときは「手続き中」のまま残り、定期処理が同じ返金をやり直す。"""
    payment.refresh_from_db()
    if payment.status != Paid.REFUND_PENDING:
        return False
    try:
        gateway_for(payment).refund(payment)
    except RefundRefused as error:
        _refund_failed(payment, f"返金が成立しませんでした（{error}）")
        return False
    except Exception as error:
        logger.exception("返金の失敗 booking=%s", payment.booking.number)
        bookings.log(
            payment.booking, f"返金に失敗しました。あとでやり直します（{type(error).__name__}）", Level.ERROR
        )
        return False
    if Payment.objects.filter(pk=payment.pk, status=Paid.REFUND_PENDING).update(
        status=Paid.REFUNDED, refunded_at=timezone.now()
    ):
        bookings.log(payment.booking, "返金しました")
    return True


def _refund_failed(payment, message, retry=True):
    """失敗と分かった返金を、新しい返金として出し直せる状態に戻す。続けて失敗したら店舗に任せる。"""
    count = max(payment.failed_refunds + 1, 0 if retry else MAX_FAILED_REFUNDS)
    give_up = count >= MAX_FAILED_REFUNDS
    # 同じ失敗の通知が重なっても、回数を1つだけ進める
    changed = Payment.objects.filter(
        pk=payment.pk, status=payment.status, failed_refunds=payment.failed_refunds
    ).update(status=Paid.REVIEW if give_up else Paid.REFUND_PENDING, failed_refunds=count, refunded_at=None)
    if changed:
        after = "店舗の確認を待ちます" if give_up else "あとでやり直します"
        bookings.log(payment.booking, f"{message}。{after}", Level.ERROR)
        logger.error("返金の不成立 booking=%s 回数=%s", payment.booking.number, count)


def check_refund(payment):
    """決済サービスの側で返金に動きがあったとき、今の状態を問い合わせて合わせる。

    管理画面からの返金と、受け付けられたあとで失敗した返金を反映する。
    """
    sync(payment, "Stripeからの通知")
    session = gateway_for(payment).retrieve(payment.session_id)
    if session.refunded:
        with transaction.atomic():
            if Payment.objects.filter(
                pk=payment.pk, status__in=[Paid.PAID, Paid.REVIEW, Paid.REFUND_PENDING]
            ).update(status=Paid.REFUNDED, refunded_at=timezone.now()):
                _cancel_refunded(payment.booking, "Stripeでの返金に合わせて予約を取り消しました")
    elif payment.status == Paid.REFUNDED:
        # 受け付けたあとで失敗した支払いには、Stripe が2度目の返金を受け付けない
        _refund_failed(payment, "返金がStripeで失敗しました", retry=False)


def _cancel_refunded(booking, message):
    if bookings.release(booking, Booking.Status.CANCELLED, message):
        bookings.notify(booking, Mail.Kind.CANCELLED)
    else:
        bookings.log(booking, "Stripeでの返金を反映しました")


def close_expired(limit=None):
    """支払いの期限が過ぎた仮予約を片づける。支払い済みなら、席を空けずに確定する。

    limit は、画面を開いた人を待たせないための上限。決済サービスにつながらなければそこでやめる。
    """
    closed = failed = 0
    waiting = Booking.objects.filter(status=Booking.Status.PENDING, hold_until__lt=timezone.now()).exclude(
        payment__status=Paid.REVIEW
    )
    for booking in waiting.order_by("hold_until")[:limit]:
        try:
            abandon(booking, "支払いの期限が過ぎたため、席を空けました", Booking.Status.EXPIRED)
            closed += 1
        except Exception:
            logger.exception("期限切れの片づけに失敗 booking=%s", booking.number)
            failed += 1
            if limit:
                break
    return closed, failed


def make_room_for_visitors():
    """見本だけの処理。訪問者の予約が増えすぎたら古いものから取り消し、次の人が試せる空きを残す。"""
    visitors = (
        Booking.objects.filter(
            status__in=[Booking.Status.PENDING, Booking.Status.CONFIRMED], ends_at__gt=timezone.now()
        )
        .exclude(payment__session_id__startswith="seed_")
        .exclude(payment__status=Paid.REVIEW)
        .order_by("-created_at", "-id")
    )
    for booking in visitors[settings.DEMO_MAX_VISITOR_BOOKINGS :]:
        try:
            cancel(booking, "見本の席を空ける処理")
        except Exception:
            logger.exception("見本の席を空けられませんでした booking=%s", booking.number)


def reconcile():
    """通知が届かなかった支払い、期限の過ぎた仮予約、残った返金を片づける定期処理。"""
    checked = refunded = 0
    closed, failed = close_expired()
    # 通知が普通に届く時間は待ち、それでも支払い待ちのものだけを照会する
    # 予約の状態では絞らない。取り消した予約に支払いがあれば、返金が要る
    waiting = Payment.objects.filter(
        status=Paid.CREATED,
        booking__created_at__lt=timezone.now() - timedelta(minutes=3),
    )
    for payment in waiting.select_related("booking"):
        try:
            sync(payment, "定期の照合")
            checked += 1
        except Exception:
            logger.exception("照合の失敗 booking=%s", payment.booking.number)
            failed += 1
    for payment in Payment.objects.filter(status=Paid.REFUND_PENDING).select_related("booking"):
        if refund(payment):
            refunded += 1
        else:
            failed += 1
    return {"期限切れ": closed, "照合": checked, "返金": refunded, "失敗": failed}
