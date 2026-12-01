#!/usr/bin/env python3
"""產生程式圖示 ui/assets/scs.png（256px）與 scs.ico（16～256 多種尺寸）。

DreamON：夜空漸層（夢）＋金色新月與星星＋白色雙音符。全部用向量繪製，小尺寸也清楚。
  python tools/make_icon.py
"""
import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import (QBrush, QColor, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPen,
                           QRadialGradient, QTransform)

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "ui" / "assets"
SIZES = (16, 24, 32, 48, 64, 128, 256)


def draw(size):
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 256, size / 256)

    # 圓角方形，夜空漸層
    bg = QPainterPath()
    bg.addRoundedRect(QRectF(8, 8, 240, 240), 54, 54)
    g = QLinearGradient(QPointF(8, 8), QPointF(248, 248))
    g.setColorAt(0.0, QColor("#1e1b4b"))
    g.setColorAt(0.55, QColor("#4c1d95"))
    g.setColorAt(1.0, QColor("#7c3aed"))
    p.fillPath(bg, QBrush(g))
    glow = QRadialGradient(QPointF(96, 176), 150)
    glow.setColorAt(0.0, QColor(244, 114, 182, 90))
    glow.setColorAt(1.0, QColor(244, 114, 182, 0))
    p.fillPath(bg, QBrush(glow))

    # 星星
    p.setPen(Qt.NoPen)
    for x, y, r, a in ((54, 58, 5, 230), (98, 38, 3.5, 200), (138, 56, 3, 170), (40, 118, 3, 150),
                       (216, 140, 3.5, 170), (222, 206, 3, 130)):
        p.setBrush(QColor(255, 255, 255, a))
        p.drawEllipse(QPointF(x, y), r, r)

    # 金色新月
    moon = QPainterPath()
    moon.addEllipse(QPointF(194, 62), 33, 33)
    cut = QPainterPath()
    cut.addEllipse(QPointF(209, 50), 29, 29)
    p.fillPath(moon.subtracted(cut), QBrush(QColor("#fcd34d")))

    # 白色雙音符（♫）
    white = QColor("#ffffff")
    p.setBrush(white)
    for cx, cy in ((76, 194), (156, 178)):
        head = QPainterPath()
        head.addEllipse(QPointF(0, 0), 27, 19)
        p.fillPath(QTransform().translate(cx, cy).rotate(-22).map(head), QBrush(white))
    p.setPen(QPen(white, 11, Qt.SolidLine, Qt.FlatCap))
    p.drawLine(QPointF(98, 186), QPointF(98, 106))
    p.drawLine(QPointF(178, 170), QPointF(178, 90))
    beam = QPainterPath()
    beam.moveTo(92.5, 108)
    beam.lineTo(183.5, 82)
    beam.lineTo(183.5, 108)
    beam.lineTo(92.5, 134)
    beam.closeSubpath()
    p.fillPath(beam, QBrush(white))
    p.end()
    return img


def png_bytes(img):
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(ba)


def write_ico(path, images):
    """ICO 檔：每個尺寸一張 PNG（Windows Vista 以後支援）。"""
    pngs = [png_bytes(img) for img in images]
    header = struct.pack("<HHH", 0, 1, len(pngs))
    offset = 6 + 16 * len(pngs)
    entries = b""
    for img, data in zip(images, pngs):
        s = img.width()
        entries += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    Path(path).write_bytes(header + entries + b"".join(pngs))


def main():
    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    imgs = [draw(s) for s in SIZES]
    OUT.mkdir(parents=True, exist_ok=True)
    imgs[-1].save(str(OUT / "scs.png"))
    write_ico(OUT / "scs.ico", imgs)
    preview = QImage(sum(SIZES) + 10 * len(SIZES), 256, QImage.Format_ARGB32)
    preview.fill(QColor("#f0f0f0"))
    p = QPainter(preview)
    x = 0
    for img in imgs:
        p.drawImage(x, 256 - img.height(), img)
        x += img.width() + 10
    p.end()
    if len(sys.argv) > 1:
        preview.save(sys.argv[1])
    print(f"已產生 {OUT / 'scs.png'}、{OUT / 'scs.ico'}（{', '.join(map(str, SIZES))} px）")
    del app


if __name__ == "__main__":
    main()
