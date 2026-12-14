#!/usr/bin/env python3
"""產生程式圖示 ui/assets/scs.png（256px）與 scs.ico（16～256 多種尺寸）。

圖示（v1.1.2 起）：SSMC 標誌（音符＋打勾＋「SSMC」字樣），原圖為去背 PNG：packaging/icon_source.png。
做法：裁掉四周透明邊（保留淡淡的光暈）、補成正方形，再縮成各種尺寸；透明背景全程保留。
  python tools/make_icon.py [預覽圖.png]
"""
import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRect, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "packaging" / "icon_source.png"
OUT = ROOT / "ui" / "assets"
SIZES = (16, 24, 32, 48, 64, 128, 256)
ALPHA_CUT = 8          # 透明度低於這個值當作背景（原圖四周有極淡的光暈雜點）
MARGIN = 0.02          # 正方形四周留一點空間


def square_source():
    src = QImage(str(SOURCE)).convertToFormat(QImage.Format_ARGB32)
    if src.isNull():
        raise SystemExit(f"讀不到原圖 {SOURCE}")
    w, h = src.width(), src.height()
    xs, ys = [], []
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            if (src.pixel(x, y) >> 24) > ALPHA_CUT:
                xs.append(x)
                ys.append(y)
    box = QRect(min(xs), min(ys), max(xs) - min(xs) + 2, max(ys) - min(ys) + 2)
    side = int(max(box.width(), box.height()) * (1 + 2 * MARGIN))
    sq = QImage(side, side, QImage.Format_ARGB32)
    sq.fill(Qt.transparent)
    p = QPainter(sq)
    p.drawImage((side - box.width()) // 2, (side - box.height()) // 2, src, box.x(), box.y(), box.width(), box.height())
    p.end()
    return sq


def png_bytes(img):
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(ba)


def write_ico(path, images):
    pngs = [png_bytes(img) for img in images]
    header = struct.pack("<HHH", 0, 1, len(pngs))
    offset = 6 + 16 * len(pngs)
    entries = b""
    for img, data in zip(images, pngs):
        s = img.width()
        entries += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    Path(path).write_bytes(header + entries + b"".join(pngs))


def scaled(sq, size):
    # 大幅縮小時分兩段縮，邊緣比較乾淨
    img = sq
    while img.width() > size * 2:
        img = img.scaled(img.width() // 2, img.height() // 2, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    return img.scaled(size, size, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).convertToFormat(QImage.Format_ARGB32)


def main():
    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    sq = square_source()
    imgs = [scaled(sq, s) for s in SIZES]
    OUT.mkdir(parents=True, exist_ok=True)
    imgs[-1].save(str(OUT / "scs.png"))
    write_ico(OUT / "scs.ico", imgs)
    if len(sys.argv) > 1:                      # 預覽：淺色與深色背景各一排
        preview = QImage(sum(SIZES) + 10 * len(SIZES), 2 * 256 + 10, QImage.Format_ARGB32)
        preview.fill(QColor("#f0f0f0"))
        p = QPainter(preview)
        p.fillRect(0, 266, preview.width(), 256, QColor("#22303f"))
        x = 0
        for img in imgs:
            p.drawImage(x, 256 - img.height(), img)
            p.drawImage(x, 266 + 256 - img.height(), img)
            x += img.width() + 10
        p.end()
        preview.save(sys.argv[1])
    print(f"已產生 {OUT / 'scs.png'}、{OUT / 'scs.ico'}（{', '.join(map(str, SIZES))} px）")
    del app


if __name__ == "__main__":
    main()
