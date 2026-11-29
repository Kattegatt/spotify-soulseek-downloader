from __future__ import annotations

import asyncio
import inspect
import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QScrollArea

import fsd_downloader.gui.widgets as gui_widgets
from fsd_downloader.config_manager import (
    ConfigManager,
    SERVICE_NAME,
    SOULSEEK_PASSWORD,
    SOULSEEK_USERNAME,
    SPOTIFY_CLIENT_ID,
    SPOTIFY_CLIENT_SECRET,
)
from fsd_downloader.gui import (
    HelpButton,
    MainWindow,
    StatusBadge,
    TrackProgressBar,
    TrackSelectionCheckBox,
)
from fsd_downloader.models import (
    DownloadJob,
    DownloadState,
    DownloadUpdate,
    Playlist,
    Track,
)


class MemoryCredentialStore:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}

    def get_password(self, service_name: str, username: str) -> str | None:
        return self.values.get((service_name, username))

    def set_password(self, service_name: str, username: str, password: str) -> None:
        self.values[(service_name, username)] = password

    def delete_password(self, service_name: str, username: str) -> None:
        self.values.pop((service_name, username), None)


TRACKS = [
    Track("t1", "Midnight City", ("M83",), "Hurry Up", 244_000),
    Track("t2", "Genesis", ("Grimes",), "Visions", 255_000),
]


class FakeSpotifyService:
    async def login(self) -> dict[str, str]:
        return {"display_name": "Test Listener"}

    async def get_fsd_playlists(self) -> list[Playlist]:
        # The GUI keeps a defensive prefix filter even though the service does it too.
        return [
            Playlist("p1", "dl Evening", 2, "Test Listener"),
            Playlist("p2", "FSD Road Trip", 1, "Test Listener"),
        ]

    async def get_playlist_tracks(self, playlist_id: str) -> list[Track]:
        assert playlist_id == "p1"
        return list(TRACKS)


class FakeSoulseekService:
    def __init__(self) -> None:
        self.test_calls = 0
        self.disconnect_calls = 0

    async def test_connection(self) -> bool:
        self.test_calls += 1
        return True

    async def disconnect(self) -> None:
        self.disconnect_calls += 1


class FakeDownloadManager:
    def __init__(self) -> None:
        self.listeners = []
        self.jobs: list[DownloadJob] = []
        self.start_calls = 0
        self.shutdown_calls: list[bool] = []

    def add_listener(self, listener) -> None:
        self.listeners.append(listener)

    async def start(self) -> None:
        self.start_calls += 1

    async def enqueue_many(
        self,
        tracks: list[Track],
        playlist_name: str,
        *,
        playlist_id: str = "",
        track_indices: list[int] | None = None,
    ) -> list[DownloadJob]:
        created = []
        indices = track_indices or list(range(len(tracks)))
        for track, track_index in zip(tracks, indices, strict=True):
            job = DownloadJob(
                f"job-{len(self.jobs) + 1}",
                playlist_name,
                track,
                playlist_id=playlist_id,
                playlist_track_index=track_index,
                state=DownloadState.QUEUED,
                details="Waiting in queue",
            )
            self.jobs.append(job)
            created.append(job)
            self.emit(
                DownloadUpdate(
                    job.job_id,
                    DownloadState.QUEUED,
                    details=job.details,
                )
            )
        return created

    def emit(self, update: DownloadUpdate) -> None:
        for listener in tuple(self.listeners):
            result = listener(update)
            assert not inspect.isawaitable(result)

    async def shutdown(self, *, cancel_pending: bool = False) -> None:
        self.shutdown_calls.append(cancel_pending)


@pytest.fixture(scope="session")
def qt_app() -> QApplication:
    return QApplication.instance() or QApplication(["fsd-downloader-tests"])


def make_window(tmp_path: Path, qt_app: QApplication):
    store = MemoryCredentialStore()
    config = ConfigManager(tmp_path / "config", store)
    config.update_settings(
        download_folder=str(tmp_path / "music"),
        concurrent_downloads=3,
        search_timeout_seconds=18.0,
        soulseek_listen_port=2242,
    )
    config.save_credentials(
        spotify_client_id="spotify-id",
        spotify_client_secret="spotify-secret",
        soulseek_username="listener",
        soulseek_password="soulseek-secret",
    )
    spotify = FakeSpotifyService()
    soulseek = FakeSoulseekService()
    downloads = FakeDownloadManager()
    window = MainWindow(config, spotify, soulseek, downloads)
    return window, config, store, soulseek, downloads


