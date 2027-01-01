from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.utils import timezone

from .models import BusinessHour, ClosedDay, Seat, SlotClaim

SLOT = timedelta(minutes=settings.SLOT_MINUTES)
STEP = timedelta(minutes=settings.START_STEP_MINUTES)


@dataclass(frozen=True)
class Start:
    at: datetime
    free_seats: int


def slots_between(starts_at, ends_at):
    result = []
    while starts_at < ends_at:
        result.append(starts_at)
        starts_at += SLOT
    return result


def bookable_dates():
    today = timezone.localdate()
    return [today + timedelta(days=i) for i in range(settings.BOOKING_DAYS)]


def open_dates():
    """予約を受け付ける日を、営業しているかどうかと一緒に返す。"""
    dates = bookable_dates()
    weekdays = set(BusinessHour.objects.values_list("weekday", flat=True))
    closed = set(ClosedDay.objects.filter(date__in=dates).values_list("date", flat=True))
    return [(d, d.weekday() in weekdays and d not in closed) for d in dates]


def starts_for(service, date):
    """その日に始められる時刻と、空いている席の数。満席の時刻も0席として返す。"""
    if date not in bookable_dates() or ClosedDay.objects.filter(date=date).exists():
        return []
    hours = BusinessHour.objects.filter(weekday=date.weekday()).first()
    if not hours:
        return []
    opens = timezone.make_aware(datetime.combine(date, hours.opens))
    closes = timezone.make_aware(datetime.combine(date, hours.closes))
    seats = set(Seat.objects.filter(is_active=True).values_list("id", flat=True))
    taken = {
        (seat, at)
        for seat, at in SlotClaim.objects.filter(starts_at__gte=opens, starts_at__lt=closes).values_list(
            "seat_id", "starts_at"
        )
    }
    length = timedelta(minutes=service.duration_minutes)
    # 支払いを待つ間に開始時刻が来ないよう、その分だけ手前で締め切る
    earliest = timezone.now() + timedelta(minutes=settings.HOLD_MINUTES)
    result = []
    at = opens
    while at + length <= closes:
        if at > earliest:
            needed = slots_between(at, at + length)
            free = sum(all((seat, slot) not in taken for slot in needed) for seat in seats)
            result.append(Start(at, free))
        at += STEP
    return result
