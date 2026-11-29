from __future__ import annotations

import asyncio
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from fsd_downloader.models import DownloadState, DownloadUpdate, Playlist, Track
from test_gui import FakeSpotifyService, TRACKS, make_window


@pytest.fixture(scope="session")
def qt_app() -> QApplication:
    return QApplication.instance() or QApplication(["fsd-downloader-ui-regressions"])


@pytest.mark.asyncio
async def test_playlist_load_clears_stale_rows_and_blocks_queueing(
    tmp_path, qt_app: QApplication
) -> None:
    load_started = asyncio.Event()
    release_load = asyncio.Event()
    replacement = Track("new", "New response", ("Artist",), "New Album", 61_000)

    class BlockingSpotify(FakeSpotifyService):
        async def get_playlist_tracks(self, playlist_id: str) -> list[Track]:
            assert playlist_id == "new-playlist"
            load_started.set()
            await release_load.wait()
            return [replacement]

    window, _config, _store, _soulseek, downloads = make_window(tmp_path, qt_app)
    await window.initialize()
    old_playlist = Playlist("old-playlist", "FSD Old", len(TRACKS))
    new_playlist = Playlist("new-playlist", "FSD New", 1)
    window._current_playlist = old_playlist
    window._tracks = list(TRACKS)
    window._populate_tracks(TRACKS)
    window.set_all_tracks_checked(True)
    window.spotify_service = BlockingSpotify()

    previous_tasks = set(window._tasks)
    window._start_playlist_load(new_playlist)
    created_tasks = window._tasks - previous_tasks
    assert len(created_tasks) == 1
    load_task = created_tasks.pop()

    # Preparation is synchronous: no old row can be paired with the newly
    # selected playlist before the network coroutine gets an event-loop turn.
    assert window._current_playlist == new_playlist
    assert window._tracks == []
    assert window.track_table.rowCount() == 0
    assert not window.track_table.isEnabled()
    assert not window.download_selected_button.isEnabled()
    assert not window.download_all_button.isEnabled()

    await load_started.wait()
    assert await window.queue_selected_tracks(all_tracks=True) == []
    assert downloads.start_calls == 0
    assert downloads.jobs == []

    release_load.set()
    await load_task
    assert window._playlist_loading_generation is None
    assert window.track_table.isEnabled()
    assert window.track_table.rowCount() == 1
    assert window.track_table.item(0, 1).text() == "New response"

    await window.shutdown()
    window.close()


@pytest.mark.asyncio
async def test_failed_current_playlist_can_retry_without_selection_change(
    tmp_path, qt_app: QApplication
) -> None:
    playlist = Playlist("retry-playlist", "dl Retry", 1)
    recovered_track = Track(
        "recovered", "Recovered track", ("Artist",), "Recovered Album", 90_000
    )

    class FlakySpotify(FakeSpotifyService):
        def __init__(self) -> None:
            self.track_calls = 0

        async def get_fsd_playlists(self) -> list[Playlist]:
            return [playlist]

        async def get_playlist_tracks(self, playlist_id: str) -> list[Track]:
            assert playlist_id == playlist.spotify_id
            self.track_calls += 1
            if self.track_calls == 1:
                raise RuntimeError("temporary Spotify failure")
            return [recovered_track]

    window, _config, _store, _soulseek, _downloads = make_window(tmp_path, qt_app)
    await window.initialize()
    spotify = FlakySpotify()
    window.spotify_service = spotify

    await window.refresh_playlists()
    selected_item = window.playlist_list.currentItem()
    assert selected_item is not None
    assert selected_item.data(int(Qt.ItemDataRole.UserRole)) == playlist
    assert window._current_playlist == playlist
    assert window.track_table.rowCount() == 0
    assert window.track_count_label.text() == "Load failed"
    assert not window.retry_playlist_button.isHidden()

    previous_tasks = set(window._tasks)
    window._retry_current_playlist()
    created_tasks = window._tasks - previous_tasks
    assert len(created_tasks) == 1
    await created_tasks.pop()

    assert spotify.track_calls == 2
    assert window.playlist_list.currentItem() is selected_item
    assert window._current_playlist == playlist
    assert window.track_table.rowCount() == 1
    assert window.track_table.item(0, 1).text() == "Recovered track"
    assert window.retry_playlist_button.isHidden()

    await window.shutdown()
    window.close()


@pytest.mark.asyncio
async def test_existing_job_is_not_duplicated_but_failed_job_can_retry(
    tmp_path, qt_app: QApplication
) -> None:
    window, _config, _store, _soulseek, downloads = make_window(tmp_path, qt_app)
    await window.initialize()
    playlist = Playlist("dedupe-playlist", "FSD Dedupe", 1)
    track = Track("dedupe-track", "Once", ("Artist",), "Album", 120_000)
    window._current_playlist = playlist
    window._tracks = [track]
    window._populate_tracks([track])
    window.set_track_checked(0, True)

    first_batch = await window.queue_selected_tracks()
    assert len(first_batch) == 1
    assert len(downloads.jobs) == 1
    assert downloads.start_calls == 1

    # Download All must apply the same occurrence-level duplicate guard even
    # though an active row is automatically unchecked and made non-checkable.
    assert await window.queue_selected_tracks(all_tracks=True) == []
    assert len(downloads.jobs) == 1
    assert downloads.start_calls == 1

    downloads.emit(
        DownloadUpdate(
            first_batch[0].job_id,
            DownloadState.FAILED,
            details="Failed: Connection timeout",
        )
    )
    assert window._row_state(0) is DownloadState.FAILED
    assert window._track_checkbox(0).isEnabled()

    retry_batch = await window.queue_selected_tracks(all_tracks=True)
    assert len(retry_batch) == 1
    assert retry_batch[0].job_id != first_batch[0].job_id
    assert len(downloads.jobs) == 2
    assert downloads.start_calls == 2

    await window.shutdown()
    window.close()


@pytest.mark.asyncio
async def test_identical_track_occurrences_map_jobs_to_distinct_rows(
    tmp_path, qt_app: QApplication
) -> None:
    window, _config, _store, _soulseek, downloads = make_window(tmp_path, qt_app)
    await window.initialize()
    playlist = Playlist("duplicates", "FSD Duplicates", 2)
    duplicate = Track("same-track", "Repeat", ("Artist",), "Album", 90_000)
    tracks = [duplicate, duplicate]
    window._current_playlist = playlist
    window._tracks = tracks
    window._populate_tracks(tracks)

    jobs = await window.queue_selected_tracks(all_tracks=True)

    assert len(jobs) == 2
    assert [job.playlist_track_index for job in jobs] == [0, 1]
    assert window._job_rows[jobs[0].job_id] == 0
    assert window._job_rows[jobs[1].job_id] == 1

    downloads.emit(
        DownloadUpdate(
            jobs[0].job_id,
            DownloadState.DOWNLOADING,
            progress=25,
            details="Downloading first occurrence",
        )
    )
    assert window.track_table.item(0, 8).text() == "Downloading first occurrence"
    assert window.track_table.item(1, 8).text() == "Waiting in queue"

    # Refreshing after the second occurrence was removed must not redirect
    # its progress to the remaining copy.
    window._tracks = [duplicate]
    window._populate_tracks(window._tracks)
    downloads.emit(DownloadUpdate(jobs[1].job_id, DownloadState.COMPLETED))
    assert window._row_state(0) is DownloadState.DOWNLOADING

    await window.shutdown()
    window.close()
