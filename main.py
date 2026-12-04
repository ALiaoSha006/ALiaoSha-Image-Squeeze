"""ALiaoSha-Image-Squeeze —— 可控的图片压缩工具（PyQt5 + Pillow）。

布局：A 顶部工具栏 / B 文件列表 / C 设置区 / D 实时预览区。
"""

from __future__ import annotations

import math
import os
import shutil
import sys
import tempfile
import time
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image
from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import Qt, QPoint, QSize, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import (
    QBrush, QColor, QFont, QIcon, QImage, QPainter, QPen, QPixmap, QPolygon
)
from PyQt5.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog,
    QFileDialog, QFrame, QGroupBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QMessageBox, QProgressBar, QPushButton, QScrollArea,
    QSizePolicy, QSlider, QSpinBox, QSplitter, QTableWidget,
    QTableWidgetItem, QToolBar, QToolButton, QVBoxLayout, QWidget
)

from compressor import (
    INPUT_EXTENSIONS, SIZE_TOLERANCE, Settings, compress_file,
    compress_lossless_jpeg, compress_to_bytes, compute_metrics,
    fit_to_target, format_size, output_path_for, read_animation, resolve_format,
    resolve_lossless_format
)

APP_NAME = "ALiaoSha-Image-Squeeze"
APP_VERSION = "v1.2.0"
AUTHOR = "ALiaoSha"


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def make_icon(kind: str, color: str) -> QIcon:
    """用 QPainter 画简单的分色图标，不依赖外部图片文件。"""
    pix = QPixmap(32, 32)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QBrush(QColor(color)))
    if kind == "file":
        # 正方形底图 + 居中白色加号，保留"打开文件"含义
        painter.drawRect(4, 4, 24, 24)
        painter.setBrush(QBrush(QColor("#FFFFFF")))
        painter.drawRect(14, 9, 4, 14)
        painter.drawRect(9, 14, 14, 4)
    elif kind == "folder":
        painter.drawRect(4, 9, 24, 18)
        painter.drawRect(4, 6, 11, 5)
        painter.setBrush(QBrush(QColor("#FFFFFF")))
        painter.drawRect(13, 15, 6, 6)
    elif kind == "remove":
        painter.drawEllipse(5, 5, 22, 22)
        painter.setBrush(QBrush(QColor("#FFFFFF")))
        painter.drawRect(10, 15, 12, 3)
    elif kind == "clear":
        # 垃圾桶形状保留，两条腿中心 12 与 20，相对画布中线 16 左右对称
        painter.drawRect(6, 6, 20, 5)
        painter.drawRect(10, 13, 4, 12)
        painter.drawRect(18, 13, 4, 12)
    elif kind == "compress":
        # 正方形底图 + 居中白色右向三角
        painter.drawRect(4, 4, 24, 24)
        painter.setBrush(QBrush(QColor("#FFFFFF")))
        painter.drawPolygon(QPolygon([
            QtCore.QPoint(13, 10), QtCore.QPoint(13, 22), QtCore.QPoint(23, 16)
        ]))
    elif kind == "about":
        painter.drawEllipse(4, 4, 24, 24)
        painter.setPen(QPen(QColor("#FFFFFF"), 3))
        painter.drawEllipse(14, 9, 4, 4)
        painter.drawLine(16, 15, 16, 23)
    painter.end()
    return QIcon(pix)


def resource_path(relative: str) -> str:
    """兼容源码运行与 PyInstaller 打包后的资源路径。"""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, relative)


SORT_ROLE = Qt.UserRole + 1


class SortableItem(QTableWidgetItem):
    """按隐藏的数值排序，显示文本仍保持易读格式。"""

    def __lt__(self, other):
        left = self.data(SORT_ROLE)
        right = other.data(SORT_ROLE)
        if left is None or right is None:
            return super().__lt__(other)
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            return left < right
        return str(left).lower() < str(right).lower()


_STATUS_ICON_CACHE = {}


