from datetime import datetime, time, timedelta

import pytest
from django.utils import timezone

from accounts.models import User
from booking import services as bookings
from booking.models import BusinessHour, Seat, Service
from payments import services as payments


@pytest.fixture(autouse=True)
def _settings(settings):
    settings.DEMO_MODE = True
    settings.STRIPE_SECRET_KEY = settings.STRIPE_WEBHOOK_SECRET = ""


@pytest.fixture
def shop(db):
    for weekday in range(7):
        BusinessHour.objects.create(weekday=weekday, opens=time(10), closes=time(18))
    Seat.objects.create(name="1番の席")
    return Service.objects.create(name="ふだん磨き", description="説明", duration_minutes=60, price=1800)


@pytest.fixture
def user(db):
    return User.objects.create_user("a@example.com", "pass-word-123", name="お客様A")


@pytest.fixture
def start():
    return timezone.make_aware(datetime.combine(timezone.localdate() + timedelta(days=3), time(12)))


@pytest.fixture
def booking(shop, user, start):
    """支払い画面まで進んだ予約"""
    booking = bookings.hold(user, shop, start)
    payments.start_checkout(booking, "http://testserver/checkout/done/", "http://testserver/")
    return booking
