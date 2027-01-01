from django.db import models

from booking.models import Booking


class Payment(models.Model):
    class Status(models.TextChoices):
        CREATED = "created", "未払い"
        PAID = "paid", "支払い済み"
        REFUND_PENDING = "refunding", "返金の手続き中"
        REFUNDED = "refunded", "返金済み"
        CLOSED = "closed", "支払いなしで終了"
        REVIEW = "review", "確認が必要"

    booking = models.OneToOneField(
        Booking, on_delete=models.PROTECT, related_name="payment", verbose_name="予約"
    )
    session_id = models.CharField("Checkout Session", max_length=255, unique=True)
    checkout_url = models.TextField("支払い画面")
    payment_intent = models.CharField("PaymentIntent", max_length=255, blank=True, db_index=True)
    amount = models.PositiveIntegerField("金額（円）")
    status = models.CharField("状態", max_length=10, choices=Status, default=Status.CREATED)
    paid_at = models.DateTimeField("支払い", null=True, blank=True)
    refunded_at = models.DateTimeField("返金", null=True, blank=True)
    failed_refunds = models.PositiveSmallIntegerField("失敗した返金の回数", default=0)

    class Meta:
        verbose_name = verbose_name_plural = "支払い"

    def __str__(self):
        return f"{self.booking.number} {self.get_status_display()}"


class WebhookEvent(models.Model):
    class Status(models.TextChoices):
        RECEIVED = "received", "受信"
        DONE = "done", "処理済み"
        FAILED = "failed", "失敗（再送待ち）"

    event_id = models.CharField("イベントID", max_length=255, unique=True)
    type = models.CharField("種類", max_length=100)
    status = models.CharField("状態", max_length=10, choices=Status, default=Status.RECEIVED)
    deliveries = models.PositiveIntegerField("届いた回数", default=0)
    error = models.CharField("失敗の理由", max_length=200, blank=True)
    received_at = models.DateTimeField("最初の受信", auto_now_add=True)
    done_at = models.DateTimeField("処理", null=True, blank=True)

    class Meta:
        ordering = ["-received_at", "-id"]
        verbose_name = verbose_name_plural = "Stripeからの通知"

    def __str__(self):
        return f"{self.type} {self.event_id}"


class DemoCheckout(models.Model):
    """Stripeをつながないときの、決済サービス側の代わり。"""

    session_id = models.CharField(max_length=255, unique=True)
    booking = models.ForeignKey(Booking, on_delete=models.CASCADE)
    amount = models.PositiveIntegerField()
    success_url = models.TextField()
    cancel_url = models.TextField()
    status = models.CharField(
        max_length=10,
        choices=[("open", "受付中"), ("complete", "完了"), ("expired", "期限切れ")],
        default="open",
    )
    refunded = models.BooleanField(default=False)

    def __str__(self):
        return self.session_id
