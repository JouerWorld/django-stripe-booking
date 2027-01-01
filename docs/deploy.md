# 公開と運用の手順

構成と、動かし方の入口は [README](../README.md) にあります。

## AWS に置く

CloudFront、Lambda、EventBridge Scheduler で動かし、データベースは外の PostgreSQL（Supabase の東京）を使います。作るものは2つのスタックに分かれます。スタックを消せばなくなり、残るのはパラメータストアの `/booking-sample/` の鍵だけです。

| スタック | 地域 | 中身 |
|---|---|---|
| `booking-sample`（`deploy/stack.yaml`） | 東京 | アプリ、定期処理、警報、予算の通知 |
| `booking-sample-edge`（`deploy/edge.yaml`） | us-east-1 | CloudFront、WAF、CloudFront の定額プランの無料枠 |

使うのは aws CLI、[uv](https://docs.astral.sh/uv/)、git、zip、openssl、python3 です。別のアカウントに置いてしまわないよう、プロファイルとアカウント番号の末尾4桁を必ず指定します。合わなければ止まります。

```
export AWS_PROFILE=... AWS_ACCOUNT_SUFFIX=0000
deploy/build.sh                                          # dist/app.zip を作る（コミット済みの内容だけが入る）
deploy/set-secret.sh new-database-password                # 作ったパスワードを Supabase の画面に貼り付ける（Mac）
deploy/set-secret.sh database <プーラーのホスト> <利用者名>  # 接続先を保存する
ALARM_EMAIL=... deploy/deploy.sh                          # 何度実行しても同じ結果になる
```

- 置いたあとは `deploy/check_live.py` で、実際のサイトの予約、支払い、返金、店舗の画面、回数の制限を通しで確かめる（使い方はファイルの先頭）。
- `dist/app.zip` は、別のコンピューターで作って持ってきてもよい。
- 最初は `PREVIEW_KEY` が自動で作られ、合言葉を知らない人は開けない。公開するときは `/booking-sample/PREVIEW_KEY` を消して、`deploy/deploy.sh` を実行する。だれが開けるかは、最後の行に出る。
- Supabase は、直接の接続先が IPv6 だけなので、プーラーの Session mode（ポート5432）につなぐ。Data API は使わないので切っておく。
- Stripe につなぐときは、`deploy/set-secret.sh stripe-key` で鍵を入れ、`deploy/set-secret.sh stripe-webhook https://サイト` で通知の送り先を登録し、`deploy/deploy.sh` を実行する。3つは続けて行う。鍵だけを保存した状態で Lambda が新しく起動すると、支払いと通知の処理が止まる。テスト環境の鍵でなければ保存しない。鍵を変えたときも `deploy/deploy.sh` で読み直される。
- Lambda の関数の URL に直接届いた要求は断る。CloudFront だけが知っている `ORIGIN_KEY` で見分ける。
- 訪問者の接続元は、CloudFront の関数が付ける `X-Viewer-Ip` で見分ける。`X-Forwarded-For` は使わないので、`TRUSTED_PROXY_COUNT` は0のままでよい。

### 費用と悪用への備え

- CloudFront は[定額プランの無料枠](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/flat-rate-pricing-plan.html)で動かすので、大量に見られても追加の請求がない。この枠では、独自のキャッシュや転送の決まりは使えない。
- WAF が、5分に600回を超えた接続元と、攻撃元として知られた接続元を断る。
- 従量で請求されうるのは、Lambda とその記録（CloudWatch Logs）。同時に動く数を web は5、job は1に制限し、同じアカウントのほかのサービスへの影響も抑える。
- 定期処理の失敗、多すぎる要求、費用の発生は、`ALARM_EMAIL` に届く。最初に AWS から届く確認のメールで、受け取りを承認する。
- 警報が鳴っても自動では止まらない。すぐに止めるときは `deploy/stop.sh`、戻すときは `deploy/stop.sh resume`。データは消えない。

## 見本を荒らされないための決まり

だれでもログインせずに試せるため、`DEMO_MODE=1` では次のように制限します。

- 会員登録の名前は受け付けず「見本のお客様」にする。店舗の画面は、ほかの訪問者も見るため。
- 管理画面（`/admin/`）は出さない。手元（`DEBUG=1`）では開ける。
- 店舗の入口から入った人の予約は受け付けない。全員が同じ利用者になり、互いの予約が見えるため。
- 入口、会員登録、ログイン、予約の回数を、接続元ごとに10分単位で制限する。接続元のアドレスは元に戻せない形で記録し、1日で消す。
- 訪問者の予約が40件を超えたら、古いものから取り消して席を空ける。

## Stripe のテスト環境につなぐ

1. `.env.example` を見て、環境変数 `STRIPE_SECRET_KEY`（`sk_test_` か `rk_test_` で始まるもの）と `STRIPE_WEBHOOK_SECRET` を設定する。
2. 通知の送り先に `/webhooks/stripe/` を登録し、`checkout.session.completed`、`checkout.session.expired`、`charge.refunded`、`refund.failed`、`refund.updated` を選ぶ。
3. `python manage.py seed_demo --reset` で入れ直す。模擬の支払い画面で作った予約は、Stripe には存在しない。残っていても模擬のまま片づくので、処理は止まらない。鍵を外して模擬画面に戻すときも、同じように入れ直す。

## Stripe のテスト環境で確かめる

カード番号の入力はブラウザで行う。本物のカードは使わない（Stripe の規約で禁じられている）。

| カード番号 | することと、期待する結果 |
|---|---|
| 4242 4242 4242 4242 | 支払うと予約が確定する。Stripe の管理画面から全額を返金すると、予約も取り消される |
| 4000 0000 0000 5126 | 支払って、サイトで予約を取り消す。いったん返金され、数分後に失敗の通知が届いて、店舗の確認待ちになる |
| 4000 0000 0000 0002 | Stripe の画面で断られ、予約は支払い待ちのまま残る |

届いた通知は、店舗の画面の「Stripeの通知」に出る。同じ Stripe を使うほかのサイトの通知は、記録せずに無視する（サーバーの記録にだけ残る）。

## 定期処理

`python manage.py run_periodic` を5分ごとに動かします。支払いの照合、返金のやり直し、前日のお知らせ、古い記録の削除を行います。使っていない間はデータベースが止まる無料枠では、枠を使い切らないよう30分ごとにします。

## AWS を使わずに公開する

設定は `.env.example` の環境変数で渡します。何も設定しなければ `DEBUG` と `DEMO_MODE` は0で、`SECRET_KEY` がないと起動しません。

```
python manage.py migrate && python manage.py collectstatic --noinput
gunicorn config.wsgi --timeout 60
```

- 手前のプロキシが `X-Forwarded-Proto` を必ず上書きすることを確かめる。このアプリは、その値で HTTPS かどうかを決める。
- `TRUSTED_PROXY_COUNT` に手前のプロキシの数を入れる。0のままだと、訪問者全員を同じ接続元とみなして回数を制限する。
- 見本として公開するとき（`DEMO_MODE=1`）は、`python manage.py seed_demo --reset` を毎日1回動かす。予約、支払い、お客様、臨時休業を消して入れ直す。店舗の利用者とメニューは残る。
- 公開の前に自分だけで確かめるときは、`PREVIEW_KEY` に長い合言葉を入れる。`/?preview=合言葉` を開いたブラウザだけが、7日間中を見られる。Stripe の通知は合言葉がなくても届く。
