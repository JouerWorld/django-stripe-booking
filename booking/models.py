import uuid
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone


class Service(models.Model):
    class Tin(models.TextChoices):
        BLACK = "black", "黒"
        OXBLOOD = "oxblood", "赤茶"
        NAVY = "navy", "紺"
        NEUTRAL = "neutral", "無色"

    name = models.CharField("メニュー名", max_length=30)
    description = models.TextField("説明", max_length=200)
    duration_minutes = models.PositiveSmallIntegerField(
        "所要時間（分）", choices=[(m, f"{m}分") for m in range(15, 181, 15)]
    )
    price = models.PositiveIntegerField("料金（税込・円）")
    tin = models.CharField("缶の色", max_length=10, choices=Tin, default=Tin.BLACK)
    order = models.PositiveSmallIntegerField("並び順", default=0)
    is_active = models.BooleanField("予約を受け付ける", default=True)

    class Meta:
        ordering = ["order", "id"]
        verbose_name = verbose_name_plural = "メニュー"
        constraints = [
            # Stripe で扱える日本円の最小額は50円
            models.CheckConstraint(condition=models.Q(price__gte=50), name="service_price_min")
        ]

    def __str__(self):
        return self.name


class Seat(models.Model):
    name = models.CharField("席の名前", max_length=20)
    is_active = models.BooleanField("使う", default=True)

    class Meta:
        ordering = ["id"]
        verbose_name = verbose_name_plural = "席"

    def __str__(self):
        return self.name


class BusinessHour(models.Model):
    weekday = models.PositiveSmallIntegerField(
        "曜日", unique=True, choices=list(enumerate(["月", "火", "水", "木", "金", "土", "日"]))
    )
    opens = models.TimeField("開店")
    closes = models.TimeField("閉店")

    class Meta:
        ordering = ["weekday"]
        verbose_name = verbose_name_plural = "営業時間（ない曜日は定休日）"
        constraints = [
            models.CheckConstraint(condition=models.Q(closes__gt=models.F("opens")), name="hours_in_order")
        ]

    def __str__(self):
        return f"{self.get_weekday_display()} {self.opens:%H:%M}〜{self.closes:%H:%M}"


class ClosedDay(models.Model):
    date = models.DateField("日付", unique=True)
    reason = models.CharField("理由", max_length=50, blank=True)

    class Meta:
        ordering = ["date"]
        verbose_name = verbose_name_plural = "臨時休業"

    def __str__(self):
        return f"{self.date} {self.reason}"


class Booking(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "支払い待ち"
        CONFIRMED = "confirmed", "予約確定"
        CANCELLED = "cancelled", "取り消し"
        EXPIRED = "expired", "期限切れ"

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="bookings", verbose_name="お客様"
    )
    service = models.ForeignKey(Service, on_delete=models.PROTECT, verbose_name="メニュー")
    seat = models.ForeignKey(Seat, on_delete=models.PROTECT, verbose_name="席")
    # メニューを後から変えても、予約したときの内容が残るように写しておく
    service_name = models.CharField("予約時のメニュー名", max_length=30)
    price = models.PositiveIntegerField("予約時の料金")
    starts_at = models.DateTimeField("開始")
    ends_at = models.DateTimeField("終了")
    status = models.CharField("状態", max_length=10, choices=Status, default=Status.PENDING)
    hold_until = models.DateTimeField("支払いの期限")
    created_at = models.DateTimeField("受付", auto_now_add=True)

    class Meta:
        ordering = ["starts_at"]
        verbose_name = verbose_name_plural = "予約"
        indexes = [models.Index(fields=["status", "starts_at"])]

    def __str__(self):
        return f"{timezone.localtime(self.starts_at):%Y-%m-%d %H:%M} {self.service_name}"

    @property
    def number(self):
        return f"K-{self.pk:05d}"

    @property
    def can_cancel(self):
        limit = self.starts_at - timedelta(hours=settings.FREE_CANCEL_HOURS)
        return self.status == self.Status.CONFIRMED and timezone.now() < limit

    @property
    def on_review(self):
        """支払いに食い違いがあり、店舗の確認を待っているか。"""
        return hasattr(self, "payment") and self.payment.status == "review"

    @property
    def is_past(self):
        return self.ends_at < timezone.now()


class SlotClaim(models.Model):
    """席を15分ごとに押さえる記録。

    同じ席の同じ時刻は1行しか作れないため、同時に申し込まれても二重予約にならない。
    """

    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name="claims")
    seat = models.ForeignKey(Seat, on_delete=models.PROTECT)
    starts_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["seat", "starts_at"], name="one_booking_per_seat_slot")
        ]

    def __str__(self):
        return f"{self.seat} {self.starts_at}"


class BookingLog(models.Model):
    class Level(models.TextChoices):
        INFO = "info", "記録"
        GUARD = "guard", "防いだ"
        ERROR = "error", "失敗"

    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name="logs")
    level = models.CharField(max_length=5, choices=Level, default=Level.INFO)
    message = models.CharField(max_length=200)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["at", "id"]

    def __str__(self):
        return self.message


class Mail(models.Model):
    class Kind(models.TextChoices):
        CONFIRMED = "confirmed", "予約確定"
        CANCELLED = "cancelled", "取り消し"
        REMINDER = "reminder", "前日のお知らせ"

    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name="mails")
    kind = models.CharField(max_length=10, choices=Kind)
    subject = models.CharField(max_length=100)
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = verbose_name_plural = "メール"
        # 同じ予約に同じお知らせを二度送らない
        constraints = [models.UniqueConstraint(fields=["booking", "kind"], name="one_mail_per_kind")]

    def __str__(self):
        return self.subject
