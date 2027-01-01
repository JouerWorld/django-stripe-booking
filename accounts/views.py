import logging
import secrets

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.hashers import make_password
from django.contrib.auth.views import LoginView
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from .forms import LoginForm, SignupForm
from .limits import limited
from .models import DEMO_DOMAIN, VISITOR_NAME, User

logger = logging.getLogger(__name__)


def safe_next(request, default):
    url = request.POST.get("next") or request.GET.get("next") or ""
    if url_has_allowed_host_and_scheme(url, {request.get_host()}, require_https=request.is_secure()):
        return url
    return default


class SiteLoginView(LoginView):
    template_name = "accounts/login.html"
    authentication_form = LoginForm


@limited("signup")
def signup(request):
    if request.user.is_authenticated:
        return redirect("mypage")
    form = SignupForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        login(request, form.save())
        messages.success(request, "会員登録が済みました。")
        return redirect(safe_next(request, "mypage"))
    return render(request, "accounts/signup.html", {"form": form, "next": safe_next(request, "")})


def shop_viewer():
    """見本の店舗画面を見るための、だれでも使える閲覧用の利用者。"""
    user, _ = User.objects.get_or_create(
        email=f"shop-viewer{DEMO_DOMAIN}",
        defaults={"name": "見本の店舗担当", "role": User.Role.VIEWER, "password": make_password(None)},
    )
    if user.role != User.Role.VIEWER:
        logger.error("閲覧用の利用者の役割が変わっているため、入口を閉じました")
        raise Http404
    return user


@require_POST
@limited("demo_login")
def demo_login(request, side):
    """見本を見る人が、個人情報を入れずに試すための入口。"""
    if not settings.DEMO_MODE:
        raise Http404
    if side == "customer":
        user = User(email=f"guest-{secrets.token_hex(8)}{DEMO_DOMAIN}", name=VISITOR_NAME)
        user.set_unusable_password()
        user.save()
        target = safe_next(request, "mypage")
    else:
        user = shop_viewer()
        target = "shop:today"
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    return redirect(target)
