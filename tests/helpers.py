from payments.models import DemoCheckout
from payments.views import signed_event
from payments.webhook import receive


def pay(booking):
    """決済サービスの側だけで支払いを済ませる。通知はまだ送らない。"""
    DemoCheckout.objects.filter(booking=booking).update(status="complete")


def completed(booking):
    return signed_event(
        "checkout.session.completed", {"id": booking.payment.session_id, "object": "checkout.session"}
    )


def notify_paid(booking):
    return receive(*completed(booking))


def messages(booking):
    return " / ".join(booking.logs.values_list("message", flat=True))
