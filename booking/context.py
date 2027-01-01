from django.conf import settings


def site(request):
    return {
        "SHOP_NAME": settings.SHOP_NAME,
        "DEMO_MODE": settings.DEMO_MODE,
        "STRIPE_ON": bool(settings.STRIPE_SECRET_KEY),
        "FREE_CANCEL_HOURS": settings.FREE_CANCEL_HOURS,
    }
