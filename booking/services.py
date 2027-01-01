from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.template.loader import render_to_string
from django.utils import timezone

from .availability import slots_between, starts_for
from .models import Booking, BookingLog, Mail, Seat, SlotClaim

Status = Booking.Status


class BookingError(Exception):
    """お客様にそのまま見せてよい説明を持つ失敗。"""


def log(booking, message, level=BookingLog.Level.INFO):
    BookingLog.objects.create(booking=booking, message=message, level=level)


def claim_seat(booking):
    """空いている席を1つ押さえる。取れなければ False。"""
    needed = slots_between(booking.starts_at, booking.ends_at)
    for seat in Seat.objects.filter(is_active=True):
        try:
            with transaction.atomic():
                SlotClaim.objects.bulk_create(
                    [SlotClaim(booking=booking, seat=seat, starts_at=at) for at in needed]
                )
        except IntegrityError:
            continue
        booking.seat = seat
        booking.save(update_fields=["seat"])
        return True
    return False


def hold(user, service, starts_at):
    """支払いが済むまで、席を仮に押さえる。"""
    if not service.is_active or starts_at not in [
        s.at for s in starts_for(service, timezone.localdate(starts_at)) if s.free_seats
    ]:
        raise BookingError("この時間は予約できません。別の時間を選んでください。")
    with transaction.atomic():
        # 同じ人の申し込みを1つずつ通し、件数の上限を同時の申し込みで超えられないようにする
        user = get_user_model().objects.select_for_update().get(pk=user.pk)
        active = user.bookings.filter(
            status__in=[Status.PENDING, Status.CONFIRMED], ends_at__gt=timezone.now()
        )
        if active.count() >= settings.MAX_ACTIVE_BOOKINGS:
            raise BookingError(f"同時に持てる予約は{settings.MAX_ACTIVE_BOOKINGS}件までです。")
        booking = Booking.objects.create(
            user=user,
            service=service,
            seat=Seat.objects.filter(is_active=True).first(),
            service_name=service.name,
            price=service.price,
            starts_at=starts_at,
            ends_at=starts_at + timedelta(minutes=service.duration_minutes),
            hold_until=timezone.now() + timedelta(minutes=settings.HOLD_MINUTES),
        )
        if not claim_seat(booking):
            raise BookingError("ひと足先に予約が入りました。別の時間を選んでください。")
        log(booking, f"{booking.seat}を仮に押さえました")
    return booking


def release(booking, status, message):
    """席を空ける。支払い待ちか確定済みの予約だけが対象で、二度呼ばれても害がない。"""
    with transaction.atomic():
        changed = Booking.objects.filter(pk=booking.pk, status__in=[Status.PENDING, Status.CONFIRMED]).update(
            status=status
        )
        if changed:
            SlotClaim.objects.filter(booking=booking).delete()
            log(booking, message)
    booking.refresh_from_db()
    return bool(changed)


def notify(booking, kind):
    """お知らせを1通だけ作る。見本では送らず、画面で読めるようにする。"""
    subject = {
        Mail.Kind.CONFIRMED: "ご予約が確定しました",
        Mail.Kind.CANCELLED: "ご予約を取り消しました",
        Mail.Kind.REMINDER: "明日のご予約のお知らせ",
    }[kind]
    body = render_to_string(f"emails/{kind}.txt", {"booking": booking, "hours": settings.FREE_CANCEL_HOURS})
    mail, created = Mail.objects.get_or_create(
        booking=booking, kind=kind, defaults={"subject": f"{subject}（{booking.number}）", "body": body}
    )
    if created and not settings.DEMO_MODE:
        transaction.on_commit(lambda: deliver(mail))
    return created


def deliver(mail):
    """届けられなかったメールは sent_at が空のまま残り、定期処理が送り直す。"""
    try:
        send_mail(mail.subject, mail.body, None, [mail.booking.user.email])
    except Exception as error:
        log(mail.booking, f"メールを送れませんでした（{type(error).__name__}）", BookingLog.Level.ERROR)
        return False
    Mail.objects.filter(pk=mail.pk).update(sent_at=timezone.now())
    return True


def send_reminders():
    tomorrow = timezone.localdate() + timedelta(days=1)
    due = Booking.objects.filter(status=Status.CONFIRMED, starts_at__date=tomorrow).exclude(
        mails__kind=Mail.Kind.REMINDER
    )
    return sum(notify(booking, Mail.Kind.REMINDER) for booking in due)


def resend_failed_mails():
    if settings.DEMO_MODE:
        return 0
    stale = timezone.now() - timedelta(minutes=5)
    return sum(deliver(m) for m in Mail.objects.filter(sent_at=None, created_at__lt=stale)[:50])
