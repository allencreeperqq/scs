"""以 Qt 排版引擎把 HTML 輸出成 PDF（中文字型會嵌入檔案）；給了 password 或 keys 就加密（AES-256）。

keys：scs.pdfcrypt.make_keys() 產生的金鑰（月報用最高管理員密碼產生的金鑰，見 scs/services/report_lock.py）。

先在記憶體產生並加密，完成後才寫到磁碟：硬碟上不會出現未加密的報表，失敗也不會弄壞原本的檔案。
"""
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QMarginsF, QSizeF
from PySide6.QtGui import QPageLayout, QPageSize, QPdfWriter, QTextDocument


def html_to_pdf(html, path, landscape=False, password=None, keys=None):
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    writer = QPdfWriter(buf)
    writer.setResolution(150)
    writer.setPageLayout(QPageLayout(QPageSize(QPageSize.A4),
                                     QPageLayout.Landscape if landscape else QPageLayout.Portrait,
                                     QMarginsF(12, 12, 12, 12), QPageLayout.Millimeter))
    doc = QTextDocument()
    doc.setHtml(html)
    rect = writer.pageLayout().paintRectPixels(writer.resolution())
    doc.setPageSize(QSizeF(rect.width(), rect.height()))
    doc.print_(writer)
    del writer
    data = bytes(buf.data())
    buf.close()
    if password or keys:
        from scs.pdfcrypt import encrypt_pdf
        data = encrypt_pdf(data, password, keys=keys)
    Path(path).write_bytes(data)
