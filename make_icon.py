# -*- coding: utf-8 -*-
"""Genera fiesta.ico con el logo cromado de PERRE'UTT sobre fondo oscuro."""
import struct
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
from PySide6.QtGui import (QColor, QImage, QLinearGradient, QPainter,
                           QPainterPath, QRadialGradient)

ROOT = Path(__file__).resolve().parent
LOGO = ROOT / "desktop/artwork/references/perreutt-chrome.png"
SIZES = [16, 24, 32, 48, 64, 128, 256]


def render(size):
    master = QImage(1024, 1024, QImage.Format_ARGB32_Premultiplied)
    master.fill(Qt.GlobalColor.transparent)
    painter = QPainter(master)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    frame = QRectF(0, 0, 1024, 1024)
    rounded = QPainterPath()
    rounded.addRoundedRect(frame, 224, 224)
    painter.setClipPath(rounded)
    background = QLinearGradient(0, 0, 0, 1024)
    background.setColorAt(0, QColor("#171024"))
    background.setColorAt(.55, QColor("#0c0814"))
    background.setColorAt(1, QColor("#05040a"))
    painter.fillRect(frame, background)
    glow = QRadialGradient(512, 470, 620)
    glow.setColorAt(0, QColor(124, 58, 237, 115))
    glow.setColorAt(.55, QColor(236, 72, 153, 42))
    glow.setColorAt(1, QColor(0, 0, 0, 0))
    painter.fillRect(frame, glow)
    logo = QImage(str(LOGO))
    width = 940
    height = round(logo.height() * width / logo.width())
    painter.drawImage(QRectF((1024-width)/2, (1024-height)/2, width, height), logo)
    painter.end()
    return master.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)


def ico_bytes(images):
    header = struct.pack("<HHH", 0, 1, len(images))
    entries, blobs = b"", b""
    offset = 6 + 16 * len(images)
    for image in images:
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        data = bytes(buffer.data())
        entries += struct.pack("<BBBBHHII", image.width() if image.width() < 256 else 0,
                               image.height() if image.height() < 256 else 0,
                               0, 0, 1, 32, len(data), offset + len(blobs))
        blobs += data
    return header + entries + blobs


if __name__ == "__main__":
    images = [render(size) for size in SIZES]
    images[-1].save(str(ROOT / "build/icon-256.png"))
    images[2].save(str(ROOT / "build/icon-32.png"))
    (ROOT / "fiesta.ico").write_bytes(ico_bytes(images))
    print(f"fiesta.ico OK -> {ROOT / 'fiesta.ico'}")
