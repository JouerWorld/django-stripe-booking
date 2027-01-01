# 店舗の予約サイト（見本）

架空の「坂道くつみがき店」の予約サイトです。空き時間の表示、Stripe Checkout での事前の支払い、取り消しと返金、店舗の管理画面までを Django で実装し、AWS で動かしています。

受注した仕事ではなく、自主制作の見本です。店名、メニュー、お客様はすべて架空で、支払いには Stripe のテスト環境だけを使っています。設計と開発には AI を利用しています。

**動いているサイト**: https://d2tf5mljl36qxa.cloudfront.net/about/
会員登録をしなくても、お客様と店舗の両方の画面を操作いただけます。

![予約する日と時刻を選ぶ画面](docs/choose-time.webp)

## 構成

```mermaid
flowchart LR
  visitor[訪問者] --> edge[CloudFront と WAF]
  edge --> web[Lambda: web<br>Django]
  schedule[EventBridge Scheduler] --> job[Lambda: job<br>定期処理]
  web --> db[(PostgreSQL)]
  job --> db
  web --> stripe[Stripe<br>テスト環境]
  job --> stripe
  stripe -- 支払いの通知 --> edge
  web -- 起動時に読む --> keys[パラメータストア<br>暗号化した鍵]
  job --> keys
```

AWS の設定は、CloudFormation の2つのテンプレートにまとめています（[`deploy/stack.yaml`](deploy/stack.yaml)、[`deploy/edge.yaml`](deploy/edge.yaml)）。置き方と運用の手順は [docs/deploy.md](docs/deploy.md) にあります。

## 主な機能

| お客様 | 店舗 |
|---|---|
| 会員登録、ログイン | 1日の予約を席ごとに表示 |
| 空き時間の確認と予約 | 予約の検索、CSV出力 |
| Stripe Checkout での事前の支払い | 取り消しと返金 |
| マイページ、取り消しと全額返金 | お客様ごとの予約数と支払額 |
| 確定、取り消し、前日のお知らせ | 月ごと、メニューごとの売上 |
| | メニュー、席、営業時間、臨時休業の設定 |

## 決済で起きる問題への対処

支払いの有無は通知の中身で決めず、毎回 Stripe に問い合わせて決めます。処理は [`payments/services.py`](payments/services.py) と [`payments/webhook.py`](payments/webhook.py) にあります。

| 起きること | 対処 | 確かめているテスト |
|---|---|---|
| 同じ通知が2回届く | 処理済みの通知は受け取るだけにする。確定と返金は、状態が変わる前の1回だけ通す | `test_same_notice_twice_is_handled_once` |
| 通知が届かない | 戻り画面で照会し、それも通らなければ定期処理が3分後から照会する | `test_lost_notice_is_recovered_by_periodic_check` |
| 通知の処理が失敗する | 500を返して再送してもらい、次の1回で処理する | `test_notice_that_failed_is_handled_on_redelivery` |
| 通知の順番が入れ替わる | 通知の中身で決めず、毎回 Stripe に今の状態を聞く | `test_notice_claiming_payment_is_checked_with_the_service` |
| 期限切れのあとに支払いが分かる | 席が空いていれば取り直し、埋まっていれば返金する | `test_late_payment_*` |
| 返金の通信が途中で切れる | 「手続き中」のまま残し、定期処理が同じ冪等キーでやり直す。二重には返金しない | `test_failed_refund_is_retried`、`test_refund_key_changes_only_after_a_definite_failure` |
| 受け付けられた返金があとで失敗する | `refund.failed` を受けて、店舗の画面に「確認が必要」と出す。Stripe は同じ支払いへの2度目の返金を断るので、出し直さない。返金の依頼がその場で断られたときは、合計3回まで試す | `test_refund_that_*` |
| 支払いの確認より先に返金の通知が届く | 確定する前に返金の有無も聞き、返金済みなら確定しない | `test_refund_notice_before_the_payment_is_known` |
| 支払われた金額が予約と違う | 自動では決めず、席を押さえたまま店舗の画面に出す | `test_wrong_amount_waits_for_the_shop` |
| 片づけの途中でサーバーが落ちる | 支払いの終了と席の解放を一緒に記録し、次の定期処理が続きを行う | `test_crash_while_closing_does_not_keep_the_seat` |
| 支払い待ちの予約を店舗が取り消す | 先に支払い画面を閉じる。直前に支払われていたら返金する | `test_shop_cancelling_*` |
| 同時に同じ時間を申し込まれる | 席を15分単位で押さえ、重複をデータベースの制約で防ぐ | `test_simultaneous_requests_leave_one_booking` |

カード番号は Stripe の画面で入力され、このアプリには届きません。見本のため、本番環境の鍵を設定すると支払いの処理が動かず、`manage.py check` でも知らせます。

次の画面は、手元の模擬の支払いで通知が届かない状況を起こし、照会で予約を確定したときの記録です。

