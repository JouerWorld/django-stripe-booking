"""Stripe のテスト環境に通知の送り先を登録し、署名シークレットを標準出力に書く。set-secret.sh が使う。

鍵は標準入力から受け取る。同じ送り先が登録済みなら、シークレットは二度と見られないので、止めて知らせる。
"""

import json
import os
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

VERSION = "2026-12-16.endive"  # requirements.txt の stripe が使う版と同じにする
EVENTS = (
    "checkout.session.completed",
    "checkout.session.expired",
    "charge.refunded",
    "refund.failed",
    "refund.updated",
)
API = os.environ.get("STRIPE_API_BASE", "https://api.stripe.com") + "/v1/webhook_endpoints"

key, site = sys.stdin.read().strip(), urlsplit(sys.argv[1])
if site.scheme != "https" or not site.hostname or f"https://{site.netloc}" != sys.argv[1].rstrip("/"):
    sys.exit("サイトのアドレスは https://ホスト名 だけを渡してください。登録しませんでした")
url = f"https://{site.netloc}/webhooks/stripe/"
if not key.startswith(("sk_test_", "rk_test_")):
    sys.exit("テスト環境の鍵ではないため、登録しませんでした")


def call(address, data=None):
    headers = {"Authorization": f"Bearer {key}", "Stripe-Version": VERSION}
    try:
        with urlopen(Request(address, data and urlencode(data).encode(), headers), timeout=30) as response:
            return json.load(response)
    except HTTPError as error:
        sys.exit(f"Stripe が断りました: {json.load(error)['error'].get('message', error.code)}")


if any(e["url"] == url for e in call(API + "?limit=100")["data"]):
    sys.exit(
        f"{url} は登録済みです。シークレットを入れ直すときは、Stripe の画面で消してからやり直してください"
    )
data = [("url", url), ("api_version", VERSION), ("description", "booking-sample")]
print(call(API, data + [("enabled_events[]", event) for event in EVENTS])["secret"])
