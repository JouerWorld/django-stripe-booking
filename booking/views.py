import logging
from datetime import date, datetime

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.limits import limited
from payments import services as payments

from .availability import bookable_dates, open_dates, starts_for
from .models import Booking, BusinessHour, Mail, Service
from .services import BookingError, hold, release

logger = logging.getLogger(__name__)


def home(request):
    return render(
        request,
        "booking/home.html",
        {"services": Service.objects.filter(is_active=True), "hours": BusinessHour.objects.all()},
    )


def about(request):
    return render(request, "booking/about.html")


def choose_time(request, service_id):
    service = get_object_or_404(Service, pk=service_id, is_active=True)
    days = open_dates()
    first_open = next((d for d, is_open in days if is_open and starts_for(service, d)), days[0][0])
    try:
        chosen = date.fromisoformat(request.GET.get("date", ""))
    except ValueError:
        chosen = first_open
    if chosen not in [d for d, _ in days]:
        chosen = first_open
    # 期限の過ぎた仮予約が席をふさいだままにならないよう、見に来たときにも少しだけ片づける
    payments.close_expired(limit=2)
    return render(
        request,
        "booking/choose_time.html",
        {"service": service, "days": days, "chosen": chosen, "starts": starts_for(service, chosen)},
    )


@login_required
@limited("booking")
def confirm(request, service_id):
    if request.user.can_view_shop:
        # 見本の店舗の入口は、全員が同じ利用者で入る。予約を受け付けると、ほかの訪問者に見え、取り消せてしまう
        messages.error(request, "店舗の利用者では予約できません。お客様として入り直してください。")
        return redirect("about" if settings.DEMO_MODE else "home")
    service = get_object_or_404(Service, pk=service_id, is_active=True)
    try:
        starts_at = datetime.fromisoformat(request.GET.get("at") or request.POST.get("at", ""))
        if timezone.is_naive(starts_at):
            starts_at = timezone.make_aware(starts_at)
        day = timezone.localdate(starts_at)
    except (ValueError, OverflowError):
        return redirect("choose_time", service_id)
    if day not in bookable_dates():
        return redirect("choose_time", service_id)
    if request.method == "POST":
        try:
            booking = hold(request.user, service, starts_at)
        except BookingError as error:
            messages.error(request, str(error))
            return redirect(f"{reverse('choose_time', args=[service_id])}?date={day}")
        try:
            payment = payments.start_checkout(
                booking,
                success_url=request.build_absolute_uri(reverse("checkout_done")),
                cancel_url=request.build_absolute_uri(reverse("booking_detail", args=[booking.public_id])),
            )
        except Exception:
            logger.exception("支払い画面の用意に失敗しました booking=%s", booking.number)
            release(booking, Booking.Status.CANCELLED, "支払い画面を用意できなかったため、席を空けました")
            messages.error(
                request,
                "支払い画面を用意できませんでした。席は押さえていません。少し待ってやり直してください。",
            )
            return redirect("choose_time", service_id)
        if settings.DEMO_MODE:
            payments.make_room_for_visitors()
        return redirect(payment.checkout_url)
    return render(
        request,
        "booking/confirm.html",
        {"service": service, "starts_at": starts_at, "hold_minutes": settings.HOLD_MINUTES - 1},
    )


def own_booking(request, public_id):
    return get_object_or_404(
        Booking.objects.select_related("payment", "seat", "service"), public_id=public_id, user=request.user
    )


@login_required
def booking_detail(request, public_id):
    booking = own_booking(request, public_id)
    payment = getattr(booking, "payment", None)
    return render(
        request,
        "booking/detail.html",
        {
            "booking": booking,
            "payment": payment,
            "can_pay": booking.status == Booking.Status.PENDING
            and booking.hold_until > timezone.now()
            and not booking.on_review,
            "logs": booking.logs.all(),
        },
    )


@login_required
@require_POST
def booking_check(request, public_id):
    """支払いが反映されていないとき、お客様が自分で照会する。"""
    booking = own_booking(request, public_id)
    if booking.status == Booking.Status.PENDING and hasattr(booking, "payment"):
        try:
            payments.sync(booking.payment, "照合")
        except Exception:
            logger.exception("照会に失敗しました booking=%s", booking.number)
            messages.error(request, "いま支払いの状態を確かめられません。少し待ってやり直してください。")
            return redirect("booking_detail", public_id)
        booking.refresh_from_db()
        if booking.status == Booking.Status.CONFIRMED:
            messages.success(request, "支払いを確認し、予約を確定しました。")
        else:
            messages.info(request, "支払いはまだ済んでいません。")
    return redirect("booking_detail", public_id)


@login_required
@require_POST
def booking_cancel(request, public_id):
    booking = own_booking(request, public_id)
    if booking.on_review:
        messages.error(request, "お支払いの内容を店舗が確かめています。ここからは取り消せません。")
    elif booking.status == Booking.Status.PENDING:
        try:
            payments.abandon(booking)
        except Exception:
            logger.exception("取りやめに失敗しました booking=%s", booking.number)
            messages.error(request, "いま取りやめられません。少し待ってやり直してください。")
            return redirect("booking_detail", public_id)
        if booking.status == Booking.Status.CONFIRMED:
            messages.info(
                request,
                "支払いが済んでいたため、予約を確定しました。取り消すときは、もう一度押してください。",
            )
        else:
            messages.success(request, "予約をやめました。")
    elif booking.can_cancel:
        payments.cancel(booking, "お客様")
        messages.success(request, "予約を取り消しました。代金は全額お返しします。")
    else:
        messages.error(request, "この予約は、ここからは取り消せません。")
    return redirect("booking_detail", public_id)


@login_required
def mypage(request):
    bookings = list(request.user.bookings.select_related("payment"))
    active = [Booking.Status.PENDING, Booking.Status.CONFIRMED]
    upcoming = [b for b in bookings if b.status in active and not b.is_past]
    return render(
        request,
        "booking/mypage.html",
        {
            "upcoming": upcoming,
            "past": [b for b in reversed(bookings) if b not in upcoming],
            "mails": Mail.objects.filter(booking__user=request.user)[:20],
        },
    )
