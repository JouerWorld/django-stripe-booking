"""通知の送り先を登録する deploy/stripe_webhook.py。Stripe には問い合わせずに確かめられる範囲。"""

import re
import subprocess
import sys
from pathlib import Path

import pytest
import stripe

SCRIPT = Path(__file__).parent.parent / "deploy" / "stripe_webhook.py"


def run(key, address):
    # 問い合わせまで進んでも、外には出さない
    return subprocess.run(
        [sys.executable, SCRIPT, address],
        input=key,
        capture_output=True,
        text=True,
        env={"STRIPE_API_BASE": "http://127.0.0.1:9", "PYTHONIOENCODING": "utf8"},
    )


def test_api_version_matches_the_library():
    assert re.search(r'^VERSION = "(.+?)"', SCRIPT.read_text(), re.M)[1] == stripe.api_version


@pytest.mark.parametrize(
    "address",
    [
        "https://example.com/?preview=himitsu",
        "https://example.com/about/",
        "https://example.com#x",
        "http://example.com",
        "example.com",
    ],
)
def test_only_a_bare_address_is_registered(address):
    result = run("sk_test_123", address)
    assert result.returncode and "登録しませんでした" in result.stderr and not result.stdout


def test_live_key_is_refused():
    result = run("sk_live_123", "https://example.com")
    assert result.returncode and "テスト環境の鍵ではない" in result.stderr
    assert "sk_live_123" not in result.stdout + result.stderr
