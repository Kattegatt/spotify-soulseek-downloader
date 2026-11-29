from __future__ import annotations

import asyncio
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtWidgets import QApplication

from fsd_downloader.app import run_application


class FakeWindow:
    def __init__(self) -> None:
        self.shown = False
        self.initialized = False
        self.shutdown_calls = 0

    def show(self) -> None:
        self.shown = True

    async def initialize(self) -> None:
        await asyncio.sleep(0)
        self.initialized = True

    async def shutdown(self) -> None:
        self.shutdown_calls += 1


@pytest.fixture(scope="session")
def qt_app() -> QApplication:
    return QApplication.instance() or QApplication(["fsd-app-tests"])


@pytest.mark.asyncio
async def test_last_window_close_runs_cleanup_before_returning(
    qt_app: QApplication,
) -> None:
    original_quit_behavior = qt_app.quitOnLastWindowClosed()
    window = FakeWindow()
    running = asyncio.create_task(run_application(qt_app, window))  # type: ignore[arg-type]
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert window.shown
    assert window.initialized
    assert not running.done()

    qt_app.lastWindowClosed.emit()
    assert await asyncio.wait_for(running, timeout=1) == 0
    assert window.shutdown_calls == 1
    assert qt_app.quitOnLastWindowClosed() is original_quit_behavior


@pytest.mark.asyncio
async def test_direct_qt_quit_is_deferred_until_async_cleanup(
    qt_app: QApplication,
) -> None:
    window = FakeWindow()
    running = asyncio.create_task(run_application(qt_app, window))  # type: ignore[arg-type]
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    QCoreApplication.postEvent(qt_app, QEvent(QEvent.Type.Quit))
    qt_app.processEvents()

    assert await asyncio.wait_for(running, timeout=1) == 0
    assert window.shutdown_calls == 1
