from django.urls import path

from . import views

urlpatterns = [
    path("webhooks/stripe/", views.stripe_webhook, name="stripe_webhook"),
    path("checkout/done/", views.checkout_done, name="checkout_done"),
    path("demo-checkout/<str:session_id>/", views.demo_checkout, name="demo_checkout"),
]
