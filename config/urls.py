from django.conf import settings
from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path

from accounts.limits import limited

# 管理画面は別のログインの入口を持つ。会員のログインと合わせて回数を数える
admin.site.login = limited("login")(admin.site.login)

urlpatterns = [
    path("healthz", lambda request: HttpResponse("ok"), name="healthz"),
    path("account/", include("accounts.urls")),
    path("shop/", include("shop.urls")),
    path("", include("payments.urls")),
    path("", include("booking.urls")),
]
if settings.ADMIN_ENABLED:
    urlpatterns.append(path("admin/", admin.site.urls))
