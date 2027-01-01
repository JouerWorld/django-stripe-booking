import hashlib
import hmac
from datetime import timedelta
from functools import wraps
from ipaddress import ip_address, ip_network

from django.conf import settings
from django.shortcuts import render
from django.utils import timezone

from .models import Attempt

WINDOW = timedelta(minutes=10)


def client_address(request):
    hops = settings.TRUSTED_PROXY_COUNT
    chain = [a.strip() for a in request.headers.get("X-Forwarded-For", "").split(",") if a.strip()]
    # 右端から数える。左側は、送ってきた人が自由に書ける
    text = chain[-hops] if hops and len(chain) >= hops else request.META.get("REMOTE_ADDR", "")
    try:
        address = ip_address(text)
    except ValueError:
        return text
    # IPv6 は1つの契約に /64 より広い範囲が渡ることが多い。/56 でまとめて数える
    return str(address if address.version == 4 else ip_network((address, 56), strict=False))


def too_many(request, action):
    text = f"{action}:{client_address(request)}"
    key = hmac.new(settings.SECRET_KEY.encode(), text.encode(), hashlib.sha256).hexdigest()
    if (
        Attempt.objects.filter(key=key, at__gt=timezone.now() - WINDOW).count()
        >= settings.RATE_LIMITS[action]
    ):
        return True
    Attempt.objects.create(key=key)
    return False


def limited(action):
    """同じ接続元からの POST の回数を制限する。"""

    def decorate(view):
        @wraps(view)
        def inner(request, *args, **kwargs):
            if request.method == "POST" and too_many(request, action):
                return render(request, "429.html", status=429)
            return view(request, *args, **kwargs)

        return inner

    return decorate


def forget_old_attempts():
    Attempt.objects.filter(at__lt=timezone.now() - timedelta(days=1)).delete()
