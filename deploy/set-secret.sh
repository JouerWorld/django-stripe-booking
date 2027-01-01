#!/usr/bin/env bash
# 本人だけが知っている鍵を、画面に出さずに受け取り、パラメータストアに入れる。
#
#   AWS_PROFILE=... AWS_ACCOUNT_SUFFIX=... deploy/set-secret.sh new-database-password
#   AWS_PROFILE=... AWS_ACCOUNT_SUFFIX=... deploy/set-secret.sh database <接続先のホスト> <利用者名>
#   AWS_PROFILE=... AWS_ACCOUNT_SUFFIX=... deploy/set-secret.sh stripe-key
#   AWS_PROFILE=... AWS_ACCOUNT_SUFFIX=... deploy/set-secret.sh stripe-webhook https://サイト
#
# Mac では窓が開く。形の違う値は保存しない。
# new-database-password は、新しいパスワードを作ってクリップボードに入れる（Mac だけ）。
# Supabase の画面に貼り付けてデータベースを作ったあと、database で接続先を保存する。
# stripe-webhook は、保存済みの鍵で通知の送り先を Stripe に登録し、署名シークレットを保存する。
set -euo pipefail
cd "$(dirname "$0")/.."
. deploy/account.sh

ask() {
  if command -v osascript >/dev/null; then
    osascript -e 'on run argv' \
      -e 'set answer to display dialog (item 1 of argv) default answer "" with hidden answer with title "見本の予約サイト" giving up after 3000' \
      -e 'if gave up of answer then error "時間切れです"' \
      -e 'return text returned of answer' -e 'end run' "$1"
  else
    read -r -s -p "$1: " value && echo >&2 && printf %s "$value"
  fi
}

# 形が合うものだけを通す
only() {
  python3 -c 'import re, sys
value = sys.stdin.read().strip()
if not re.fullmatch(sys.argv[1], value):
    sys.exit(sys.argv[2] + "ではないため、保存しませんでした")
print(value)' "$1" "$2"
}

case "${1:-}" in
  new-database-password)
    value=$(openssl rand -hex 24)
    printf %s "$value" | put DATABASE_PASSWORD overwrite
    osascript -e 'set answer to display dialog "Supabase のデータベースのパスワードを新しく作りました。「コピー」を押したら、Chrome の Supabase の画面で Database password の欄に貼り付け、Create new project を押してください。" with title "見本の予約サイト" buttons {"やめる", "コピー"} default button "コピー" cancel button "やめる" giving up after 3000' \
      -e 'if gave up of answer then error "時間切れです"' >/dev/null
    printf %s "$value" | pbcopy
    echo "新しいパスワードを保存し、クリップボードに入れました"
    exit ;;
  database)
    name=DATABASE_URL
    export DB_HOST=${2:?接続先のホスト} DB_USER=${3:?利用者名}
    value=$(aws ssm get-parameter --name "/$STACK/DATABASE_PASSWORD" --with-decryption --query Parameter.Value --output text |
      python3 deploy/database_url.py) ;;
  stripe-key)
    name=STRIPE_SECRET_KEY
    value=$(ask "Stripe のテスト環境のシークレットキー（sk_test_ か rk_test_ で始まるもの）を貼り付けてください" |
      only '(sk|rk)_test_\w+' "テスト環境のシークレットキー") ;;
  stripe-webhook)
    name=STRIPE_WEBHOOK_SECRET
    value=$(aws ssm get-parameter --name "/$STACK/STRIPE_SECRET_KEY" --with-decryption --query Parameter.Value --output text |
      python3 deploy/stripe_webhook.py "${2:?サイトのアドレス}") ;;
  *) sed -n '2,13p' "$0"; exit 1 ;;
esac
printf %s "$value" | put "$name" overwrite
echo "$name を保存しました"
# パスワードは接続先の中に入ったので、単独では残さない
test "$name" != DATABASE_URL || aws ssm delete-parameter --name "/$STACK/DATABASE_PASSWORD"
