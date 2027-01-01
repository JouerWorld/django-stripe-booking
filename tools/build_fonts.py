"""見出しの書体を2つに分けて書き出す。

いま画面で使っている文字だけの小さな1枚と、残りの漢字の1枚に分ける。
設定画面でメニュー名を変えたときだけ、残りの1枚が読み込まれる。

使い方: python tools/build_fonts.py <KaiseiDecol-Bold.ttf>   （pip install fonttools brotli）
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FONTS = ROOT / "static/fonts"


def jis_level1():
    chars = {chr(c) for c in range(0x20, 0x7F)}
    for high in range(0xA1, 0xA1 + 47):
        for low in range(0xA1, 0xFF):
            try:
                chars.add(bytes([high, low]).decode("euc_jp"))
            except UnicodeDecodeError:
                pass
    return chars


def used():
    files = [*ROOT.glob("templates/**/*.html"), *ROOT.glob("booking/management/commands/seed_demo.py")]
    chars = {c for f in files for c in f.read_text()} | {chr(c) for c in range(0x3041, 0x30FF)}
    return chars | {chr(c) for c in range(0x20, 0x7F)}


def ranges(chars):
    points, result = sorted(map(ord, chars)), []
    for p in points:
        if result and result[-1][1] == p - 1:
            result[-1][1] = p
        else:
            result.append([p, p])
    return ",".join(f"U+{a:X}" if a == b else f"U+{a:X}-{b:X}" for a, b in result)


if __name__ == "__main__":
    everything = jis_level1()
    main = everything & used()
    css = []
    for name, chars in (("main", main), ("rest", everything - main)):
        unicodes = ranges(chars)
        subprocess.run(
            ["pyftsubset", sys.argv[1], f"--unicodes={unicodes}", "--flavor=woff2",
             f"--output-file={FONTS / f'kaisei-decol-{name}.woff2'}"],
            check=True,
        )  # fmt: skip
        css.append(
            f'@font-face {{ font-family: "Kaisei Decol"; src: url("../fonts/kaisei-decol-{name}.woff2") '
            f'format("woff2"); font-weight: 700; font-display: swap; unicode-range: {unicodes}; }}\n'
        )
    (ROOT / "static/css/fonts.css").write_text("".join(css))
