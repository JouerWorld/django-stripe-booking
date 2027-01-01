import threading
from datetime import timedelta

import pytest
from django.db import connection
from django.utils import timezone

from accounts.models import User
from booking import services as bookings
from booking.availability import starts_for
from booking.models import Booking, ClosedDay, Mail, Seat, SlotClaim

from .helpers import notify_paid, pay

pytestmark = pytest.mark.django_db


def free_times(service, day):
    return {timezone.localtime(s.at).strftime("%H:%M"): s.free_seats for s in starts_for(service, day)}


def test_times_fit_within_opening_hours(shop, start):
    times = free_times(shop, timezone.localdate(start))
    assert min(times) == "10:00" and max(times) == "17:00"


def test_booked_time_blocks_overlapping_starts(booking, shop, start):
    times = free_times(shop, timezone.localdate(start))
    assert {t for t, seats in times.items() if not seats} == {"11:30", "12:00", "12:30"}


def test_second_seat_takes_same_time(booking, shop, user, start):
    Seat.objects.create(name="2番の席")
    assert bookings.hold(user, shop, start).seat.name == "2番の席"


def test_closed_day_has_no_times(shop, start):
    ClosedDay.objects.create(date=timezone.localdate(start))
    assert starts_for(shop, timezone.localdate(start)) == []


@pytest.mark.parametrize(
    "shift", [timedelta(minutes=7), timedelta(days=-10), timedelta(days=60), timedelta(hours=9)]
)
def test_times_not_offered_are_refused(shop, user, start, shift):
    with pytest.raises(bookings.BookingError):
        bookings.hold(user, shop, start + shift)
    assert not SlotClaim.objects.exists()


def test_start_leaves_time_to_pay(shop, monkeypatch):
    """支払いを待つ間に始まってしまう時刻は受け付けない。"""
    noon = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(timezone, "now", lambda: noon)
    assert min(free_times(shop, noon.date())) == "13:00"


def test_booking_limit(shop, user, start, settings):
    settings.MAX_ACTIVE_BOOKINGS = 1
    bookings.hold(user, shop, start)
    with pytest.raises(bookings.BookingError):
        bookings.hold(user, shop, start + timedelta(hours=2))


@pytest.mark.django_db(transaction=True)
def test_simultaneous_requests_leave_one_booking(shop, start, monkeypatch):
    """空きを確かめた直後に全員が同時に申し込んでも、受け付けるのは1件だけ。"""
    users = [User.objects.create_user(f"u{i}@example.com", name=f"利用者{i}") for i in range(6)]
    ready = threading.Barrier(len(users))
    offered = starts_for(shop, timezone.localdate(start))
    monkeypatch.setattr(bookings, "starts_for", lambda *a: ready.wait(10) is not None and offered)
    results = []

    def attempt(user):
        try:
            bookings.hold(user, shop, start)
            results.append("ok")
        except bookings.BookingError:
            results.append("taken")
        except Exception as error:
            results.append(repr(error))
        finally:
            connection.close()

    threads = [threading.Thread(target=attempt, args=[u]) for u in users]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["ok"] + ["taken"] * 5
    assert Booking.objects.count() == 1
    assert SlotClaim.objects.count() == 4


@pytest.mark.django_db(transaction=True)
def test_simultaneous_requests_respect_the_limit(shop, user, start, settings):
    settings.MAX_ACTIVE_BOOKINGS = 1
    for number in range(2, 7):
        Seat.objects.create(name=f"{number}番の席")
    ready, results = threading.Barrier(6), []

    def attempt():
        try:
            ready.wait(10)
            bookings.hold(User.objects.get(pk=user.pk), shop, start)
            results.append("ok")
        except bookings.BookingError:
            results.append("limit")
        except Exception as error:
            results.append(repr(error))
        finally:
            connection.close()

    threads = [threading.Thread(target=attempt) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["limit"] * 5 + ["ok"]


def test_reminder_is_sent_once(booking):
    pay(booking)
    notify_paid(booking)
    now = timezone.now()
    Booking.objects.update(starts_at=now + timedelta(days=1), ends_at=now + timedelta(days=1, hours=1))
    assert bookings.send_reminders() == 1
    assert bookings.send_reminders() == 0
    assert Mail.objects.filter(kind="reminder").count() == 1
