from django.contrib.auth import views as auth
from django.urls import path, register_converter

from . import views
from .limits import limited


class SideConverter:
    regex = "customer|shop"

    def to_python(self, value):
        return value

    to_url = to_python


register_converter(SideConverter, "side")

urlpatterns = [
    path("login/", limited("login")(views.SiteLoginView.as_view()), name="login"),
    path("logout/", auth.LogoutView.as_view(), name="logout"),
    path("signup/", views.signup, name="signup"),
    path("demo/<side:side>/", views.demo_login, name="demo_login"),
]
