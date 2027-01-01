import random
from datetime import datetime, time, timedelta

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import DEMO_DOMAIN, User
from accounts.views import shop_viewer
from booking.availability import slots_between
from booking.models import Booking, BookingLog, BusinessHour, ClosedDay, Mail, Seat, Service, SlotClaim
from booking.services import notify
from payments.models import DemoCheckout, Payment, WebhookEvent

SERVICES = [
    (
        "ふだん磨き",
        "ほこりを落とし、栄養を入れて、自然なつやに仕上げます。履いたままでお待ちいただけます。",
        30,
        1800,
        "neutral",
    ),
    ("鏡面磨き", "つま先とかかとを、顔が映るまで磨き込みます。式や商談の前の日にどうぞ。", 60, 4200, "black"),
    ("色の補修", "すり傷と色あせを、革に合わせて調合したクリームで目立たなくします。", 75, 5800, "oxblood"),
    ("磨き方の教室", "お持ちの靴を使って、家で続けられる手入れを一対一でお伝えします。", 90, 6600, "navy"),
]
FAMILY = ["青木", "石田", "上野", "江口", "大西", "川端", "木村", "小松", "坂井", "杉本"]
GIVEN = ["実", "葵", "湊", "凪", "光", "梢", "律", "岬"]


class Command(BaseCommand):
    help = "見本のメニュー、席、営業時間、架空の予約を入れる。--reset で予約とお客様を消して入れ直す。"

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true")

    @transaction.atomic
    def handle(self, *args, reset, **options):
        if not settings.DEMO_MODE:
            raise CommandError("DEMO_MODE=1 のときだけ使えます。")
        if reset:
            for model in (Payment, WebhookEvent, DemoCheckout, Mail, Booking, ClosedDay):
                model.objects.all().delete()
            User.objects.filter(role=User.Role.CUSTOMER, is_staff=False).delete()
        elif Booking.objects.exists():
            self.stdout.write("予約がすでにあるため、何もしませんでした。")
            return
        services = [
            Service.objects.update_or_create(
                name=name,
                defaults={
                    "description": text,
                    "duration_minutes": minutes,
                    "price": price,
                    "tin": tin,
                    "order": i,
                },
            )[0]
            for i, (name, text, minutes, price, tin) in enumerate(SERVICES)
        ]
        seats = [Seat.objects.get_or_create(name=name)[0] for name in ("窓側の席", "奥の席")]
        for weekday in (0, 1, 3, 4, 5, 6):
            hours = (time(10), time(18)) if weekday >= 5 else (time(11), time(20))
            BusinessHour.objects.update_or_create(
                weekday=weekday, defaults={"opens": hours[0], "closes": hours[1]}
            )
        shop_viewer()
        count = self._bookings(services, seats)
        self.stdout.write(f"架空の予約を{count}件入れました。")

    def _bookings(self, services, seats):
        rng = random.Random(7)
        users = [
            User.objects.get_or_create(
                email=f"sample-{i}{DEMO_DOMAIN}", defaults={"name": name, "password": make_password(None)}
            )[0]
            for i, name in enumerate((f"{f} {g}" for g in GIVEN for f in FAMILY), 1)
        ]
        hours = {h.weekday: h for h in BusinessHour.objects.all()}
        now, today, count = timezone.now(), timezone.localdate(), 0
        for offset in range(-60, 11):
            day = today + timedelta(days=offset)
            if day.weekday() not in hours:
                continue
            opens = timezone.make_aware(datetime.combine(day, hours[day.weekday()].opens))
            closes = timezone.make_aware(datetime.combine(day, hours[day.weekday()].closes))
            for seat in seats:
                at = opens
                while True:
                    # 先の日ほど空きを多く残す
                    gap = rng.choice([0, 30, 60, 120]) + max(offset, 0) * 30
                    service = rng.choices(services, weights=[6, 4, 2, 1])[0]
                    at += timedelta(minutes=gap)
                    end = at + timedelta(minutes=service.duration_minutes)
                    if end > closes:
                        break
                    self._one(rng.choice(users), service, seat, at, end, now, rng.random() < 0.07)
                    count += 1
                    minutes = -(-service.duration_minutes // 30) * 30
                    at += timedelta(minutes=minutes)
        return count

    def _one(self, user, service, seat, at, end, now, cancelled):
        status = Booking.Status.CANCELLED if cancelled else Booking.Status.CONFIRMED
        booked_at = min(at - timedelta(days=3, hours=2), now - timedelta(hours=1))
        booking = Booking.objects.create(
            user=user,
            service=service,
            seat=seat,
            service_name=service.name,
            price=service.price,
            starts_at=at,
            ends_at=end,
            status=status,
            hold_until=booked_at + timedelta(minutes=31),
        )
        Booking.objects.filter(pk=booking.pk).update(created_at=booked_at)
        if not cancelled:
            SlotClaim.objects.bulk_create(
                [SlotClaim(booking=booking, seat=seat, starts_at=s) for s in slots_between(at, end)]
            )
        Payment.objects.create(
            booking=booking,
            session_id=f"seed_{booking.public_id}",
            checkout_url="",
            amount=service.price,
            payment_intent=f"pi_seed_{booking.public_id}",
            paid_at=booked_at + timedelta(minutes=2),
            status=Payment.Status.REFUNDED if cancelled else Payment.Status.PAID,
            refunded_at=booked_at + timedelta(days=1) if cancelled else None,
        )
        BookingLog.objects.create(booking=booking, message="見本として入れた架空の予約です")
        notify(booking, Mail.Kind.CANCELLED if cancelled else Mail.Kind.CONFIRMED)
