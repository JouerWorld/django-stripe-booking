import csv
import logging
from datetime import date, timedelta
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, F, Max, Q, Sum
from django.db.models.functions import TruncMonth
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import User
from booking.models import Booking, Seat
from payments import services as payments
from payments.models import Payment, WebhookEvent

logger = logging.getLogger(__name__)
KEPT = Q(status=Payment.Status.PAID)


def shop_only(view):
    @login_required
    @wraps(view)
    def inner(request, *args, **kwargs):
        if not request.user.can_view_shop:
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return inner


def parse_day(text, default):
    try:
        day = date.fromisoformat(text or "")
    except ValueError:
        return default
    # 端の年は前後の日や時差の計算ができない
    return day if 2000 <= day.year <= 2100 else default


@shop_only
def today(request):
    day = parse_day(request.GET.get("date"), timezone.localdate())
    bookings = Booking.objects.filter(
        starts_at__date=day, status__in=[Booking.Status.CONFIRMED, Booking.Status.PENDING]
    ).select_related("user", "seat")
    seats = [
        (seat, [b for b in bookings if b.seat_id == seat.pk])
        for seat in Seat.objects.filter(Q(is_active=True) | Q(pk__in=bookings.values("seat")))
    ]
    troubled = Payment.objects.select_related("booking").order_by("booking__starts_at")
    return render(
        request,
        "shop/today.html",
        {
            "tab": "today",
            "day": day,
            "previous": day - timedelta(days=1),
            "next": day + timedelta(days=1),
            "seats": seats,
            "count": len(bookings),
            "total": sum(b.price for b in bookings if b.status == Booking.Status.CONFIRMED),
            "refunding": troubled.filter(status=Payment.Status.REFUND_PENDING),
            "review": troubled.filter(status=Payment.Status.REVIEW),
            "failed_events": WebhookEvent.objects.filter(status=WebhookEvent.Status.FAILED).count(),
        },
    )


def filtered_bookings(request):
    rows = Booking.objects.select_related("user", "payment", "seat").order_by("-starts_at")
    status = request.GET.get("status", "")
    if status in Booking.Status.values:
        rows = rows.filter(status=status)
    if since := parse_day(request.GET.get("from"), None):
        rows = rows.filter(starts_at__date__gte=since)
    if until := parse_day(request.GET.get("to"), None):
        rows = rows.filter(starts_at__date__lte=until)
    if word := request.GET.get("q", "").strip():
        rows = rows.filter(Q(user__name__icontains=word) | Q(service_name__icontains=word))
    return rows


@shop_only
def booking_list(request):
    page = Paginator(filtered_bookings(request), 25).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return render(
        request,
        "shop/bookings.html",
        {"tab": "bookings", "page": page, "statuses": Booking.Status.choices, "query": query.urlencode()},
    )


def safe_cell(text):
    """表計算ソフトに式として読まれる文字で始まる値を、ただの文字にする。"""
    text = str(text)
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@shop_only
def booking_csv(request):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="bookings.csv"'
    response.write("\ufeff")  # Excel で文字化けしないようにする
    out = csv.writer(response)
    out.writerow(["予約番号", "開始", "終了", "お客様", "メニュー", "席", "料金", "予約", "支払い"])
    for b in filtered_bookings(request).iterator():
        payment = getattr(b, "payment", None)
        out.writerow(
            [
                b.number,
                f"{timezone.localtime(b.starts_at):%Y-%m-%d %H:%M}",
                f"{timezone.localtime(b.ends_at):%H:%M}",
                safe_cell(b.user.name),
                safe_cell(b.service_name),
                b.seat.name,
                b.price,
                b.get_status_display(),
                payment.get_status_display() if payment else "",
            ]
        )
    return response


def can_cancel(booking):
    open_booking = booking.status in (Booking.Status.CONFIRMED, Booking.Status.PENDING)
    return (open_booking and not booking.is_past) or booking.on_review


@shop_only
def booking_detail(request, pk):
    booking = get_object_or_404(Booking.objects.select_related("user", "payment", "seat"), pk=pk)
    return render(
        request,
        "shop/booking.html",
        {
            "tab": "bookings",
            "booking": booking,
            "payment": getattr(booking, "payment", None),
            "logs": booking.logs.all(),
            "can_cancel": can_cancel(booking),
        },
    )


@shop_only
@require_POST
def booking_cancel(request, pk):
    booking = get_object_or_404(Booking.objects.select_related("payment"), pk=pk)
    if not request.user.can_manage_shop:
        messages.error(request, "閲覧用の入口のため、取り消しはできません。")
        return redirect("shop:booking", pk)
    try:
        done = can_cancel(booking) and payments.cancel(booking, "店舗")
    except Exception:
        logger.exception("店舗からの取り消しに失敗しました booking=%s", booking.number)
        messages.error(request, "いま支払いの状態を確かめられません。少し待ってやり直してください。")
        return redirect("shop:booking", pk)
    if done and Payment.objects.filter(booking=booking, status=Payment.Status.REVIEW).exists():
        messages.error(request, "返金が成立しませんでした。Stripeの管理画面で理由を確かめてください。")
    elif done:
        messages.success(request, "予約を取り消しました。受け取った代金があれば、返金の手続きをしました。")
    else:
        messages.error(request, "この予約は取り消せません。")
    return redirect("shop:booking", pk)


@shop_only
def customers(request):
    rows = (
        User.objects.filter(role=User.Role.CUSTOMER)
        .annotate(
            visits=Count("bookings", filter=Q(bookings__status=Booking.Status.CONFIRMED)),
            last=Max("bookings__starts_at", filter=Q(bookings__status=Booking.Status.CONFIRMED)),
            spent=Sum("bookings__price", filter=Q(bookings__payment__status=Payment.Status.PAID)),
        )
        .order_by("-visits", "id")
    )
    page = Paginator(rows, 25).get_page(request.GET.get("page"))
    return render(request, "shop/customers.html", {"tab": "customers", "page": page})


@shop_only
def sales(request):
    paid = Payment.objects.exclude(paid_at=None).order_by()
    numbers = {
        "gross": Sum("amount"),
        "refunds": Sum("amount", filter=~KEPT),
        "net": Sum("amount", filter=KEPT),
        "count": Count("id", filter=KEPT),
    }
    months = list(
        paid.annotate(month=TruncMonth("paid_at")).values("month").annotate(**numbers).order_by("-month")
    )
    for row in months:
        row["label"] = f"{row['month']:%Y年%-m月}"
    menus = paid.values(label=F("booking__service_name")).annotate(**numbers).order_by("-net")
    return render(
        request,
        "shop/sales.html",
        {
            "tab": "sales",
            "total": paid.aggregate(**numbers),
            "tables": [("月ごと", "月", months), ("メニューごと", "メニュー", menus)],
        },
    )


@shop_only
def events(request):
    return render(request, "shop/events.html", {"tab": "events", "events": WebhookEvent.objects.all()[:50]})
