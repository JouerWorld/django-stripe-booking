from django.conf import settings
from django.core.exceptions import MiddlewareNotUsed, SuspiciousOperation
from django.http import HttpResponse, HttpResponseNotFound, HttpResponseRedirect
from django.utils.crypto import constant_time_compare


def refuse_nul(get_response):
    """PostgreSQL は NUL 文字を保存も検索もできない。URLか Cookie に含む要求は入口で断る。"""

    def middleware(request):
        if (
            "\x00" in request.path
            or "%00" in request.META.get("QUERY_STRING", "")
            or any("\x00" in value for value in request.COOKIES.values())
        ):
            raise SuspiciousOperation("NUL 文字を含む要求です")
        return get_response(request)

    return middleware


def no_pages_under_static(get_response):
    """ないファイルには、だれにでも同じ応答を返す。

    /static/ の応答は CloudFront が保存してほかの人にも返すので、Cookie や個人の画面を混ぜない。
    """

    def middleware(request):
        if request.path.startswith(settings.STATIC_URL):
            return HttpResponseNotFound("ファイルがありません。", content_type="text/plain; charset=utf-8")
        return get_response(request)

    return middleware


def preview_gate(get_response):
    """PREVIEW_KEY があるあいだは、?preview=<合言葉> で一度開いたブラウザだけに見せる。"""
    key = settings.PREVIEW_KEY
    if not key:
        raise MiddlewareNotUsed
    open_paths = ("/healthz", "/webhooks/stripe/")  # 通知は署名で確かめる
    cookie = {"key": "preview", "salt": f"preview-{key}"}

    def middleware(request):
        if request.path in open_paths:
            return get_response(request)
        if constant_time_compare(request.GET.get("preview", ""), key):
            response = HttpResponseRedirect("/")
            response.set_signed_cookie(
                **cookie,
                value="1",
                max_age=7 * 86400,
                httponly=True,
                secure=not settings.DEBUG,
                samesite="Lax",
            )
            return response
        if request.get_signed_cookie(**cookie, default="", max_age=7 * 86400) == "1":
            return get_response(request)
        return HttpResponse("このサイトは準備中です。", status=403, content_type="text/plain; charset=utf-8")

    return middleware
