"""The look of the original window, for Qt: same colours, segmented switch, radar and progress ring."""
import functools
import subprocess

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QButtonGroup, QHBoxLayout, QPushButton, QSizePolicy, QStackedWidget, QStyle,
                               QStyledItemDelegate, QVBoxLayout, QWidget)

LIGHT = dict(bg="#F2F2F7", card="#FFFFFF", text="#111111", sub="#6C6C70", track="#E5E5EA", pill="#FFFFFF",
             accent="#0A84FF", hi="#3395FF", soft="#E3F0FF", off="#C7C7CC")
DARK = dict(bg="#000000", card="#1C1C1E", text="#FFFFFF", sub="#8E8E93", track="#2C2C2E", pill="#636366",
            accent="#0A84FF", hi="#3395FF", soft="#0B2A4A", off="#3A3A3C")


@functools.lru_cache(maxsize=None)     # asking the desktop twice only slows startup
def palette():
    for key in ("color-scheme", "gtk-theme"):
        try:
            if "dark" in subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", key], capture_output=True,
                                        text=True, timeout=2).stdout.lower():
                return DARK
        except (OSError, subprocess.TimeoutExpired):
            pass
    return LIGHT


def style(p):
    return """
QWidget {{ background:{bg}; color:{text}; font-size:14px; }}
QLabel {{ background:transparent; }}
QLabel#title {{ font-size:36px; font-weight:800; }}
QLabel#head {{ font-size:19px; font-weight:700; }}
QLabel#app {{ font-size:16px; font-weight:700; color:{sub}; }}
QLabel#section {{ font-size:12px; font-weight:700; color:{sub}; }}
QWidget#card {{ background:{card}; border-radius:24px; }}
QListWidget#files {{ padding:0; border-radius:0; }}
QListWidget#files::item {{ padding:0; margin:0; }}
QListWidget#files::item:selected {{ background:transparent; }}
QListWidget#files QWidget {{ background:transparent; }}
QPushButton#remove {{ background:{soft}; color:{accent}; border-radius:13px; min-height:26px; max-height:26px;
    min-width:26px; max-width:26px; padding:0; }}
QPushButton#chip {{ background:{soft}; color:{accent}; border-radius:17px; min-height:34px; padding:0 22px; }}
QPushButton#link {{ background:transparent; color:{accent}; min-height:24px; font-weight:400; }}
QLabel#sub {{ color:{sub}; }}
QLabel#big {{ font-size:18px; color:{sub}; }}
QLabel#drop {{ background:{card}; border-radius:24px; color:{sub}; }}
QPushButton {{ background:{accent}; color:white; border:0; border-radius:20px; min-height:40px; padding:0 12px; font-weight:600; }}
QPushButton:hover {{ background:{hi}; }}
QPushButton:disabled {{ background:{track}; color:{sub}; }}
QPushButton#soft {{ background:{soft}; color:{accent}; }}
QPushButton#seg {{ background:transparent; color:{text}; border-radius:15px; min-height:30px; }}
QPushButton#seg:checked {{ background:{pill}; }}
QWidget#segbar {{ background:{track}; border-radius:18px; }}
QListWidget {{ background:transparent; border:0; outline:0; }}
QListWidget::item {{ padding:12px; border-radius:14px; }}
QListWidget::item:selected {{ background:{soft}; color:{accent}; }}
""".format(**p)


class Tabs(QWidget):
    """Segmented switch over stacked pages."""
    currentChanged = Signal(int)

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        bar = QWidget(objectName="segbar")
        bar.setAttribute(Qt.WA_StyledBackground)
        self.row = QHBoxLayout(bar)
        self.row.setContentsMargins(3, 3, 3, 3)
        self.group, self.pages = QButtonGroup(self), QStackedWidget()
        bar.setFixedWidth(260)
        layout.addWidget(bar, 0, Qt.AlignHCenter)
        layout.addWidget(self.pages)
        self.group.idClicked.connect(self.setCurrentIndex)

    def addTab(self, page, text):
        b = QPushButton(text, objectName="seg", checkable=True)
        i = self.pages.addWidget(page)
        b.setChecked(i == 0)
        self.group.addButton(b, i)
        self.row.addWidget(b)

    def setCurrentIndex(self, i):
        self.group.button(i).setChecked(True)
        if i != self.pages.currentIndex():
            self.pages.setCurrentIndex(i)
            self.currentChanged.emit(i)


