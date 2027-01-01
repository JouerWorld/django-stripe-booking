import csv
import io
import os
import subprocess
import sys

import pytest
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from accounts.limits import client_address
from accounts.models import Attempt, User
from booking.models import Booking
from payments.gateway import DemoGateway, RefundRefused
from payments.models import DemoCheckout, Payment

from .helpers import notify_paid, pay

pytestmark = pytest.mark.django_db


@pytest.fixture
def customer(client, user):
    client.force_login(user)
    return client


def at(start):
    return f"{timezone.localtime(start):%Y-%m-%dT%H:%M}"


def shop_client(client, role):
    client.force_login(User.objects.create_user(f"{role}@example.com", name="店舗", role=role))
    return client


@pytest.mark.parametrize(
    "scenario, status, paid",
    [
        ("normal", "confirmed", "paid"),
        ("twice", "confirmed", "paid"),
        ("lost", "pending", "created"),
        ("declined", "pending", "created"),
    ],
)
def test_booking_through_checkout(customer, shop, start, scenario, status, paid):
    page = customer.post(reverse("confirm", args=[shop.pk]), {"at": at(start)})
    customer.post(page.url, {"scenario": scenario}, follow=True)
    booking = Booking.objects.get()
    assert (booking.status, booking.payment.status) == (status, paid)
    if scenario == "lost":
        customer.post(reverse("booking_check", args=[booking.public_id]))
        booking.refresh_from_db()
        assert booking.status == "confirmed"


def test_return_page_confirms_before_notice_arrives(customer, booking):
    pay(booking)
    customer.get(reverse("checkout_done"), {"session_id": booking.payment.session_id})
    booking.refresh_from_db()
    assert booking.status == "confirmed"


def test_seat_is_freed_when_checkout_cannot_open(customer, shop, start, monkeypatch):
    def down(*args):
        raise ConnectionError

    monkeypatch.setattr(DemoGateway, "create", down)
    response = customer.post(reverse("confirm", args=[shop.pk]), {"at": at(start)}, follow=True)
    assert "支払い画面を用意できませんでした" in response.content.decode()
    booking = Booking.objects.get()
    assert booking.status == "cancelled" and not booking.claims.exists()


def test_other_customers_cannot_reach_a_booking(client, booking):
    client.force_login(User.objects.create_user("b@example.com", name="お客様B"))
    session = booking.payment.session_id
    assert client.get(reverse("booking_detail", args=[booking.public_id])).status_code == 404
    assert client.post(reverse("booking_cancel", args=[booking.public_id])).status_code == 404
    assert client.get(reverse("checkout_done"), {"session_id": session}).status_code == 404
    assert client.get(reverse("demo_checkout", args=[session])).status_code == 404


def test_cancel_deadline(customer, booking):
    pay(booking)
    notify_paid(booking)
    soon = timezone.now() + timezone.timedelta(hours=23)
    Booking.objects.update(starts_at=soon, ends_at=soon + timezone.timedelta(hours=1))
    customer.post(reverse("booking_cancel", args=[booking.public_id]))
    booking.refresh_from_db()
    assert booking.status == "confirmed"


@pytest.mark.parametrize("name", ["today", "bookings", "bookings_csv", "customers", "sales", "events"])
def test_shop_pages_are_for_the_shop(client, user, booking, name):
    url = reverse(f"shop:{name}")
    assert client.get(url).status_code == 302
    client.force_login(user)
    assert client.get(url).status_code == 403
    assert shop_client(client, "viewer").get(url).status_code == 200


@pytest.mark.parametrize("role, expected", [("viewer", "confirmed"), ("manager", "cancelled")])
def test_only_managers_can_cancel(client, booking, role, expected):
    pay(booking)
    notify_paid(booking)
    shop_client(client, role).post(reverse("shop:cancel", args=[booking.pk]))
    booking.refresh_from_db()
    assert booking.status == expected


def test_shop_is_told_when_the_refund_is_refused_again(client, booking, monkeypatch):
    def refuse(self, payment):
        raise RefundRefused("invalid_request")

    pay(booking)
    notify_paid(booking)
    Payment.objects.update(status="review", failed_refunds=3)
    monkeypatch.setattr(DemoGateway, "refund", refuse)
    url = reverse("shop:cancel", args=[booking.pk])
    page = shop_client(client, "manager").post(url, follow=True).content.decode()
    assert "返金が成立しませんでした。Stripeの管理画面で" in page and "返金の手続きをしました" not in page


def test_csv_does_not_carry_formulas(client, booking):
    User.objects.filter(pk=booking.user_id).update(name="=1+1")
    text = shop_client(client, "viewer").get(reverse("shop:bookings_csv")).content.decode("utf-8-sig")
    assert list(csv.reader(io.StringIO(text)))[1][3] == "'=1+1"


