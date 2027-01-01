from django.apps import AppConfig


class PaymentsConfig(AppConfig):
    name = "payments"
    verbose_name = "支払い"

    def ready(self):
        from . import checks  # noqa: F401