def status_icon(kind: str) -> QIcon:
    """列表状态图标：成功绿勾、跳过黄三角、失败红叉。"""
    if not kind:
        return QIcon()
    if kind in _STATUS_ICON_CACHE:
        return _STATUS_ICON_CACHE[kind]
    pixmap = QPixmap(16, 16)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    if kind in ("compressed", "copied"):
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#2e9e5b"))
        painter.drawEllipse(1, 1, 14, 14)
        painter.setPen(QPen(Qt.white, 2, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(QPoint(4, 8), QPoint(7, 11))
        painter.drawLine(QPoint(7, 11), QPoint(12, 5))
    elif kind == "skipped":
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#e0a020"))
        painter.drawPolygon(QPolygon([
            QPoint(8, 1), QPoint(15, 14), QPoint(1, 14)
        ]))
        painter.setPen(QPen(QColor("#3a2400"), 2, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(QPoint(8, 6), QPoint(8, 10))
        painter.drawPoint(QPoint(8, 12))
    elif kind == "error":
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#d04040"))
        painter.drawEllipse(1, 1, 14, 14)
        painter.setPen(QPen(Qt.white, 2, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(QPoint(5, 5), QPoint(11, 11))
        painter.drawLine(QPoint(11, 5), QPoint(5, 11))
    painter.end()
    icon = QIcon(pixmap)
    _STATUS_ICON_CACHE[kind] = icon
    return icon


def pil_to_pixmap(image: Image.Image) -> QPixmap:
    """PIL 图像转 QPixmap（深拷贝，避免字节缓冲被回收）。"""
    image = image.convert("RGBA")
    data = image.tobytes("raw", "RGBA")
    qimage = QImage(data, image.width, image.height, QImage.Format_RGBA8888)
    return QPixmap.fromImage(qimage.copy())


def hline() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.HLine)
    line.setFrameShadow(QFrame.Sunken)
    line.setStyleSheet("color: #DDD;")
    return line


def section_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet(
        "font-weight: 600; color: #2F80ED; padding-top: 6px; padding-bottom: 2px;"
    )
    return label


# ---------------------------------------------------------------------------
# 关于窗口（参考 ALiaoSha-Capture-Palette）
# ---------------------------------------------------------------------------

class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("关于 " + APP_NAME)
        self.setWindowIcon(QIcon(resource_path("logo.png")))
        self.setFixedSize(440, 560)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        self.init_ui()

    def init_ui(self):
        root = QVBoxLayout(self)
        root.setAlignment(Qt.AlignCenter)
        root.setContentsMargins(36, 24, 36, 24)
        root.setSpacing(8)

        logo = QLabel()
        logo.setPixmap(QPixmap(resource_path("about_logo.png")).scaled(
            170, 170, Qt.KeepAspectRatio, Qt.SmoothTransformation
        ))
        logo.setAlignment(Qt.AlignCenter)
        root.addWidget(logo)

        title = QLabel(APP_NAME)
        title.setFont(QFont("Microsoft YaHei", 17, QFont.Bold))
        title.setAlignment(Qt.AlignCenter)
        root.addWidget(title)

        ver = QLabel(APP_VERSION)
        ver.setFont(QFont("Microsoft YaHei", 10))
        ver.setStyleSheet("color: #777;")
        ver.setAlignment(Qt.AlignCenter)
        root.addWidget(ver)

        # 与 ALiaoSha-Capture-Palette 的 AboutDialog 完全一致：普通 HLine，不加 Sunken
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setStyleSheet("color: #DDD;")
        root.addWidget(line)

        info = QLabel(
            "作者：" + AUTHOR + "\n\n"
            "一款可控的本地图片压缩工具：\n"
            "支持 PNG / JPG / WebP / TIFF / ICO / GIF 输出；\n"
            "可按画质或输出上限压缩；\n"
            "实时预览原图与压缩图的差异；\n"
            "可拖入外部两张图片做独立对比；\n"
            "支持自动挑最优、JPG 系数级无损与动画 WebP；\n"
            "显示最大误差、RMSE 与独特颜色数。\n\n"
            "所有处理均在本机完成，不联网、不上传。"
        )
        info.setFont(QFont("Microsoft YaHei", 10))
        info.setAlignment(Qt.AlignCenter)
        info.setWordWrap(True)
        root.addWidget(info)

        root.addStretch()
        btn = QPushButton("关闭")
        btn.setFixedWidth(110)
        btn.clicked.connect(self.close)
        root.addWidget(btn, alignment=Qt.AlignCenter)


# ---------------------------------------------------------------------------
# 压缩完成弹窗（无左侧大 logo）
# ---------------------------------------------------------------------------

class DoneDialog(QDialog):
    def __init__(self, results: list, parent=None):
        super().__init__(parent)
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(resource_path("logo.png")))
        self.setFixedWidth(380)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)

        total = len(results)
        original = sum(r.get("original_size", 0) for r in results)
        compressed = sum(r.get("compressed_size", 0) for r in results)
        saved = max(0, original - compressed)
        percent = (saved / original * 100) if original else 0.0

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        root.setSpacing(12)
        title = QLabel("压缩完成！")
        title.setFont(QFont("Microsoft YaHei", 15, QFont.Bold))
        root.addWidget(title)
        info = QLabel(
            f"文件总数：{total}\n"
            f"原始大小：{format_size(original)}\n"
            f"压缩大小：{format_size(compressed)}\n"
            f"节省了：{format_size(saved)} ({percent:.0f}%)"
        )
        info.setFont(QFont("Microsoft YaHei", 11))
        info.setStyleSheet("line-height: 150%;")
        root.addWidget(info)

        button = QPushButton("确定")
        button.setFixedWidth(100)
        button.clicked.connect(self.accept)
        root.addWidget(button, alignment=Qt.AlignRight)


# ---------------------------------------------------------------------------
# 支持外部文件拖入的表格控件
# ---------------------------------------------------------------------------

class DropTableWidget(QTableWidget):
    """重写事件（PyQt5 中必须用子类，实例级赋值覆盖不了 C++ 虚函数），
    并对视口启用拖拽，支持从资源管理器拖入文件/文件夹。"""

    filesDropped = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(0, 8, parent)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)

    def _accept_drag(self, event):
        """先设置动作再 accept()，否则鼠标会显示禁止符号（圆圈加斜杠）。"""
        event.setDropAction(Qt.CopyAction)
        event.accept()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            self._accept_drag(event)
            self.setStyleSheet("QTableWidget { border: 2px dashed #2F80ED; }")
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        # 拖拽在控件内移动时也要持续接受，否则光标会变成禁止符号
        if event.mimeData().hasUrls():
            self._accept_drag(event)
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.setStyleSheet("")
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self.setStyleSheet("")
        paths = []
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            local = url.toLocalFile()
            if os.path.isdir(local):
                for root, _, files in os.walk(local):
                    for name in files:
                        if Path(name).suffix.lower() in INPUT_EXTENSIONS:
                            paths.append(os.path.join(root, name))
            elif os.path.isfile(local):
                paths.append(local)
        if paths:
            self.filesDropped.emit(paths)
        self._accept_drag(event)


# ---------------------------------------------------------------------------
# 对比预览控件
# ---------------------------------------------------------------------------

class CompareView(QWidget):
    """支持左右对比、滑动对比、差异对比，以及鼠标滚轮缩放 / 拖拽平移。
    对比模式下还可直接拖入两张外部图片（前原图、后压缩图）。"""

    MIN_SCALE = 0.05
    MAX_SCALE = 20.0
    imagesDropped = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.external_compare = False  # 对比模式下显示专用提示与标签
        self.original: QPixmap = QPixmap()
        self.compressed: QPixmap = QPixmap()
        self.difference: QPixmap = QPixmap()
        self.mode = "左右对比"
        self.zoom = "适应窗口"           # 适应窗口 / 100% / 自定义
        self.scale = 1.0                  # 相对基准（适应窗口）的缩放倍率
        self.pan = QtCore.QPointF(0, 0)   # 平移偏移（像素）
        self.divider_ratio = 0.5
        self.diff_factor = 2
        self.auto_swing = False
        self._swing_start = time.time()
        self._panning = False
        self._dragging_divider = False
        self._last_mouse = QtCore.QPointF()
        self.setMinimumHeight(180)
        self.setMouseTracking(True)
        self.setCursor(Qt.OpenHandCursor)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._on_swing)
        self.timer.start(30)

    def set_images(self, original: Image.Image, compressed: Image.Image, factor: int = 4):
        # 关键：两张图必须同尺寸。JPG 系数级无损时压缩图来自源文件全尺寸，
        # 而原图是预览缩略图，分辨率不一致会让左右/滑动对比用同一缩放系数画出错位。
        # 这里统一把压缩图拉伸到原图尺寸（与差异对比、外部对比的处理一致）。
        if compressed.size != original.size:
            compressed = compressed.resize(original.size, Image.Resampling.LANCZOS)
        self.original = pil_to_pixmap(original)
        self.compressed = pil_to_pixmap(compressed)
        self.diff_factor = factor
        self.difference = self._make_diff(original, compressed, factor)
        self.update()

    def clear_images(self):
        self.original = QPixmap()
        self.compressed = QPixmap()
        self.difference = QPixmap()
        self.update()

    # ---------- 拖入外部图片 ----------

    def _accept_drag(self, event):
        """先设置动作再 accept()，避免鼠标显示禁止符号。"""
        event.setDropAction(Qt.CopyAction)
        event.accept()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            self._accept_drag(event)
            self.setStyleSheet("border: 2px dashed #2F80ED;")
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            self._accept_drag(event)
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.setStyleSheet("")
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self.setStyleSheet("")
        paths = []
        for url in event.mimeData().urls():
            if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in INPUT_EXTENSIONS:
                paths.append(url.toLocalFile())
        if paths:
            self.imagesDropped.emit(paths)
        self._accept_drag(event)

    def _make_diff(self, original: Image.Image, compressed: Image.Image, factor: int) -> QPixmap:
        left = np.asarray(original.convert("RGB"), dtype=np.int16)
        right_img = compressed.convert("RGB")
        if right_img.size != original.size:
            right_img = right_img.resize(original.size, Image.Resampling.LANCZOS)
        right = np.asarray(right_img, dtype=np.int16)
        diff = np.abs(right - left).max(axis=2).astype(np.float32) * factor
        diff = np.clip(diff, 0, 255).astype(np.uint8)
        rgb = np.empty((diff.shape[0], diff.shape[1], 3), dtype=np.uint8)
        rgb[:, :, 0] = 255
        rgb[:, :, 1] = 255 - diff
        rgb[:, :, 2] = 255 - diff
        rgb = np.ascontiguousarray(rgb)
        height, width = rgb.shape[:2]
        qimage = QImage(rgb.data, width, height, 3 * width, QImage.Format_RGB888)
        return QPixmap.fromImage(qimage.copy())

    def _reference_pixmap(self):
        if self.mode == "差异对比":
            return self.difference
        return self.original

    def _base_scale(self, rect: QtCore.QRect) -> float:
        """适应窗口模式下的基准缩放（把图片完整放进 rect）。"""
        pix = self._reference_pixmap()
        if pix.isNull() or pix.width() == 0 or pix.height() == 0:
            return 1.0
        if rect.width() <= 0 or rect.height() <= 0:
            return 1.0
        return min(rect.width() / pix.width(), rect.height() / pix.height())

    def _effective_scale(self, rect: QtCore.QRect) -> float:
        if self.zoom == "100%":
            return self.scale
        return self._base_scale(rect) * self.scale

    def _draw_scaled(self, painter: QPainter, pix: QPixmap, rect: QtCore.QRect,
                     factor: float, clip: QtCore.QRect = None):
        """按统一缩放 + 平移绘制图片，在 rect 内居中。"""
        if pix.isNull() or factor <= 0:
            return
        w = max(1, int(pix.width() * factor))
        h = max(1, int(pix.height() * factor))
        scaled = pix.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        cx = rect.left() + rect.width() / 2.0 + self.pan.x()
        cy = rect.top() + rect.height() / 2.0 + self.pan.y()
        x = int(cx - w / 2.0)
        y = int(cy - h / 2.0)
        if clip is not None:
            painter.save()
            painter.setClipRect(clip)
            painter.drawPixmap(x, y, scaled)
            painter.restore()
        else:
            painter.drawPixmap(x, y, scaled)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QBrush(QColor("#F7F8FA")))
        width, height = self.width(), self.height()
        if self.original.isNull():
            painter.setPen(QColor("#999999"))
            hint = (
                "对比模式：把两张图片拖到这里（先原图，后压缩图）\n"
                "也可以点工具栏「选择对比图」一次选两张"
                if self.external_compare else "选择图片以预览压缩效果"
            )
            painter.drawText(self.rect(), Qt.AlignCenter, hint)
            painter.end()
            return

        if self.mode == "左右对比":
            half = width // 2
            left_rect = QtCore.QRect(0, 0, half, height)
            right_rect = QtCore.QRect(half, 0, width - half, height)
            factor = self._effective_scale(left_rect)
            # 各自裁剪到本半区，放大/平移时不会越过中线
            self._draw_scaled(painter, self.original, left_rect, factor, left_rect)
            self._draw_scaled(painter, self.compressed, right_rect, factor, right_rect)
            painter.setPen(QPen(QColor("#CCCCCC"), 1))
            painter.drawLine(half, 0, half, height)
            painter.setPen(QColor("#333333"))
            front_label = "原图" if self.external_compare else "原始"
            back_label = "压缩图" if self.external_compare else "压缩"
            painter.drawText(10, 18, front_label)
            painter.drawText(half + 10, 18, back_label)
        elif self.mode == "滑动对比":
            divider = int(width * self.divider_ratio)
            rect = self.rect()
            factor = self._effective_scale(rect)
            # 左边=原始，右边=预览（压缩）：整幅先画压缩图，再在左侧裁剪画原图
            self._draw_scaled(painter, self.compressed, rect, factor)
            clip = QtCore.QRect(0, 0, divider, height)
            self._draw_scaled(painter, self.original, rect, factor, clip)
            painter.setPen(QPen(QColor("#2F80ED"), 2))
            painter.drawLine(divider, 0, divider, height)
        else:
            rect = self.rect()
            factor = self._effective_scale(rect)
            self._draw_scaled(painter, self.difference, rect, factor)
            painter.setPen(QColor("#333333"))
            painter.drawText(10, 18, f"差异对比 x{self.diff_factor}")
        painter.end()

    # ---------- 鼠标交互 ----------

    def _divider_x(self) -> float:
        return self.width() * self.divider_ratio

    def mousePressEvent(self, event):
        if self.original.isNull():
            return
        pos = event.pos()
        # 滑动对比：靠近分割线时拖动分割线，否则平移
        if (self.mode == "滑动对比"
                and abs(pos.x() - self._divider_x()) <= 14):
            self._dragging_divider = True
            self.auto_swing = False
            self._set_swing_check(False)
        else:
            self._panning = True
            self._last_mouse = QtCore.QPointF(pos)
            self.setCursor(Qt.ClosedHandCursor)
        event.accept()

    def mouseMoveEvent(self, event):
        if self.original.isNull():
            return
        pos = event.pos()
        qpos = QtCore.QPointF(pos)
        if self._dragging_divider:
            self.divider_ratio = max(0.02, min(0.98, pos.x() / max(1, self.width())))
            self.update()
        elif self._panning and event.buttons() & Qt.LeftButton:
            delta = qpos - self._last_mouse
            self.pan += delta
            self._last_mouse = qpos
            self.update()
        else:
            # 悬停在分割线附近时显示水平调整光标
            if (self.mode == "滑动对比"
                    and abs(pos.x() - self._divider_x()) <= 14):
                self.setCursor(Qt.SplitHCursor)
            else:
                self.setCursor(Qt.OpenHandCursor)
        event.accept()

    def mouseReleaseEvent(self, event):
        self._panning = False
        self._dragging_divider = False
        self.setCursor(Qt.OpenHandCursor)
        event.accept()

    def wheelEvent(self, event):
        if self.original.isNull():
            return
        delta = event.angleDelta().y()
        if delta == 0:
            return
        factor = 1.1 if delta > 0 else 1.0 / 1.1
        new_scale = max(self.MIN_SCALE, min(self.MAX_SCALE, self.scale * factor))
        if new_scale == self.scale:
            return
        # 以光标位置为锚点缩放：保持光标下的图像内容不动
        rect = self._base_rect()
        cursor = QtCore.QPointF(event.pos())
        center = QtCore.QPointF(
            rect.left() + rect.width() / 2.0 + self.pan.x(),
            rect.top() + rect.height() / 2.0 + self.pan.y(),
        )
        ratio = new_scale / self.scale
        offset = cursor - center
        self.pan = self.pan + offset * (1.0 - ratio)
        self.scale = new_scale
        self.zoom = "自定义"
        self._sync_zoom_buttons()
        self.update()
        event.accept()

    def _base_rect(self) -> QtCore.QRect:
        if self.mode == "左右对比":
            return QtCore.QRect(0, 0, self.width() // 2, self.height())
        return self.rect()

    def reset_view(self, zoom: str):
        """由工具栏调用：适应窗口 / 100%。"""
        self.zoom = zoom
        self.scale = 1.0
        self.pan = QtCore.QPointF(0, 0)
        self.update()

    def _sync_zoom_buttons(self):
        """缩放变为自定义时，取消两个工具栏按钮的选中态。"""
        parent = self.parentWidget()
        if parent is None:
            return
        for button in parent.findChildren(QPushButton):
            if button.text() in ("100%", "适应窗口") and button.isChecked():
                button.setChecked(False)

    def _set_swing_check(self, value: bool):
        parent = self.parentWidget()
        if parent is None:
            return
        for check in parent.findChildren(QCheckBox):
            if check.text() == "自动摆动" and check.isChecked() != value:
                check.setChecked(value)

    def _on_swing(self):
        if self.auto_swing and self.mode == "滑动对比" and not self.compressed.isNull():
            self.divider_ratio = 0.5 + 0.45 * math.sin(
                (time.time() - self._swing_start) * 1.6
            )
            self.update()


# ---------------------------------------------------------------------------
# 后台预览线程（缩小图片后再计算，避免卡死界面）
# ---------------------------------------------------------------------------

PREVIEW_MAX_SIDE = 1400


class PreviewWorker(QThread):
    ready = pyqtSignal(str, int, object, object, dict, int, int, tuple, tuple)
    failed = pyqtSignal(str, int, str)
    progress = pyqtSignal(int, int, str)  # generation, 百分比, 阶段文字

    def __init__(self, path: str, settings: Settings, generation: int, parent=None,
                 source_override: str | None = None):
        super().__init__(parent)
        self.path = path                      # 界面列表里的原始路径（信号仍用它）
        self.source_override = source_override  # 覆盖模式下改从临时备份读原图
        self.settings = settings
        self.generation = generation
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def _step(self, percent: int, text: str):
        if not self._cancelled:
            self.progress.emit(self.generation, percent, text)

    def run(self):
        try:
            self._step(5, "读取图片")
            # 覆盖模式下优先读备份，保证「替换前原图 vs 压缩结果」的前后对比一直有效。
            source = Path(self.source_override or self.path)
            original_size = source.stat().st_size
            with Image.open(source) as image:
                image.load()
                original_dimensions = image.size
                preview = image.copy()
                self._step(20, "缩放预览")
                preview.thumbnail(
                    (PREVIEW_MAX_SIDE, PREVIEW_MAX_SIDE), Image.Resampling.LANCZOS
                )
                if preview.mode not in ("RGB", "RGBA"):
                    preview = preview.convert("RGBA" if "A" in preview.getbands() else "RGB")

            self._step(35, "准备参数")
            settings = Settings(**vars(self.settings))
            # 预览先缩到 PREVIEW_MAX_SIDE 以内防卡死，所以这里算出的字节是缩略图的。
            # 信息栏必须按面积比例反推成“预计输出大小”，否则会出现
            # “27MB → 675KB”但实际输出 5MB 的误导。
            scale = (preview.width * preview.height) / max(
                1, original_dimensions[0] * original_dimensions[1]
            )
            target_bytes = None
            if settings.mode == "size":
                target_bytes = settings.target_bytes(original_size)
                settings.size_unit = "B"
                settings.max_output_size = max(1, int(target_bytes * scale))

            if self._cancelled:
                return
            fmt, format_note, skip_policy = resolve_lossless_format(settings, source)
            target = settings.target_bytes(preview.width * preview.height)
            info: dict = {}
            coeff_data = None
            if skip_policy == "coeff":
                coeff_data = compress_lossless_jpeg(source, settings)
                if coeff_data is not None:
                    skip_policy = "ignore"
                    format_note = "JPG 系数级无损（jpegtran，像素零误差）"
                else:
                    skip_policy = "force"
                    format_note = "jpegtran 不可用，已回退 JPG 最高画质（非无损）"
            self._step(50, "压缩渲染")
            if coeff_data is not None:
                # 系数级无损直接读全文件字节，不需要按预览面积反推
                data = coeff_data
                scale = 1.0
                info = {"strategy": "coeff_lossless"}
            elif target is not None:
                data, info = fit_to_target(
                    preview, fmt, settings, target, with_info=True
                )
            else:
                animation = (
                    read_animation(source)
                    if settings.preserve_animation and fmt == "WebP" else None
                )
                data, info = compress_to_bytes(
                    preview, fmt, settings, with_info=True, animation=animation,
                    source_size=original_size,
                )

            if self._cancelled:
                return
            self._step(85, "计算质量指标")
            with Image.open(BytesIO(data)) as compressed:
                compressed.load()
                metrics = compute_metrics(preview, compressed)
                compressed_rgb = compressed.convert("RGB")
            # 展示用的估算信息放进 metrics，避免改动信号签名
            metrics["lossless_format_note"] = format_note
            metrics["actual_format"] = fmt
            metrics["lossless_skip_policy"] = skip_policy
            metrics["preview_bytes"] = len(data)
            metrics["preview_scale"] = scale
            metrics["estimated_output_bytes"] = int(len(data) / max(scale, 1e-9))
            # 提示里显示用户设置的原始上限，而不是按预览面积缩放后的内部目标
            metrics["target_bytes"] = (
                target_bytes if settings.mode == "size" else None
            )
            metrics["over_limit"] = (
                target is not None and len(data) > target * (1 + SIZE_TOLERANCE)
            )
            metrics["within_tolerance"] = (
                target is not None
                and target < len(data) <= target * (1 + SIZE_TOLERANCE)
            )
            metrics["strategy"] = info.get("strategy")
            metrics["candidates"] = info.get("candidates", [])
            metrics["recommended_label"] = info.get("recommended_label", "")
            metrics["animated_frames"] = info.get("animated_frames", 0)

            if self._cancelled:
                return
            self._step(100, "完成")
            self.ready.emit(
                self.path, self.generation, preview.convert("RGB"),
                compressed_rgb, metrics, original_size, len(data),
                original_dimensions, preview.size,
            )
        except Exception as exc:
            self.failed.emit(self.path, self.generation, str(exc))


# ---------------------------------------------------------------------------
# 后台对比线程：读取外部两张图片并对齐分辨率
# ---------------------------------------------------------------------------

class CompareImagesWorker(QThread):
    ready = pyqtSignal(int, object, object, dict, tuple, tuple, int, int, bool)
    failed = pyqtSignal(int, str)
    progress = pyqtSignal(int, int, str)

    def __init__(self, original_path: str, compressed_path: str,
                 generation: int, parent=None):
        super().__init__(parent)
        self.original_path = original_path
        self.compressed_path = compressed_path
        self.generation = generation
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def _step(self, percent: int, text: str):
        if not self._cancelled:
            self.progress.emit(self.generation, percent, text)

    def run(self):
        try:
            self._step(5, "读取原图")
            with Image.open(self.original_path) as image:
                image.load()
                original_size_bytes = Path(self.original_path).stat().st_size
                original_dimensions = image.size
                original = image.copy()
            self._step(25, "读取压缩图")
            with Image.open(self.compressed_path) as image:
                image.load()
                compressed_size_bytes = Path(self.compressed_path).stat().st_size
                compressed_dimensions = image.size
                compressed = image.copy()

            self._step(45, "缩放预览")
            original.thumbnail(
                (PREVIEW_MAX_SIDE, PREVIEW_MAX_SIDE), Image.Resampling.LANCZOS
            )
            preview_dimensions = original.size
            # 分辨率不一致：把后放的压缩图拉伸到原图尺寸，三种对比方法共用同一基准
            stretched = compressed.size != original.size
            if stretched:
                compressed = compressed.resize(
                    original.size, Image.Resampling.LANCZOS
                )

            if self._cancelled:
                return
            self._step(75, "计算质量指标")
            original_rgb = original.convert("RGB")
            compressed_rgb = compressed.convert("RGB")
            metrics = compute_metrics(original_rgb, compressed_rgb)

            if self._cancelled:
                return
            self._step(100, "完成")
            self.ready.emit(
                self.generation, original_rgb, compressed_rgb, metrics,
                original_dimensions, compressed_dimensions,
                original_size_bytes, compressed_size_bytes, stretched,
            )
        except Exception as exc:
            self.failed.emit(self.generation, str(exc))


# ---------------------------------------------------------------------------
# 后台候选指标线程：对比模式下一键计算多张候选图的 RMSE / 最大误差
# ---------------------------------------------------------------------------

class CandidateMetricsWorker(QThread):
    row_ready = pyqtSignal(int, dict)
    all_done = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(self, original_path: str, candidates: list, generation: int, parent=None):
        super().__init__(parent)
        self.original_path = original_path
        self.candidates = candidates
        self.generation = generation
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        try:
            with Image.open(self.original_path) as image:
                image.load()
                original = image.copy()
            original.thumbnail(
                (PREVIEW_MAX_SIDE, PREVIEW_MAX_SIDE), Image.Resampling.LANCZOS
            )
            original_rgb = original.convert("RGB")
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        results = []
        for index, candidate in enumerate(self.candidates):
            if self._cancelled:
                return
            path = candidate.get("path")
            item = dict(candidate)
            try:
                with Image.open(path) as image:
                    image.load()
                    other = image.copy()
                    size_bytes = Path(path).stat().st_size
                other.thumbnail(
                    (PREVIEW_MAX_SIDE, PREVIEW_MAX_SIDE), Image.Resampling.LANCZOS
                )
                if other.size != original_rgb.size:
                    other = other.resize(
                        original_rgb.size, Image.Resampling.LANCZOS
                    )
                metrics = compute_metrics(original_rgb, other.convert("RGB"))
                item.update({
                    "size": size_bytes,
                    "rmse": metrics["rmse"],
                    "max_error": metrics["max_error"],
                    "unique_colors": metrics["unique_colors"],
                })
            except Exception as exc:
                item["error"] = str(exc)
            results.append(item)
            self.row_ready.emit(index, item)
        self.all_done.emit(results)


# ---------------------------------------------------------------------------
# 后台压缩线程
# ---------------------------------------------------------------------------

class CompressWorker(QThread):
    item_done = pyqtSignal(int, dict)
    all_done = pyqtSignal(list)
    progress = pyqtSignal(int, str)  # 总进度百分比, 阶段文字

    def __init__(self, paths: list, settings: Settings, parent=None,
                 source_overrides: dict | None = None):
        super().__init__(parent)
        self.paths = paths
        self.settings = settings
        # 覆盖模式：原图已备份到临时目录，读取走备份，输出路径仍按原文件算。
        self.source_overrides = source_overrides or {}
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        results = []
        total = max(1, len(self.paths))
        for index, path in enumerate(self.paths):
            if self._cancelled:
                break
            # 把单文件 0-100 的阶段进度换算成整体进度：(已完成文件 + 当前文件比例) / 总数
            def report(percent: int, text: str, i=index):
                overall = int((i * 100 + percent) / total)
                self.progress.emit(min(100, overall), f"第 {i + 1}/{total} 张：{text}")
            try:
                real_path = self.source_overrides.get(path, path)
                result = compress_file(
                    Path(real_path), self.settings, progress=report,
                    output_source=Path(path),
                )
            except Exception as exc:
                result = {
                    "path": str(path), "original_size": 0, "compressed_size": 0,
                    "saved_percent": 0.0, "original_dimensions": (0, 0),
                    "compressed_dimensions": (0, 0), "data": b"",
                    "output_path": None, "status": "error", "info": f"错误：{exc}",
                    "metrics": {"max_error": 0, "rmse": 0.0, "unique_colors": 0},
                }
            results.append(result)
            self.item_done.emit(index, result)
        self.all_done.emit(results)


# ---------------------------------------------------------------------------
# 主窗口
# ---------------------------------------------------------------------------

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(resource_path("logo.png")))
        self.resize(1280, 820)
        self.settings = Settings()
        self.worker: CompressWorker | None = None
        self.preview_worker: PreviewWorker | None = None
        self.compare_worker: CompareImagesWorker | None = None
        self._preview_generation = 0
        self._last_preview_key = None
        self._last_compare_key = None
        self.compare_original_path: str | None = None
        self.compare_compressed_path: str | None = None
        self.compare_candidates: list = []
        self.candidate_worker = None
        self._candidate_auto_set = False
        self.results: list = []
        # 直接替换原文件前，把原图备份到临时目录：
        # 1) 压缩过程不读写同一个文件；2) 压缩后前后预览仍能拿到原始图。
        self._backup_root: str | None = None
        self._source_backups: dict[str, str] = {}
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.timeout.connect(self._start_preview)
        self._build_ui()
        self.statusBar().showMessage("就绪")

    # ---------- 界面搭建 ----------

    def _build_ui(self):
        toolbar = self._build_toolbar()
        self.addToolBar(toolbar)

        # 构建顺序不能乱：settings 里的显隐初始化会读 mode_combo，
        # preview 里的初始化还会读 table 与 candidate_widget。
        self._build_table()
        settings_widget = self._build_settings()
        preview_widget = self._build_preview()

        # 左栏：文件列表 + 预览，垂直分割；预览占满列表下方的全部高度
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_split = QSplitter(Qt.Vertical)
        left_split.addWidget(self.table)
        left_split.addWidget(preview_widget)
        left_split.setSizes([430, 380])
        left_layout.addWidget(left_split)

        # 中栏：设置区（内部拆成两竖；右竖 = 图片尺寸 / 文件夹 / 后缀 / 候选结果）
        left.setMinimumWidth(340)
        settings_widget.setMinimumWidth(360)

        # 候选结果表并入设置区右竖，放在后缀下面，固定一直显示。
        # 注意：candidate_widget 在 preview 构建时才创建，所以要在这里追加。
        self.candidate_widget.setMinimumWidth(0)
        self.candidate_table.setMinimumWidth(0)
        # 候选区占满右竖剩余高度，不再在底部追加 stretch：
        # 这样表格底部会贴着窗口/设置区底部，红框标题也不会被顶出空白。
        self._settings_right_layout.addWidget(self.candidate_widget, 1)

        main_split = QSplitter(Qt.Horizontal)
        main_split.addWidget(left)
        main_split.addWidget(settings_widget)
        main_split.setSizes([580, 500])
        self.setCentralWidget(main_split)

    def _build_toolbar(self) -> QToolBar:
        toolbar = QToolBar("主工具栏", self)
        toolbar.setIconSize(QSize(30, 30))
        toolbar.setMovable(False)
        buttons = [
            ("打开文件", "file", "#2F80ED", self.open_files, "Ctrl+O"),
            ("打开文件夹", "folder", "#E2A93B", self.open_folder, "Ctrl+Shift+O"),
            ("移除", "remove", "#EB5757", self.remove_selected, "Del"),
            ("清空", "clear", "#828282", self.clear_all, ""),
            ("压缩", "compress", "#27AE60", self.start_compress, "Ctrl+P"),
            ("关于", "about", "#7B3FC6", self.show_about, ""),
        ]
        for text, kind, color, slot, shortcut in buttons:
            button = QToolButton(toolbar)
            button.setIcon(make_icon(kind, color))
            button.setText(text)
            button.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            button.setToolTip(text)
            button.setMinimumWidth(78)
            button.setToolTip(f"{text}（{shortcut}）" if shortcut else text)
            button.clicked.connect(slot)
            toolbar.addWidget(button)
        toolbar.addSeparator()
        self.progress = QProgressBar()
        self.progress.setFixedWidth(160)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat("%p%")
        self.progress.setVisible(False)
        toolbar.addWidget(self.progress)
        self.compress_stage = QLabel("")
        self.compress_stage.setFixedWidth(150)
        self.compress_stage.setStyleSheet("color: #2F80ED;")
        toolbar.addWidget(self.compress_stage)
        return toolbar

    def _build_table(self):
        self.table = DropTableWidget(self)
        self.table.setHorizontalHeaderLabels([
            "名称", "大小", "分辨率", "已节省", "最大误差", "RMSE", "独特颜色", "信息"
        ])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignLeft)
        for column in range(self.table.columnCount()):
            header_item = self.table.horizontalHeaderItem(column)
            if header_item is not None:
                header_item.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.table.setSortingEnabled(True)
        widths = [220, 195, 100, 70, 70, 60, 75, 170]
        for index, width in enumerate(widths):
            self.table.setColumnWidth(index, width)
        self.table.filesDropped.connect(self.add_paths)
        self.table.currentCellChanged.connect(self._on_current_changed)
        self.table.itemSelectionChanged.connect(self._on_current_changed)

    def _on_current_changed(self, *args):
        self._on_format_changed()
        self.schedule_preview()

    def _slider_row(self, label: str, minimum: int, maximum: int, value: int) -> tuple:
        widget = QWidget()
        layout = QHBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(QLabel(label))
        slider = QSlider(Qt.Horizontal)
        slider.setRange(minimum, maximum)
        slider.setValue(value)
        spin = QSpinBox()
        spin.setRange(minimum, maximum)
        spin.setValue(value)
        spin.setFixedWidth(62)
        layout.addWidget(slider, 1)
        layout.addWidget(spin)
        slider.valueChanged.connect(spin.setValue)
        spin.valueChanged.connect(slider.setValue)
        return widget, slider, spin

    def _build_settings(self) -> QWidget:
        container = QScrollArea()
        container.setWidgetResizable(True)
        container.setFrameShape(QFrame.NoFrame)
        container.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        page = QWidget()
        outer = QHBoxLayout(page)
        outer.setContentsMargins(8, 8, 12, 8)
        outer.setSpacing(8)
        container.setWidget(page)
        # 设置区拆成两竖：左列放模式与格式参数，右列放尺寸 / 文件夹 / 后缀
        left_widget = QWidget()
        left_widget.setMinimumWidth(0)
        left_widget.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(4)
        right_widget = QWidget()
        right_widget.setMinimumWidth(0)
        right_widget.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(4)
        columns = QSplitter(Qt.Horizontal)
        columns.setChildrenCollapsible(False)
        columns.addWidget(left_widget)
        columns.addWidget(right_widget)
        columns.setSizes([220, 270])
        outer.addWidget(columns)

        left_layout.addWidget(section_label("模式"))
        left_layout.addWidget(hline())
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["画质模式", "大小模式", "无损模式", "对比模式"])
        left_layout.addWidget(self.mode_combo)

        quality_widget, self.quality_slider, self.quality_spin = self._slider_row(
            "图片质量", 1, 100, 60
        )
        left_layout.addWidget(quality_widget)

        size_widget = QWidget()
        size_layout = QHBoxLayout(size_widget)
        size_layout.setContentsMargins(0, 0, 0, 0)
        size_layout.addWidget(QLabel("文件最大输出大小"))
        self.size_spin = QSpinBox()
        self.size_spin.setRange(1, 100000)
        self.size_spin.setValue(500)
        size_layout.addWidget(self.size_spin)
        self.unit_combo = QComboBox()
        self.unit_combo.addItems(["B", "KB", "MB", "%"])
        self.unit_combo.setCurrentText("KB")
        size_layout.addWidget(self.unit_combo)
        left_layout.addWidget(size_widget)
        self.size_widget = size_widget
        self.quality_widget = quality_widget
        # 无损模式不显示质量/大小控件，PNG 优化级别在 PNG 分区显示，其他格式无参数
        self.lossless_widget = QLabel(
            "无损模式：像素零误差优先，变大照常保存\n"
            "PNG / WebP / TIFF 零误差；JPG / GIF / ICO 本身无法零误差，按最高画质输出、变大跳过\n"
            "输出格式按你选的来，程序不会擅自改格式"
        )
        self.lossless_widget.setStyleSheet("color: #888;")
        self.lossless_widget.setWordWrap(True)
        left_layout.addWidget(self.lossless_widget)
        self.compare_hint = QLabel(
            "对比模式：在下方预览区拖入两张图片\n"
            "顺序：先原图，后压缩图；分辨率不同会自动拉伸对齐"
        )
        self.compare_hint.setStyleSheet("color: #2F80ED;")
        left_layout.addWidget(self.compare_hint)
        self.auto_best_check = QCheckBox("自动挑最优（PNG 17 档 / JPG 22 组合）")
        self.auto_best_check.setToolTip(
            "画质模式下逐档试压，按 RMSE 与体积评分并标注推荐档位"
        )
        left_layout.addWidget(self.auto_best_check)

        # 图片尺寸：与原版一致的 7 种调整方式（右列）
        self.resize_section = section_label("图片尺寸")
        self.resize_line = hline()
        right_layout.addWidget(self.resize_section)
        right_layout.addWidget(self.resize_line)
        self.resize_mode_combo = QComboBox()
        self.resize_mode_combo.addItems([
            "保持原始尺寸", "指定像素", "百分比", "短边", "长边", "宽度", "高度"
        ])
        right_layout.addWidget(self.resize_mode_combo)

        self.resize_input_widget = QWidget()
        resize_layout = QHBoxLayout(self.resize_input_widget)
        resize_layout.setContentsMargins(0, 0, 0, 0)
        self.resize_width_label = QLabel("宽度")
        self.resize_width_spin = QSpinBox()
        self.resize_width_spin.setRange(0, 99999)
        self.resize_width_spin.setSuffix(" px")
        self.resize_height_label = QLabel("高度")
        self.resize_height_spin = QSpinBox()
        self.resize_height_spin.setRange(0, 99999)
        self.resize_height_spin.setSuffix(" px")
        self.resize_edge_label = QLabel("边长")
        self.resize_edge_spin = QSpinBox()
        self.resize_edge_spin.setRange(1, 99999)
        self.resize_edge_spin.setValue(100)
        self.resize_edge_spin.setSuffix(" px")
        resize_layout.addWidget(self.resize_width_label)
        resize_layout.addWidget(self.resize_width_spin)
        resize_layout.addWidget(self.resize_height_label)
        resize_layout.addWidget(self.resize_height_spin)
        resize_layout.addWidget(self.resize_edge_label)
        resize_layout.addWidget(self.resize_edge_spin)
        right_layout.addWidget(self.resize_input_widget)

        self.resize_flags_widget = QWidget()
        flags_layout = QHBoxLayout(self.resize_flags_widget)
        flags_layout.setContentsMargins(0, 0, 0, 0)
        self.do_not_enlarge_check = QCheckBox("不要放大")
        self.keep_aspect_ratio_check = QCheckBox("保持长宽比")
        flags_layout.addWidget(self.do_not_enlarge_check)
        flags_layout.addWidget(self.keep_aspect_ratio_check)
        right_layout.addWidget(self.resize_flags_widget)

        self.resize_mode_combo.currentIndexChanged.connect(self._on_resize_mode_changed)
        self.resize_width_spin.valueChanged.connect(self._on_resize_width_changed)
        self.do_not_enlarge_check.stateChanged.connect(self._on_do_not_enlarge_changed)

        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)

        # 输出格式选「和输入保持一致」时，列表里每个文件的格式可能不同：
        # 必须同时列出所有格式的专属设置，各组只对输出为该格式的文件生效。
        self.follow_format_hint = QLabel(
            "和输入保持一致：每个文件按自己的格式输出；"
            "下面列出所有格式设置，每组只对对应格式的文件生效"
        )
        self.follow_format_hint.setStyleSheet("color: #2F80ED;")
        self.follow_format_hint.setWordWrap(True)
        self.follow_format_hint.setVisible(False)
        left_layout.addWidget(self.follow_format_hint)

        # 每种格式只保留自己特有的选项；画质设置已统一到上方模式区，避免重复
        self.png_section = section_label("PNG")
        left_layout.addWidget(self.png_section)
        self.png_line = hline()
        left_layout.addWidget(self.png_line)
        self.optimize_widget, self.optimize_slider, self.optimize_spin = self._slider_row(
            "优化级别", 0, 10, 3
        )
        left_layout.addWidget(self.optimize_widget)
        self.keep_metadata_check = QCheckBox("保留元数据")
        self.keep_metadata_check.setChecked(True)
        left_layout.addWidget(self.keep_metadata_check)

        self.jpeg_section = section_label("JPEG")
        left_layout.addWidget(self.jpeg_section)
        self.jpeg_line = hline()
        left_layout.addWidget(self.jpeg_line)
        subsampling_row = QWidget()
        subsampling_layout = QHBoxLayout(subsampling_row)
        subsampling_layout.setContentsMargins(0, 0, 0, 0)
        subsampling_layout.addWidget(QLabel("色度二次采样"))
        self.subsampling_combo = QComboBox()
        self.subsampling_combo.addItems(["自动", "4:4:4", "4:2:2", "4:2:0"])
        subsampling_layout.addWidget(self.subsampling_combo, 1)
        left_layout.addWidget(subsampling_row)
        self.subsampling_row = subsampling_row
        self.progressive_check = QCheckBox("渐进式")
        self.progressive_check.setChecked(True)
        left_layout.addWidget(self.progressive_check)

        self.webp_section = section_label("WebP")
        left_layout.addWidget(self.webp_section)
        self.webp_line = hline()
        left_layout.addWidget(self.webp_line)
        self.webp_hint = QLabel("WebP 使用上方统一的画质设置")
        self.webp_hint.setStyleSheet("color: #888;")
        left_layout.addWidget(self.webp_hint)
        self.animation_check = QCheckBox("保留动画（GIF / APNG / WebP 源）")
        self.animation_check.setChecked(True)
        self.animation_check.setToolTip("逐帧编码 WebP，保留帧延迟、循环次数与背景色")
        left_layout.addWidget(self.animation_check)

        self.tiff_section = section_label("TIFF")
        left_layout.addWidget(self.tiff_section)
        self.tiff_line = hline()
        left_layout.addWidget(self.tiff_line)
        self.tiff_method_combo = QComboBox()
        self.tiff_method_combo.addItems(["LZW", "Deflate", "PackBits", "不压缩"])
        left_layout.addWidget(self.tiff_method_combo)
        self.tiff_level_widget, self.tiff_level_slider, _ = self._slider_row("默认级别", 0, 9, 4)
        left_layout.addWidget(self.tiff_level_widget)

        self.ico_section = section_label("ICO")
        left_layout.addWidget(self.ico_section)
        self.ico_line = hline()
        left_layout.addWidget(self.ico_line)
        ico_row = QWidget()
        ico_layout = QHBoxLayout(ico_row)
        ico_layout.setContentsMargins(0, 0, 0, 0)
        ico_layout.addWidget(QLabel("图标尺寸"))
        self.ico_size_combo = QComboBox()
        self.ico_size_combo.addItems(["16", "32", "48", "64", "128", "256"])
        self.ico_size_combo.setCurrentText("64")
        ico_layout.addWidget(self.ico_size_combo)
        left_layout.addWidget(ico_row)

        self.gif_section = section_label("GIF")
        left_layout.addWidget(self.gif_section)
        self.gif_line = hline()
        left_layout.addWidget(self.gif_line)
        self.gif_colors_widget, self.gif_colors_slider, self.gif_colors_spin = self._slider_row(
            "调色板颜色数", 2, 256, 256
        )
        left_layout.addWidget(self.gif_colors_widget)

        right_layout.addWidget(section_label("文件夹"))
        right_layout.addWidget(hline())
        self.same_folder_check = QCheckBox("输出到原目录")
        self.same_folder_check.setChecked(True)
        right_layout.addWidget(self.same_folder_check)
        folder_row = QWidget()
        folder_layout = QHBoxLayout(folder_row)
        folder_layout.setContentsMargins(0, 0, 0, 0)
        self.output_folder_edit = QLineEdit()
        self.output_folder_edit.setPlaceholderText("输出文件夹（可留空）")
        folder_layout.addWidget(self.output_folder_edit)
        folder_button = QPushButton("选择...")
        folder_button.clicked.connect(self.choose_output_folder)
        folder_layout.addWidget(folder_button)
        right_layout.addWidget(folder_row)
        self.keep_structure_check = QCheckBox("保留目录结构")
        self.keep_structure_check.setChecked(True)
        self.skip_bigger_check = QCheckBox("如果输出文件大于源文件就跳过")
        self.skip_bigger_check.setChecked(True)
        self.move_original_check = QCheckBox("移动原始文件（删除原图）")
        self.keep_created_check = QCheckBox("保留创建时间")
        self.keep_modified_check = QCheckBox("保留修改时间")
        self.keep_accessed_check = QCheckBox("保留访问时间")
        for widget in (
            self.keep_structure_check, self.skip_bigger_check,
            self.move_original_check, self.keep_created_check,
            self.keep_modified_check, self.keep_accessed_check
        ):
            right_layout.addWidget(widget)

        right_layout.addWidget(section_label("后缀"))
        right_layout.addWidget(hline())
        self.use_suffix_check = QCheckBox("使用后缀（关闭则直接替换原文件）")
        self.use_suffix_check.setChecked(True)
        self.use_suffix_check.setToolTip(
            "关闭后输出文件名不追加后缀；若输出到源目录且格式一致，"
            "压缩前会弹窗确认是否覆盖源文件"
        )
        right_layout.addWidget(self.use_suffix_check)
        self.suffix_edit = QLineEdit("_squeezed")
        right_layout.addWidget(self.suffix_edit)
        self.use_suffix_check.toggled.connect(self._on_use_suffix_changed)

        # 所有影响压缩结果的控件都要触发预览重算。
        # 之前只有模式下拉接了信号，质量/无损/优化级别等改了预览不会更新。
        for control in (
            self.quality_spin, self.size_spin, self.optimize_spin,
            self.gif_colors_spin, self.tiff_level_slider,
            self.resize_height_spin, self.resize_edge_spin,
        ):
            control.valueChanged.connect(self.schedule_preview)
        for control in (
            self.unit_combo, self.subsampling_combo, self.tiff_method_combo,
            self.ico_size_combo,
        ):
            control.currentIndexChanged.connect(self.schedule_preview)
        for control in (
            self.keep_metadata_check, self.progressive_check,
            self.keep_aspect_ratio_check, self.auto_best_check,
            self.animation_check,
        ):
            control.stateChanged.connect(self.schedule_preview)
        self.auto_best_check.stateChanged.connect(self._sync_candidate_visibility)

        # 所有控件建好后初始化一次显隐
        self._on_resize_mode_changed()
        self._on_mode_changed()
        left_layout.addStretch()
        # 候选结果表在 preview 构建时才创建，由 _build_ui 追加到这一竖的末尾。
        # 右竖 = 图片尺寸 / 文件夹 / 后缀 / 候选结果，合成一竖。
        self._settings_right_layout = right_layout
        return container

    def _build_preview(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(8, 4, 8, 8)

        toolbar = QHBoxLayout()
        self.preview_format_combo = QComboBox()
        self.preview_format_combo.addItems([
            "和输入保持一致", "JPG", "PNG", "WebP", "TIFF", "ICO", "GIF"
        ])
        self.preview_format_combo.setCurrentText("和输入保持一致")
        toolbar.addWidget(QLabel("输出格式"))
        toolbar.addWidget(self.preview_format_combo)

        self.compare_mode_combo = QComboBox()
        self.compare_mode_combo.addItems(["左右对比", "滑动对比", "差异对比"])
        toolbar.addWidget(self.compare_mode_combo)
        self.diff_factor_combo = QComboBox()
        self.diff_factor_combo.addItems(["x2", "x4", "x8", "x16"])
        self.diff_factor_combo.setCurrentText("x2")
        toolbar.addWidget(self.diff_factor_combo)

        self.swing_check = QCheckBox("自动摆动")
        toolbar.addWidget(self.swing_check)
        zoom_100 = QPushButton("100%")
        zoom_100.setCheckable(True)
        zoom_fit = QPushButton("适应窗口")
        zoom_fit.setCheckable(True)
        zoom_fit.setChecked(True)
        zoom_100.clicked.connect(lambda: self._on_zoom_button("100%", zoom_100, zoom_fit))
        zoom_fit.clicked.connect(lambda: self._on_zoom_button("适应窗口", zoom_fit, zoom_100))
        toolbar.addWidget(zoom_100)
        toolbar.addWidget(zoom_fit)
        self.live_check = QCheckBox("实时调参预览")
        self.live_check.setChecked(True)
        toolbar.addWidget(self.live_check)
        self.refresh_button = QPushButton("刷新预览")
        self.refresh_button.setToolTip("立即重新计算预览（即使未开启实时预览）")
        self.refresh_button.clicked.connect(self._on_refresh_preview)
        toolbar.addWidget(self.refresh_button)
        self.compare_select_button = QPushButton("选择对比图")
        self.compare_select_button.setToolTip("一次选择两张图片：先原图，后压缩图")
        self.compare_select_button.clicked.connect(self.choose_compare_images)
        toolbar.addWidget(self.compare_select_button)
        self.compare_clear_button = QPushButton("清除对比")
        self.compare_clear_button.setToolTip("清除对比模式里拖入的两张图片")
        self.compare_clear_button.clicked.connect(self.clear_compare_images)
        toolbar.addWidget(self.compare_clear_button)
        self.preview_progress = QProgressBar()
        self.preview_progress.setRange(0, 100)
        self.preview_progress.setValue(0)
        self.preview_progress.setFixedWidth(120)
        self.preview_progress.setFormat("%p%")
        self.preview_progress.setVisible(False)
        toolbar.addWidget(self.preview_progress)
        self.preview_stage = QLabel("")
        self.preview_stage.setFixedWidth(90)
        self.preview_stage.setStyleSheet("color: #2F80ED;")
        toolbar.addWidget(self.preview_stage)
        toolbar.addStretch(1)
        layout.addLayout(toolbar)

        self.compare = CompareView()
        self.compare.imagesDropped.connect(self._on_compare_images_dropped)
        layout.addWidget(self.compare, 1)

        self.preview_info = QLabel("")
        self.preview_info.setStyleSheet("color: #555;")
        layout.addWidget(self.preview_info)

        # 对比模式的候选结果列表：可导入本次压缩输出或任意三方结果做一键对照
        self.candidate_widget = QWidget()
        candidate_layout = QVBoxLayout(self.candidate_widget)
        candidate_layout.setContentsMargins(0, 0, 0, 0)
        candidate_layout.setSpacing(2)
        # 候选栏现在位于设置区右竖（窄列），按钮两行网格排布，避免挤成一行看不清。
        candidate_bar = QGridLayout()
        candidate_bar.setContentsMargins(0, 0, 0, 0)
        candidate_bar.setSpacing(2)
        self.candidate_hint = QLabel("自动挑最优候选（体积按预览尺寸估算）")
        self.candidate_hint.setWordWrap(True)
        # 与「后缀」等分区标题保持同样的蓝色粗体和上下间距，下面配同款横线。
        self.candidate_hint.setStyleSheet(
            "font-weight: 600; color: #2F80ED; padding-top: 6px; padding-bottom: 2px;"
        )
        self.candidate_hint.setVisible(True)
        candidate_bar.addWidget(self.candidate_hint, 0, 0, 1, 2)
        self.candidate_hint_line = hline()
        self.candidate_hint_line.setVisible(True)
        candidate_bar.addWidget(self.candidate_hint_line, 1, 0, 1, 2)
        self.import_results_button = QPushButton("导入本次压缩结果")
        self.import_results_button.clicked.connect(self.import_compress_results)
        self.add_candidates_button = QPushButton("添加候选图")
        self.add_candidates_button.clicked.connect(self.add_compare_candidates)
        self.auto_compare_button = QPushButton("一键对照（推荐）")
        self.auto_compare_button.setToolTip("计算全部候选的指标，星标推荐并自动设为压缩图")
        self.auto_compare_button.clicked.connect(self.auto_compare_candidates)
        self.clear_candidates_button = QPushButton("清除候选")
        self.clear_candidates_button.clicked.connect(self.clear_compare_candidates)
        for index, button in enumerate((
            self.import_results_button, self.add_candidates_button,
            self.auto_compare_button, self.clear_candidates_button,
        )):
            candidate_bar.addWidget(button, 2 + index // 2, index % 2)
        candidate_layout.addLayout(candidate_bar)
        self.candidate_table = QTableWidget(0, 5)
        self.candidate_table.setHorizontalHeaderLabels([
            "候选结果", "体积", "RMSE", "最大误差", "推荐"
        ])
        self.candidate_table.verticalHeader().setVisible(False)
        self.candidate_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.candidate_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        # 不再限制最大高度：候选区占满剩余高度，表格一直贴到设置区底部。
        self.candidate_table.setMinimumHeight(80)
        # 候选面板在设置区右竖底部固定显示，不占预览区高度；
        # 第一列随栏宽拉伸，其余列按内容收缩，窄栏也能看全。
        table_header = self.candidate_table.horizontalHeader()
        table_header.setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        for index in range(1, 5):
            table_header.setSectionResizeMode(
                index, QtWidgets.QHeaderView.ResizeToContents
            )
        self.candidate_table.doubleClicked.connect(self._on_candidate_double_clicked)
        # stretch=1 让表格吃掉标题/按钮之外的全部高度，底部贴住窗口最底。
        candidate_layout.addWidget(self.candidate_table, 1)
        self.candidate_widget.setVisible(True)

        self.preview_format_combo.currentIndexChanged.connect(self._on_format_changed)
        self.compare_mode_combo.currentIndexChanged.connect(self._on_compare_mode_changed)
        self.diff_factor_combo.currentIndexChanged.connect(self.schedule_preview)
        self.swing_check.stateChanged.connect(self._on_swing_changed)
        # 此时 compare 相关按钮才创建完毕，再同步一次模式显隐
        self._on_mode_changed()
        return widget

    # ---------- 事件处理 ----------

    def _on_resize_mode_changed(self):
        """按原版 7 种调整方式切换输入框与复选框的显隐。"""
        mode = self.resize_mode_combo.currentText()
        active = mode != "保持原始尺寸"
        self.resize_input_widget.setVisible(active)
        self.resize_flags_widget.setVisible(active)
        is_percent = mode == "百分比"
        show_width = mode in ("指定像素", "百分比", "宽度")
        show_height = mode in ("指定像素", "百分比", "高度")
        show_edge = mode in ("短边", "长边")
        for widget in (self.resize_width_label, self.resize_width_spin):
            widget.setVisible(show_width)
        for widget in (self.resize_height_label, self.resize_height_spin):
            widget.setVisible(show_height)
        for widget in (self.resize_edge_label, self.resize_edge_spin):
            widget.setVisible(show_edge)
        suffix = "%" if is_percent else " px"
        maximum = (
            100 if is_percent and self.do_not_enlarge_check.isChecked()
            else 999 if is_percent else 99999
        )
        for spin in (self.resize_width_spin, self.resize_height_spin):
            spin.setSuffix(suffix)
            spin.setMaximum(maximum)
            if is_percent and spin.value() == 0:
                spin.setValue(100)
        self.keep_aspect_ratio_check.setEnabled(
            mode in ("百分比", "短边", "长边")
        )
        self.schedule_preview()

    def _on_resize_width_changed(self, value):
        """百分比 + 保持长宽比时，宽度变化同步高度（与原版一致）。"""
        if (
            self.resize_mode_combo.currentText() == "百分比"
            and self.keep_aspect_ratio_check.isChecked()
        ):
            self.resize_height_spin.blockSignals(True)
            self.resize_height_spin.setValue(value)
            self.resize_height_spin.blockSignals(False)
        self.schedule_preview()

    def _on_do_not_enlarge_changed(self):
        """勾选不要放大后，百分比上限从 999 收紧到 100。"""
        if self.resize_mode_combo.currentText() == "百分比":
            maximum = 100 if self.do_not_enlarge_check.isChecked() else 999
            for spin in (self.resize_width_spin, self.resize_height_spin):
                spin.setMaximum(maximum)
                if spin.value() > maximum:
                    spin.setValue(maximum)
        self.schedule_preview()

    def _on_mode_changed(self):
        mode = self.mode_combo.currentText()
        index = self.mode_combo.currentIndex()
        compare_mode = mode == "对比模式"
        # 前三个模式平等独立：只切换当前模式的输入控件，不改写其他模式的设置。
        self.quality_widget.setVisible(index == 0)
        self.size_widget.setVisible(index == 1)
        self.lossless_widget.setVisible(index == 2)
        self.compare_hint.setVisible(compare_mode)
        # 对比模式只比较外部图片，不压缩，隐藏尺寸与格式参数，避免误以为会影响对比
        for widget in (
            self.resize_section, self.resize_line, self.resize_mode_combo,
            self.resize_input_widget, self.resize_flags_widget,
        ):
            widget.setVisible(not compare_mode)
        if hasattr(self, "compare"):
            self.compare.external_compare = compare_mode
            if not compare_mode:
                self.compare.update()
        if hasattr(self, "compare_select_button"):
            self.compare_select_button.setVisible(compare_mode)
            self.compare_clear_button.setVisible(compare_mode)
        if hasattr(self, "candidate_widget"):
            self._sync_candidate_visibility()
        # 无损模式只有 PNG 有优化级别参数，其他格式不显示任何参数（由 _on_format_changed 控制）
        self._on_format_changed()
        self.schedule_preview()

    def _visible_format(self) -> str:
        """当前应显示的格式分区：指定格式直接用；跟随输入时按选中文件推断。"""
        if not hasattr(self, "preview_format_combo"):
            return ""
        fmt = self.preview_format_combo.currentText()
        if fmt != "和输入保持一致":
            return fmt
        row = self.table.currentRow()
        if row >= 0 and self.table.item(row, 0):
            path = self.table.item(row, 0).data(Qt.UserRole)
            if path:
                return resolve_format(
                    Settings(output_format="和输入保持一致"), Path(path)
                )
        return ""

    def _on_format_changed(self):
        compare_mode = self.mode_combo.currentText() == "对比模式"
        # 跟随输入时，列表里每个文件的格式可能不同：所有格式分区都要列出，
        # 各组设置只对输出为该格式的文件生效，不能只按当前选中行猜一个格式。
        follow_input = (
            not compare_mode
            and hasattr(self, "preview_format_combo")
            and self.preview_format_combo.currentText() == "和输入保持一致"
        )
        active = "" if compare_mode else self._visible_format()
        lossless_mode = self.mode_combo.currentText() == "无损模式"
        panels = {
            "PNG": [self.png_section, self.png_line, self.keep_metadata_check],
            "JPG": [self.jpeg_section, self.jpeg_line, self.subsampling_row,
                    self.progressive_check],
            "WebP": [self.webp_section, self.webp_line, self.webp_hint,
                     self.animation_check],
            "TIFF": [self.tiff_section, self.tiff_line,
                     self.tiff_method_combo, self.tiff_level_widget],
            "ICO": [self.ico_section, self.ico_line],
            "GIF": [self.gif_section, self.gif_line, self.gif_colors_widget],
        }
        for name, widgets in panels.items():
            visible = follow_input or (name == active)
            for widget in widgets:
                widget.setVisible(visible)
        if hasattr(self, "follow_format_hint"):
            self.follow_format_hint.setVisible(follow_input)
        # 无损模式：只有 PNG 显示优化级别；PNG 在有损模式下不显示优化级别
        self.optimize_widget.setVisible(
            lossless_mode and (follow_input or active == "PNG")
        )
        # 无损模式下其他格式没有可调参数：隐藏其专属控件，只保留分区标题
        if lossless_mode:
            for name, widgets in panels.items():
                if name != "PNG" and (follow_input or name == active):
                    for widget in widgets[2:]:
                        widget.setVisible(False)
        self.ico_size_combo.parentWidget().setVisible(
            (follow_input or active == "ICO") and not lossless_mode
        )
        self.auto_best_check.setVisible(
            self.mode_combo.currentIndex() == 0
            and (follow_input or active in ("PNG", "JPG"))
        )
        if hasattr(self, "candidate_widget"):
            self._sync_candidate_visibility()
        self.schedule_preview()

    def _on_compare_mode_changed(self):
        self.compare.mode = self.compare_mode_combo.currentText()
        self.compare.update()

    def _on_swing_changed(self, state):
        self.compare.auto_swing = bool(state)
        if not self.compare.auto_swing:
            self.compare.divider_ratio = 0.5
            self.compare.update()

    def _on_zoom_button(self, value: str, checked_button, other_button):
        if checked_button.isChecked():
            other_button.setChecked(False)
            self.compare.reset_view(value)
        else:
            checked_button.setChecked(True)

    def choose_output_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择输出文件夹")
        if folder:
            self.output_folder_edit.setText(folder)

    # ---------- 外部图片对比 ----------

    def choose_compare_images(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择对比图片（先原图，后压缩图）", "",
            "图片文件 (*.png *.jpg *.jpeg *.webp *.tif *.tiff *.bmp *.gif *.ico)"
        )
        if paths:
            self._on_compare_images_dropped(paths)

    def clear_compare_images(self):
        self.compare_original_path = None
        self.compare_compressed_path = None
        self._last_compare_key = None
        if self.compare_worker is not None and self.compare_worker.isRunning():
            self.compare_worker.cancel()
        self.compare.clear_images()
        self.preview_info.setText("对比模式：等待拖入原图与压缩图")
        self.preview_progress.setVisible(False)
        self.preview_stage.setText("")
        self.statusBar().showMessage("已清除对比图片")

    # ---------- 候选列表：自动挑档 + 对比模式多结果 ----------

    def _sync_candidate_visibility(self):
        compare_mode = self.mode_combo.currentText() == "对比模式"
        # 候选面板、标题与横线在设置区右竖底部固定一直显示，
        # 不再跟随「自动挑最优」勾选状态或输出格式隐藏。
        self.candidate_widget.setVisible(True)
        self.candidate_hint.setVisible(True)
        self.candidate_hint_line.setVisible(True)
        for button in (
            self.import_results_button, self.add_candidates_button,
            self.auto_compare_button, self.clear_candidates_button,
        ):
            button.setVisible(compare_mode)

    def _show_auto_candidates(self, candidates: list, scale: float):
        """画质模式自动挑档：把全部档位与 RMSE / 体积直接列出来。"""
        self.candidate_table.setRowCount(0)
        for candidate in candidates or []:
            row = self.candidate_table.rowCount()
            self.candidate_table.insertRow(row)
            estimate = int(candidate.get("size", 0) / max(scale, 1e-9))
            values = [
                candidate.get("label", "-"), format_size(estimate),
                str(candidate.get("rmse", "-")),
                str(candidate.get("max_error", "-")),
                "★" if candidate.get("recommended") else "",
            ]
            for column, value in enumerate(values):
                self.candidate_table.setItem(row, column, QTableWidgetItem(value))

    def _refresh_candidate_table(self):
        self.candidate_table.setRowCount(0)
        for candidate in self.compare_candidates:
            path = candidate.get("path", "")
            row = self.candidate_table.rowCount()
            self.candidate_table.insertRow(row)
            values = [
                Path(path).name if path else candidate.get("label", "-"),
                format_size(candidate.get("size", 0)),
                "-" if candidate.get("rmse") is None else str(candidate["rmse"]),
                "-" if candidate.get("max_error") is None else str(candidate["max_error"]),
                "★" if candidate.get("recommended") else "",
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.UserRole, path)
                self.candidate_table.setItem(row, column, item)

    def _mark_recommended_candidate(self):
        usable = [
            c for c in self.compare_candidates
            if c.get("rmse") is not None and c.get("size")
        ]
        for candidate in self.compare_candidates:
            candidate["recommended"] = False
        if not usable:
            return None
        max_rmse = max(c.get("rmse", 0) for c in usable) or 1
        max_size = max(c.get("size", 0) for c in usable) or 1
        for candidate in usable:
            candidate["score"] = round(
                candidate["rmse"] / max_rmse + candidate["size"] / max_size, 4
            )
        best = min(usable, key=lambda c: c["score"])
        best["recommended"] = True
        return best

    def import_compress_results(self):
        """把本次压缩的输出文件导入候选列表，用于三方结果对照。"""
        if not self.results:
            self.statusBar().showMessage("还没有压缩结果可导入")
            return
        if not self.compare_original_path:
            first = next((r.get("path") for r in self.results if r.get("path")), None)
            if first:
                self.compare_original_path = first
        added = 0
        for result in self.results:
            path = result.get("output_path")
            if not path or not Path(path).is_file():
                continue
            if any(c.get("path") == path for c in self.compare_candidates):
                continue
            metrics = result.get("metrics", {})
            self.compare_candidates.append({
                "path": path,
                "size": result.get("compressed_size", 0),
                "rmse": metrics.get("rmse", 0.0),
                "max_error": metrics.get("max_error", 0),
                "source": result.get("path", ""),
            })
            added += 1
        self._mark_recommended_candidate()
        self._refresh_candidate_table()
        self.statusBar().showMessage(f"已导入 {added} 个压缩结果")

    def add_compare_candidates(self):
        """手工加入原版 / 网页版 / 其他工具的压缩输出。"""
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择候选结果图", "",
            "图片文件 (*.png *.jpg *.jpeg *.webp *.tif *.tiff *.bmp *.gif *.ico)"
        )
        added = 0
        for path in paths:
            if not Path(path).is_file():
                continue
            if any(c.get("path") == path for c in self.compare_candidates):
                continue
            self.compare_candidates.append({
                "path": path, "size": Path(path).stat().st_size,
                "rmse": None, "max_error": None,
            })
            added += 1
        self._refresh_candidate_table()
        self.statusBar().showMessage(f"已添加 {added} 个候选结果")

    def clear_compare_candidates(self):
        if self.candidate_worker is not None and self.candidate_worker.isRunning():
            self.candidate_worker.cancel()
        self.compare_candidates = []
        self.candidate_table.setRowCount(0)
        self.statusBar().showMessage("已清除候选结果")

    def auto_compare_candidates(self):
        """一键计算全部候选指标，星标推荐并把它设为压缩图。"""
        if not self.compare_original_path:
            self.statusBar().showMessage("请先设置原图，再一键对照")
            return
        if not self.compare_candidates:
            self.statusBar().showMessage("请先导入或添加候选结果")
            return
        if self.candidate_worker is not None and self.candidate_worker.isRunning():
            self.candidate_worker.cancel()
        self._candidate_auto_set = True
        self._preview_generation += 1
        worker = CandidateMetricsWorker(
            self.compare_original_path, list(self.compare_candidates),
            self._preview_generation, self,
        )
        worker.row_ready.connect(self._on_candidate_row_ready)
        worker.all_done.connect(self._on_candidate_all_done)
        worker.failed.connect(self._on_candidate_failed)
        worker.finished.connect(lambda w=worker: self._cleanup_candidate_worker(w))
        self.candidate_worker = worker
        self.statusBar().showMessage("正在计算候选指标...")
        worker.start()

    def _on_candidate_row_ready(self, index: int, item: dict):
        if 0 <= index < len(self.compare_candidates):
            self.compare_candidates[index] = item
        self._refresh_candidate_table()

    def _on_candidate_all_done(self, results: list):
        self.compare_candidates = results
        best = self._mark_recommended_candidate()
        self._refresh_candidate_table()
        if self._candidate_auto_set and best:
            self.compare_compressed_path = best.get("path")
            self._last_compare_key = None
            self._on_refresh_preview()
            self.statusBar().showMessage(
                f"已对照 {len(results)} 个结果，推荐：{Path(best['path']).name}"
            )

    def _on_candidate_failed(self, message: str):
        self.statusBar().showMessage(f"候选指标计算失败：{message}")

    def _cleanup_candidate_worker(self, worker):
        if self.candidate_worker is worker:
            self.candidate_worker = None

    def _on_candidate_double_clicked(self, index):
        path = self.candidate_table.item(index.row(), 0).data(Qt.UserRole)
        if not path:
            return
        if not self.compare_original_path:
            self.compare_original_path = path
            self.compare_compressed_path = None
        else:
            self.compare_compressed_path = path
        self._last_compare_key = None
        self._on_refresh_preview()

    def _on_compare_images_dropped(self, paths: list):
        # 非对比模式拖到预览区：当作普通导入，方便使用
        if self.mode_combo.currentText() != "对比模式":
            self.add_paths(paths)
            return
        valid = [
            str(path) for path in paths
            if Path(path).is_file()
            and Path(path).suffix.lower() in INPUT_EXTENSIONS
        ]
        if not valid:
            self.statusBar().showMessage("没有识别到可用的图片文件")
            return
        if len(valid) >= 2:
            # 一次拖入多张：第一张原图、第二张压缩图，其余忽略
            self.compare_original_path = valid[0]
            self.compare_compressed_path = valid[1]
            if len(valid) > 2:
                self.statusBar().showMessage("对比模式只取前两张图片：先原图，后压缩图")
        elif self.compare_original_path and not self.compare_compressed_path:
            # 分两次拖入：补上压缩图
            self.compare_compressed_path = valid[0]
        else:
            # 否则这次先作为原图，等待再拖入压缩图
            self.compare_original_path = valid[0]
            self.compare_compressed_path = None
        self._on_refresh_preview()

    # ---------- 文件操作 ----------

    def add_paths(self, paths: list):
        existing = {
            self.table.item(row, 0).data(Qt.UserRole)
            for row in range(self.table.rowCount())
            if self.table.item(row, 0)
        }
        header = self.table.horizontalHeader()
        sort_column = header.sortIndicatorSection()
        sort_order = header.sortIndicatorOrder()
        self.table.setSortingEnabled(False)
        added = 0
        for path in paths:
            path = str(path)
            if path in existing or not Path(path).is_file():
                continue
            if Path(path).suffix.lower() not in INPUT_EXTENSIONS:
                continue
            stat = Path(path).stat()
            with Image.open(path) as image:
                size = image.size
            values = [
                Path(path).name,
                format_size(stat.st_size),
                f"{size[0]}x{size[1]}",
                "0%", "-", "-", "-", ""
            ]
            sort_values = [
                Path(path).name.lower(), stat.st_size, size[0] * size[1],
                0.0, 0.0, 0.0, 0.0, ""
            ]
            row = self.table.rowCount()
            self.table.insertRow(row)
            for column, (value, sort_value) in enumerate(zip(values, sort_values)):
                item = SortableItem(value)
                item.setData(SORT_ROLE, sort_value)
                if column == 0:
                    item.setData(Qt.UserRole, path)
                self.table.setItem(row, column, item)
            existing.add(path)
            added += 1
        self.table.setSortingEnabled(True)
        if added:
            self.table.sortItems(sort_column, sort_order)
        if added and self.table.rowCount() == added:
            self.table.selectRow(0)
        self.statusBar().showMessage(f"已添加 {added} 个文件")

    def open_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "打开图片", "",
            "图片文件 (*.png *.jpg *.jpeg *.webp *.tif *.tiff *.bmp *.gif *.ico)"
        )
        if paths:
            self.add_paths(paths)

    def open_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "打开文件夹")
        if not folder:
            return
        paths = []
        for root, _, files in os.walk(folder):
            for name in files:
                if Path(name).suffix.lower() in INPUT_EXTENSIONS:
                    paths.append(os.path.join(root, name))
        self.add_paths(paths)

    def remove_selected(self):
        rows = sorted(
            {item.row() for item in self.table.selectedItems()}, reverse=True
        )
        for row in rows:
            self.table.removeRow(row)
        self._last_preview_key = None
        self.schedule_preview()

    def clear_all(self):
        if self.table.rowCount() == 0:
            return
        reply = QMessageBox.question(
            self, "清空列表", "确定要清空文件列表吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )
        if reply == QMessageBox.Yes:
            self.table.setRowCount(0)
            self.compare.clear_images()
            self.preview_info.setText("")
            self._last_preview_key = None

    # ---------- 设置收集 ----------

    def _clear_source_backups(self):
        """清理上一轮覆盖任务的临时原图备份（退出程序时也会调用）。"""
        self._source_backups.clear()
        if self._backup_root:
            shutil.rmtree(self._backup_root, ignore_errors=True)
            self._backup_root = None

    def closeEvent(self, event):
        self._clear_source_backups()
        super().closeEvent(event)

    def _on_use_suffix_changed(self, checked: bool):
        """关闭后缀后禁用后缀输入框，并按新的输出路径规则刷新预览。"""
        self.suffix_edit.setEnabled(checked)
        self._last_preview_key = None
        self.schedule_preview()

    def collect_settings(self) -> Settings:
        settings = Settings()
        mode_index = self.mode_combo.currentIndex()
        settings.mode = {
            0: "quality", 1: "size", 2: "lossless", 3: "compare"
        }.get(mode_index, "quality")
        settings.quality = self.quality_spin.value()
        settings.max_output_size = self.size_spin.value()
        settings.size_unit = self.unit_combo.currentText()
        settings.resize_mode = self.resize_mode_combo.currentText()
        settings.resize_width = self.resize_width_spin.value()
        settings.resize_height = self.resize_height_spin.value()
        settings.resize_percent_width = self.resize_width_spin.value()
        settings.resize_percent_height = self.resize_height_spin.value()
        settings.resize_edge = self.resize_edge_spin.value()
        settings.do_not_enlarge = self.do_not_enlarge_check.isChecked()
        settings.keep_aspect_ratio = self.keep_aspect_ratio_check.isChecked()
        settings.output_format = self.preview_format_combo.currentText()
        settings.jpeg_subsampling = self.subsampling_combo.currentText()
        settings.jpeg_progressive = self.progressive_check.isChecked()
        settings.auto_best = self.auto_best_check.isChecked()
        settings.preserve_animation = self.animation_check.isChecked()
        settings.png_optimize_level = self.optimize_spin.value()
        settings.tiff_method = self.tiff_method_combo.currentText()
        settings.tiff_level = self.tiff_level_slider.value()
        settings.ico_size = int(self.ico_size_combo.currentText())
        settings.gif_colors = self.gif_colors_spin.value()
        # 无损是独立模式，由 mode 决定；画质/大小模式都是有损。
        settings.lossless = settings.mode == "lossless"
        settings.keep_metadata = self.keep_metadata_check.isChecked()
        settings.same_folder = self.same_folder_check.isChecked()
        settings.output_folder = self.output_folder_edit.text().strip()
        settings.keep_structure = self.keep_structure_check.isChecked()
        settings.skip_if_bigger = self.skip_bigger_check.isChecked()
        settings.move_original = self.move_original_check.isChecked()
        settings.keep_created = self.keep_created_check.isChecked()
        settings.keep_modified = self.keep_modified_check.isChecked()
        settings.keep_accessed = self.keep_accessed_check.isChecked()
        settings.keep_dates = False
        settings.use_suffix = self.use_suffix_check.isChecked()
        settings.suffix = self.suffix_edit.text() if settings.use_suffix else ""
        return settings

    # ---------- 预览 ----------

    def schedule_preview(self):
        if not hasattr(self, "live_check") or not self.live_check.isChecked():
            return
        # 不能因为旧预览线程还在跑就丢掉请求：_start_preview 会取消旧线程并启动新的。
        # 之前的提前 return 会导致改了设置却永远不刷新。
        self._preview_timer.start(120)

    def _on_refresh_preview(self):
        """手动刷新：清掉去重键、跳过防抖，立即重新计算预览。"""
        self._preview_timer.stop()
        self._last_preview_key = None
        self._last_compare_key = None
        if self.mode_combo.currentText() == "对比模式":
            self._start_compare_load()
        else:
            self._start_preview()

    def _start_preview(self):
        if self.mode_combo.currentText() == "对比模式":
            self._start_compare_load()
            return
        row = self.table.currentRow()
        if row < 0 or not self.table.item(row, 0):
            self.compare.clear_images()
            self.preview_info.setText("")
            return
        path = self.table.item(row, 0).data(Qt.UserRole)
        if not path or not Path(path).is_file():
            return
        settings = self.collect_settings()
        backup = self._source_backups.get(path)
        key = (
            path, backup, repr(vars(settings)), self.diff_factor_combo.currentText(),
            self.compare.mode,
        )
        if key == self._last_preview_key:
            return
        self._last_preview_key = key
        # 保存本次计算用的参数快照，信息栏显示它而不是重新读取界面，
        # 避免"下拉已改成大小、信息栏却还显示画质模式"这类不一致。
        self._preview_settings = settings
        self._preview_generation += 1
        generation = self._preview_generation
        if self.preview_worker is not None and self.preview_worker.isRunning():
            self.preview_worker.cancel()
        worker = PreviewWorker(
            path, settings, generation, self, source_override=backup
        )
        worker.progress.connect(self._on_preview_progress)
        worker.ready.connect(self._on_preview_ready)
        worker.failed.connect(self._on_preview_failed)
        worker.finished.connect(lambda w=worker: self._cleanup_preview_worker(w))
        self.preview_progress.setValue(0)
        self.preview_progress.setVisible(True)
        self.preview_stage.setText("读取图片")
        self.preview_worker = worker
        worker.start()

    def _start_compare_load(self):
        """对比模式：读取拖入的两张外部图片，不需要文件列表与压缩参数。"""
        if not self.compare_original_path:
            if self.compare_worker is not None and self.compare_worker.isRunning():
                self.compare_worker.cancel()
            self.compare.clear_images()
            self.preview_info.setText("对比模式：把两张图片拖到预览区（先原图，后压缩图）")
            self.preview_progress.setVisible(False)
            self.preview_stage.setText("")
            self._last_compare_key = None
            return
        if not self.compare_compressed_path:
            self.preview_info.setText(
                "已设为原图：" + Path(self.compare_original_path).name
                + "；请再拖入一张压缩图（或直接一次拖入两张）"
            )
            return
        key = (
            self.compare_original_path, self.compare_compressed_path,
            self.diff_factor_combo.currentText(), self.compare.mode,
        )
        if key == self._last_compare_key:
            return
        self._last_compare_key = key
        self._preview_generation += 1
        generation = self._preview_generation
        if self.preview_worker is not None and self.preview_worker.isRunning():
            self.preview_worker.cancel()
        if self.compare_worker is not None and self.compare_worker.isRunning():
            self.compare_worker.cancel()
        worker = CompareImagesWorker(
            self.compare_original_path, self.compare_compressed_path, generation, self
        )
        worker.progress.connect(self._on_preview_progress)
        worker.ready.connect(self._on_compare_ready)
        worker.failed.connect(self._on_compare_failed)
        worker.finished.connect(lambda w=worker: self._cleanup_compare_worker(w))
        self.preview_progress.setValue(0)
        self.preview_progress.setVisible(True)
        self.preview_stage.setText("读取图片")
        self.compare_worker = worker
        worker.start()

    def _on_compare_ready(
        self, generation, original, compressed, metrics, original_dimensions,
        compressed_dimensions, original_size, compressed_size, stretched
    ):
        if generation != self._preview_generation:
            return
        self.preview_progress.setValue(100)
        self.preview_progress.setVisible(False)
        self.preview_stage.setText("")
        factor = int(self.diff_factor_combo.currentText().replace("x", ""))
        self.compare.set_images(original, compressed, factor)
        align_note = (
            f"压缩图 {compressed_dimensions[0]}x{compressed_dimensions[1]} "
            f"已拉伸到原图 {original_dimensions[0]}x{original_dimensions[1]}"
            if stretched else "分辨率一致"
        )
        self.preview_info.setText(
            f"对比模式　原图：{Path(self.compare_original_path).name} "
            f"{format_size(original_size)}　|　压缩图：{Path(self.compare_compressed_path).name} "
            f"{format_size(compressed_size)}　{align_note}　"
            f"最大误差：{metrics['max_error']}　RMSE：{metrics['rmse']}　"
            f"独特颜色：{metrics['unique_colors']} 种"
        )
        self.statusBar().showMessage("对比图片已加载")

    def _on_compare_failed(self, generation: int, message: str):
        if generation != self._preview_generation:
            return
        self.preview_progress.setVisible(False)
        self.preview_stage.setText("")
        self.preview_info.setText(f"对比失败：{message}")

    def _cleanup_compare_worker(self, worker):
        if self.compare_worker is worker:
            self.compare_worker = None
            if not self.preview_progress.isHidden():
                self.preview_progress.setVisible(False)
                self.preview_stage.setText("")

    def _on_preview_progress(self, generation: int, value: int, text: str):
        if generation != self._preview_generation:
            return
        self.preview_progress.setValue(value)
        self.preview_stage.setText(text)

    def _on_preview_ready(
        self, path, generation, original, compressed, metrics,
        original_size, compressed_size, original_dimensions, preview_dimensions
    ):
        if generation != self._preview_generation:
            return
        self.preview_progress.setValue(100)
        self.preview_progress.setVisible(False)
        self.preview_stage.setText("")
        factor = int(self.diff_factor_combo.currentText().replace("x", ""))
        self.compare.set_images(original, compressed, factor)
        note = ""
        if preview_dimensions != original_dimensions:
            note = f"（预览缩放到 {preview_dimensions[0]}x{preview_dimensions[1]}）"
        settings = getattr(self, "_preview_settings", None) or self.collect_settings()
        strategy = metrics.get("strategy", "")
        if settings.mode == "size":
            mode_text = (
                f"大小模式：上限 {settings.max_output_size} {settings.size_unit}，"
                f"自动选择最优画质（含 +{int(SIZE_TOLERANCE * 100)}% 容差）"
            )
            if strategy == "tiff_traversal":
                mode_text += "；TIFF 已遍历压缩算法取最小"
        elif settings.mode == "lossless":
            if metrics.get("lossless_skip_policy") == "force":
                mode_text = "无损模式：该格式本身无法零误差，按最高画质输出，变大将跳过"
            elif metrics.get("lossless_format_note"):
                mode_text = f"无损模式：{metrics['lossless_format_note']}"
            else:
                mode_text = "无损模式：像素零误差，变大照常保存"
        else:
            mode_text = (
                f"画质模式：当前画质 {settings.quality}，忽略体积大小"
            )
            if str(strategy).startswith("auto_best"):
                mode_text += f"；自动挑最优，推荐 {metrics.get('recommended_label')}（{len(metrics.get('candidates', []))} 档）"
        warn = ""
        if settings.mode == "size" and settings.output_format in ("GIF", "ICO"):
            warn = "　⚠ 该格式无法按大小自动调节"
        if metrics.get("within_tolerance"):
            warn += (
                "　容差内：略超上限但在 +"
                f"{int(SIZE_TOLERANCE * 100)}% 内，已接受"
            )
        if metrics.get("over_limit"):
            warn += (
                "　⚠ 最低画质仍超上限 "
                f"{format_size(metrics.get('target_bytes'))} → "
                f"{format_size(metrics.get('estimated_output_bytes'))}，"
                "请调大上限或缩小图片"
            )
        if metrics.get("animated_frames"):
            warn += f"　动画 WebP：保留 {metrics['animated_frames']} 帧"
        # 预览字节是缩略图的大小，不是最终输出；按面积比例反推并明确标注
        estimated = metrics.get("estimated_output_bytes", compressed_size)
        size_text = f"预计输出 {format_size(estimated)}"
        if metrics.get("preview_scale", 1.0) < 0.999:
            size_text += f"（预览缩略图 {format_size(compressed_size)}）"
        shown_format = metrics.get("actual_format", settings.output_format)
        self.preview_info.setText(
            f"{note}　{mode_text}　格式：{shown_format}{warn}　"
            f"{format_size(original_size)} → {size_text}　"
            f"最大误差：{metrics['max_error']}　RMSE：{metrics['rmse']}　"
            f"独特颜色：{metrics['unique_colors']} 种"
        )
        if str(strategy).startswith("auto_best"):
            self._show_auto_candidates(
                metrics.get("candidates", []), metrics.get("preview_scale", 1.0)
            )
        elif self.mode_combo.currentIndex() != 3:
            self.candidate_table.setRowCount(0)

    def _on_preview_failed(self, path, generation, message):
        if generation == self._preview_generation:
            self.preview_progress.setVisible(False)
            self.preview_stage.setText("")
            self.preview_info.setText(f"预览失败：{message}")

    def _cleanup_preview_worker(self, worker):
        if self.preview_worker is worker:
            self.preview_worker = None
            # 线程被取消时不会发 ready/failed，这里兜底隐藏进度条
            if not self.preview_progress.isHidden():
                self.preview_progress.setVisible(False)
                self.preview_stage.setText("")

    # ---------- 压缩 ----------

    def start_compress(self):
        if self.mode_combo.currentText() == "对比模式":
            QMessageBox.information(
                self, APP_NAME, "对比模式只比较外部图片，不执行压缩。\n请切回画质 / 大小 / 无损模式后再压缩。"
            )
            return
        if self.table.rowCount() == 0:
            QMessageBox.information(self, APP_NAME, "请先添加图片。")
            return
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, APP_NAME, "正在压缩中，请稍候。")
            return
        self._preview_timer.stop()
        if self.preview_worker is not None and self.preview_worker.isRunning():
            self.preview_worker.cancel()
        self._last_preview_key = None
        settings = self.collect_settings()
        if not settings.same_folder and settings.output_folder:
            Path(settings.output_folder).mkdir(parents=True, exist_ok=True)
        paths = [
            self.table.item(row, 0).data(Qt.UserRole)
            for row in range(self.table.rowCount())
            if self.table.item(row, 0)
        ]

        # 关闭后缀 + 输出到源目录时，先算出真正会被覆盖的文件，弹窗确认。
        # 只有输出路径与原路径完全一致才算覆盖（跨格式输出换扩展名不算）。
        self._clear_source_backups()
        if not settings.use_suffix and settings.same_folder:
            overwrite_paths = []
            for path in paths:
                try:
                    fmt, _, _ = resolve_lossless_format(settings, Path(path))
                    out = output_path_for(Path(path), settings, fmt)
                    if out.resolve() == Path(path).resolve():
                        overwrite_paths.append(path)
                except Exception:
                    continue
            if overwrite_paths:
                sample = "\n".join(
                    "  · " + Path(p).name for p in overwrite_paths[:6]
                )
                more = (
                    f"\n  …… 还有 {len(overwrite_paths) - 6} 个"
                    if len(overwrite_paths) > 6 else ""
                )
                reply = QMessageBox.warning(
                    self, APP_NAME,
                    f"以下 {len(overwrite_paths)} 个文件将被压缩结果直接覆盖，"
                    f"原文件无法恢复：\n\n{sample}{more}\n\n确认继续压缩吗？",
                    QMessageBox.Ok | QMessageBox.Cancel, QMessageBox.Cancel,
                )
                if reply != QMessageBox.Ok:
                    self.statusBar().showMessage("已取消压缩，原文件未改动")
                    return
                # 备份原图到临时目录：压缩从备份读，输出仍写回原路径；
                # 之后的预览也读备份，前后对比不会因为原文件被替换而失效。
                root = tempfile.mkdtemp(prefix="ALS_orig_")
                self._backup_root = root
                for index, path in enumerate(overwrite_paths):
                    backup = Path(root) / f"{index:04d}_{Path(path).name}"
                    shutil.copy2(path, backup)
                    self._source_backups[path] = str(backup)

        self.results = []
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.compress_stage.setText("第 1/%d 张：准备中" % len(paths))
        # 先在每行信息列写「压缩中...」，大图耗时较长时用户能明确看出任务仍在处理，
        # 不会再误以为点了压缩却什么都没发生。
        for row in range(len(paths)):
            info_item = self.table.item(row, 7)
            if info_item is None:
                info_item = SortableItem("压缩中...")
                self.table.setItem(row, 7, info_item)
            else:
                info_item.setText("压缩中...")
        self.table.viewport().update()
        self.worker = CompressWorker(
            paths, settings, self, source_overrides=self._source_backups
        )
        self.worker.progress.connect(self._on_compress_progress)
        self.worker.item_done.connect(self._on_item_done)
        self.worker.all_done.connect(self._on_all_done)
        self.worker.start()
        self.statusBar().showMessage("正在压缩...")

    def _on_compress_progress(self, percent: int, text: str):
        self.progress.setValue(percent)
        self.compress_stage.setText(text)

    def _on_item_done(self, index: int, result: dict):
        path = result.get("path")
        row = -1
        for candidate in range(self.table.rowCount()):
            item = self.table.item(candidate, 0)
            if item is not None and item.data(Qt.UserRole) == path:
                row = candidate
                break
        if row < 0 and 0 <= index < self.table.rowCount():
            # 路径匹配失败时用任务序号回退：paths 的顺序就是启动压缩时的表格行顺序，
            # 避免压缩完成弹窗说成功、列表却静默不更新的情况。
            row = index
        if row < 0:
            return
        metrics = result.get("metrics", {})
        state = result.get("status", "")
        original_size = result.get("original_size", 0)
        compressed_size = result.get("compressed_size", 0)
        # 与原版一致：成功时旧大小加删除线 + 新大小；跳过/失败只显示当前大小
        if state in ("skipped", "error"):
            size_text = format_size(compressed_size)
        elif original_size != compressed_size:
            size_text = (
                f"<s><small>{format_size(original_size)}</small></s> "
                f"{format_size(compressed_size)}"
            )
        else:
            size_text = format_size(compressed_size)
        values = [
            None,
            size_text,
            f"{result['compressed_dimensions'][0]}x{result['compressed_dimensions'][1]}",
            f"{result['saved_percent']:.0f}%",
            str(metrics.get("max_error", "-")),
            str(metrics.get("rmse", "-")),
            str(metrics.get("unique_colors", "-")),
            result.get("info", ""),
        ]
        sort_values = [
            None,
            result.get("compressed_size", 0),
            result.get("compressed_dimensions", (0, 0))[0]
            * result.get("compressed_dimensions", (0, 0))[1],
            result.get("saved_percent", 0.0),
            metrics.get("max_error", 0.0),
            metrics.get("rmse", 0.0),
            metrics.get("unique_colors", 0.0),
            result.get("info", ""),
        ]
        header = self.table.horizontalHeader()
        sort_column = header.sortIndicatorSection()
        sort_order = header.sortIndicatorOrder()
        self.table.setSortingEnabled(False)
        name_item = self.table.item(row, 0)
        if name_item is not None:
            name_item.setIcon(status_icon(state))
        for column in range(1, len(values)):
            item = self.table.item(row, column)
            if item is None:
                item = SortableItem()
                self.table.setItem(row, column, item)
            item.setText(values[column])
            item.setData(SORT_ROLE, sort_values[column])
        self.table.setSortingEnabled(True)
        self.table.sortItems(sort_column, sort_order)

    def _on_all_done(self, results: list):
        self.results = results
        self.progress.setValue(100)
        self.progress.setVisible(False)
        self.compress_stage.setText("")
        self.statusBar().showMessage("压缩完成")
        DoneDialog(results, self).exec_()
        self._last_preview_key = None
        self.schedule_preview()

    def show_about(self):
        AboutDialog(self).exec_()


def main():
    # 与 ALiaoSha-Capture-Palette 一致：启用高 DPI 缩放，保证面板尺寸显示一致
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(QIcon(resource_path("logo.png")))
    app.setFont(QFont("Microsoft YaHei", 10))
    window = MainWindow()
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
