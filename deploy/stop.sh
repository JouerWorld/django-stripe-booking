#!/usr/bin/env bash
# 悪用や故障のとき、サイトと定期処理をすぐに止める。データは消えない。
#
#   AWS_PROFILE=... AWS_ACCOUNT_SUFFIX=... deploy/stop.sh          止める
#   AWS_PROFILE=... AWS_ACCOUNT_SUFFIX=... deploy/stop.sh resume   元に戻す
set -euo pipefail
cd "$(dirname "$0")/.."
. deploy/account.sh

case "${1:-stop}" in
  stop) web=0 job=0 ;;
  resume) web=5 job=1 ;; # stack.yaml と同じ数
  *) sed -n '2,5p' "$0"; exit 1 ;;
esac
aws lambda put-function-concurrency --function-name "$STACK-web" --reserved-concurrent-executions "$web" --output text
aws lambda put-function-concurrency --function-name "$STACK-job" --reserved-concurrent-executions "$job" --output text
echo "web を $web、job を $job にしました"
