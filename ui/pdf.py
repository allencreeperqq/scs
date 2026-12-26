"""把報表輸出成 PDF（中文字型會嵌入檔案）；給了 password 或 keys 就加密（AES-256）。

keys：scs.pdfcrypt.make_keys() 產生的金鑰（月報用最高管理員密碼產生的金鑰，見 scs/services/report_lock.py）。

HTML 由 Qt 排版；上千列的大表格（scs.reports.render.Grid）直接畫格線和文字，速度快十倍，而且每頁都有表頭、
同一列不會被切成兩頁（v1.1.9）。

先在記憶體產生並加密，完成後才寫到磁碟：硬碟上不會出現未加密的報表，失敗也不會弄壞原本的檔案。
"""
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QLineF, QMarginsF, QRectF, QSizeF, Qt
from PySide6.QtGui import (QAbstractTextDocumentLayout, QColor, QFont, QFontMetricsF, QPageLayout, QPageSize, QPainter,
                           QPalette, QPdfWriter, QPen, QTextBlockFormat, QTextCursor, QTextDocument)

FAMILIES = ["Microsoft JhengHei", "Noto Sans CJK TC"]


def _px(pt):
    return round(pt * 96 / 72)         # 和 HTML 排版（96 dpi）同樣大小


class Pages:
    """在同一份 PDF 上接著畫：html() 排版一段 HTML，grid() 直接畫一個大表格。"""
    PAD = 3

    def __init__(self, writer):
        self.w = writer
        r = writer.pageLayout().paintRectPixels(writer.resolution())
        self.W, self.H = r.width(), r.height()
        self.p = QPainter(writer)
        self.y = 0

    def new_page(self):
        self.w.newPage()
        self.y = 0

    def html(self, text):
        doc = QTextDocument()
        doc.setHtml(text)
        if self.y:                       # 接在前一段後面：最前面放一個空白段落佔住已用掉的高度，其餘照一般分頁
            if self.H - self.y < 160:
                self.new_page()
            else:
                cur = QTextCursor(doc)
                cur.insertBlock()
                f = QTextBlockFormat()
                f.setLineHeight(self.y, QTextBlockFormat.LineHeightTypes.FixedHeight.value)
                cur = QTextCursor(doc.firstBlock())
                cur.setBlockFormat(f)
        doc.setPageSize(QSizeF(self.W, self.H))
        layout = doc.documentLayout()
        ctx = QAbstractTextDocumentLayout.PaintContext()
        ctx.palette.setColor(QPalette.Text, Qt.black)
        n = doc.pageCount()
        for i in range(n):
            if i:
                self.w.newPage()
            self.p.save()
            self.p.translate(0, -i * self.H)
            ctx.clip = QRectF(0, i * self.H, self.W, self.H)
            self.p.setClipRect(ctx.clip)
            layout.draw(self.p, ctx)
            self.p.restore()
        self.y = max(1, layout.blockBoundingRect(doc.lastBlock()).bottom() - (n - 1) * self.H)

    # ----- 大表格 -----
    def grid(self, g):
        fonts = {}
        for style in ("", "b", "muted", "bad"):
            f = QFont()
            f.setFamilies(FAMILIES)
            f.setPixelSize(_px(11))
            f.setBold(style in ("b", "bad"))
            fonts[style] = f
        fm = {k: QFontMetricsF(f) for k, f in fonts.items()}
        widths = {}

        def width(text, style):
            k = (text, fonts[style].bold())
            if k not in widths:
                widths[k] = fm[style].horizontalAdvance(text)
            return widths[k]

        line_h, pad = max(m.height() for m in fm.values()) * 0.92, self.PAD
        n = len(g.headers)
        cols = self._columns([[(h, "b")] for h in g.headers], g.rows, width, n)

        def wrap(cell, room):
            out = []
            for text, style in cell:
                text = " ".join(text.split())
                if width(text, style) <= room:
                    out.append((text, style))
                    continue
                line = ""
                for ch in text:
                    if line and width(line + ch, style) > room:
                        out.append((line, style))
                        line = ""
                    line += ch
                out.append((line, style))
            return out

        head = [wrap([(h, "b")], cols[i] - 2 * pad) for i, h in enumerate(g.headers)]
        head_h = max(map(len, head)) * line_h + 2 * pad
        title_font = QFont(fonts["b"])
        title_font.setPixelSize(_px(15))
        title_h = QFontMetricsF(title_font).height() + 8
        grey, colors = QPen(QColor("#999999"), 1), {"muted": QColor("#666666"), "bad": QColor("#b00020")}
        self.p.setRenderHint(QPainter.Antialiasing, False)

        def draw_row(cells, h, fill=None):
            x, y = 0, self.y
            if fill:
                self.p.fillRect(QRectF(0, y, sum(cols), h), QColor(fill))
            self.p.setPen(grey)
            self.p.drawRect(QRectF(0, y, sum(cols), h))
            lines = []
            for c in cols[:-1]:
                x += c
                lines.append(QLineF(x, y, x, y + h))
            self.p.drawLines(lines)
            x = 0
            for c, cell in zip(cols, cells):
                ty = y + pad + fm[""].ascent()
                for text, style in cell:
                    if text:
                        self.p.setFont(fonts[style])
                        self.p.setPen(colors.get(style, Qt.black))
                        self.p.drawText(round(x + pad), round(ty), text)
                    ty += line_h
                x += c
            self.y += h

        gap = 14 if self.y else 0
        if self.y and self.H - self.y < gap + title_h + head_h + 4 * line_h:
            self.new_page()
            gap = 0
        self.y += gap
        self.p.setFont(title_font)
        self.p.setPen(Qt.black)
        self.p.drawText(QRectF(0, self.y, self.W, title_h), Qt.AlignLeft | Qt.AlignVCenter, g.title)
        self.y += title_h
        draw_row(head, head_h, "#e8eef5")
        most = int((self.H - head_h - 2 * pad) // line_h)         # 一頁最多幾行：再長的備註也不會被切掉
        for row in g.rows:
            cells = [wrap(c, cols[i] - 2 * pad) for i, c in enumerate(row)]
            lines = max(map(len, cells))
            for k in range(0, lines, most):
                part = [c[k:k + most] for c in cells]
                h = max(map(len, part)) * line_h + 2 * pad
                if self.y + h > self.H:
                    self.new_page()
                    draw_row(head, head_h, "#e8eef5")
                draw_row(part, h)

    def _columns(self, head, rows, width, n):
        """欄寬：照內容需要的寬度分配；放不下時從最寬的欄開始縮，放得下就把多的空間分給各欄（最後一欄有備註，分多一點）。"""
        need = [max(max(width(t, s) for t, s in cell) for cell in [head[i]] + [r[i] for r in rows]) + 2 * self.PAD + 2
                for i in range(n)]
        limit = self.W / 4
        need = [min(x, limit) for x in need]
        over = sum(need) - self.W
        while over > 0.5:
            i = need.index(max(need))
            cut = min(over, max(need[i] * 0.1, 1))
            need[i] -= cut
            over -= cut
        extra = self.W - sum(need)
        return [x + extra * 0.4 / (n - 1) for x in need[:-1]] + [need[-1] + extra * 0.6]


def report_to_pdf(parts, path, landscape=False, password=None, keys=None):
    """parts：HTML 字串或 Grid 的清單，依序接著印。"""
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    writer = QPdfWriter(buf)
    writer.setResolution(150)
    writer.setPageLayout(QPageLayout(QPageSize(QPageSize.A4),
                                     QPageLayout.Landscape if landscape else QPageLayout.Portrait,
                                     QMarginsF(12, 12, 12, 12), QPageLayout.Millimeter))
    pages = Pages(writer)
    for part in parts:
        if isinstance(part, str):
            pages.html(part)
        else:
            pages.grid(part)
    pages.p.end()
    del pages, writer
    data = bytes(buf.data())
    buf.close()
    if password or keys:
        from scs.pdfcrypt import encrypt_pdf
        data = encrypt_pdf(data, password, keys=keys)
    Path(path).write_bytes(data)


def html_to_pdf(html, path, landscape=False, password=None, keys=None):
    report_to_pdf([html], path, landscape, password, keys)
