"""Desktop application composition root and qasync entry point."""

from __future__ import annotations

import asyncio
import inspect
import logging
import sys
from collections.abc import Sequence

from PyQt6.QtCore import QCoreApplication, QEvent, QObject
from PyQt6.QtWidgets import QApplication
from qasync import run as qasync_run

from .config_manager import ConfigManager
from .download_manager import DownloadManager
from .gui import MainWindow
from .match_engine import MatchEngine
from .soulseek_service import SoulseekService
from .spotify_service import SpotifyService
from .tagger import Tagger


class _QuitEventFilter(QObject):
    """Turn a direct Qt quit request into an awaitable cleanup request."""

    def __init__(self, callback: object) -> None:
        super().__init__()
        self._callback = callback

    def eventFilter(self, watched: QObject | None, event: QEvent | None) -> bool:
        if event is not None and event.type() == QEvent.Type.Quit:
            callback = self._callback
            if callable(callback):
                callback()
            return True
        return super().eventFilter(watched, event)


def build_main_window(config_manager: ConfigManager | None = None) -> MainWindow:
    """Compose production services while retaining a test-friendly seam."""

    config = config_manager or ConfigManager()
    spotify = SpotifyService(config)
    soulseek = SoulseekService(config)
    matcher = MatchEngine(soulseek, settings_provider=lambda: config.settings)
    tagger = Tagger()
    downloads = DownloadManager(config, matcher, soulseek, tagger)
    return MainWindow(config, spotify, soulseek, downloads)


async def run_application(app: QApplication, window: MainWindow | None = None) -> int:
    """Show the main window and close every asynchronous resource on exit."""

    main_window = window or build_main_window()
    closing = asyncio.Event()
    # If Qt quits as soon as the final window closes, qasync stops before this
    # coroutine can resume from ``aboutToQuit`` and run asynchronous cleanup.
    # Keep the Qt loop alive, use ``lastWindowClosed`` as the request, clean up,
    # then let the completed top-level coroutine stop qasync normally.
    previous_quit_behavior = app.quitOnLastWindowClosed()
    app.setQuitOnLastWindowClosed(False)
    close_callback = closing.set
    quit_filter = _QuitEventFilter(close_callback)
    app.installEventFilter(quit_filter)
    app.lastWindowClosed.connect(close_callback)
    main_window.show()
    try:
        initialize = getattr(main_window, "initialize", None)
        if callable(initialize):
            result = initialize()
            if inspect.isawaitable(result):
                await result
        await closing.wait()
    finally:
        try:
            app.lastWindowClosed.disconnect(close_callback)
        except (TypeError, RuntimeError):
            pass
        app.removeEventFilter(quit_filter)
        try:
            await main_window.shutdown()
        finally:
            app.setQuitOnLastWindowClosed(previous_quit_behavior)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Launch FSD Downloader with one event loop for Qt and asyncio."""

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    qt_argv = list(argv) if argv is not None else sys.argv
    app = QApplication.instance() or QApplication(qt_argv)
    QCoreApplication.setOrganizationName("FSD Downloader")
    QCoreApplication.setApplicationName("FSD Downloader")
    QCoreApplication.setApplicationVersion("1.0.0")
    try:
        return int(qasync_run(run_application(app)))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover - exercised via console script
    raise SystemExit(main())
