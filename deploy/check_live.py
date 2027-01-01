"""置いたサイトを、訪問者と同じ通り道で確かめる。予約を1件作り、模擬の支払いをして、取り消す。

Stripe につないであるときは、支払わずに取り消すところまでを確かめる。支払いと返金は、
docs/deploy.md の「Stripe のテスト環境で確かめる」のとおり、ブラウザで確かめる。

  aws ssm get-parameter --name /booking-sample/PREVIEW_KEY --with-decryption \\
    --query Parameter.Value --output text | python3 deploy/check_live.py https://サイト

合言葉は標準入力から受け取り、画面に出さない。だれでも開ける状態のときは、空の行を渡す。
最後に入口を押しすぎて回数の制限を確かめるので、同じ接続からは10分ほど入口が使えなくなる。
"""

import re
import socket
import sys
import time
from html import unescape
from http.cookiejar import CookieJar
from urllib.error import HTTPError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener

SITE, KEY = sys.argv[1].rstrip("/"), sys.stdin.readline().strip()
SPOOF = ("X-Forwarded-For", "X_Forwarded_For", "X-Viewer-Ip", "X_Viewer_Ip")
failed = []


def check(name, ok, note=""):
    print("○" if ok else "×", name, note)
    if not ok:
        failed.append(name)


class Visitor:
    def __init__(self):
        class Stay(HTTPRedirectHandler):
            def redirect_request(self, *args):
                return None

        self.jar = CookieJar()
        self.opener = build_opener(HTTPCookieProcessor(self.jar), Stay)

    def open(self, path, data=None, headers=None):
        """(状態, 行き先, 本文) を返す。行き先は同じサイトの中だけを追う。"""
        url = urljoin(SITE + "/", path)
        assert urlsplit(url).netloc == urlsplit(SITE).netloc
        body = urlencode(data).encode() if data is not None else None
        try:
            response = self.opener.open(Request(url, body, {"Referer": url} | (headers or {})), timeout=30)
        except HTTPError as error:
            response = error
        with response:
            return (
                response.status,
                response.headers.get("Location", ""),
                response.read().decode("utf8", "replace"),
            )

    def post(self, page, action="", headers=None, **data):
        token = re.search(r'csrfmiddlewaretoken" value="([^"]+)', self.open(page)[2])[1]
        return self.open(action or page, data | {"csrfmiddlewaretoken": token}, headers)

    def enter(self):
        if KEY:
            self.open("/?" + urlencode({"preview": KEY}))
        return self


def booking():
    visitor = Visitor().enter()
    check("お客様として入れる", visitor.post("/about/", "/account/demo/customer/", next="/")[0] == 302)
    menu = re.search(r"/menu/\d+/", visitor.open("/")[2])[0]
    for day in re.findall(r"\?date=[\d-]+", visitor.open(menu)[2])[1:]:
        slot = re.search(r'/menu/\d+/confirm/\?at=[^"]+', visitor.open(menu + day)[2])
        if slot:
            break
    page = unescape(slot[0])
    status, checkout, _ = visitor.post(page, at=page.split("at=")[1])
    if urlsplit(checkout).netloc == "checkout.stripe.com":
        check("予約すると Stripe の支払い画面へ進む", status == 302)
        detail = re.search(r"/bookings/[0-9a-f-]{36}/", visitor.open("/mypage/")[2])[0]
        visitor.post(detail, urljoin(detail, "cancel/"))
        return check("支払わずにやめると席が空く", "席を空けました" in visitor.open(detail)[2])
    check("予約すると支払いへ進む", status == 302 and "/demo-checkout/" in checkout)
    _, done, _ = visitor.post(checkout, scenario="normal")
    status, detail, body = visitor.open(done)
    detail = detail or re.search(r"/bookings/[0-9a-f-]{36}/", body)[0]
    check(
        "支払うと予約が確定する",
        "予約が確定" in visitor.open(detail)[2] or "取り消して返金" in visitor.open(detail)[2],
    )
    visitor.post(detail, urljoin(detail, "cancel/"))
    check(
        "取り消すと返金される",
        "返金" in visitor.open(detail)[2] and "取り消して返金を受ける" not in visitor.open(detail)[2],
    )


def shop():
    visitor = Visitor().enter()
    check("店舗の画面に入れる", visitor.post("/about/", "/account/demo/shop/")[0] == 302)
    pages = (
        "/shop/",
        "/shop/bookings/",
        "/shop/customers/",
        "/shop/sales/",
        "/shop/events/",
        "/shop/bookings.csv",
    )
    answers = {page: visitor.open(page)[0] for page in pages}
    check(
        "店舗の画面が全部開く",
        set(answers.values()) == {200},
        "" if set(answers.values()) == {200} else answers,
    )
    menu = re.search(r"/menu/\d+/", visitor.open("/")[2])[0]
    check("店舗の利用者では予約できない", visitor.open(menu + "confirm/")[1] == "/about/")
    check("管理画面は出さない", visitor.open("/admin/login/")[0] == 404)


def speed():
    visitor = Visitor().enter()
    for path in ("/", "/about/"):
        times = []
        for _ in range(6):
            start = time.monotonic()
            status, _, _ = visitor.open(path)
            times.append(round((time.monotonic() - start) * 1000))
        check(f"{path} が開く", status == 200, f"{sorted(times)} ミリ秒")


def limit(family, name):
    """接続元を偽るヘッダーを毎回変えながら、入口を14回押す。"""
    original = socket.getaddrinfo
    socket.getaddrinfo = lambda host, port, _=0, *rest, **more: original(host, port, family, *rest, **more)
    try:
        answers = []
        for i in range(14):
            fake = {header: f"9.9.{len(header)}.{i}" for header in SPOOF}
            answers.append(Visitor().enter().post("/about/", "/account/demo/customer/", headers=fake)[0])
    except OSError as error:
        return print("－", f"{name} ではつながらないため、確かめていない: {error}")
    finally:
        socket.getaddrinfo = original
    check(f"{name}: 接続元を偽っても回数の制限が効く", 429 in answers and answers[-1] == 429, answers)
    return answers.count(302)


if KEY:
    for path in ("/", "/about/", "/admin/", "/shop/"):
        check(f"合言葉なしの {path} は開かない", Visitor().open(path)[0] == 403)
speed()
booking()
shop()
first = limit(socket.AF_INET, "IPv4")
second = limit(socket.AF_INET6, "IPv6")
if first is not None and second is not None:
    check("別の接続元は別に数える", second > 0, f"IPv4 で{first}回、続けて IPv6 で{second}回通った")
sys.exit(f"{len(failed)}件が期待と違います" if failed else 0)
