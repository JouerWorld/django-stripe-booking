"""AWS Lambda の入口。CloudFront から届く形の要求を、実際の入口に渡して確かめる。"""

import importlib
import io

import pytest
from django.core.handlers.wsgi import WSGIRequest
from django.http import HttpResponse

from accounts.limits import client_address
from booking.models import Booking
from config import middleware

pytest.importorskip("apig_wsgi")
KEY = "k" * 32


@pytest.fixture(scope="module")
def app():
    patch = pytest.MonkeyPatch()
    patch.setenv("ORIGIN_KEY", KEY)
    yield importlib.import_module("config.lambda_app")
    patch.undo()


def visit(app, path="/", key=KEY, host="testserver", query="", **headers):
    event = {
        "version": "2.0",
        "rawPath": path,
        "rawQueryString": query,
        "headers": {
            "host": "abc.lambda-url.ap-northeast-1.on.aws",
            "x-forwarded-for": "203.0.113.9, 130.176.0.1",
            "x-forwarded-proto": "https",
            "x-viewer-host": host,
            "x-viewer-ip": "203.0.113.9",
            "x-origin-key": key,
        }
        | headers,
        "requestContext": {"http": {"method": "GET", "protocol": "HTTP/1.1", "sourceIp": "130.176.0.1"}},
        "isBase64Encoded": False,
    }
    return app.web(event, None)


@pytest.mark.django_db(transaction=True)  # 本物の要求と同じように、前後で接続を点検させる
def test_visitor_reaches_the_site_through_cloudfront(app, shop):
    response = visit(app)
    assert response["statusCode"] == 200
    assert "ふだん磨き" in response["body"]


@pytest.mark.parametrize("key", ["", "x" * 32])
def test_direct_requests_are_refused(app, key):
    assert visit(app, key=key)["statusCode"] == 403


@pytest.mark.django_db
def test_unknown_host_is_refused(app):
    assert visit(app, host="evil.example")["statusCode"] == 400


def test_visitor_cannot_pretend_to_be_someone_else(app, monkeypatch):
    seen = []

    def page(environ, start_response):
        seen.append(environ)
        start_response("200 OK", [])
        return []

    monkeypatch.setattr(app, "_web", app.make_lambda_handler(app.BehindCloudFront(page, KEY)))
    visit(app, x_viewer_ip="9.9.9.9", x_viewer_host="evil.example", X_Origin_Key="x")
    visit(app, **{"x-forwarded-for": "9.9.9.9, 203.0.113.9"})
    for environ in seen:
        address = client_address(WSGIRequest(environ | {"wsgi.input": io.BytesIO()}))
        assert (address, environ["HTTP_HOST"]) == ("203.0.113.9", "testserver")
    assert len(seen) == 2


def test_shared_answers_under_static_carry_nothing_personal(app, settings):
    # CloudFront は /static/ の要求に、訪問者のヘッダーも Cookie も付けない
    settings.PREVIEW_KEY = "secret"
    response = visit(app, "/static/nope", host="", query="preview=secret", cookie="sessionid=x")
    assert response["statusCode"] == 404
    assert not response.get("cookies")
    assert "set-cookie" not in {k.lower() for k in response["headers"]}


def test_warming_does_not_open_a_page(app):
    assert app.web({"warm": True}, None) == "ok"


@pytest.mark.django_db
def test_only_listed_jobs_run(app, booking):
    assert app.job({"command": "run_periodic"}, None) == "run_periodic"
    assert app.job({"command": "seed"}, None) == "seed"  # 予約があれば、何度呼んでも変えない
    assert Booking.objects.count() == 1
    assert Booking.objects.exists()
    for command in ("flush", "seed_demo", None):
        with pytest.raises(ValueError):
            app.job({"command": command}, None)


def test_parameters_become_settings(app, monkeypatch):
    pages = [{"Parameters": [{"Name": "/booking-sample/SOME_KEY", "Value": "v"}]}]

    class Client:
        def get_paginator(self, name):
            return self

        def paginate(self, **options):
            assert options == {"Path": "/booking-sample", "WithDecryption": True}
            return pages

    monkeypatch.setitem(
        __import__("sys").modules, "boto3", type("boto3", (), {"client": lambda name: Client()})
    )
    monkeypatch.setenv("SOME_KEY", "")
    app.load_parameters("/booking-sample")
    import os

    assert os.environ["SOME_KEY"] == "v"


def test_site_stays_closed_until_it_is_published(rf, settings):
    settings.PREVIEW_KEY = "secret"
    gate = middleware.preview_gate(lambda request: HttpResponse("中身"))
    assert gate(rf.get("/")).status_code == 403
    assert gate(rf.get("/", {"preview": "wrong"})).status_code == 403
    assert gate(rf.post("/webhooks/stripe/")).status_code == 200
    opened = gate(rf.get("/menu/1/", {"preview": "secret"}))
    assert (opened.status_code, opened.url) == (302, "/")
    rf.cookies = opened.cookies
    assert gate(rf.get("/")).content.decode() == "中身"
    settings.PREVIEW_KEY = "changed"
    assert middleware.preview_gate(lambda request: HttpResponse())(rf.get("/")).status_code == 403


def test_gate_is_gone_after_publishing(settings):
    settings.PREVIEW_KEY = ""
    with pytest.raises(middleware.MiddlewareNotUsed):
        middleware.preview_gate(None)
