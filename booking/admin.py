from django.conf import settings
from django.contrib import admin

from .models import BusinessHour, ClosedDay, Seat, Service


@admin.register(Service)
class ServiceAdmin(admin.ModelAdmin):
    list_display = ["name", "duration_minutes", "price", "is_active", "order"]
    list_editable = ["price", "is_active", "order"]


@admin.register(BusinessHour)
class BusinessHourAdmin(admin.ModelAdmin):
    list_display = ["weekday", "opens", "closes"]


admin.site.register([ClosedDay, Seat])
admin.site.site_header = admin.site.site_title = f"{settings.SHOP_NAME} 設定"