def test_help_button_opens_english_popup(
    qt_app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[object, ...]] = []

    class FakeToolTip:
        @staticmethod
        def showText(*args: object) -> None:
            calls.append(args)

    monkeypatch.setattr(gui_widgets, "QToolTip", FakeToolTip)
    explanation = "Higher values reject more unconventional filenames."
    button = HelpButton("Minimum Match Score", explanation)

    button.click()

    assert len(calls) == 1
    assert calls[0][1] == explanation
    assert button.accessibleName() == "Help for Minimum Match Score"


@pytest.mark.asyncio
async def test_four_tab_layout_and_secure_settings_form(
    tmp_path: Path, qt_app: QApplication
) -> None:
    window, config, _store, soulseek, downloads = make_window(tmp_path, qt_app)
    await window.initialize()

    assert [window.tabs.tabText(index) for index in range(window.tabs.count())] == [
        "Dashboard",
        "Playlists",
        "Settings",
        "Logs",
    ]
    assert window.track_table.columnCount() == 9
    assert window.spotify_client_id_input.text() == "spotify-id"
    assert window.spotify_client_secret_input.echoMode().name == "Password"
    assert window.soulseek_password_input.echoMode().name == "Password"
    assert window.parallel_downloads_input.minimum() == 1
    assert window.parallel_downloads_input.maximum() == 5
    assert window.parallel_downloads_input.value() == 3
    assert window.parallel_downloads_input.width() == 96
    assert window.flac_format_button.isChecked()
    assert window.wav_format_button.isChecked()
    assert window.mp3_format_button.isChecked()
    assert not window.m4a_format_button.isChecked()
    assert not window.ogg_format_button.isChecked()
    assert not window.opus_format_button.isChecked()
    assert window.lossy_bitrate_check_input.currentData() is True
    assert window.minimum_lossy_bitrate_input.value() == 256
    assert window.minimum_lossy_bitrate_input.isEnabled()
    assert window.match_score_input.value() == 80
    assert window.duration_check_input.currentData() is True
    assert window.duration_tolerance_input.value() == 6.0
    assert window.duration_tolerance_input.isEnabled()
    help_buttons = window.settings_tab.findChildren(HelpButton)
    assert len(help_buttons) == 7
    assert all(button.toolTip() for button in help_buttons)
    assert all(button.accessibleDescription() == button.toolTip() for button in help_buttons)
    for extension in (".mp3", ".m4a", ".ogg", ".opus"):
        window._format_buttons[extension].setChecked(False)
    assert not window.minimum_lossy_bitrate_input.isEnabled()
    window.mp3_format_button.setChecked(True)
    assert window.minimum_lossy_bitrate_input.isEnabled()
    window.opus_format_button.setChecked(True)
    for button in window._format_buttons.values():
        if button is not window.opus_format_button:
            button.setChecked(False)
    window.opus_format_button.setChecked(False)
    assert window.opus_format_button.isChecked()
    assert window.download_folder_input.text() == config.settings.download_folder

    await window.shutdown()
    assert downloads.shutdown_calls == [True]
    assert soulseek.disconnect_calls == 1
    window.close()


@pytest.mark.asyncio
async def test_light_theme_remains_readable_with_a_dark_system_palette(
    tmp_path: Path, qt_app: QApplication
) -> None:
    original_palette = qt_app.palette()
    dark_palette = QPalette(original_palette)
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
        QPalette.ColorRole.HighlightedText,
    ):
        dark_palette.setColor(role, QColor("#FFFFFF"))
    for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base):
        dark_palette.setColor(role, QColor("#15171A"))
    qt_app.setPalette(dark_palette)

    try:
        window, _config, _store, _soulseek, _downloads = make_window(tmp_path, qt_app)
        await window.initialize()
        window.show()
        qt_app.processEvents()

        for control in (
            window.spotify_client_id_input,
            window.playlist_list,
            window.track_table,
            window.log_output,
        ):
            palette = control.palette()
            assert palette.color(QPalette.ColorRole.Text).name() == "#172033"
            assert palette.color(QPalette.ColorRole.Base).name() == "#ffffff"
        field_palette = window.spotify_client_id_input.palette()
        assert field_palette.color(QPalette.ColorRole.HighlightedText).name() == "#172033"
        assert field_palette.color(QPalette.ColorRole.Highlight).name() == "#bfd2fa"
        guide = next(
            label
            for label in window.findChildren(QLabel)
            if label.text().startswith("1. Add your Spotify")
        )
        assert guide.palette().color(QPalette.ColorRole.WindowText).name() == "#172033"

        await window.shutdown()
        window.close()
    finally:
        qt_app.setPalette(original_palette)


