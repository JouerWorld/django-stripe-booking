#!/usr/bin/env bash
# Lambda に置く zip を dist/app.zip に作る。コミット済みの内容だけを入れる。
# uv が要る。Python 3.13 と部品は dist/ の中だけに入れ、パソコンの設定は変えない。
set -euo pipefail
cd "$(dirname "$0")/.."

rm -rf dist && mkdir -p dist/app
git archive HEAD accounts booking config payments shop static templates manage.py | tar -x -C dist/app

export UV_PYTHON_INSTALL_DIR=$PWD/dist/python UV_CACHE_DIR=$PWD/dist/cache UV_PYTHON_INSTALL_BIN=0
uv venv --quiet --python 3.13 dist/venv
uv pip install --quiet --python dist/venv -r requirements-lambda.txt
# 手元の設定を引き継ぐと、画像やCSSが欠けたままできてしまう
(cd dist/app && env -i PATH="$PATH" SECRET_KEY=build ../venv/bin/python manage.py collectstatic --noinput --verbosity 0)
test -s dist/app/staticfiles/staticfiles.json
rm -rf dist/app/static

# Lambda（arm64、Python 3.13）で動く部品を入れる。作る側のOSの部品は混ぜない
uv pip install --quiet --python dist/venv --target dist/app --python-platform aarch64-manylinux_2_28 \
  --python-version 3.13 --only-binary :all: -r requirements-lambda.txt
rm -rf dist/app/bin dist/app/gunicorn*
find dist/app -name __pycache__ -type d -prune -exec rm -rf {} +

(cd dist/app && zip -q -r -X ../app.zip .)
echo "dist/app.zip $(du -h dist/app.zip | cut -f1) $(git rev-parse --short HEAD)"
