"""Small reusable widgets used by the FSD Downloader interface."""

from __future__ import annotations

from PyQt6.QtCore import QPoint, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QPaintEvent, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QCheckBox, QLabel, QProgressBar, QToolButton, QToolTip

from ..models import DownloadState


_STATUS_PRESENTATION: dict[DownloadState, tuple[str, str, str]] = {
    DownloadState.IDLE: ("Pending", "#58677A", "#EEF2F7"),
    DownloadState.QUEUED: ("Queued", "#58677A", "#EEF2F7"),
    DownloadState.SEARCHING: ("Searching", "#8C5D00", "#FFF4CE"),
    DownloadState.DOWNLOADING: ("Downloading", "#175CD3", "#E8F1FF"),
    DownloadState.TAGGING: ("Tagging", "#6941C6", "#F2ECFF"),
    DownloadState.COMPLETED: ("Completed", "#067647", "#E8F7EF"),
    DownloadState.FAILED: ("Failed", "#B42318", "#FEECEB"),
}


class HelpButton(QToolButton):
    """Small accessible question-mark button that opens contextual help."""

    def __init__(self, setting_name: str, explanation: str) -> None:
        super().__init__()
        self._explanation = explanation
        self.setObjectName("settingHelpButton")
        self.setProperty("settingHelp", True)
        self.setText("?")
        self.setFixedSize(20, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip(explanation)
        self.setAccessibleName(f"Help for {setting_name}")
        self.setAccessibleDescription(explanation)
        self.clicked.connect(self.show_help)

    def show_help(self) -> None:
        QToolTip.showText(
            self.mapToGlobal(QPoint(0, self.height() + 4)),
            self._explanation,
            self,
            self.rect(),
            12_000,
        )


class TrackSelectionCheckBox(QCheckBox):
    """Theme-independent track selector with an explicit visible check mark."""

    def __init__(self, track_label: str) -> None:
        super().__init__()
        self.setObjectName("trackSelectionCheckBox")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(f"Select {track_label} for download")
        self.setToolTip(f"Include {track_label} in the download queue")
        self.toggled.connect(self._update_accessibility)
        self._update_accessibility(False)

    def sizeHint(self) -> QSize:
        return QSize(30, 30)

    def hitButton(self, position: QPoint) -> bool:
        return self.rect().contains(position)

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        side = 18.0
        indicator = QRectF(
            (self.width() - side) / 2.0,
            (self.height() - side) / 2.0,
            side,
            side,
        )
        if self.hasFocus():
            focus_pen = QPen(QColor("#8AB4FF"), 2.0)
            painter.setPen(focus_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(indicator.adjusted(-3.0, -3.0, 3.0, 3.0), 6.0, 6.0)

        if not self.isEnabled():
            fill = QColor("#9FB6E5") if self.isChecked() else QColor("#E8EDF4")
            border = QColor("#B8C3D1")
        elif self.isChecked():
            fill = QColor("#245FD6") if self.isDown() else QColor("#2E6EEB")
            border = QColor("#245FD6")
        else:
            fill = QColor("#F8FAFC") if self.isDown() else QColor("#FFFFFF")
            border = QColor("#2E6EEB") if self.underMouse() else QColor("#98A7BC")

        painter.setPen(QPen(border, 1.4))
        painter.setBrush(fill)
        painter.drawRoundedRect(indicator, 4.0, 4.0)

        if self.isChecked():
            check = QPainterPath()
            check.moveTo(indicator.left() + 4.2, indicator.top() + 9.2)
            check.lineTo(indicator.left() + 7.5, indicator.top() + 12.3)
            check.lineTo(indicator.left() + 14.0, indicator.top() + 5.7)
            check_pen = QPen(QColor("#FFFFFF"), 2.2)
            check_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            check_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(check_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(check)

    def _update_accessibility(self, checked: bool) -> None:
        state = "Checked" if checked else "Unchecked"
        self.setAccessibleDescription(
            f"{state}. Toggle to change whether this track will be downloaded."
        )


class StatusBadge(QLabel):
    """Compact colored badge representing a download state."""

    def __init__(self, state: DownloadState = DownloadState.IDLE) -> None:
        super().__init__()
        self.setObjectName("statusBadge")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumWidth(92)
        self.set_state(state)

    def set_state(self, state: DownloadState | str, details: str = "") -> None:
        try:
            normalized = state if isinstance(state, DownloadState) else DownloadState(str(state))
        except ValueError:
            normalized = DownloadState.FAILED
            details = details or f"Unknown state: {state}"

        label, foreground, background = _STATUS_PRESENTATION[normalized]
        if normalized is DownloadState.FAILED and details:
            lowered = details.casefold()
            if "no match" in lowered or "not found" in lowered or "flac" in lowered:
                label = "Failed: No Match"
            elif "queue" in lowered:
                label = "Failed: Queue Full"
            elif "timeout" in lowered or "timed out" in lowered:
                label = "Failed: Timeout"

        self.setText(label)
        self.setToolTip(details)
        self.setAccessibleName(f"Download status: {label}")
        self.setAccessibleDescription(
            details or f"Current track download state is {label.casefold()}."
        )
        self.setProperty("downloadState", normalized.value)
        self.setStyleSheet(
            "QLabel {"
            f"color: {foreground}; background: {background};"
            "border: 1px solid transparent; border-radius: 9px;"
            "font-size: 11px; font-weight: 600; padding: 3px 8px;"
            "}"
        )


class TrackProgressBar(QProgressBar):
    """Slim progress bar with an explicit percentage label."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("trackProgress")
        self.setRange(0, 100)
        self.setValue(0)
        self.setTextVisible(True)
        self.setFormat("%p%")
        self.setFixedHeight(18)
        self.setAccessibleName("Track download progress")
        self.setAccessibleDescription("Track download progress: 0 percent.")
        self.setStyleSheet("QProgressBar { font-size: 11px; }")

    def set_progress(self, value: int | float) -> None:
        bounded_value = max(0, min(100, int(value)))
        self.setValue(bounded_value)
        self.setAccessibleDescription(
            f"Track download progress: {bounded_value} percent."
        )