class DeviceCard(QStyledItemDelegate):
    """One white rounded card per device: icon, name, hint and chevron."""

    def __init__(self, p, parent):
        super().__init__(parent)
        self.p = p

    def sizeHint(self, option, index):
        return QSize(0, 76)

    def paint(self, q, option, index):
        q.save()
        q.setRenderHint(QPainter.Antialiasing)
        box = QRectF(option.rect).adjusted(0, 4, 0, -4)
        q.setPen(Qt.NoPen)
        q.setBrush(QColor(self.p["soft" if option.state & QStyle.State_MouseOver else "card"]))
        q.drawRoundedRect(box, 20, 20)
        centre = QPointF(box.left() + 36, box.center().y())
        q.setBrush(QColor(self.p["accent"]))
        q.drawEllipse(centre, 21, 21)
        q.setPen(QPen(QColor("white"), 2.4))
        q.setBrush(Qt.NoBrush)
        q.drawRoundedRect(QRectF(centre.x() - 7, centre.y() - 11, 14, 22), 3, 3)
        font = q.font()
        font.setPixelSize(16)
        font.setBold(True)
        q.setFont(font)
        q.setPen(QColor(self.p["text"]))
        text = box.adjusted(72, 12, -36, -12)
        q.drawText(text, Qt.AlignLeft | Qt.AlignTop, q.fontMetrics().elidedText(index.data(), Qt.ElideRight, int(text.width())))
        font.setPixelSize(13)
        font.setBold(False)
        q.setFont(font)
        q.setPen(QColor(self.p["sub"]))
        q.drawText(text, Qt.AlignLeft | Qt.AlignBottom, "Tap to send")
        font.setPixelSize(24)
        q.setFont(font)
        q.drawText(box.adjusted(0, 0, -18, -2), Qt.AlignRight | Qt.AlignVCenter, "\u203a")
        q.restore()


class Radar(QWidget):
    """Pulsing rings while we are searching or visible."""

    def __init__(self, p, size=150, glyph="waves"):
        super().__init__()
        self.p, self.t, self.active, self.glyph = p, 0.0, False, glyph
        self.setFixedHeight(size)
        QTimer(self, timeout=self.tick).start(40)

    def tick(self):
        if self.active and self.isVisible():
            self.t = (self.t + 0.012) % 1
            self.update()

    def paintEvent(self, _):
        q = QPainter(self)
        q.setRenderHint(QPainter.Antialiasing)
        centre, outer = QPointF(self.width() / 2, self.height() / 2), self.height() / 2 - 2
        q.setPen(Qt.NoPen)
        if self.active:
            for k in range(3):
                f = (self.t + k / 3) % 1
                colour = QColor(self.p["accent"])
                colour.setAlpha(int(90 * (1 - f)))
                q.setBrush(colour)
                q.drawEllipse(centre, 24 + (outer - 24) * f, 24 + (outer - 24) * f)
        q.setBrush(QColor(self.p["accent" if self.active else "off"]))
        q.drawEllipse(centre, 26, 26)
        q.setPen(QPen(QColor("white"), 3, Qt.SolidLine, Qt.RoundCap))
        if self.glyph == "phone":
            q.setBrush(Qt.NoBrush)
            q.drawRoundedRect(QRectF(centre.x() - 8, centre.y() - 13, 16, 26), 3, 3)
            q.drawLine(QPointF(centre.x() - 3, centre.y() + 8), QPointF(centre.x() + 3, centre.y() + 8))
            return
        origin = QPointF(centre.x(), centre.y() + 10)
        q.setPen(QPen(QColor("white"), 4.5, Qt.SolidLine, Qt.RoundCap))
        q.setBrush(Qt.NoBrush)
        for r in (10, 20):
            q.drawArc(QRectF(origin.x() - r, origin.y() - r, 2 * r, 2 * r), 45 * 16, 90 * 16)
        q.setPen(QPen(QColor("white"), 6.5, Qt.SolidLine, Qt.RoundCap))
        q.drawPoint(origin)


class Ring(QWidget):
    """Circular transfer progress with the percentage inside."""

    def __init__(self, p):
        super().__init__()
        self.p, self.value = p, 0
        self.setMinimumHeight(260)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def setValue(self, value):
        self.value = value
        self.update()

    def paintEvent(self, _):
        q = QPainter(self)
        q.setRenderHint(QPainter.Antialiasing)
        side = min(self.width(), self.height(), 340) - 24
        box = QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)
        q.setPen(QPen(QColor(self.p["track"]), 16))
        q.drawEllipse(box)
        q.setPen(QPen(QColor(self.p["accent"]), 16, Qt.SolidLine, Qt.RoundCap))
        q.drawArc(box, 90 * 16, int(-3.6 * self.value * 16))
        font = q.font()
        font.setPixelSize(int(side / 5))
        font.setBold(True)
        q.setFont(font)
        q.setPen(QColor(self.p["text"]))
        q.drawText(box, Qt.AlignCenter, f"{self.value}%")