@pytest.mark.asyncio
async def test_responsive_settings_redirect_help_and_readable_track_columns(
    tmp_path: Path, qt_app: QApplication
) -> None:
    window, config, _store, _soulseek, _downloads = make_window(tmp_path, qt_app)
    await window.initialize()
    window.show()
    qt_app.processEvents()

    assert isinstance(window.settings_tab, QScrollArea)
    assert window.spotify_redirect_uri_input.isReadOnly()
    assert window.spotify_redirect_uri_input.text() == config.settings.spotify_redirect_uri
    window.copy_redirect_uri_button.click()
    assert QApplication.clipboard().text() == config.settings.spotify_redirect_uri

    window.tabs.setCurrentWidget(window.playlists_tab)
    qt_app.processEvents()
    assert window.track_table.horizontalHeaderItem(0).text() == "Select"
    assert window.track_table.columnWidth(1) >= 160
    assert window.track_table.horizontalScrollBar().maximum() == 0

    window.resize(900, 650)
    qt_app.processEvents()
    spotify_index = window._settings_cards_layout.indexOf(window._settings_spotify_card)
    soulseek_index = window._settings_cards_layout.indexOf(window._settings_soulseek_card)
    assert window._settings_cards_layout.getItemPosition(spotify_index)[0] == 0
    assert window._settings_cards_layout.getItemPosition(soulseek_index)[0] == 1

    window.resize(1200, 750)
    qt_app.processEvents()
    spotify_index = window._settings_cards_layout.indexOf(window._settings_spotify_card)
    soulseek_index = window._settings_cards_layout.indexOf(window._settings_soulseek_card)
    assert window._settings_cards_layout.getItemPosition(spotify_index)[0] == 0
    assert window._settings_cards_layout.getItemPosition(soulseek_index)[0] == 0

    await window.shutdown()
    window.close()


@pytest.mark.asyncio
async def test_playlist_queue_progress_and_transition_logging(
    tmp_path: Path, qt_app: QApplication
) -> None:
    window, _config, _store, soulseek, downloads = make_window(tmp_path, qt_app)
    await window.initialize()

    playlists = await window.refresh_playlists()
    assert [playlist.name for playlist in playlists] == ["dl Evening"]
    assert window.playlist_list.count() == 1
    assert window.track_table.rowCount() == 2
    assert window.track_table.item(0, 4).text() == "4:04"
    assert isinstance(window.track_table.cellWidget(0, 5), StatusBadge)
    selector = window.track_table.cellWidget(0, 0)
    assert isinstance(selector, TrackSelectionCheckBox)
    assert not selector.isChecked()

    window.set_all_tracks_checked(False)
    window.set_track_checked(0, True)
    assert selector.isChecked()
    jobs = await window.queue_selected_tracks()
    assert downloads.start_calls == 1
    assert len(jobs) == 1

    progress = DownloadUpdate(
        jobs[0].job_id,
        DownloadState.DOWNLOADING,
        progress=37,
        speed_bytes_per_second=2 * 1024 * 1024,
        details="Downloading from lossless-peer",
    )
    downloads.emit(progress)
    downloads.emit(
        DownloadUpdate(
            jobs[0].job_id,
            DownloadState.DOWNLOADING,
            progress=72,
            speed_bytes_per_second=2 * 1024 * 1024,
            details="Downloading from lossless-peer",
        )
    )
    badge = window.track_table.cellWidget(0, 5)
    bar = window.track_table.cellWidget(0, 7)
    assert isinstance(badge, StatusBadge) and badge.text() == "Downloading"
    assert isinstance(bar, TrackProgressBar) and bar.value() == 72
    assert window.track_table.item(0, 6).text() == "2.0 MB/s"
    assert window.log_output.toPlainText().count(": DOWNLOADING") == 1

    downloads.emit(
        DownloadUpdate(
            jobs[0].job_id,
            DownloadState.FAILED,
            progress=72,
            details="Failed: No FLAC file found",
        )
    )
    assert badge.text() == "Failed: No Match"
    assert window.track_table.item(0, 8).text() == "Failed: No FLAC file found"

    # Rebuilding the table (as happens after navigating away and back) must
    # restore the latest job state instead of resetting it to Pending.
    window._populate_tracks(TRACKS)
    restored_badge = window.track_table.cellWidget(0, 5)
    assert isinstance(restored_badge, StatusBadge)
    assert restored_badge.text() == "Failed: No Match"
    assert window.track_table.item(0, 8).text() == "Failed: No FLAC file found"

    # A distinct Spotify playlist may legally have the same display name.
    window._current_playlist = Playlist("different-id", "dl Evening", 2)
    window._populate_tracks(TRACKS)
    unrelated_badge = window.track_table.cellWidget(0, 5)
    assert isinstance(unrelated_badge, StatusBadge)
    assert unrelated_badge.text() == "Pending"

    await window.shutdown()
    assert downloads.shutdown_calls == [True]
    assert soulseek.disconnect_calls == 1
    window.close()


