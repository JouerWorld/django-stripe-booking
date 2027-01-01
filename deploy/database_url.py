"""標準入力のパスワードから、データベースの接続先を作る。set-secret.sh が使う。"""

import os
import sys
from urllib.parse import quote

password = sys.stdin.read().strip()
if not password:
    sys.exit("パスワードが空です")
user = quote(os.environ["DB_USER"], safe="")
print(f"postgres://{user}:{quote(password, safe='')}@{os.environ['DB_HOST']}:5432/postgres?sslmode=require")
