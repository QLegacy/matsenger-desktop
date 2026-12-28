"""Генерирует windows/matsenger.ico из векторного логотипа MatSenger."""
import io
import sys
from pathlib import Path
from PySide6.QtCore import QBuffer, QIODevice, QPointF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPolygonF


def render_icon(size: int) -> QImage:
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#6750A4"))
    p.drawEllipse(0, 0, size, size)
    p.setBrush(QColor("#FFFFFF"))
    s = size / 128.0
    plane = [(30, 98), (108, 64), (30, 30), (30, 56), (78, 64), (30, 72)]
    p.drawPolygon(QPolygonF([QPointF(x * s, y * s) for x, y in plane]))
    p.end()
    return img


def main() -> None:
    app = QGuiApplication(sys.argv)
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("windows/matsenger.ico")
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        from PIL import Image
        sizes = [16, 24, 32, 48, 64, 128, 256]
        frames = []
        for sz in sizes:
            buf = QBuffer()
            buf.open(QIODevice.WriteOnly)
            render_icon(sz).save(buf, "PNG")
            frames.append(Image.open(io.BytesIO(bytes(buf.data()))).convert("RGBA"))
        frames[-1].save(out, format="ICO", sizes=[(s, s) for s in sizes])
    except Exception:
        render_icon(256).save(str(out), "ICO")
    del app
    print("Icon saved:", out)


if __name__ == "__main__":
    main()
