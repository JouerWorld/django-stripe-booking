# shellcheck shell=bash
# ほかの sh から読み込む。使う AWS アカウントを取り違えたまま進まないようにする
: "${AWS_PROFILE:?使うプロファイルを AWS_PROFILE に入れてください}"
: "${AWS_ACCOUNT_SUFFIX:?置く先のアカウント番号の末尾4桁を AWS_ACCOUNT_SUFFIX に入れてください}"
export AWS_PROFILE AWS_REGION=ap-northeast-1 AWS_PAGER=""
# 環境変数に別の鍵があると、プロファイルより優先されてしまう
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN

STACK=booking-sample
account=$(aws sts get-caller-identity --query Account --output text)
if [ "${#AWS_ACCOUNT_SUFFIX}" -ne 4 ] || [ "${account: -4}" != "$AWS_ACCOUNT_SUFFIX" ]; then
  echo "$AWS_PROFILE は末尾 ${account: -4} のアカウントです。$AWS_ACCOUNT_SUFFIX ではないため止めました" >&2
  exit 1
fi
unset account

# 通信や権限の失敗を「ない」と取り違えて鍵を作り直さないよう、ほかの失敗では止まる
has() {
  local error
  error=$(aws ssm get-parameter --name "/$STACK/$1" --query Parameter.Name --output text 2>&1 >/dev/null) && return
  case "$error" in *ParameterNotFound*) return 1 ;; esac
  echo "$error" >&2
  exit 1
}
# 費用の集計に使う札。このアプリだけの名前にして、同じアカウントのほかの札と混ざらないようにする
TAG=booking-sample

# 値は標準入力から受け取る。コマンドの引数に書くと、ほかのプログラムから見えてしまう。
# 2つ目の引数に overwrite を付けたときだけ、すでにある値を置き換える
put() {
  local value; value=$(cat)
  if [ -z "$value" ]; then echo "空のため、$1 は保存しませんでした" >&2; return 1; fi
  printf %s "$value" | aws ssm put-parameter --name "/$STACK/$1" --type SecureString \
    --value file:///dev/stdin ${2:+"--$2"} --output text >/dev/null || return
  aws ssm add-tags-to-resource --resource-type Parameter --resource-id "/$STACK/$1" --tags "Key=$TAG,Value=1"
}