def test_manager_can_cancel_an_unpaid_booking(client, booking):
    shop_client(client, "manager").post(reverse("shop:cancel", args=[booking.pk]))
    booking.refresh_from_db()
    assert (booking.status, booking.payment.status) == ("cancelled", "closed")


def test_payment_on_review_is_shown_to_both_sides(client, customer, booking):
    pay(booking)
    DemoCheckout.objects.update(amount=1)
    notify_paid(booking)
    page = customer.get(reverse("booking_detail", args=[booking.public_id])).content.decode()
    assert "お支払いの内容を確かめています" in page and "支払いへ進む" not in page
    customer.post(reverse("booking_cancel", args=[booking.public_id]))
    booking.refresh_from_db()
    assert booking.status == "pending"
    shop_client(client, "viewer")
    assert "支払いの確認が必要な予約" in client.get(reverse("shop:today")).content.decode()
    assert "金額が予約と違います" in client.get(reverse("shop:booking", args=[booking.pk])).content.decode()


@pytest.mark.parametrize(
    "url",
    [
        "/shop/?date=0001-01-01",
        "/shop/?date=9999-12-31",
        "/shop/bookings/?from=0001-01-01&to=9999-12-31",
        "/shop/bookings/?q=a%00",
        "/checkout/done/?session_id=%00",
        "/menu/{menu}/confirm/?at=0001-01-01T00:00%2B14:00",
        "/menu/{menu}/confirm/?at=9999-12-31T23:59-12:00",
        "/menu/{menu}/confirm/?at=9999-12-31T23:59",
    ],
)
def test_odd_input_does_not_break_the_page(client, shop, url):
    shop_client(client, "viewer")
    assert client.get(url.format(menu=shop.pk)).status_code in (200, 302, 400)


def test_shop_entrance_cannot_be_taken(client, shop):
    form = {"password1": "long-pass-882", "password2": "long-pass-882"}
    for mode_address in ("shop-viewer@demo.example.com", "Shop-Viewer@Demo.Example.com"):
        client.post(reverse("signup"), form | {"email": mode_address})
    assert not User.objects.exists()
    response = client.post(reverse("demo_login", args=["shop"]), follow=True)
    assert response.status_code == 200
    assert User.objects.get().role == "viewer"


def test_reserved_addresses_are_refused_outside_demo_mode_too(client, settings):
    settings.DEMO_MODE = False
    form = {"name": "山", "password1": "long-pass-882", "password2": "long-pass-882"}
    client.post(reverse("signup"), form | {"email": "shop-viewer@demo.example.com"})
    assert not User.objects.exists()


def test_visitors_cannot_write_on_the_shop_screens(client, shop):
    form = {"name": "http://evil.example", "password1": "long-pass-882", "password2": "long-pass-882"}
    client.post(reverse("signup"), form | {"email": "x@example.com"})
    assert User.objects.get().name == "見本のお客様"


def test_too_many_entrances_are_refused(client, settings):
    settings.RATE_LIMITS = settings.RATE_LIMITS | {"demo_login": 2}
    url = reverse("demo_login", args=["customer"])
    codes = [client.post(url, headers={"X-Forwarded-For": f"10.0.0.{i}"}).status_code for i in range(3)]
    assert codes == [302, 302, 429]
    assert User.objects.count() == 2
    Attempt.objects.update(at=timezone.now() - timezone.timedelta(minutes=11))
    assert client.post(url).status_code == 302


def test_wrong_passwords_are_counted_over_both_login_pages(client, settings):
    User.objects.create_superuser("owner@example.com", "correct-pass-882")
    settings.RATE_LIMITS = settings.RATE_LIMITS | {"login": 2}
    wrong = {"username": "owner@example.com", "password": "wrong"}
    assert client.post(reverse("login"), wrong).status_code == 200
    assert client.post(reverse("admin:login"), wrong).status_code == 200
    for name in ("login", "admin:login"):
        assert client.post(reverse(name), wrong | {"password": "correct-pass-882"}).status_code == 429
    assert client.get(reverse("admin:index")).status_code == 302


def test_admin_pages_are_gone_where_anyone_can_enter():
    """だれでも開ける見本（DEBUG=0、DEMO_MODE=1）では、管理画面を出さない。"""
    script = """
import django
from django.conf import settings
settings.STORAGES["staticfiles"]["BACKEND"] = "django.contrib.staticfiles.storage.StaticFilesStorage"
django.setup()
from django.template.loader import render_to_string
from django.test import Client
from accounts.models import User
settings.ALLOWED_HOSTS = ["testserver"]
print(Client().get("/admin/login/", secure=True).status_code)
print("設定" in render_to_string("shop/base.html", {"user": User(is_staff=True, role="manager")}))
"""
    names = ("DEBUG", "DEMO_MODE", "DATABASE_URL")
    env = {k: v for k, v in os.environ.items() if k not in names}
    env |= {
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "SECRET_KEY": "x",
        "DATABASE_URL": "sqlite://:memory:",
    }

    def run(mode):
        result = subprocess.run(
            [sys.executable, "-c", script], env=env | {"DEMO_MODE": mode}, capture_output=True, text=True
        )
        return result.stdout.split() or result.stderr

    assert run("1") == ["404", "False"]
    assert run("0") == ["200", "True"]