<img src="docs/recovered.webp" width="500" alt="通知が届かなかった予約が、照会によって確定した画面。下に処理の記録が並んでいる">

## セキュリティと運用

| 対象 | 実装 | 場所 |
|---|---|---|
| 鍵の保管 | リポジトリにも Lambda の設定にも書かず、パラメータストアの暗号化した値を起動時に読む。保存するときは画面に出さない | [`config/lambda_app.py`](config/lambda_app.py)、[`deploy/set-secret.sh`](deploy/set-secret.sh) |
| AWS の権限 | Lambda に許すのは、自分のログへの書き込みと、自分の鍵の読み取りだけ | [`deploy/stack.yaml`](deploy/stack.yaml) |
| 大量のアクセス | WAF が、5分に600回を超えた接続元と、攻撃元として知られた接続元を断る | [`deploy/edge.yaml`](deploy/edge.yaml) |
| CloudFront の迂回 | Lambda の URL に直接届いた要求を、CloudFront だけが付ける鍵で見分けて断る | [`config/lambda_app.py`](config/lambda_app.py) |
| 接続元の偽装 | CloudFront の関数が必ず上書きするヘッダーだけを信じる | [`deploy/edge.yaml`](deploy/edge.yaml)、[`accounts/limits.py`](accounts/limits.py) |
| 連続した操作 | ログイン（管理画面を含む）、会員登録、予約の回数を、接続元ごとに10分単位で制限する。接続元のアドレスは、元に戻せない形で記録する | [`accounts/limits.py`](accounts/limits.py) |
| 支払いの通知 | 署名を検証し、合わないものは断る | [`payments/webhook.py`](payments/webhook.py) |
| 画面の権限 | お客様には本人の予約だけを見せる。店舗の利用者は、閲覧だけの人と操作できる人に分け、予約は受け付けない。だれでも開ける見本では、管理画面（`/admin/`）を出さない | [`booking/views.py`](booking/views.py)、[`shop/views.py`](shop/views.py)、[`config/urls.py`](config/urls.py) |
| 費用 | 同時に動く数に上限を置き、多すぎる要求と費用の発生をメールで知らせる | [`deploy/stack.yaml`](deploy/stack.yaml) |
| 置く先の取り違え | アカウント番号の末尾4桁が合わなければ、どのスクリプトも止まる | [`deploy/account.sh`](deploy/account.sh) |
| 緊急停止 | 1つのコマンドで、サイトと定期処理を止める。データは消えない | [`deploy/stop.sh`](deploy/stop.sh) |

## 動かす

Python 3.12 以上が必要です。

```
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
export DJANGO_SETTINGS_MODULE=config.settings_local   # 手元用の設定。公開するサーバーでは使わない
python manage.py migrate
python manage.py seed_demo          # 架空の予約を入れる。--reset で入れ直す
python manage.py runserver
```

http://localhost:8000/about/ から、お客様と店舗の両方の画面を試せます。鍵を設定しなければ、支払いは模擬の画面になり、通知の重複や不達も選んで起こせます。

店の設定を変えるには、`python manage.py createsuperuser` で管理者を作り、`/admin/` を開きます。

## テスト

```
pytest
```

GitHub Actions では、SQLite と PostgreSQL の両方でテストを行います。あわせて [stripe-mock](https://github.com/stripe/stripe-mock) を使い、送る内容が Stripe の API の仕様に合うかを確かめます。手元で同じことをするには、`DATABASE_URL=postgres://...` と `STRIPE_MOCK_URL=http://localhost:12111` を付けて実行します。

## 確かめていないこと、入れていないこと

- Stripe のテスト環境では、支払い、取り消し、Stripe の管理画面からの返金、あとから失敗する返金を、動いているサイトで確かめました（2026年12月29日）。断られるカードと、返金の失敗をすぐ店舗に任せるように直したあとの動きは、自動テストだけで確かめています。
- Stripe の本番環境では動かしていません。
- 返金の失敗の通知が、再送も含めて一度も届かなければ、失敗に気づけません。
- パスワードの再設定、SNSアカウントでのログイン、定期課金は入れていません。
- 実際の店で使うには、特定商取引法に基づく表記、利用規約、個人情報の扱いの掲示が別に必要です。

## 利用について

実装の例としてご覧いただくために公開しています。閲覧と、内容を確かめるために手元で動かすことは、ご自由にどうぞ。GitHub の利用規約で認められている範囲を除き、それ以外の複製、改変、再配布、業務での利用は許諾していません。

見出しの書体 [Kaisei Decol](https://github.com/Font-Kai/Kaisei) は、[SIL Open Font License 1.1](static/fonts/OFL.txt) に従って同梱しています。

## お問い合わせ

このリポジトリでは、Issue と Pull Request を受け付けておらず、連絡先も載せていません。クラウドソーシングのサイトからご覧の方は、そのサイトのメッセージでご連絡ください。
