#!/usr/bin/env python3
"""KarinVox v1.3.0 — Fullscreen Transparent Click-Through PyQt5 Overlay.

Window flags enforce click-through always-on-top rendering:
  Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
  Qt.WA_TranslucentBackground | Qt.WA_TransparentForMouseEvents
"""

from __future__ import annotations

import math
from typing import Optional

from PyQt5.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt5.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PyQt5.QtWidgets import QApplication, QWidget

from core_engine import (
    RISK_DESTRUCTIVE_CONFIRM,
    RISK_LOCAL_MUTATE,
    RISK_SAFE_READ,
    TargetRect,
)

RISK_COLORS: dict[str, QColor] = {
    RISK_SAFE_READ: QColor(16, 185, 129),        # emerald #10b981
    RISK_LOCAL_MUTATE: QColor(245, 158, 11),     # amber   #f59e0b
    RISK_DESTRUCTIVE_CONFIRM: QColor(239, 68, 68),  # crimson #ef4444
}

RISK_LABELS: dict[str, str] = {
    RISK_SAFE_READ: "SAFE_READ",
    RISK_LOCAL_MUTATE: "LOCAL_MUTATE",
    RISK_DESTRUCTIVE_CONFIRM: "DESTRUCTIVE_CONFIRM",
}


class OverlayWindow(QWidget):
    """Click-through fullscreen overlay for Ghost Preview, rings, arrows, and labels."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)

        self._target_rect: Optional[QRectF] = None
        self._label: str = ""
        self._message: str = ""
        self._risk_level: str = RISK_SAFE_READ
        self._guide_from: Optional[QPointF] = None
        self._labels: list[tuple[int, int, str]] = []
        self._kill_banner: str = ""
        self._curtain_enabled: bool = True

        self._pulse_phase: float = 0.0
        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(40)
        self._pulse_timer.timeout.connect(self._tick_pulse)

        self._auto_clear_timer = QTimer(self)
        self._auto_clear_timer.setSingleShot(True)
        self._auto_clear_timer.timeout.connect(self.clear)

        self._sync_screen_geometry()

    def _sync_screen_geometry(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.geometry())
        else:
            self.setGeometry(0, 0, 1280, 720)

    def _tick_pulse(self) -> None:
        self._pulse_phase = (self._pulse_phase + 0.14) % (2.0 * math.pi)
        self.update()

    def set_curtain(self, enabled: bool) -> None:
        self._curtain_enabled = bool(enabled)
        self.update()

    def show_target(
        self,
        rect: TargetRect,
        label: str,
        risk_level: str = RISK_SAFE_READ,
        guide_from: Optional[tuple[int, int]] = None,
        message: str = "",
        timeout_ms: int = 8000,
    ) -> None:
        self._sync_screen_geometry()
        self._kill_banner = ""
        self._labels = []
        self._target_rect = QRectF(rect.x, rect.y, rect.w, rect.h)
        self._label = label
        self._message = message
        self._risk_level = risk_level if risk_level in RISK_COLORS else RISK_SAFE_READ
        self._guide_from = QPointF(guide_from[0], guide_from[1]) if guide_from else None
        if not self._pulse_timer.isActive():
            self._pulse_timer.start()
        if timeout_ms > 0:
            self._auto_clear_timer.start(timeout_ms)
        self.show()
        self.update()

    def show_labels(self, labels: Optional[list[tuple[int, int, str]]] = None) -> None:
        self._sync_screen_geometry()
        self._kill_banner = ""
        self._target_rect = None
        if labels is None:
            w = max(self.width(), 800)
            h = max(self.height(), 600)
            self._labels = [
                (int(w * 0.15), int(h * 0.16), "1 · TOP-LEFT"),
                (int(w * 0.50), int(h * 0.16), "2 · TOP-CENTER"),
                (int(w * 0.85), int(h * 0.16), "3 · TOP-RIGHT"),
                (int(w * 0.15), int(h * 0.50), "4 · MID-LEFT"),
                (int(w * 0.50), int(h * 0.50), "5 · CENTER"),
                (int(w * 0.85), int(h * 0.50), "6 · MID-RIGHT"),
                (int(w * 0.15), int(h * 0.82), "7 · BOT-LEFT"),
                (int(w * 0.50), int(h * 0.82), "8 · BOT-CENTER"),
                (int(w * 0.85), int(h * 0.82), "9 · BOT-RIGHT"),
            ]
        else:
            self._labels = list(labels)
        self._auto_clear_timer.start(8000)
        self.show()
        self.update()

    def show_kill_banner(self, reason: str = "DOUBLE-ESC") -> None:
        self._sync_screen_geometry()
        self._target_rect = None
        self._guide_from = None
        self._labels = []
        self._pulse_timer.stop()
        self._auto_clear_timer.stop()
        self._kill_banner = f"KILL SWITCH ENGAGED · {reason.upper()}"
        self.show()
        self.update()

    def clear(self) -> None:
        self._target_rect = None
        self._guide_from = None
        self._labels = []
        self._label = ""
        self._message = ""
        self._kill_banner = ""
        self._pulse_timer.stop()
        self._auto_clear_timer.stop()
        self.update()
        if not self._curtain_enabled:
            self.hide()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        if self._curtain_enabled:
            border_color = QColor(16, 185, 129, 95)
            pen = QPen(border_color, 3)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(self.rect().adjusted(2, 2, -2, -2))

        if self._kill_banner:
            self._draw_kill_banner(painter)
            return

        if self._labels:
            self._draw_labels(painter)

        if self._target_rect is not None:
            color = RISK_COLORS.get(self._risk_level, RISK_COLORS[RISK_SAFE_READ])
            self._draw_target_box(painter, self._target_rect, color)
            self._draw_pulsing_ring(painter, self._target_rect.center(), color)
            if self._guide_from is not None:
                self._draw_dashed_arrow(painter, self._guide_from, self._target_rect.center(), color)
            self._draw_risk_pill(painter, self._target_rect, color)

    def _draw_target_box(self, painter: QPainter, r: QRectF, color: QColor) -> None:
        fill = QColor(color.red(), color.green(), color.blue(), 26)
        painter.setBrush(fill)
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(r, 8, 8)

        # Crisp corner brackets
        corner = min(22.0, r.width() * 0.25, r.height() * 0.35)
        pen = QPen(color, 3.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        painter.setPen(pen)
        x1, y1, x2, y2 = r.left(), r.top(), r.right(), r.bottom()

        # Top-left
        painter.drawLine(QPointF(x1, y1 + corner), QPointF(x1, y1))
        painter.drawLine(QPointF(x1, y1), QPointF(x1 + corner, y1))
        # Top-right
        painter.drawLine(QPointF(x2 - corner, y1), QPointF(x2, y1))
        painter.drawLine(QPointF(x2, y1), QPointF(x2, y1 + corner))
        # Bottom-left
        painter.drawLine(QPointF(x1, y2 - corner), QPointF(x1, y2))
        painter.drawLine(QPointF(x1, y2), QPointF(x1 + corner, y2))
        # Bottom-right
        painter.drawLine(QPointF(x2 - corner, y2), QPointF(x2, y2))
        painter.drawLine(QPointF(x2, y2), QPointF(x2, y2 - corner))

    def _draw_pulsing_ring(self, painter: QPainter, center: QPointF, color: QColor) -> None:
        pulse = 0.5 + 0.5 * math.sin(self._pulse_phase)
        radius = 12.0 + 16.0 * pulse
        alpha = int(200 * (1.0 - 0.65 * pulse))
        ring_color = QColor(color.red(), color.green(), color.blue(), alpha)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(ring_color, 2.5))
        painter.drawEllipse(center, radius, radius)

        painter.setBrush(color)
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(center, 4.0, 4.0)

    def _draw_dashed_arrow(
        self, painter: QPainter, start: QPointF, end: QPointF, color: QColor
    ) -> None:
        pen = QPen(color, 2.5, Qt.DashLine, Qt.RoundCap)
        painter.setPen(pen)
        painter.drawLine(start, end)

        dx = end.x() - start.x()
        dy = end.y() - start.y()
        dist = math.hypot(dx, dy)
        if dist < 12.0:
            return
        angle = math.atan2(dy, dx)
        head_len = 13.0
        p1 = QPointF(
            end.x() - head_len * math.cos(angle - math.pi / 6.0),
            end.y() - head_len * math.sin(angle - math.pi / 6.0),
        )
        p2 = QPointF(
            end.x() - head_len * math.cos(angle + math.pi / 6.0),
            end.y() - head_len * math.sin(angle + math.pi / 6.0),
        )
        path = QPainterPath()
        path.moveTo(end)
        path.lineTo(p1)
        path.lineTo(p2)
        path.closeSubpath()
        painter.setBrush(color)
        painter.setPen(Qt.NoPen)
        painter.drawPath(path)

    def _draw_risk_pill(self, painter: QPainter, r: QRectF, color: QColor) -> None:
        risk_tag = RISK_LABELS.get(self._risk_level, self._risk_level)
        title = f" {risk_tag}  ·  {self._label} "
        font = QFont("Sans Serif", 9, QFont.Bold)
        painter.setFont(font)
        fm = painter.fontMetrics()
        pill_w = max(180, fm.horizontalAdvance(title) + 20)
        pill_h = 28
        px = max(8.0, min(r.left(), self.width() - pill_w - 8.0))
        py = r.top() - pill_h - 8.0 if r.top() > pill_h + 12.0 else r.bottom() + 8.0
        pill = QRectF(px, py, pill_w, pill_h)

        painter.setBrush(QColor(15, 23, 42, 235))
        painter.setPen(QPen(color, 1.8))
        painter.drawRoundedRect(pill, 14, 14)

        painter.setPen(color)
        painter.drawText(pill, Qt.AlignCenter, title)

        if self._message:
            msg_font = QFont("Sans Serif", 9)
            painter.setFont(msg_font)
            mfm = painter.fontMetrics()
            msg_text = self._message[:96]
            mw = max(200, mfm.horizontalAdvance(msg_text) + 20)
            mx = max(8.0, min(px, self.width() - mw - 8.0))
            my = py + pill_h + 6.0
            msg_rect = QRectF(mx, my, mw, 24)
            painter.setBrush(QColor(15, 23, 42, 215))
            painter.setPen(QPen(QColor(148, 163, 184, 110), 1))
            painter.drawRoundedRect(msg_rect, 8, 8)
            painter.setPen(QColor(226, 232, 240))
            painter.drawText(msg_rect, Qt.AlignCenter, msg_text)

    def _draw_labels(self, painter: QPainter) -> None:
        font = QFont("Sans Serif", 9, QFont.Bold)
        painter.setFont(font)
        fm = painter.fontMetrics()
        accent = RISK_COLORS[RISK_SAFE_READ]
        for x, y, text in self._labels:
            w = max(92, fm.horizontalAdvance(text) + 18)
            h = 26
            rect = QRectF(x - w / 2.0, y - h / 2.0, w, h)
            painter.setBrush(QColor(15, 23, 42, 230))
            painter.setPen(QPen(accent, 1.5))
            painter.drawRoundedRect(rect, 12, 12)
            painter.setPen(accent)
            painter.drawText(rect, Qt.AlignCenter, text)

    def _draw_kill_banner(self, painter: QPainter) -> None:
        crimson = RISK_COLORS[RISK_DESTRUCTIVE_CONFIRM]
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(crimson, 6))
        painter.drawRect(self.rect().adjusted(3, 3, -3, -3))

        bw = min(560, max(360, self.width() - 80))
        bh = 52
        rect = QRectF((self.width() - bw) / 2.0, 28, bw, bh)
        painter.setBrush(QColor(15, 23, 42, 242))
        painter.setPen(QPen(crimson, 2.2))
        painter.drawRoundedRect(rect, 14, 14)

        painter.setFont(QFont("Sans Serif", 11, QFont.Bold))
        painter.setPen(crimson)
        painter.drawText(rect, Qt.AlignCenter, self._kill_banner)
