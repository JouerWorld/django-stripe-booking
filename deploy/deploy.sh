#!/usr/bin/env bash
# AWS に見本のサイトを置く。何度実行しても同じ結果になる。
#
#   AWS_PROFILE=... AWS_ACCOUNT_SUFFIX=... ALARM_EMAIL=... deploy/deploy.sh
#
# 先に dist/app.zip を作り、deploy/set-secret.sh database まで済ませておく。
# 鍵の値は画面に出さない。
set -euo pipefail
cd "$(dirname "$0")/.."
. deploy/account.sh
: "${ALARM_EMAIL:?警告を受け取るメールアドレスを ALARM_EMAIL に入れてください}"
test -f dist/app.zip || { echo "先に deploy/build.sh を実行してください"; exit 1; }

put_random() {
  if ! has "$1"; then
    openssl rand -hex 32 | put "$1"
    echo "$1 を作りました"
  fi
}
run_job() {
  local out error; out=$(mktemp)
  error=$(aws lambda invoke --function-name "$STACK-job" --cli-binary-format raw-in-base64-out \
    --cli-read-timeout 310 --payload "{\"command\": \"$1\"}" --query FunctionError --output text "$out")
  if [ "$error" != None ]; then echo "$1 に失敗しました"; cat "$out"; exit 1; fi
  echo "$1 が済みました"
}
# 2つ目からの引数は「名前=値」。鍵をコマンドの引数に書かないよう、標準入力で渡す
stack() {
  local file=$1; shift
  python3 -c 'import json, sys; print(json.dumps(sys.argv[1:] + sys.stdin.read().split()))' "$@" |
    aws cloudformation deploy --template-file "deploy/$file" --capabilities CAPABILITY_IAM \
      --no-fail-on-empty-changeset --tags "$TAG=1" --parameter-overrides file:///dev/stdin \
      --stack-name "$([ "$file" = edge.yaml ] && echo "$STACK-edge" || echo "$STACK")" \
      --region "$([ "$file" = edge.yaml ] && echo us-east-1 || echo "$AWS_REGION")"
}
app() {
  stack stack.yaml "AlarmEmail=$ALARM_EMAIL" "ScheduleState=$1" "DeployedAt=$(date -u +%FT%TZ)" \
    "DomainName=${DOMAIN_NAME:-}" </dev/null
}
output() {
  aws cloudformation describe-stacks --stack-name "$1" --region "$2" --output text \
    --query "Stacks[0].Outputs[?OutputKey=='$3'].OutputValue"
}

if ! has DATABASE_URL; then echo "/$STACK/DATABASE_URL がありません"; exit 1; fi
put_random ORIGIN_KEY
# 最初は合言葉を知る人にだけ見せる。公開するために PREVIEW_KEY を消したあとは、作り直さない
if ! has SECRET_KEY; then put_random PREVIEW_KEY; put_random SECRET_KEY; fi

if ! aws cloudformation describe-stacks --stack-name "$STACK" >/dev/null 2>&1; then
  # 同時に動ける数は、同じアカウントのサービス全部で分け合う
  free=$(aws lambda get-account-settings --query AccountLimit.UnreservedConcurrentExecutions --output text)
  if [ "$free" -lt 200 ]; then echo "同時に動ける数の残りが $free しかないため止めました"; exit 1; fi
  app DISABLED
fi

for name in web job; do
  aws lambda update-function-code --function-name "$STACK-$name" --zip-file fileb://dist/app.zip --query CodeSha256 --output text
  aws lambda wait function-updated-v2 --function-name "$STACK-$name"
done

run_job migrate
run_job seed
run_job check
app ENABLED
# スタックの更新で、中身が仮のものに戻っていないことを確かめる
expected=$(openssl dgst -sha256 -binary dist/app.zip | base64)
for name in web job; do
  actual=$(aws lambda get-function-configuration --function-name "$STACK-$name" --query CodeSha256 --output text)
  if [ "$actual" != "$expected" ]; then echo "$name の中身が dist/app.zip と違います"; exit 1; fi
done

web_host=$(output "$STACK" "$AWS_REGION" WebHost)
if [[ "$web_host" != *.lambda-url.* ]]; then echo "関数の URL が分かりません: $web_host"; exit 1; fi
aws ssm get-parameter --name "/$STACK/ORIGIN_KEY" --with-decryption --query Parameter.Value --output text | sed 's/^/OriginKey=/' |
  stack edge.yaml "WebHost=$web_host" "DomainName=${DOMAIN_NAME:-}" "CertificateArn=${CERTIFICATE_ARN:-}"

aws ce update-cost-allocation-tags-status --region us-east-1 \
  --cost-allocation-tags-status "TagKey=$TAG,Status=Active" --query Errors --output text ||
  echo "費用の札はまだ有効にできません。置いてから1日ほどたって、もう一度実行してください"
output "$STACK-edge" us-east-1 SiteUrl
if has PREVIEW_KEY; then echo "合言葉を知る人だけが開けます"; else echo "だれでも開けます"; fi