@pytest.mark.asyncio
async def test_track_selector_supports_mouse_and_keyboard(
    tmp_path: Path, qt_app: QApplication
) -> None:
    window, _config, _store, _soulseek, _downloads = make_window(tmp_path, qt_app)
    await window.initialize()
    await window.refresh_playlists()
    window.tabs.setCurrentWidget(window.playlists_tab)
    window.show()
    qt_app.processEvents()

    selector = window.track_table.cellWidget(0, 0)
    assert isinstance(selector, TrackSelectionCheckBox)
    assert selector.accessibleDescription().startswith("Unchecked.")

    selector.setFocus()
    QTest.keyClick(selector, Qt.Key.Key_Space)
    assert selector.isChecked()
    assert selector.accessibleDescription().startswith("Checked.")

    QTest.mouseClick(
        selector,
        Qt.MouseButton.LeftButton,
        pos=selector.rect().center(),
    )
    assert not selector.isChecked()
    assert selector.accessibleDescription().startswith("Unchecked.")

    await window.shutdown()
    window.close()


@pytest.mark.asyncio
async def test_duplicate_track_occurrences_restore_the_correct_row(
    tmp_path: Path, qt_app: QApplication
) -> None:
    window, _config, _store, _soulseek, downloads = make_window(tmp_path, qt_app)
    await window.initialize()
    playlist = Playlist("p1", "FSD Duplicates", 2)
    duplicate = Track("same-track", "Repeat", ("Artist",), "Album", 90_000)
    tracks = [duplicate, duplicate]
    window._current_playlist = playlist
    window._tracks = tracks
    window._populate_tracks(tracks)
    window.set_all_tracks_checked(False)
    window.set_track_checked(1, True)

    jobs = await window.queue_selected_tracks()
    downloads.emit(
        DownloadUpdate(
            jobs[0].job_id,
            DownloadState.FAILED,
            details="Failed: Connection timeout",
        )
    )
    window._populate_tracks(tracks)

    first = window.track_table.cellWidget(0, 5)
    second = window.track_table.cellWidget(1, 5)
    assert isinstance(first, StatusBadge) and first.text() == "Pending"
    assert isinstance(second, StatusBadge) and second.text() == "Failed: Timeout"

    await window.shutdown()
    window.close()