def test_visitors_behind_a_trusted_proxy_are_told_apart(rf, settings):
    def seen(text):
        return client_address(rf.get("/", headers={"X-Forwarded-For": text}))

    assert seen("203.0.113.9") == "127.0.0.1"
    settings.TRUSTED_PROXY_COUNT = 1
    assert seen("10.9.9.9, 203.0.113.9") == "203.0.113.9"
    assert seen("2001:db8:1:2:3::4") == seen("2001:db8:1:ff::1") != seen("2001:db8:1:100::1")


def test_people_sharing_the_shop_entrance_cannot_book(client, shop, start):
    client.post(reverse("demo_login", args=["shop"]))
    for send in (client.get, client.post):
        page = send(reverse("confirm", args=[shop.pk]), {"at": at(start)})
        assert (page.status_code, page.url) == (302, reverse("about"))
    assert "お客様として入り直してください" in client.get(page.url).content.decode()
    assert not Booking.objects.exists()


def test_visitors_cannot_fill_the_sample(client, shop, start, settings):
    settings.DEMO_MAX_VISITOR_BOOKINGS = 2
    for hours in range(4):
        client.post(reverse("demo_login", args=["customer"]))
        page = client.post(
            reverse("confirm", args=[shop.pk]), {"at": at(start + timezone.timedelta(hours=hours))}
        )
        client.post(page.url, {"scenario": "normal"})
    states = list(Booking.objects.order_by("id").values_list("status", "payment__status"))
    assert states == [("cancelled", "refunded")] * 2 + [("confirmed", "paid")] * 2


def test_reset_keeps_shop_staff(client, settings):
    manager = User.objects.create_user("m@example.com", name="店長", role="manager")
    call_command("seed_demo", stdout=io.StringIO())
    client.post(reverse("demo_login", args=["customer"]))
    call_command("seed_demo", "--reset", stdout=io.StringIO())
    assert User.objects.filter(pk=manager.pk).exists()
    assert not User.objects.filter(name="見本のお客様").exists()
    assert client.post(reverse("demo_login", args=["shop"]), follow=True).status_code == 200


def test_settings_are_safe_when_nothing_is_set():
    names = ("DEBUG", "DEMO_MODE", "SECRET_KEY", "ALLOWED_HOSTS")
    env = {k: v for k, v in os.environ.items() if k not in names}
    show = "from config import settings as s; print(s.DEBUG, s.DEMO_MODE, s.ALLOWED_HOSTS)"

    def run(**extra):
        return subprocess.run([sys.executable, "-c", show], env=env | extra, capture_output=True, text=True)

    assert "SECRET_KEY" in run().stderr
    assert run(SECRET_KEY="x").stdout.split() == ["False", "False", "[]"]


def test_signup_takes_only_made_up_addresses_in_the_sample(client):
    form = {"name": "山", "password1": "long-pass-882", "password2": "long-pass-882"}
    client.post(reverse("signup"), form | {"email": "someone@example.net"})
    assert not User.objects.exists()
    client.post(reverse("signup"), form | {"email": "someone@example.com"})
    assert User.objects.get().role == "customer"


def test_sample_entrances_close_outside_demo_mode(client, booking, settings):
    settings.DEMO_MODE = False
    assert client.post(reverse("demo_login", args=["shop"])).status_code == 404
    client.force_login(booking.user)
    url = reverse("demo_checkout", args=[DemoCheckout.objects.get().session_id])
    assert client.get(url).status_code == 404


def test_login_does_not_redirect_outside(client):
    response = client.post(reverse("demo_login", args=["customer"]), {"next": "https://evil.example/"})
    assert response.url == reverse("mypage")


def test_null_characters_are_refused_at_the_door(client, db):
    # Cookie の \000 は、読み取るときに NUL 文字へ戻る
    assert client.get("/", headers={"Cookie": r'sessionid="aaa\000"'}).status_code == 400


def test_expired_logins_are_forgotten(client, db):
    client.post(reverse("demo_login", args=["customer"]))
    client.post(reverse("logout"))
    client.post(reverse("demo_login", args=["customer"]))
    now = Session.objects.get()
    Session.objects.create(
        session_key="old", session_data="", expire_date=timezone.now() - timezone.timedelta(1)
    )
    call_command("run_periodic", stdout=io.StringIO())
    assert list(Session.objects.all()) == [now]
