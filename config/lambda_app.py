"""AWS Lambda で動かすための入口。ほかのサーバーでは使わない。

web  訪問者の要求。CloudFront から届く
job  定期処理と、置いた直後の準備。EventBridge か管理者が呼ぶ
"""

import os
from hmac import compare_digest


def load_parameters(path):
    """鍵は設定ファイルにも環境変数にも書かず、パラメータストアの暗号化した値から読む。"""
    import boto3  # Lambda に最初から入っている

    pages = boto3.client("ssm").get_paginator("get_parameters_by_path")
    for page in pages.paginate(Path=path, WithDecryption=True):
        for item in page["Parameters"]:
            os.environ[item["Name"].rsplit("/", 1)[1]] = item["Value"]


if os.environ.get("PARAMETER_PATH"):
    load_parameters(os.environ["PARAMETER_PATH"])

from apig_wsgi import make_lambda_handler  # noqa: E402
from django.core.management import call_command  # noqa: E402

from .wsgi import application  # noqa: E402

JOBS = {
    "migrate": ["migrate", "--noinput"],
    "seed": ["seed_demo"],
    "reset": ["seed_demo", "--reset"],
    "run_periodic": ["run_periodic"],
    "check": ["check", "--deploy"],
}


class BehindCloudFront:
    """CloudFront を通らずに直接届いた要求を断る。

    直接届く要求を通すと、接続元を偽って回数の制限を外せてしまう。
    訪問者の接続元とホスト名は、CloudFront の関数（deploy/edge.yaml）が必ず上書きするヘッダーで受け取る。
    """

    def __init__(self, app, key):
        if not key:
            raise RuntimeError("ORIGIN_KEY が必要です。")
        self.app, self.key = app, key.encode()

    def __call__(self, environ, start_response):
        if not compare_digest(environ.pop("HTTP_X_ORIGIN_KEY", "").encode(), self.key):
            start_response("403 Forbidden", [("Content-Type", "text/plain")])
            return [b"Forbidden"]
        # /static/ の要求には付かない
        environ["HTTP_HOST"] = environ.pop("HTTP_X_VIEWER_HOST", "")
        environ["REMOTE_ADDR"] = environ.pop("HTTP_X_VIEWER_IP", "")
        return self.app(environ, start_response)


_web = make_lambda_handler(BehindCloudFront(application, os.environ.get("ORIGIN_KEY")), binary_support=True)


def web(event, context):
    if event.get("warm"):
        return "ok"  # 最初の表示を待たせないよう、定期的に起こしておく
    # X_Viewer_Ip は、アプリに届くと X-Viewer-Ip と同じ名前になる。訪問者が本物を上書きできないよう落とす
    event["headers"] = {k: v for k, v in event["headers"].items() if "_" not in k}
    return _web(event, context)


def job(event, context):
    name = event.get("command")
    if name not in JOBS:
        raise ValueError(f"この処理は呼べません: {name}")
    call_command(*JOBS[name])
    return name
