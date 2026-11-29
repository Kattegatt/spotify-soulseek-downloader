"""Responsive PyQt6 interface for SS Downloader."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections import Counter
from collections.abc import Awaitable, Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QSignalBlocker, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPalette, QResizeEvent
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStatusBar,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from ..config_manager import (
    ConfigManager,
    LOSSY_AUDIO_FORMATS,
    SOULSEEK_PASSWORD,
    SOULSEEK_USERNAME,
    SPOTIFY_CLIENT_ID,
    SPOTIFY_CLIENT_SECRET,
)
from ..models import DownloadJob, DownloadState, DownloadUpdate, Playlist, Track
from .widgets import HelpButton, StatusBadge, TrackProgressBar, TrackSelectionCheckBox


LOG = logging.getLogger(__name__)
USER_ROLE = int(Qt.ItemDataRole.UserRole)
ROW_STATE_ROLE = USER_ROLE + 1
TRACK_COLUMNS = (
    "Select",
    "Title",
    "Artist",
    "Album",
    "Duration",
    "Status",
    "Speed",
    "Progress",
    "Details / Reason",
)


APP_STYLESHEET = """
QMainWindow, QWidget#appRoot { background: #F5F7FA; color: #172033; }
QWidget { color: #172033; font-family: "Inter", "SF Pro Text", "Segoe UI", sans-serif;
          font-size: 13px; }
QFrame#header { background: #FFFFFF; border-bottom: 1px solid #DDE4EE; }
QLabel#appTitle { font-size: 21px; font-weight: 700; color: #15223B; }
QLabel#appSubtitle, QLabel[muted="true"] { color: #5F6C80; }
QLabel#pageTitle { font-size: 20px; font-weight: 700; color: #15223B; }
QLabel#sectionTitle { font-size: 15px; font-weight: 650; color: #24324A; }
QLabel#metricValue { font-size: 25px; font-weight: 700; color: #15223B; }
QLabel#banner { background: #E8F1FF; color: #175CD3; border: 1px solid #C6DAFF;
                border-radius: 7px; padding: 7px 11px; }