@pytest.mark.asyncio
async def test_settings_save_and_soulseek_probe_are_nonblocking(
    tmp_path: Path, qt_app: QApplication
) -> None:
    window, config, store, soulseek, _downloads = make_window(tmp_path, qt_app)
    await window.initialize()
    destination = tmp_path / "new music"
    window.download_folder_input.setText(str(destination))
    window.parallel_downloads_input.setValue(5)
    window.search_timeout_input.setValue(42.5)
    window.soulseek_listen_port_input.setValue(3344)
    window.wav_format_button.setChecked(False)
    window.mp3_format_button.setChecked(False)
    window.m4a_format_button.setChecked(True)
    bitrate_disabled_index = window.lossy_bitrate_check_input.findData(False)
    window.lossy_bitrate_check_input.setCurrentIndex(bitrate_disabled_index)
    window.minimum_lossy_bitrate_input.setValue(320)
    window.match_score_input.setValue(73)
    disabled_index = window.duration_check_input.findData(False)
    window.duration_check_input.setCurrentIndex(disabled_index)
    window.duration_tolerance_input.setValue(12.5)
    window.spotify_client_id_input.setText("new-id")
    window.soulseek_username_input.setText("verified-user")

    assert await window.save_settings()
    assert config.settings.download_folder == str(destination)
    assert config.settings.concurrent_downloads == 5
    assert config.settings.search_timeout_seconds == 42.5
    assert config.settings.download_formats == (".flac", ".m4a")
    assert not config.settings.lossy_bitrate_filter_enabled
    assert config.settings.minimum_lossy_bitrate_kbps == 320
    assert config.settings.match_score_threshold == 73.0
    assert not config.settings.duration_tolerance_enabled
    assert config.settings.duration_tolerance_seconds == 12.5
    assert not window.duration_tolerance_input.isEnabled()
    assert store.values[(SERVICE_NAME, SPOTIFY_CLIENT_ID)] == "new-id"
    settings_json = json.loads(config.settings_path.read_text(encoding="utf-8"))
    assert "new-id" not in json.dumps(settings_json)
    assert SOULSEEK_PASSWORD not in settings_json
    assert SPOTIFY_CLIENT_SECRET not in settings_json

    await window._on_soulseek_test()
    assert soulseek.test_calls == 1
    assert window.soulseek_status_label.text() == "Verified: verified-user"
    assert window.soulseek_metric.value_label.text() == "Verified"

    await window.shutdown()
    window.close()


@pytest.mark.asyncio
async def test_saving_after_keychain_read_failure_preserves_password(
    tmp_path: Path, qt_app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, config, store, _soulseek, _downloads = make_window(tmp_path, qt_app)
    original_get = store.get_password

    def read(service: str, name: str) -> str | None:
        if name == SOULSEEK_PASSWORD:
            raise RuntimeError("Keychain unavailable")
        return original_get(service, name)

    with monkeypatch.context() as patch:
        patch.setattr(store, "get_password", read)
        await window.initialize()
    assert window.soulseek_password_input.text() == ""
    assert await window.save_settings()
    assert config.get_credential(SOULSEEK_PASSWORD) == "soulseek-secret"
    window.soulseek_password_input.setText("replacement")
    assert await window.save_settings()
    window.soulseek_password_input.clear()
    assert await window.save_settings()
    assert config.get_credential(SOULSEEK_PASSWORD) == ""
    await window.shutdown()
    window.close()


@pytest.mark.asyncio
async def test_slow_playlist_response_cannot_overwrite_new_selection(
    tmp_path: Path, qt_app: QApplication
) -> None:
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    old_track = Track("old", "Old response", ("Artist",), "Old", 60_000)
    new_track = Track("new", "Newest response", ("Artist",), "New", 61_000)

    class RacingSpotify(FakeSpotifyService):
        async def get_playlist_tracks(self, playlist_id: str) -> list[Track]:
            if playlist_id == "old":
                first_started.set()
                await release_first.wait()
                return [old_track]
            return [new_track]

    window, config, _store, soulseek, downloads = make_window(tmp_path, qt_app)
    await window.initialize()
    window.spotify_service = RacingSpotify()
    old_playlist = Playlist("old", "FSD Old", 1)
    new_playlist = Playlist("new", "FSD New", 1)

    old_load = asyncio.create_task(window.load_playlist(old_playlist))
    await first_started.wait()
    new_load = asyncio.create_task(window.load_playlist(new_playlist))
    await new_load
    release_first.set()
    await old_load

    assert window.track_list_title.text() == "FSD New"
    assert window.track_table.item(0, 1).text() == "Newest response"

    await window.shutdown()
    assert downloads.shutdown_calls == [True]
    assert soulseek.disconnect_calls == 1
    window.close()
