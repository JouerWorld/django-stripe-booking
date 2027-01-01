from django.contrib import admin

from .models import Payment, WebhookEvent


class ReadOnlyAdmin(admin.ModelAdmin):
    """支払いの記録は画面から書き換えさせない。"""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Payment)
class PaymentAdmin(ReadOnlyAdmin):
    list_display = ["booking", "amount", "status", "paid_at", "refunded_at"]
    list_filter = ["status"]
    search_fields = ["session_id", "payment_intent"]


@admin.register(WebhookEvent)
class WebhookEventAdmin(ReadOnlyAdmin):
    list_display = ["event_id", "type", "status", "deliveries", "received_at"]
    list_filter = ["status", "type"]
    search_fields = ["event_id"]