QFrame#card, QFrame#panel { background: #FFFFFF; border: 1px solid #DDE4EE; border-radius: 10px; }
QTabWidget::pane { border: 0; background: #F5F7FA; }
QTabBar::tab { background: transparent; color: #5F6C80; border: 0; padding: 12px 18px;
               font-weight: 600; }
QTabBar::tab:selected { color: #245FD6; border-bottom: 2px solid #2E6EEB; }
QTabBar::tab:hover:!selected { color: #24324A; background: #F4F7FB; }
QPushButton { background: #FFFFFF; color: #24324A; border: 1px solid #CBD5E1;
              border-radius: 7px; padding: 7px 13px; font-weight: 600; }
QPushButton:hover { border-color: #98A7BC; background: #F8FAFC; }
QPushButton:pressed { background: #EEF2F7; }
QPushButton:focus { border: 2px solid #2E6EEB; padding: 6px 12px; }
QPushButton:disabled { color: #738094; background: #F1F4F8; border-color: #E1E6ED; }
QPushButton[primary="true"] { color: white; background: #2E6EEB; border-color: #2E6EEB; }
QPushButton[primary="true"]:hover { background: #245FD6; border-color: #245FD6; }
QPushButton[primary="true"]:focus { border: 2px solid #174EA6; }
QPushButton[primary="true"]:disabled {
    color: #738094; background: #E4EAF3; border-color: #D6DFEB;
}
QPushButton[formatChoice="true"] { min-width: 58px; padding: 6px 12px; }
QPushButton[formatChoice="true"]:checked {
    color: #174EA6; background: #E8F1FF; border: 2px solid #2E6EEB;
    padding: 5px 11px;
}
QToolButton[settingHelp="true"] { color: #245FD6; background: #EEF4FF;
                                  border: 1px solid #BFD2FA; border-radius: 10px;
                                  font-size: 12px; font-weight: 700; padding: 0; }
QToolButton[settingHelp="true"]:hover { color: #FFFFFF; background: #2E6EEB;
                                        border-color: #2E6EEB; }
QToolButton[settingHelp="true"]:focus { border: 2px solid #2E6EEB; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox { color: #172033; background: #FFFFFF;
                                    placeholder-text-color: #68758A;
                                    selection-color: #172033;
                                    border: 1px solid #CBD5E1;
                                    border-radius: 7px; padding: 7px 9px; min-height: 18px;
                                    selection-background-color: #BFD2FA; }
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    border: 1px solid #2E6EEB;
}
QLineEdit:read-only { color: #334155; background: #F6F8FB; }
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {
    color: #738094; background: #F1F4F8; border-color: #E1E6ED;
}
QComboBox::drop-down { border: 0; width: 24px; }
QComboBox QAbstractItemView { color: #172033; background: #FFFFFF;
                              selection-color: #172033;
                              selection-background-color: #BFD2FA; }
QListWidget, QTableWidget, QPlainTextEdit { color: #172033; background: #FFFFFF;
                                          selection-color: #174EA6;
                                          selection-background-color: #EAF2FF;
                                          border: 1px solid #DDE4EE;
                                          border-radius: 8px;
                                          alternate-background-color: #F8FAFC; }
QListWidget:focus, QTableWidget:focus, QPlainTextEdit:focus { border: 1px solid #2E6EEB; }
QListWidget::item { color: #172033; border-bottom: 1px solid #EDF1F5; padding: 10px 9px; }
QListWidget::item:hover:!selected { color: #172033; background: #F4F7FB; }
QListWidget::item:selected { color: #174EA6; background: #EAF2FF; border-left: 3px solid #2E6EEB; }
QHeaderView::section { color: #5E6C80; background: #F6F8FB; border: 0;
                       border-bottom: 1px solid #DDE4EE; padding: 8px; font-weight: 650; }
QTableWidget { gridline-color: #E8EDF3; }
QTableWidget::item { color: #172033; padding: 6px; }
QTableWidget::item:hover { background: #F4F7FB; }
QTableWidget::item:selected { color: #174EA6; background: #EAF2FF; }
QProgressBar { color: #334155; background: #E8EDF4; border: 0; border-radius: 8px;
               text-align: center; font-size: 11px; font-weight: 600; }
QProgressBar::chunk { background: #4A7FE7; border-radius: 8px; }
QScrollArea, QWidget#settingsContent { background: #F5F7FA; border: 0; }
QToolTip { color: #172033; background: #FFFFFF; border: 1px solid #CBD5E1; padding: 4px; }
QStatusBar { background: #FFFFFF; border-top: 1px solid #DDE4EE; color: #5F6C80; }
"""


def _light_palette() -> QPalette:
    """Return a complete light palette so native dark mode cannot leak into controls."""

    palette = QPalette()
    colors = {
        QPalette.ColorRole.Window: "#F5F7FA",
        QPalette.ColorRole.WindowText: "#172033",
        QPalette.ColorRole.Base: "#FFFFFF",
        QPalette.ColorRole.AlternateBase: "#F8FAFC",
        QPalette.ColorRole.ToolTipBase: "#FFFFFF",
        QPalette.ColorRole.ToolTipText: "#172033",
        QPalette.ColorRole.Text: "#172033",
        QPalette.ColorRole.Button: "#FFFFFF",
        QPalette.ColorRole.ButtonText: "#24324A",
        QPalette.ColorRole.BrightText: "#FFFFFF",
        QPalette.ColorRole.Link: "#245FD6",
        QPalette.ColorRole.LinkVisited: "#6941C6",
        QPalette.ColorRole.Highlight: "#BFD2FA",
        QPalette.ColorRole.HighlightedText: "#172033",
        QPalette.ColorRole.PlaceholderText: "#68758A",
    }
    for role, color in colors.items():
        palette.setColor(role, QColor(color))
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
        QPalette.ColorRole.PlaceholderText,
    ):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor("#738094"))
    palette.setColor(
        QPalette.ColorGroup.Disabled, QPalette.ColorRole.Base, QColor("#F1F4F8")
    )
    palette.setColor(
        QPalette.ColorGroup.Disabled, QPalette.ColorRole.Button, QColor("#F1F4F8")
    )
    return palette


def _settings_label(
    title: str,
    explanation: str,
    help_object_name: str,
) -> QWidget:
    """Build a form label with a compact, keyboard-accessible help popup."""

    container = QWidget()
    layout = QHBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(6)
    label = QLabel(title)
    help_button = HelpButton(title, explanation)
    help_button.setObjectName(help_object_name)
    layout.addWidget(label)
    layout.addWidget(help_button)
    layout.addStretch(1)
    return container


class MainWindow(QMainWindow):
    """Main application window with dependency-injected backend services."""

    download_update_received = pyqtSignal(object)

    def __init__(
        self,
        config_manager: ConfigManager,
        spotify_service: Any,
        soulseek_service: Any,
        download_manager: Any,
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.config_manager = config_manager
        self.spotify_service = spotify_service
        self.soulseek_service = soulseek_service
        self.download_manager = download_manager

        self._playlists: list[Playlist] = []
        self._tracks: list[Track] = []
        self._current_playlist: Playlist | None = None
        self._job_rows: dict[str, int] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._shutdown = False
        self._shutdown_complete = asyncio.Event()
        self._settings_save_lock = asyncio.Lock()
        self._spotify_login_in_progress = False
        self._soulseek_test_in_progress = False
        self._playlist_refresh_in_progress = False
        self._completed_jobs: set[str] = set()
        self._failed_jobs: set[str] = set()
        self._last_logged_states: dict[str, DownloadState] = {}
        self._latest_download_updates: dict[str, DownloadUpdate] = {}
        self._playlist_load_generation = 0
        self._playlist_loading_generation: int | None = None
        self._queue_request_in_progress = False
        self._credentials_loaded = False
        self._unread_credentials: set[str] = set()
        self._settings_cards_stacked: bool | None = None

        self.setWindowTitle("SS Downloader")
        application = QApplication.instance()
        if application is not None:
            application.setPalette(_light_palette())
        self.setMinimumSize(860, 620)
        self.resize(1280, 800)
        self.setStyleSheet(APP_STYLESHEET)
        self._build_ui()
        self._reflow_settings_cards(self.width())
        self._load_settings_into_form()
        self._bind_download_updates()
        self.download_update_received.connect(self.handle_download_update)
        self._set_connection_state("spotify", "Not connected", False)
        self._set_connection_state("soulseek", "Not connected", False)

    # ---- UI construction -------------------------------------------------

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("appRoot")
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        header = QFrame()
        header.setObjectName("header")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(24, 14, 24, 14)
        title_column = QVBoxLayout()
        title_column.setSpacing(1)
        title = QLabel("SS Downloader")
        title.setObjectName("appTitle")
        subtitle = QLabel("Spotify playlists, quality-first Soulseek downloads")
        subtitle.setObjectName("appSubtitle")
        title_column.addWidget(title)
        title_column.addWidget(subtitle)
        header_layout.addLayout(title_column)
        header_layout.addStretch()
        self.header_activity = QLabel("Ready")
        self.header_activity.setProperty("muted", True)
        header_layout.addWidget(self.header_activity)
        root_layout.addWidget(header)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("mainTabs")
        self.dashboard_tab = self._build_dashboard_tab()
        self.playlists_tab = self._build_playlists_tab()
        self.settings_tab = self._build_settings_tab()
        self.logs_tab = self._build_logs_tab()
        self.tabs.addTab(self.dashboard_tab, "Dashboard")
        self.tabs.addTab(self.playlists_tab, "Playlists")
        self.tabs.addTab(self.settings_tab, "Settings")
        self.tabs.addTab(self.logs_tab, "Logs")
        root_layout.addWidget(self.tabs, 1)
        self.setCentralWidget(root)

        status = QStatusBar()
        self.setStatusBar(status)
        self.statusBar().showMessage("Ready")

    def _page_header(self, title: str, subtitle: str) -> QVBoxLayout:
        layout = QVBoxLayout()
        layout.setSpacing(3)
        heading = QLabel(title)
        heading.setObjectName("pageTitle")
        description = QLabel(subtitle)
        description.setProperty("muted", True)
        description.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(description)
        return layout

    def resizeEvent(self, event: QResizeEvent) -> None:
        """Reflow dense settings cards before they become cramped."""

        super().resizeEvent(event)
        self._reflow_settings_cards(event.size().width())

    def _reflow_settings_cards(self, window_width: int) -> None:
        if not hasattr(self, "_settings_cards_layout"):
            return
        stacked = window_width < 1050
        if stacked == self._settings_cards_stacked:
            return
        layout = self._settings_cards_layout
        spotify_card = self._settings_spotify_card
        soulseek_card = self._settings_soulseek_card
        layout.removeWidget(spotify_card)
        layout.removeWidget(soulseek_card)
        if stacked:
            layout.addWidget(spotify_card, 0, 0, 1, 2)
            layout.addWidget(soulseek_card, 1, 0, 1, 2)
            layout.setColumnStretch(0, 1)
            layout.setColumnStretch(1, 0)
        else:
            layout.addWidget(spotify_card, 0, 0)
            layout.addWidget(soulseek_card, 0, 1)
            layout.setColumnStretch(0, 1)
            layout.setColumnStretch(1, 1)
        self._settings_cards_stacked = stacked

    def _build_dashboard_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 22, 24, 24)
        layout.setSpacing(16)
        layout.addLayout(
            self._page_header(
                "Dashboard", "Connection health and the current download session at a glance."
            )
        )

        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.spotify_metric = self._metric_card("Spotify", "Not connected", "Account access")
        self.soulseek_metric = self._metric_card("Soulseek", "Not connected", "Network access")
        self.queue_metric = self._metric_card("Active", "0", "Tracks being processed")
        self.completed_metric = self._metric_card("Completed", "0", "Tracks saved and tagged")
        for card in (
            self.spotify_metric,
            self.soulseek_metric,
            self.queue_metric,
            self.completed_metric,
        ):
            cards.addWidget(card)
        layout.addLayout(cards)

        guide = QFrame()
        guide.setObjectName("card")
        guide_layout = QVBoxLayout(guide)
        guide_layout.setContentsMargins(20, 18, 20, 18)
        guide_layout.setSpacing(9)
        guide_title = QLabel("Get started")
        guide_title.setObjectName("sectionTitle")
        guide_layout.addWidget(guide_title)
        guide_layout.addWidget(
            QLabel(
                "1. Add your Spotify and Soulseek credentials in Settings.\n"
                "2. Log in, then refresh playlists beginning with dl.\n"
                "3. Select tracks and let SS Downloader find, download, and tag the best-quality matches."
            )
        )
        self.dashboard_details = QLabel("No downloads have been queued in this session.")
        self.dashboard_details.setProperty("muted", True)
        guide_layout.addWidget(self.dashboard_details)
        guide_layout.addStretch()
        layout.addWidget(guide, 1)
        return page

    @staticmethod
    def _metric_card(title: str, value: str, caption: str) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        card.setProperty("metricName", title.casefold())
        card.setMinimumHeight(116)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        heading = QLabel(title)
        heading.setProperty("muted", True)
        value_label = QLabel(value)
        value_label.setObjectName("metricValue")
        caption_label = QLabel(caption)
        caption_label.setProperty("muted", True)
        card_layout.addWidget(heading)
        card_layout.addWidget(value_label)
        card_layout.addWidget(caption_label)
        card_layout.addStretch()
        card.value_label = value_label  # type: ignore[attr-defined]
        card.caption_label = caption_label  # type: ignore[attr-defined]
        return card

    def _build_playlists_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 22, 24, 24)
        layout.setSpacing(14)
        layout.addLayout(
            self._page_header(
                "Spotify Playlists", "Only Spotify playlists whose names begin with dl appear here."
            )
        )

        self.playlist_banner = QLabel("Log in to Spotify, then refresh your playlists.")
        self.playlist_banner.setObjectName("banner")
        self.playlist_banner.setWordWrap(True)
        layout.addWidget(self.playlist_banner)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        left = QFrame()
        left.setObjectName("panel")
        left.setMinimumWidth(225)
        left.setMaximumWidth(330)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(14, 14, 14, 14)
        left_header = QHBoxLayout()
        left_title = QLabel("Playlists")
        left_title.setObjectName("sectionTitle")
        self.refresh_playlists_button = QPushButton("Refresh")
        self.refresh_playlists_button.setObjectName("refreshPlaylistsButton")
        self.refresh_playlists_button.clicked.connect(
            lambda: self._schedule(self._on_refresh_playlists())
        )
        left_header.addWidget(left_title)
        left_header.addStretch()
        left_header.addWidget(self.refresh_playlists_button)
        left_layout.addLayout(left_header)
        self.playlist_count_label = QLabel("0 playlists")
        self.playlist_count_label.setProperty("muted", True)
        left_layout.addWidget(self.playlist_count_label)
        self.playlist_list = QListWidget()
        self.playlist_list.setObjectName("playlistList")
        self.playlist_list.setAccessibleName("Spotify playlists beginning with dl")
        self.playlist_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.playlist_list.setWordWrap(True)
        self.playlist_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.playlist_list.currentItemChanged.connect(self._playlist_selection_changed)
        self.playlist_list.itemActivated.connect(self._playlist_item_activated)
        left_layout.addWidget(self.playlist_list, 1)

        right = QFrame()
        right.setObjectName("panel")
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(14, 14, 14, 14)
        track_heading = QHBoxLayout()
        self.track_list_title = QLabel("Select a playlist")
        self.track_list_title.setObjectName("sectionTitle")
        self.retry_playlist_button = QPushButton("Retry")
        self.retry_playlist_button.setObjectName("retryPlaylistButton")
        self.retry_playlist_button.setToolTip("Load the selected playlist again")
        self.retry_playlist_button.setVisible(False)
        self.retry_playlist_button.clicked.connect(self._retry_current_playlist)
        self.track_count_label = QLabel("0 tracks")
        self.track_count_label.setProperty("muted", True)
        track_heading.addWidget(self.track_list_title)
        track_heading.addWidget(self.retry_playlist_button)
        track_heading.addStretch()
        track_heading.addWidget(self.track_count_label)
        right_layout.addLayout(track_heading)

        self.track_table = QTableWidget(0, len(TRACK_COLUMNS))
        self.track_table.setObjectName("trackTable")
        self.track_table.setAccessibleName("Tracks in the selected Spotify playlist")
        self.track_table.setAccessibleDescription(
            "Check tracks to include them, then use Download Checked."
        )
        self.track_table.setHorizontalHeaderLabels(TRACK_COLUMNS)
        self.track_table.setAlternatingRowColors(True)
        self.track_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.track_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.track_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.track_table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.track_table.verticalHeader().setVisible(False)
        self.track_table.verticalHeader().setDefaultSectionSize(42)
        header = self.track_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setMinimumSectionSize(54)
        for column, width in enumerate((58, 160, 95, 110, 70, 126, 60, 82, 160)):
            self.track_table.setColumnWidth(column, width)
        select_header = self.track_table.horizontalHeaderItem(0)
        if select_header is not None:
            select_header.setToolTip("Select tracks for Download Checked")
            select_header.setData(
                Qt.ItemDataRole.AccessibleTextRole, "Select tracks for download"
            )
        right_layout.addWidget(self.track_table, 1)

        controls = QHBoxLayout()
        self.select_all_button = QPushButton("Select All")
        self.deselect_all_button = QPushButton("Deselect All")
        self.download_selected_button = QPushButton("Download Checked")
        self.download_all_button = QPushButton("Download All")
        self.download_selected_button.setToolTip("Queue only the checked tracks")
        self.download_all_button.setToolTip(
            "Queue every track that is not already queued or completed"
        )
        self.download_selected_button.setProperty("primary", True)
        self.download_selected_button.setObjectName("downloadSelectedButton")
        self.download_all_button.setObjectName("downloadAllButton")
        self.select_all_button.clicked.connect(lambda: self.set_all_tracks_checked(True))
        self.deselect_all_button.clicked.connect(lambda: self.set_all_tracks_checked(False))
        self.download_selected_button.clicked.connect(
            lambda: self._schedule(self._on_download_selected())
        )
        self.download_all_button.clicked.connect(
            lambda: self._schedule(self._on_download_all())
        )
        controls.addWidget(self.select_all_button)
        controls.addWidget(self.deselect_all_button)
        controls.addStretch()
        controls.addWidget(self.download_selected_button)
        controls.addWidget(self.download_all_button)
        right_layout.addLayout(controls)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([260, 900])
        layout.addWidget(splitter, 1)
        self._sync_track_controls()
        return page

    def _build_settings_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setObjectName("settingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page = QWidget()
        page.setObjectName("settingsContent")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(24, 22, 24, 24)
        outer.setSpacing(14)
        outer.addLayout(
            self._page_header(
                "Settings", "Credentials are stored in your operating system keychain."
            )
        )

        columns = QGridLayout()
        columns.setSpacing(14)

        spotify_card = QFrame()
        spotify_card.setObjectName("card")
        spotify_layout = QVBoxLayout(spotify_card)
        spotify_layout.setContentsMargins(18, 16, 18, 18)
        spotify_title = QLabel("Spotify")
        spotify_title.setObjectName("sectionTitle")
        spotify_layout.addWidget(spotify_title)
        spotify_form = QFormLayout()
        spotify_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.spotify_client_id_input = QLineEdit()
        self.spotify_client_id_input.setObjectName("spotifyClientIdInput")
        self.spotify_client_id_input.setPlaceholderText("Spotify application client ID")
        self.spotify_client_secret_input = QLineEdit()
        self.spotify_client_secret_input.setObjectName("spotifyClientSecretInput")
        self.spotify_client_secret_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.spotify_client_secret_input.setPlaceholderText("Optional with PKCE")
        self.spotify_redirect_uri_input = QLineEdit()
        self.spotify_redirect_uri_input.setObjectName("spotifyRedirectUriInput")
        self.spotify_redirect_uri_input.setReadOnly(True)
        self.spotify_redirect_uri_input.setAccessibleName("Spotify Redirect URI")
        self.spotify_redirect_uri_input.setToolTip(
            "Add this exact URI to the Redirect URIs list in Spotify Developer Dashboard"
        )
        redirect_row = QHBoxLayout()
        redirect_row.setSpacing(8)
        self.copy_redirect_uri_button = QPushButton("Copy")
        self.copy_redirect_uri_button.setObjectName("copyRedirectUriButton")
        self.copy_redirect_uri_button.setToolTip("Copy the Spotify Redirect URI")
        self.copy_redirect_uri_button.clicked.connect(self._copy_spotify_redirect_uri)
        redirect_row.addWidget(self.spotify_redirect_uri_input, 1)
        redirect_row.addWidget(self.copy_redirect_uri_button)
        spotify_form.addRow("Client ID", self.spotify_client_id_input)
        spotify_form.addRow("Client Secret (optional)", self.spotify_client_secret_input)
        spotify_form.addRow("Redirect URI", redirect_row)
        spotify_layout.addLayout(spotify_form)
        spotify_note = QLabel(
            "Add the exact Redirect URI shown above to your app in Spotify Developer "
            "Dashboard. SS Downloader uses loopback PKCE login, so Client Secret is optional."
        )
        spotify_note.setWordWrap(True)
        spotify_note.setProperty("muted", True)
        spotify_layout.addWidget(spotify_note)
        spotify_actions = QHBoxLayout()
        self.spotify_status_label = QLabel("Not connected")
        self.spotify_status_label.setProperty("muted", True)
        self.spotify_login_button = QPushButton("Login to Spotify")
        self.spotify_login_button.setProperty("primary", True)
        self.spotify_login_button.setObjectName("spotifyLoginButton")
        self.spotify_login_button.clicked.connect(
            lambda: self._schedule(self._on_spotify_login())
        )
        spotify_actions.addWidget(self.spotify_status_label)
        spotify_actions.addStretch()
        spotify_actions.addWidget(self.spotify_login_button)
        spotify_layout.addStretch()
        spotify_layout.addLayout(spotify_actions)

        soulseek_card = QFrame()
        soulseek_card.setObjectName("card")
        soulseek_layout = QVBoxLayout(soulseek_card)
        soulseek_layout.setContentsMargins(18, 16, 18, 18)
        soulseek_title = QLabel("Soulseek")
        soulseek_title.setObjectName("sectionTitle")
        soulseek_layout.addWidget(soulseek_title)
        soulseek_form = QFormLayout()
        soulseek_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.soulseek_username_input = QLineEdit()
        self.soulseek_username_input.setObjectName("soulseekUsernameInput")
        self.soulseek_password_input = QLineEdit()
        self.soulseek_password_input.setObjectName("soulseekPasswordInput")
        self.soulseek_password_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.soulseek_listen_port_input = QSpinBox()
        self.soulseek_listen_port_input.setObjectName("soulseekListenPortInput")
        self.soulseek_listen_port_input.setRange(1, 65535)
        soulseek_form.addRow("Username", self.soulseek_username_input)
        soulseek_form.addRow("Password", self.soulseek_password_input)
        soulseek_form.addRow("Listen Port", self.soulseek_listen_port_input)
        soulseek_layout.addLayout(soulseek_form)
        soulseek_note = QLabel(
            "Forwarding the listen port in your router improves peer connectivity "
            "and search results."
        )
        soulseek_note.setWordWrap(True)
        soulseek_note.setProperty("muted", True)
        soulseek_layout.addWidget(soulseek_note)
        soulseek_actions = QHBoxLayout()
        self.soulseek_status_label = QLabel("Not connected")
        self.soulseek_status_label.setProperty("muted", True)
        self.soulseek_test_button = QPushButton("Test Connection")
        self.soulseek_test_button.setObjectName("soulseekTestButton")
        self.soulseek_test_button.clicked.connect(
            lambda: self._schedule(self._on_soulseek_test())
        )
        soulseek_actions.addWidget(self.soulseek_status_label)
        soulseek_actions.addStretch()
        soulseek_actions.addWidget(self.soulseek_test_button)
        soulseek_layout.addStretch()
        soulseek_layout.addLayout(soulseek_actions)

        self._settings_cards_layout = columns
        self._settings_spotify_card = spotify_card
        self._settings_soulseek_card = soulseek_card
        columns.addWidget(spotify_card, 0, 0)
        columns.addWidget(soulseek_card, 0, 1)
        columns.setColumnStretch(0, 1)
        columns.setColumnStretch(1, 1)
        outer.addLayout(columns)

        preferences = QFrame()
        preferences.setObjectName("card")
        preferences_layout = QVBoxLayout(preferences)
        preferences_layout.setContentsMargins(18, 16, 18, 18)
        preferences_title = QLabel("Matching & Downloads")
        preferences_title.setObjectName("sectionTitle")
        preferences_layout.addWidget(preferences_title)
        preferences_note = QLabel(
            "Tune how SS Downloader finds the best-quality match and how many transfers it runs at once."
        )
        preferences_note.setWordWrap(True)
        preferences_note.setProperty("muted", True)
        preferences_layout.addWidget(preferences_note)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(11)
        folder_row = QHBoxLayout()
        self.download_folder_input = QLineEdit()
        self.download_folder_input.setObjectName("downloadFolderInput")
        self.download_folder_button = QPushButton("Browse…")
        self.download_folder_button.clicked.connect(self._choose_download_folder)
        folder_row.addWidget(self.download_folder_input, 1)
        folder_row.addWidget(self.download_folder_button)

        parallel_row = QHBoxLayout()
        self.parallel_downloads_input = QSpinBox()
        self.parallel_downloads_input.setObjectName("parallelDownloadsInput")
        self.parallel_downloads_input.setRange(1, 5)
        self.parallel_downloads_input.setSingleStep(1)
        self.parallel_downloads_input.setAccelerated(True)
        self.parallel_downloads_input.setKeyboardTracking(False)
        self.parallel_downloads_input.setFixedWidth(96)
        self.parallel_downloads_input.setAccessibleName("Parallel downloads")
        parallel_row.addWidget(self.parallel_downloads_input)
        parallel_row.addWidget(QLabel("tracks at a time"))
        parallel_row.addStretch(1)

        self.search_timeout_input = QDoubleSpinBox()
        self.search_timeout_input.setObjectName("searchTimeoutInput")
        self.search_timeout_input.setRange(5.0, 300.0)
        self.search_timeout_input.setDecimals(1)
        self.search_timeout_input.setSingleStep(5.0)
        self.search_timeout_input.setSuffix(" seconds")
        self.search_timeout_input.setFixedWidth(142)

        format_row = QHBoxLayout()
        self._format_buttons: dict[str, QPushButton] = {}
        for extension, label in (
            (".flac", "FLAC"),
            (".wav", "WAV"),
            (".mp3", "MP3"),
            (".m4a", "M4A"),
            (".ogg", "OGG"),
            (".opus", "OPUS"),
        ):
            button = QPushButton(label)
            button.setObjectName(f"{label.casefold()}FormatButton")
            button.setProperty("formatChoice", True)
            button.setCheckable(True)
            button.setAccessibleName(f"Download {label} files")
            button.toggled.connect(
                lambda checked, current=button: self._audio_format_toggled(
                    current, checked
                )
            )
            self._format_buttons[extension] = button
            setattr(self, f"{label.casefold()}_format_button", button)
            format_row.addWidget(button)
        format_row.addStretch(1)

        bitrate_row = QHBoxLayout()
        self.lossy_bitrate_check_input = QComboBox()
        self.lossy_bitrate_check_input.setObjectName("lossyBitrateCheckInput")
        self.lossy_bitrate_check_input.addItem("Enabled", True)
        self.lossy_bitrate_check_input.addItem("Disabled", False)
        self.lossy_bitrate_check_input.setFixedWidth(112)
        self.lossy_bitrate_check_input.setAccessibleName("Lossy bitrate filter")
        self.minimum_lossy_bitrate_input = QSpinBox()
        self.minimum_lossy_bitrate_input.setObjectName("minimumLossyBitrateInput")
        self.minimum_lossy_bitrate_input.setRange(32, 1000)
        self.minimum_lossy_bitrate_input.setSingleStep(16)
        self.minimum_lossy_bitrate_input.setSuffix(" kbps")
        self.minimum_lossy_bitrate_input.setFixedWidth(128)
        self.minimum_lossy_bitrate_input.setAccessibleName("Minimum lossy bitrate")
        self.lossy_bitrate_check_input.currentIndexChanged.connect(
            self._sync_lossy_bitrate_control
        )
        bitrate_row.addWidget(self.lossy_bitrate_check_input)
        bitrate_row.addWidget(self.minimum_lossy_bitrate_input)
        bitrate_row.addStretch(1)

        self.match_score_input = QSpinBox()
        self.match_score_input.setObjectName("matchScoreInput")
        self.match_score_input.setRange(0, 100)
        self.match_score_input.setSingleStep(1)
        self.match_score_input.setSuffix(" %")
        self.match_score_input.setFixedWidth(104)
        self.match_score_input.setAccessibleName("Minimum match score")

        duration_row = QHBoxLayout()
        self.duration_check_input = QComboBox()
        self.duration_check_input.setObjectName("durationCheckInput")
        self.duration_check_input.addItem("Enabled", True)
        self.duration_check_input.addItem("Disabled", False)
        self.duration_check_input.setFixedWidth(112)
        self.duration_check_input.setAccessibleName("Duration matching")
        self.duration_tolerance_input = QDoubleSpinBox()
        self.duration_tolerance_input.setObjectName("durationToleranceInput")
        self.duration_tolerance_input.setRange(0.0, 300.0)
        self.duration_tolerance_input.setDecimals(1)
        self.duration_tolerance_input.setSingleStep(0.5)
        self.duration_tolerance_input.setSuffix(" seconds")
        self.duration_tolerance_input.setFixedWidth(142)
        self.duration_tolerance_input.setAccessibleName("Duration tolerance")
        self.duration_check_input.currentIndexChanged.connect(
            self._sync_duration_tolerance_control
        )
        duration_row.addWidget(self.duration_check_input)
        duration_row.addWidget(self.duration_tolerance_input)
        duration_row.addStretch(1)

        form.addRow(
            _settings_label(
                "Download Folder",
                "Completed tracks are saved here in a separate subfolder for each playlist.",
                "downloadFolderHelpButton",
            ),
            folder_row,
        )
        form.addRow(
            _settings_label(
                "Parallel Downloads",
                "The number of tracks processed at the same time. Higher values may "
                "be faster, but create more Soulseek connections and can be less "
                "reliable. Two is recommended.",
                "parallelDownloadsHelpButton",
            ),
            parallel_row,
        )
        form.addRow(
            _settings_label(
                "Search Timeout",
                "The maximum wait for Soulseek search activity, queue movement, or "
                "transfer progress before SS Downloader reports a timeout.",
                "searchTimeoutHelpButton",
            ),
            self.search_timeout_input,
        )
        form.addRow(
            _settings_label(
                "Audio Formats",
                "Choose every format SS Downloader may download. FLAC and WAV are lossless; "
                "MP3, M4A, OGG, and OPUS may be lossy. Matching candidates that pass "
                "your filters are ranked by audio quality before peer speed.",
                "audioFormatsHelpButton",
            ),
            format_row,
        )
        form.addRow(
            _settings_label(
                "Minimum Lossy Bitrate",
                "Applies only to MP3, M4A, OGG, and OPUS. When enabled, files below "
                "this bitrate—or files that do not report a bitrate—are rejected. "
                "Lossless FLAC and WAV files are never rejected by this setting. "
                "256 kbps is a balanced default.",
                "lossyBitrateHelpButton",
            ),
            bitrate_row,
        )
        form.addRow(
            _settings_label(
                "Minimum Match Score",
                "The minimum weighted similarity between Spotify metadata and the "
                "Soulseek filename. Higher values reduce wrong matches but reject "
                "more unconventional filenames. 80% is recommended.",
                "matchScoreHelpButton",
            ),
            self.match_score_input,
        )
        form.addRow(
            _settings_label(
                "Duration Match",
                "When enabled, a candidate must report a duration within this "
                "tolerance of Spotify. Disable it to accept files with missing or "
                "different duration data, with a higher risk of selecting the wrong "
                "version.",
                "durationMatchHelpButton",
            ),
            duration_row,
        )
        preferences_layout.addLayout(form)
        save_row = QHBoxLayout()
        self.settings_feedback = QLabel("")
        self.settings_feedback.setProperty("muted", True)
        self.save_settings_button = QPushButton("Save Settings")
        self.save_settings_button.setProperty("primary", True)
        self.save_settings_button.setObjectName("saveSettingsButton")
        self.save_settings_button.clicked.connect(
            lambda: self._schedule(self._on_save_settings())
        )
        save_row.addWidget(self.settings_feedback)
        save_row.addStretch()
        save_row.addWidget(self.save_settings_button)
        preferences_layout.addLayout(save_row)
        outer.addWidget(preferences)
        outer.addStretch(1)
        scroll.setWidget(page)
        return scroll

    def _build_logs_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 22, 24, 24)
        layout.setSpacing(14)
        heading = self._page_header(
            "Logs", "Detailed connection, search, download, and tagging diagnostics."
        )
        layout.addLayout(heading)
        actions = QHBoxLayout()
        actions.addStretch()
        copy_button = QPushButton("Copy")
        clear_button = QPushButton("Clear")
        copy_button.clicked.connect(self._copy_logs)
        clear_button.clicked.connect(lambda: self.log_output.clear())
        actions.addWidget(copy_button)
        actions.addWidget(clear_button)
        layout.addLayout(actions)
        self.log_output = QPlainTextEdit()
        self.log_output.setObjectName("logOutput")
        self.log_output.setReadOnly(True)
        self.log_output.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        fixed_font = QFont("Menlo")
        fixed_font.setStyleHint(QFont.StyleHint.Monospace)
        self.log_output.setFont(fixed_font)
        layout.addWidget(self.log_output, 1)
        return page

    # ---- Settings/authentication -----------------------------------------

    def _audio_format_toggled(
        self, changed_button: QPushButton, checked: bool
    ) -> None:
        """Prevent an invalid state where every supported format is disabled."""

        if not checked and not any(
            button.isChecked() for button in self._format_buttons.values()
        ):
            with QSignalBlocker(changed_button):
                changed_button.setChecked(True)
            if hasattr(self, "settings_feedback"):
                self.settings_feedback.setText(
                    "Keep at least one audio format selected."
                )
        if hasattr(self, "lossy_bitrate_check_input"):
            self._sync_lossy_bitrate_control()

    def _selected_download_formats(self) -> tuple[str, ...]:
        return tuple(
            extension
            for extension, button in self._format_buttons.items()
            if button.isChecked()
        )

    def _sync_lossy_bitrate_control(self, _index: int = -1) -> None:
        has_lossy_format = any(
            extension in LOSSY_AUDIO_FORMATS
            for extension in self._selected_download_formats()
        )
        filter_enabled = bool(self.lossy_bitrate_check_input.currentData())
        self.minimum_lossy_bitrate_input.setEnabled(
            has_lossy_format and filter_enabled
        )
        if not has_lossy_format:
            explanation = "Select a lossy audio format to use this filter."
        elif not filter_enabled:
            explanation = "The lossy bitrate filter is disabled."
        else:
            explanation = (
                "Lossy candidates below this bitrate, or with unknown bitrate, "
                "will be rejected."
            )
        self.minimum_lossy_bitrate_input.setToolTip(explanation)

    def _sync_duration_tolerance_control(self, _index: int = -1) -> None:
        enabled = bool(self.duration_check_input.currentData())
        self.duration_tolerance_input.setEnabled(enabled)
        self.duration_tolerance_input.setToolTip(
            "Maximum permitted difference from the Spotify duration."
            if enabled
            else "Duration filtering is disabled; this saved value is preserved."
        )

    def _load_settings_into_form(self) -> None:
        settings = self.config_manager.settings
        self.spotify_redirect_uri_input.setText(settings.spotify_redirect_uri)
        self.download_folder_input.setText(settings.download_folder)
        self.parallel_downloads_input.setValue(settings.concurrent_downloads)
        self.soulseek_listen_port_input.setValue(settings.soulseek_listen_port)
        self.search_timeout_input.setValue(settings.search_timeout_seconds)
        format_blockers = [
            QSignalBlocker(button) for button in self._format_buttons.values()
        ]
        for extension, button in self._format_buttons.items():
            button.setChecked(extension in settings.download_formats)
        del format_blockers
        bitrate_index = self.lossy_bitrate_check_input.findData(
            settings.lossy_bitrate_filter_enabled
        )
        self.lossy_bitrate_check_input.setCurrentIndex(max(0, bitrate_index))
        self.minimum_lossy_bitrate_input.setValue(
            settings.minimum_lossy_bitrate_kbps
        )
        self._sync_lossy_bitrate_control()
        self.match_score_input.setValue(round(settings.match_score_threshold))
        duration_index = self.duration_check_input.findData(
            settings.duration_tolerance_enabled
        )
        self.duration_check_input.setCurrentIndex(max(0, duration_index))
        self.duration_tolerance_input.setValue(settings.duration_tolerance_seconds)
        self._sync_duration_tolerance_control()

    def _read_credentials_sync(self) -> tuple[dict[str, str], list[tuple[str, str]]]:
        values: dict[str, str] = {}
        errors: list[tuple[str, str]] = []
        for name in (
            SPOTIFY_CLIENT_ID,
            SPOTIFY_CLIENT_SECRET,
            SOULSEEK_USERNAME,
            SOULSEEK_PASSWORD,
        ):
            try:
                values[name] = self.config_manager.get_credential(name)
            except Exception as exc:
                errors.append((name, str(exc)))
        return values, errors

    async def initialize(self) -> None:
        """Load keychain credentials without blocking Qt's event loop."""

        if self._credentials_loaded or self._shutdown:
            return
        fields = {
            SPOTIFY_CLIENT_ID: self.spotify_client_id_input,
            SPOTIFY_CLIENT_SECRET: self.spotify_client_secret_input,
            SOULSEEK_USERNAME: self.soulseek_username_input,
            SOULSEEK_PASSWORD: self.soulseek_password_input,
        }
        controls = (
            *fields.values(),
            self.save_settings_button,
            self.spotify_login_button,
            self.soulseek_test_button,
        )
        for control in controls:
            control.setEnabled(False)
        self.settings_feedback.setText("Loading credentials from the system keychain…")
        try:
            values, errors = await asyncio.to_thread(self._read_credentials_sync)
            if self._shutdown:
                return
            for name, value in values.items():
                fields[name].setText(value)
            for name, error in errors:
                self._unread_credentials.add(name)
                self.append_log("ERROR", f"Unable to load {name}: {error}")
            self._credentials_loaded = True
            self.settings_feedback.setText(
                "Credentials loaded." if not errors else "Some credentials could not be loaded."
            )
        finally:
            if not self._shutdown:
                for control in controls:
                    control.setEnabled(True)

    def _settings_form_snapshot(self) -> dict[str, Any]:
        """Read Qt controls on the GUI thread before entering a worker thread."""

        credentials = {
            SPOTIFY_CLIENT_ID: self.spotify_client_id_input.text().strip(),
            SPOTIFY_CLIENT_SECRET: self.spotify_client_secret_input.text().strip(),
            SOULSEEK_USERNAME: self.soulseek_username_input.text().strip(),
            SOULSEEK_PASSWORD: self.soulseek_password_input.text(),
        }
        return {
            "download_folder": self.download_folder_input.text().strip(),
            "concurrent_downloads": self.parallel_downloads_input.value(),
            "soulseek_listen_port": self.soulseek_listen_port_input.value(),
            "search_timeout_seconds": self.search_timeout_input.value(),
            "download_formats": self._selected_download_formats(),
            "lossy_bitrate_filter_enabled": bool(
                self.lossy_bitrate_check_input.currentData()
            ),
            "minimum_lossy_bitrate_kbps": self.minimum_lossy_bitrate_input.value(),
            "match_score_threshold": self.match_score_input.value(),
            "duration_tolerance_enabled": bool(
                self.duration_check_input.currentData()
            ),
            "duration_tolerance_seconds": self.duration_tolerance_input.value(),
            "credentials": {
                name: value for name, value in credentials.items()
                if value or name not in self._unread_credentials
            },
        }

    def _save_settings_sync(self, values: dict[str, Any]) -> None:
        folder = str(values["download_folder"])
        if not folder:
            raise ValueError("Download folder cannot be empty.")
        self.config_manager.update_settings(
            download_folder=folder,
            concurrent_downloads=int(values["concurrent_downloads"]),
            soulseek_listen_port=int(values["soulseek_listen_port"]),
            search_timeout_seconds=float(values["search_timeout_seconds"]),
            download_formats=tuple(values["download_formats"]),
            lossy_bitrate_filter_enabled=bool(
                values["lossy_bitrate_filter_enabled"]
            ),
            minimum_lossy_bitrate_kbps=int(values["minimum_lossy_bitrate_kbps"]),
            match_score_threshold=float(values["match_score_threshold"]),
            duration_tolerance_enabled=bool(values["duration_tolerance_enabled"]),
            duration_tolerance_seconds=float(values["duration_tolerance_seconds"]),
        )
        self.config_manager.save_credentials(**values["credentials"])

    async def save_settings(self, *, announce: bool = True) -> bool:
        if self._shutdown:
            return False
        values = self._settings_form_snapshot()
        # Login and connection testing also save the form. Serialize those
        # requests so their settings and credentials cannot interleave.
        async with self._settings_save_lock:
            if self._shutdown:
                return False
            self.save_settings_button.setEnabled(False)
            try:
                await asyncio.to_thread(self._save_settings_sync, values)
                self._unread_credentials.difference_update(values["credentials"])
            except Exception as exc:
                self.settings_feedback.setText(f"Could not save: {exc}")
                self.report_error("Settings were not saved", exc)
                return False
            finally:
                if not self._shutdown:
                    self.save_settings_button.setEnabled(True)
        if self._shutdown:
            return False
        self.settings_feedback.setText("Settings saved securely.")
        if announce:
            self.notify("Settings saved securely.")
            self.append_log("INFO", "Application settings were saved.")
        return True

    async def _on_save_settings(self) -> None:
        await self.save_settings()

    async def _on_spotify_login(self) -> None:
        if self._shutdown or self._spotify_login_in_progress:
            return
        self._spotify_login_in_progress = True
        self.spotify_login_button.setEnabled(False)
        try:
            if not await self.save_settings(announce=False):
                return
            self.spotify_status_label.setText("Connecting…")
            self.header_activity.setText("Opening Spotify login…")
            profile = await self.spotify_service.login()
            display_name = _mapping_value(profile, "display_name") or _mapping_value(profile, "id")
            display_name = display_name or "Connected"
            self.spotify_status_label.setText(str(display_name))
            self._set_connection_state("spotify", str(display_name), True)
            self.notify(f"Spotify connected as {display_name}.")
            self.append_log("INFO", f"Spotify connected as {display_name}.")
        except Exception as exc:
            self.spotify_status_label.setText("Connection failed")
            self._set_connection_state("spotify", "Connection failed", False)
            self.report_error("Spotify login failed", exc)
        finally:
            self._spotify_login_in_progress = False
            if not self._shutdown:
                self.spotify_login_button.setEnabled(True)
                self.header_activity.setText("Ready")

    async def _on_soulseek_test(self) -> None:
        if self._shutdown or self._soulseek_test_in_progress:
            return
        self._soulseek_test_in_progress = True
        self.soulseek_test_button.setEnabled(False)
        try:
            if not await self.save_settings(announce=False):
                return
            self.soulseek_status_label.setText("Connecting…")
            self.header_activity.setText("Testing Soulseek…")
            result = await self._call_service_method(
                self.soulseek_service,
                ("test_connection", "connect", "start"),
            )
            if result is False:
                raise RuntimeError("Soulseek rejected the connection request.")
            username = self.soulseek_username_input.text().strip() or "account"
            self.soulseek_status_label.setText(f"Verified: {username}")
            self._set_connection_state("soulseek", f"Verified: {username}", True)
            self.notify("Soulseek connection is working.")
            self.append_log("INFO", f"Soulseek connection verified for {username}.")
        except Exception as exc:
            self.soulseek_status_label.setText("Connection failed")
            self._set_connection_state("soulseek", "Connection failed", False)
            self.report_error("Soulseek connection failed", exc)
        finally:
            self._soulseek_test_in_progress = False
            if not self._shutdown:
                self.soulseek_test_button.setEnabled(True)
                self.header_activity.setText("Ready")

    def _choose_download_folder(self) -> None:
        current = self.download_folder_input.text().strip() or str(Path.home())
        selected = QFileDialog.getExistingDirectory(self, "Choose Download Folder", current)
        if selected:
            self.download_folder_input.setText(selected)

    def _copy_spotify_redirect_uri(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is None:
            self.notify("Clipboard is unavailable.", error=True)
            return
        clipboard.setText(self.spotify_redirect_uri_input.text())
        self.notify("Spotify Redirect URI copied.")

    # ---- Playlists/tracks -------------------------------------------------

    async def _on_refresh_playlists(self) -> None:
        await self.refresh_playlists()

    async def refresh_playlists(self) -> list[Playlist]:
        if self._shutdown or self._playlist_refresh_in_progress:
            return []
        self._playlist_refresh_in_progress = True
        self.refresh_playlists_button.setEnabled(False)
        self.playlist_banner.setStyleSheet("")
        self.playlist_banner.setText("Loading Spotify playlists…")
        self.header_activity.setText("Refreshing playlists…")
        try:
            playlists = list(await self.spotify_service.get_fsd_playlists())
            if self._shutdown:
                return []
            playlists = [p for p in playlists if p.name.strip().lower().startswith("dl")]
            self._playlists = playlists
            with QSignalBlocker(self.playlist_list):
                self.playlist_list.clear()
                for playlist in playlists:
                    label = f"{playlist.name}\n{playlist.track_count} tracks"
                    item = QListWidgetItem(label)
                    item.setData(USER_ROLE, playlist)
                    item.setData(
                        Qt.ItemDataRole.AccessibleTextRole,
                        f"{playlist.name}, {playlist.track_count} tracks",
                    )
                    item.setToolTip(
                        f"{playlist.name} — {playlist.track_count} tracks"
                        + (f" — {playlist.owner_name}" if playlist.owner_name else "")
                    )
                    self.playlist_list.addItem(item)
                if playlists:
                    self.playlist_list.setCurrentRow(0)
            count = len(playlists)
            self.playlist_count_label.setText(f"{count} playlist{'s' if count != 1 else ''}")
            if not playlists:
                self._clear_tracks()
                self.playlist_banner.setText("No Spotify playlists beginning with dl were found.")
            else:
                self.playlist_banner.setText(
                    f"Found {count} matching playlist{'s' if count != 1 else ''}."
                )
                await self.load_playlist(playlists[0])
            self.append_log("INFO", f"Loaded {count} matching Spotify playlist(s).")
            return playlists
        except Exception as exc:
            self._playlists = []
            self.playlist_list.clear()
            self._clear_tracks()
            self.playlist_count_label.setText("0 playlists")
            self.playlist_banner.setText(f"Unable to refresh playlists: {exc}")
            self.report_error("Unable to refresh Spotify playlists", exc)
            return []
        finally:
            self._playlist_refresh_in_progress = False
            if not self._shutdown:
                self.refresh_playlists_button.setEnabled(True)
                self.header_activity.setText("Ready")

    def _playlist_selection_changed(
        self, current: QListWidgetItem | None, _previous: QListWidgetItem | None
    ) -> None:
        if current is None:
            return
        playlist = current.data(USER_ROLE)
        if isinstance(playlist, Playlist) and playlist != self._current_playlist:
            self._start_playlist_load(playlist)

    def _playlist_item_activated(self, item: QListWidgetItem) -> None:
        playlist = item.data(USER_ROLE)
        if (
            isinstance(playlist, Playlist)
            and self._playlist_loading_generation is None
        ):
            self._start_playlist_load(playlist)

    def _retry_current_playlist(self) -> None:
        item = self.playlist_list.currentItem()
        playlist = item.data(USER_ROLE) if item is not None else self._current_playlist
        if isinstance(playlist, Playlist) and self._playlist_loading_generation is None:
            self._start_playlist_load(playlist)

    def _start_playlist_load(self, playlist: Playlist) -> None:
        """Prepare loading synchronously before scheduling the network coroutine."""

        self._playlist_load_generation += 1
        generation = self._playlist_load_generation
        if not self._begin_playlist_load(playlist, generation):
            return
        self._schedule(
            self.load_playlist(playlist, _generation=generation, _prepared=True)
        )

    def _begin_playlist_load(self, playlist: Playlist, generation: int) -> bool:
        if self._shutdown or generation != self._playlist_load_generation:
            return False
        self._playlist_loading_generation = generation
        self._current_playlist = playlist
        self._reset_track_rows()
        self.track_list_title.setText(playlist.name)
        self.track_count_label.setText("Loading…")
        self.retry_playlist_button.setVisible(False)
        self.track_table.setEnabled(False)
        self.playlist_banner.setStyleSheet("")
        self.playlist_banner.setText(f"Loading {playlist.name}…")
        self.header_activity.setText(f"Loading {playlist.name}…")
        self._sync_track_controls()
        return True

    async def load_playlist(
        self,
        playlist: Playlist,
        *,
        _generation: int | None = None,
        _prepared: bool = False,
    ) -> list[Track]:
        if self._shutdown:
            return []
        if _generation is None:
            self._playlist_load_generation += 1
            generation = self._playlist_load_generation
        else:
            generation = _generation
            if generation != self._playlist_load_generation:
                return []
        if _prepared:
            if self._playlist_loading_generation != generation:
                return []
        elif not self._begin_playlist_load(playlist, generation):
            return []
        try:
            tracks = list(await self.spotify_service.get_playlist_tracks(playlist.spotify_id))
            if generation != self._playlist_load_generation:
                return []
            self._tracks = tracks
            self._populate_tracks(tracks)
            count = len(tracks)
            self.track_count_label.setText(f"{count} track{'s' if count != 1 else ''}")
            self.retry_playlist_button.setVisible(False)
            self.playlist_banner.setStyleSheet("")
            self.playlist_banner.setText(f"{playlist.name} is ready to download.")
            self.append_log("INFO", f"Loaded {count} track(s) from {playlist.name}.")
            return tracks
        except Exception as exc:
            if generation != self._playlist_load_generation:
                return []
            self._reset_track_rows()
            self._current_playlist = playlist
            self.track_list_title.setText(playlist.name)
            self.track_count_label.setText("Load failed")
            self.retry_playlist_button.setVisible(True)
            self.playlist_banner.setText(f"Unable to load {playlist.name}: {exc}")
            self.report_error(f"Unable to load playlist {playlist.name}", exc)
            return []
        finally:
            if self._playlist_loading_generation == generation:
                self._playlist_loading_generation = None
                self.track_table.setEnabled(True)
                self.retry_playlist_button.setEnabled(True)
                self.header_activity.setText("Ready")
                self._sync_track_controls()

    def _populate_tracks(self, tracks: Sequence[Track]) -> None:
        with QSignalBlocker(self.track_table):
            self.track_table.setRowCount(0)
            self._job_rows.clear()
            for row, track in enumerate(tracks):
                self.track_table.insertRow(row)
                artist = ", ".join(track.artists) or track.artist
                check = QTableWidgetItem()
                check.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                )
                check.setData(USER_ROLE, track)
                check.setData(ROW_STATE_ROLE, DownloadState.IDLE.value)
                check.setData(
                    Qt.ItemDataRole.AccessibleTextRole,
                    f"Select {track.title} by {artist} for download",
                )
                check.setData(
                    Qt.ItemDataRole.AccessibleDescriptionRole,
                    "Unchecked. Toggle this checkbox to include the track.",
                )
                check.setToolTip(f"Include {track.title} by {artist}")
                self.track_table.setItem(row, 0, check)
                selector = TrackSelectionCheckBox(f"{track.title} by {artist}")
                selector.toggled.connect(self._sync_track_controls)
                self.track_table.setCellWidget(row, 0, selector)
                values = (
                    track.title,
                    artist,
                    track.album,
                    _format_duration(track.duration_ms),
                )
                for column, value in enumerate(values, start=1):
                    item = QTableWidgetItem(value)
                    item.setToolTip(value)
                    if column == 1:
                        item.setData(USER_ROLE, track)
                    self.track_table.setItem(row, column, item)
                self.track_table.setCellWidget(row, 5, StatusBadge(DownloadState.IDLE))
                speed = QTableWidgetItem("—")
                speed.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.track_table.setItem(row, 6, speed)
                self.track_table.setCellWidget(row, 7, TrackProgressBar())
                details = QTableWidgetItem("Waiting to be queued")
                details.setForeground(QColor("#5F6C80"))
                self.track_table.setItem(row, 8, details)
            self._restore_visible_job_states()
        self._sync_track_controls()

    def _restore_visible_job_states(self) -> None:
        """Rehydrate progress when a user returns to a playlist."""

        if self._current_playlist is None:
            return
        jobs = getattr(self.download_manager, "jobs", ())
        if isinstance(jobs, dict):
            jobs = jobs.values()
        latest_by_position: dict[tuple[int, str], DownloadJob] = {}
        latest_by_track: dict[str, DownloadJob] = {}
        for job in jobs or ():
            if not self._job_belongs_to_current_playlist(job):
                continue
            track = getattr(job, "track", None)
            if isinstance(track, Track):
                identity = _track_identity(track)
                track_index = getattr(job, "playlist_track_index", None)
                if isinstance(track_index, int):
                    latest_by_position[(track_index, identity)] = job
                else:
                    latest_by_track[identity] = job

        occurrences = Counter(_track_identity(track) for track in self._tracks)
        for row in range(self.track_table.rowCount()):
            item = self.track_table.item(row, 0)
            track = item.data(USER_ROLE) if item is not None else None
            if not isinstance(track, Track):
                continue
            identity = _track_identity(track)
            job = latest_by_position.get((row, identity))
            if job is None and occurrences[identity] == 1:
                job = latest_by_track.get(identity)
            if job is None:
                continue
            self._job_rows[job.job_id] = row
            update = self._latest_download_updates.get(job.job_id)
            self._set_row_state(
                row,
                update.state if update is not None else job.state,
                update.progress if update is not None else job.progress,
                (
                    update.speed_bytes_per_second
                    if update is not None
                    else job.speed_bytes_per_second
                ),
                update.details if update is not None else job.details,
            )

    def _reset_track_rows(self) -> None:
        self._tracks = []
        self._job_rows.clear()
        with QSignalBlocker(self.track_table):
            self.track_table.setRowCount(0)
        self._sync_track_controls()

    def _clear_tracks(self, *, invalidate_load: bool = True) -> None:
        if invalidate_load:
            self._playlist_load_generation += 1
        self._playlist_loading_generation = None
        self._reset_track_rows()
        self._current_playlist = None
        self.track_list_title.setText("Select a playlist")
        self.track_count_label.setText("0 tracks")
        self.retry_playlist_button.setVisible(False)
        self.track_table.setEnabled(True)
        self._sync_track_controls()

    def _row_state(self, row: int) -> DownloadState:
        item = self.track_table.item(row, 0)
        value = item.data(ROW_STATE_ROLE) if item is not None else None
        try:
            return DownloadState(str(value))
        except ValueError:
            return DownloadState.IDLE

    def _row_is_queueable(self, row: int) -> bool:
        return self._row_state(row) in {DownloadState.IDLE, DownloadState.FAILED}

    def _sync_track_controls(self) -> None:
        busy = (
            self._playlist_loading_generation is not None
            or self._queue_request_in_progress
        )
        queueable_rows = [
            row
            for row in range(self.track_table.rowCount())
            if self._row_is_queueable(row)
        ]
        checked_rows = [
            row
            for row in queueable_rows
            if (selector := self._track_checkbox(row)) is not None
            and selector.isChecked()
        ]
        available = bool(queueable_rows) and not busy
        self.select_all_button.setEnabled(available)
        self.deselect_all_button.setEnabled(bool(checked_rows) and not busy)
        self.download_selected_button.setEnabled(bool(checked_rows) and not busy)
        self.download_all_button.setEnabled(available)
        if self.retry_playlist_button.isVisible():
            self.retry_playlist_button.setEnabled(not busy)

    def _track_checkbox(self, row: int) -> TrackSelectionCheckBox | None:
        widget = self.track_table.cellWidget(row, 0)
        return widget if isinstance(widget, TrackSelectionCheckBox) else None

    def set_track_checked(self, row: int, checked: bool) -> None:
        selector = self._track_checkbox(row)
        if selector is not None and self._row_is_queueable(row):
            selector.setChecked(checked)

    def set_all_tracks_checked(self, checked: bool) -> None:
        for row in range(self.track_table.rowCount()):
            self.set_track_checked(row, checked)
        self._sync_track_controls()

    async def _on_download_selected(self) -> None:
        await self.queue_selected_tracks(all_tracks=False)

    async def _on_download_all(self) -> None:
        await self.queue_selected_tracks(all_tracks=True)

    def _existing_occurrence_state(
        self, playlist: Playlist, row: int, track: Track
    ) -> DownloadState | None:
        """Return the latest job state for one exact playlist occurrence."""

        jobs = getattr(self.download_manager, "jobs", ())
        if isinstance(jobs, dict):
            jobs = jobs.values()
        exact_matches: list[DownloadJob] = []
        legacy_matches: list[DownloadJob] = []
        identity = _track_identity(track)
        visible_occurrences = sum(
            1
            for candidate_row in range(self.track_table.rowCount())
            if (
                (candidate := self.track_table.item(candidate_row, 0)) is not None
                and isinstance(candidate.data(USER_ROLE), Track)
                and _track_identity(candidate.data(USER_ROLE)) == identity
            )
        )
        for job in list(jobs or ()):
            playlist_id = getattr(job, "playlist_id", "")
            if playlist_id:
                if playlist_id != playlist.spotify_id:
                    continue
            elif getattr(job, "playlist_name", None) != playlist.name:
                continue
            job_track = getattr(job, "track", None)
            if not isinstance(job_track, Track) or _track_identity(job_track) != identity:
                continue
            track_index = getattr(job, "playlist_track_index", None)
            if isinstance(track_index, int):
                if track_index == row:
                    exact_matches.append(job)
            elif visible_occurrences == 1:
                legacy_matches.append(job)
        matches = exact_matches or legacy_matches
        if not matches:
            return None
        job = matches[-1]
        update = self._latest_download_updates.get(job.job_id)
        value = update.state if update is not None else getattr(job, "state", DownloadState.IDLE)
        try:
            return value if isinstance(value, DownloadState) else DownloadState(str(value))
        except ValueError:
            return DownloadState.IDLE

    async def queue_selected_tracks(self, *, all_tracks: bool = False) -> list[DownloadJob]:
        if self._shutdown:
            return []
        if self._playlist_loading_generation is not None:
            self.notify("Wait for the selected playlist to finish loading.", error=True)
            return []
        if self._queue_request_in_progress:
            self.notify("Tracks are already being added to the queue.")
            return []
        if self._current_playlist is None:
            self.notify("Select a playlist first.", error=True)
            return []
        playlist = self._current_playlist
        generation = self._playlist_load_generation
        selected: list[tuple[int, Track]] = []
        skipped = 0
        for row in range(self.track_table.rowCount()):
            check = self.track_table.item(row, 0)
            track = check.data(USER_ROLE) if check is not None else None
            selector = self._track_checkbox(row)
            if isinstance(track, Track) and (
                all_tracks or (selector is not None and selector.isChecked())
            ):
                existing_state = self._existing_occurrence_state(playlist, row, track)
                if existing_state is not None and existing_state is not DownloadState.FAILED:
                    skipped += 1
                    continue
                selected.append((row, track))
        if not selected:
            if skipped:
                self.notify("Those tracks are already queued or completed.")
            else:
                self.notify(
                    "Check at least one track to download."
                    if not all_tracks
                    else "No tracks are available to download.",
                    error=not all_tracks,
                )
            return []

        self._queue_request_in_progress = True
        self._sync_track_controls()
        for row, _track in selected:
            self._set_row_state(row, DownloadState.QUEUED, 0, 0, "Waiting in download queue")
        self.header_activity.setText(f"Queueing {len(selected)} track(s)…")
        try:
            # Workers are intentionally started here, after any concurrency
            # setting has been saved and immediately before a new batch.
            await self.download_manager.start()
            jobs = list(
                await self.download_manager.enqueue_many(
                    [track for _row, track in selected],
                    playlist.name,
                    playlist_id=playlist.spotify_id,
                    track_indices=[row for row, _track in selected],
                )
            )
            if len(jobs) != len(selected):
                raise RuntimeError(
                    "Download manager returned an unexpected number of queued jobs."
                )
            if self._playlist_load_generation == generation:
                for (row, _track), job in zip(selected, jobs, strict=True):
                    self._job_rows[job.job_id] = row
                    self._set_row_state(
                        row,
                        job.state,
                        job.progress,
                        job.speed_bytes_per_second,
                        job.details or "Waiting in download queue",
                    )
            message = f"Queued {len(jobs)} track(s) for quality-first download."
            if skipped:
                message += f" Skipped {skipped} already queued or completed."
            self.notify(message)
            self.append_log(
                "INFO",
                f"Queued {len(jobs)} track(s) from {playlist.name}"
                + (f"; skipped {skipped} existing." if skipped else "."),
            )
            return jobs
        except Exception as exc:
            details = f"Failed: {exc}"
            if self._playlist_load_generation == generation:
                for row, _track in selected:
                    if row < self.track_table.rowCount():
                        self._set_row_state(row, DownloadState.FAILED, 0, 0, details)
            self.report_error("Unable to queue downloads", exc)
            return []
        finally:
            self._queue_request_in_progress = False
            self._sync_track_controls()
            if self._playlist_loading_generation is None:
                self.header_activity.setText("Ready")
            self._refresh_dashboard_metrics()

    # ---- Download update bridge ------------------------------------------

    def _bind_download_updates(self) -> None:
        listener = getattr(self.download_manager, "add_listener", None)
        if callable(listener):
            listener(self._forward_download_update)

    def _forward_download_update(self, update: DownloadUpdate) -> None:
        # Emitting a Qt signal is safe when a backend invokes listeners from a
        # worker thread; Qt queues delivery to this window's thread.
        self.download_update_received.emit(update)

    def handle_download_update(self, update: object) -> None:
        if not isinstance(update, DownloadUpdate):
            self.append_log("WARNING", f"Ignored malformed download update: {update!r}")
            return
        self._latest_download_updates[update.job_id] = update
        row = self._job_rows.get(update.job_id)
        if row is None:
            # An early update may arrive before enqueue_many returns. Resolve
            # it through the manager's public jobs collection when available.
            row = self._find_job_row(update.job_id)
            if row is not None:
                self._job_rows[update.job_id] = row
        if row is None:
            # The user may have switched playlists while this job continued in
            # the background. Its lifecycle still belongs in Logs/Dashboard,
            # but it must not overwrite a row in the newly displayed playlist.
            pass
        else:
            self._set_row_state(
                row,
                update.state,
                update.progress,
                update.speed_bytes_per_second,
                update.details,
            )
        if update.state is DownloadState.COMPLETED:
            self._completed_jobs.add(update.job_id)
            self._failed_jobs.discard(update.job_id)
        elif update.state is DownloadState.FAILED:
            self._failed_jobs.add(update.job_id)
            self._completed_jobs.discard(update.job_id)
        previous_state = self._last_logged_states.get(update.job_id)
        if previous_state is not update.state:
            self._last_logged_states[update.job_id] = update.state
            self.append_log(
                "ERROR" if update.state is DownloadState.FAILED else "INFO",
                f"{update.job_id}: {update.state.value}"
                + (f" — {update.details}" if update.details else ""),
            )
        self._refresh_dashboard_metrics()

    def _find_job_row(self, job_id: str) -> int | None:
        jobs = getattr(self.download_manager, "jobs", ())
        if isinstance(jobs, dict):
            jobs = jobs.values()
        for job in jobs or ():
            if getattr(job, "job_id", None) != job_id:
                continue
            if not self._job_belongs_to_current_playlist(job):
                return None
            job_track = getattr(job, "track", None)
            if not isinstance(job_track, Track):
                return None
            track_index = getattr(job, "playlist_track_index", None)
            if isinstance(track_index, int):
                if not 0 <= track_index < self.track_table.rowCount():
                    return None
                item = self.track_table.item(track_index, 0)
                indexed_track = item.data(USER_ROLE) if item is not None else None
                if (
                    isinstance(indexed_track, Track)
                    and _track_identity(indexed_track) == _track_identity(job_track)
                ):
                    return track_index
                return None
            matching_rows = [
                row for row, track in enumerate(self._tracks)
                if _track_identity(track) == _track_identity(job_track)
            ]
            return matching_rows[0] if len(matching_rows) == 1 else None
        return None

    def _job_belongs_to_current_playlist(self, job: object) -> bool:
        if self._current_playlist is None:
            return False
        playlist_id = getattr(job, "playlist_id", "")
        if playlist_id:
            return playlist_id == self._current_playlist.spotify_id
        return getattr(job, "playlist_name", None) == self._current_playlist.name

    def _set_row_state(
        self,
        row: int,
        state: DownloadState | str,
        progress: int | float,
        speed: int | float,
        details: str,
    ) -> None:
        try:
            normalized = state if isinstance(state, DownloadState) else DownloadState(str(state))
        except ValueError:
            normalized = DownloadState.FAILED
        check_item = self.track_table.item(row, 0)
        if check_item is not None:
            with QSignalBlocker(self.track_table):
                check_item.setData(ROW_STATE_ROLE, normalized.value)
                flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                check_item.setFlags(flags)
                check_item.setData(
                    Qt.ItemDataRole.AccessibleDescriptionRole,
                    (
                        "Available to select for download."
                        if normalized in {DownloadState.IDLE, DownloadState.FAILED}
                        else f"Download state: {normalized.value.casefold()}."
                    ),
                )
        selector = self._track_checkbox(row)
        if selector is not None:
            queueable = normalized in {DownloadState.IDLE, DownloadState.FAILED}
            if not queueable:
                selector.setChecked(False)
            selector.setEnabled(queueable)
        badge = self.track_table.cellWidget(row, 5)
        if isinstance(badge, StatusBadge):
            badge.set_state(normalized, details)
        speed_item = self.track_table.item(row, 6)
        if speed_item is not None:
            speed_item.setText(_format_speed(speed) if speed else "—")
        progress_widget = self.track_table.cellWidget(row, 7)
        if isinstance(progress_widget, TrackProgressBar):
            progress_widget.set_progress(progress)
        details_item = self.track_table.item(row, 8)
        if details_item is not None:
            details_item.setText(details or _default_state_detail(normalized))
            details_item.setToolTip(details)
            details_item.setForeground(
                QColor("#B42318" if normalized is DownloadState.FAILED else "#5F6C80")
            )
        self._sync_track_controls()

    # ---- Logging/status/lifecycle ----------------------------------------

    def append_log(self, level: str, message: str) -> None:
        timestamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
        self.log_output.appendPlainText(f"{timestamp}  {level.upper():<7}  {message}")
        level_value = getattr(logging, level.upper(), logging.INFO)
        LOG.log(level_value, message)

    def report_error(self, context: str, error: BaseException) -> None:
        message = f"{context}: {error}"
        self.append_log("ERROR", message)
        self.notify(message, error=True)

    def notify(self, message: str, *, error: bool = False) -> None:
        self.statusBar().showMessage(message, 8000)
        if hasattr(self, "playlist_banner") and self.tabs.currentWidget() is self.playlists_tab:
            self.playlist_banner.setText(message)
            if error:
                self.playlist_banner.setStyleSheet(
                    "QLabel { background: #FEECEB; color: #B42318; border: 1px solid #F7C8C4; "
                    "border-radius: 7px; padding: 7px 11px; }"
                )
            else:
                self.playlist_banner.setStyleSheet("")

    def _set_connection_state(self, service: str, text: str, connected: bool) -> None:
        card = self.spotify_metric if service == "spotify" else self.soulseek_metric
        online_label = "Verified" if service == "soulseek" else "Connected"
        card.value_label.setText(online_label if connected else "Offline")  # type: ignore[attr-defined]
        card.caption_label.setText(text)  # type: ignore[attr-defined]

    def _refresh_dashboard_metrics(self) -> None:
        active_states = {
            DownloadState.QUEUED,
            DownloadState.SEARCHING,
            DownloadState.DOWNLOADING,
            DownloadState.TAGGING,
        }
        active = sum(
            state in active_states for state in self._last_logged_states.values()
        )
        self.queue_metric.value_label.setText(str(active))  # type: ignore[attr-defined]
        self.completed_metric.value_label.setText(str(len(self._completed_jobs)))  # type: ignore[attr-defined]
        self.dashboard_details.setText(
            f"{active} active · {len(self._completed_jobs)} completed · "
            f"{len(self._failed_jobs)} failed in this session."
        )

    def _copy_logs(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.log_output.toPlainText())

    def _schedule(self, awaitable: Awaitable[Any]) -> None:
        try:
            task = asyncio.create_task(awaitable)
        except RuntimeError:
            if inspect.iscoroutine(awaitable):
                awaitable.close()
            self.append_log("ERROR", "No asyncio event loop is running for this action.")
            return
        self._tasks.add(task)
        task.add_done_callback(self._task_finished)

    def _task_finished(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        try:
            error = task.exception()
        except asyncio.CancelledError:
            return
        if error is not None:
            self.report_error("Background UI action failed", error)

    @staticmethod
    async def _call_service_method(service: Any, names: Iterable[str]) -> Any:
        for name in names:
            method = getattr(service, name, None)
            if not callable(method):
                continue
            result = method()
            return await result if inspect.isawaitable(result) else result
        raise RuntimeError(f"Service does not implement any of: {', '.join(names)}")

    async def shutdown(self) -> None:
        if self._shutdown:
            return
        self._shutdown = True
        for task in tuple(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*tuple(self._tasks), return_exceptions=True)
        shutdown = getattr(self.download_manager, "shutdown", None)
        if callable(shutdown):
            try:
                result = shutdown(cancel_pending=True)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                self.append_log("ERROR", f"Download manager shutdown failed: {exc}")
        disconnect = getattr(self.soulseek_service, "disconnect", None)
        if callable(disconnect):
            try:
                result = disconnect()
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                self.append_log("ERROR", f"Soulseek shutdown failed: {exc}")


def _format_duration(duration_ms: int) -> str:
    total_seconds = max(0, int(duration_ms) // 1000)
    minutes, seconds = divmod(total_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


def _track_identity(track: Track) -> str:
    return track.spotify_id or "\x1f".join(
        (
            track.artist.casefold(),
            track.title.casefold(),
            str(track.duration_ms),
        )
    )


def _format_speed(value: int | float) -> str:
    speed = max(0.0, float(value))
    units = ("B/s", "KB/s", "MB/s", "GB/s")
    unit = units[0]
    for unit in units:
        if speed < 1024 or unit == units[-1]:
            break
        speed /= 1024
    return f"{speed:.0f} {unit}" if speed >= 100 else f"{speed:.1f} {unit}"


def _default_state_detail(state: DownloadState | str) -> str:
    try:
        normalized = state if isinstance(state, DownloadState) else DownloadState(str(state))
    except ValueError:
        return "Unknown download state"
    return {
        DownloadState.IDLE: "Waiting to be queued",
        DownloadState.QUEUED: "Waiting in download queue",
        DownloadState.SEARCHING: "Searching Soulseek for the best-quality match",
        DownloadState.DOWNLOADING: "Receiving file from peer",
        DownloadState.TAGGING: "Writing Spotify metadata and artwork",
        DownloadState.COMPLETED: "Saved and tagged successfully",
        DownloadState.FAILED: "Download failed",
    }[normalized]


def _mapping_value(value: Any, key: str) -> Any:
    return value.get(key) if hasattr(value, "get") else None


__all__ = ["MainWindow", "TRACK_COLUMNS"]
