import json
import logging
import secrets
import time

import stripe
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from booking.models import BookingLog
from booking.services import log

from .gateway import get_gateway
from .models import DemoCheckout, Payment
from .services import sync
from .webhook import Rejected, receive

logger = logging.getLogger(__name__)


@csrf_exempt
@require_POST
def stripe_webhook(request):
    payload = request.body  # 大きすぎる通知は、Django が400で断る
    try:
        result = receive(payload, request.headers.get("Stripe-Signature", ""))
    except Rejected as error:
        logger.warning("通知を断りました: %s", error)
        return HttpResponse(status=400)
    except Exception:
        logger.exception("通知の処理に失敗しました")
        return HttpResponse(status=500)
    return HttpResponse(result)


@login_required
def checkout_done(request):
    """支払い画面からの戻り先。通知より先にお客様が戻っても、ここで確定できる。"""
    payment = get_object_or_404(
        Payment.objects.select_related("booking"),
        session_id=request.GET.get("session_id", ""),
        booking__user=request.user,
    )
    try:
        sync(payment, "戻り画面の照会")
    except Exception:
        logger.exception("戻り画面での照会に失敗しました")
    return redirect("booking_detail", payment.booking.public_id)


# ---- ここから下は、Stripe をつながないときの模擬画面


def signed_event(event_type, item):
    """Stripe と同じ形式と署名の通知を作る。受け取る処理は本物と同じものを通す。"""
    payload = json.dumps(
        {
            "id": f"evt_demo_{secrets.token_hex(12)}",
            "object": "event",
            "type": event_type,
            "livemode": False,
            "data": {"object": item},
        }
    )
    at = int(time.time())
    signature = stripe.WebhookSignature._compute_signature(f"{at}.{payload}", get_gateway().webhook_secret)
    return payload, f"t={at},v1={signature}"


@login_required
def demo_checkout(request, session_id):
    if settings.STRIPE_SECRET_KEY or not settings.DEMO_MODE:
        raise Http404
    checkout = get_object_or_404(DemoCheckout, session_id=session_id, booking__user=request.user)
    booking = checkout.booking
    if checkout.status != "open":
        return redirect("booking_detail", booking.public_id)
    declined = False
    if request.method == "POST":
        scenario = request.POST.get("scenario")
        if scenario == "declined":
            log(booking, "カードが使えず、支払いは成立していません", BookingLog.Level.ERROR)
            declined = True
        elif scenario in ("normal", "twice", "lost"):
            if DemoCheckout.objects.filter(pk=checkout.pk, status="open").update(status="complete"):
                notice = signed_event(
                    "checkout.session.completed", {"id": session_id, "object": "checkout.session"}
                )
                for _ in range({"normal": 1, "twice": 2, "lost": 0}[scenario]):
                    receive(*notice)
            if scenario == "lost":
                log(booking, "支払いは成立しましたが、通知が届きませんでした", BookingLog.Level.ERROR)
                return redirect("booking_detail", booking.public_id)
            return redirect(f"{checkout.success_url}?session_id={session_id}")
    return render(
        request,
        "payments/demo_checkout.html",
        {"checkout": checkout, "booking": booking, "declined": declined},
    )
