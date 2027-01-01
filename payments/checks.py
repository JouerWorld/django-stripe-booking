from django.conf import settings
from django.core.checks import Error, register


def key_problem():
    """見本に本番の鍵が入ると、本当のお金が動く。設定の時点で止める。"""
    key = settings.STRIPE_SECRET_KEY
    if key and not key.startswith(("sk_test_", "rk_test_")):
        return "STRIPE_SECRET_KEY はテスト環境の鍵（sk_test_ か rk_test_ で始まるもの）だけを使えます。"
    if key and not settings.STRIPE_WEBHOOK_SECRET:
        return "STRIPE_SECRET_KEY を使うときは STRIPE_WEBHOOK_SECRET も必要です。"
    if not key and not settings.DEMO_MODE:
        return "DEMO_MODE=0 のときは STRIPE_SECRET_KEY が必要です。"
    return None


@register()
def stripe_keys(app_configs, **kwargs):
    problem = key_problem()
    return [Error(problem, id="payments.E001")] if problem else []
