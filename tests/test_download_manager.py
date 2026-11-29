from __future__ import annotations

import asyncio
import inspect
from dataclasses import replace
from pathlib import Path

import pytest

from fsd_downloader.config_manager import AppSettings
from fsd_downloader.download_manager import DownloadManager
from fsd_downloader.models import (
    DownloadState,
    MatchFailure,
    MatchOutcome,
    SearchResult,
    Track,
)
from fsd_downloader.soulseek_service import (
    SoulseekConnectionError,
    SoulseekQueueFullError,
    SoulseekTimeoutError,
)
from fsd_downloader.tagger import TaggingError


class FakeConfig:
    def __init__(self, download_folder: Path, concurrent_downloads: int = 2) -> None:
        self.settings = AppSettings(
            download_folder=str(download_folder),
            concurrent_downloads=concurrent_downloads,
        )

    def set_concurrency(self, value: int) -> None:
        self.settings = replace(self.settings, concurrent_downloads=value)


def make_track(
    spotify_id: str = "track-1",
    *,
    title: str = "Midnight City",
    artist: str = "M83",
) -> Track:
    return Track(
        spotify_id=spotify_id,
        title=title,
        artists=(artist,),
        album="Hurry Up, We're Dreaming",
        duration_ms=244_000,
    )


def make_result(name: str = "M83 - Midnight City.flac") -> SearchResult:
    return SearchResult(
        username="lossless-peer",
        filename=name,
        size=12,
        duration_seconds=244.0,
        free_upload_slots=True,
    )


class FakeMatcher:
    def __init__(self, outcomes: dict[str, MatchOutcome] | None = None) -> None:
        self.outcomes = outcomes or {}
        self.calls: list[str] = []

    async def search_and_match(self, track: Track) -> MatchOutcome:
        self.calls.append(track.spotify_id)
        return self.outcomes.get(
            track.spotify_id,
            MatchOutcome(result=make_result(), score=100.0),
        )


class FakeDownloader:
    def __init__(
        self,
        staging_folder: Path,
        *,
        failures: list[BaseException] | None = None,
        delay: float = 0.0,
    ) -> None:
        self.staging_folder = staging_folder
        self.failures = list(failures or [])
        self.delay = delay
        self.calls = 0
        self.active = 0
        self.peak_active = 0

    async def download(self, result: SearchResult, progress_callback=None) -> Path:
        self.calls += 1
        self.active += 1
        self.peak_active = max(self.peak_active, self.active)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            if self.failures:
                raise self.failures.pop(0)
            if progress_callback is not None:
                response = progress_callback(45, 8_192, 3)
                if inspect.isawaitable(response):
                    await response
                response = progress_callback(100, 16_384, None)
                if inspect.isawaitable(response):
                    await response

            self.staging_folder.mkdir(parents=True, exist_ok=True)
            path = self.staging_folder / f"download-{self.calls}{result.extension}"
            path.write_bytes(b"lossless-data")
            return path
        finally:
            self.active -= 1


class FakeTagger:
    def __init__(self, *, failure: BaseException | None = None) -> None:
        self.failure = failure
        self.calls: list[tuple[Path, str]] = []

    async def tag_file(self, path: str | Path, track: Track) -> Path:
        audio_path = Path(path)
        self.calls.append((audio_path, track.spotify_id))
        if self.failure is not None:
            raise self.failure
        audio_path.write_bytes(audio_path.read_bytes() + b"-tagged")
        return audio_path


def distinct_states(updates) -> list[DownloadState]:
    states: list[DownloadState] = []
    for update in updates:
        if not states or states[-1] is not update.state:
            states.append(update.state)
    return states


async def test_success_pipeline_publishes_exact_states_and_safe_output_path(
    tmp_path: Path,
) -> None:
    config = FakeConfig(tmp_path / "music")
    downloader = FakeDownloader(tmp_path / "staging")
    tagger = FakeTagger()
    updates = []
    manager = DownloadManager(config, FakeMatcher(), downloader, tagger)
    manager.add_listener(updates.append)

    job = await manager.enqueue(
        make_track(title="T:itle", artist="A/B"), "FSD / Mix"
    )
    await manager.wait_until_idle()

    assert job.state is DownloadState.COMPLETED
    assert distinct_states(updates) == [
        DownloadState.QUEUED,
        DownloadState.SEARCHING,
        DownloadState.DOWNLOADING,
        DownloadState.TAGGING,
        DownloadState.COMPLETED,
    ]
    assert any(
        update.progress == 45 and update.speed_bytes_per_second == 8_192
        for update in updates
    )
    assert any("queue position 3" in update.details for update in updates)
    assert any(
        update.state is DownloadState.DOWNLOADING
        and update.progress == 100
        and update.details == "Downloading from lossless-peer"
        for update in updates
    )
    assert job.output_path == tmp_path / "music" / "FSD _ Mix" / "A_B - T_itle.flac"
    assert job.output_path.read_bytes() == b"lossless-data-tagged"
    assert tagger.calls[0][0].parent == tmp_path / "staging"
    assert not tagger.calls[0][0].exists()

    await manager.shutdown()


async def test_existing_output_is_never_overwritten(tmp_path: Path) -> None:
    output_folder = tmp_path / "music" / "FSD"
    output_folder.mkdir(parents=True)
    existing = output_folder / "M83 - Midnight City.flac"
    existing.write_bytes(b"keep-me")
    manager = DownloadManager(
        FakeConfig(tmp_path / "music"),
        FakeMatcher(),
        FakeDownloader(tmp_path / "staging"),
        FakeTagger(),
    )

    job = await manager.enqueue(make_track(), "FSD")
    await manager.wait_until_idle()

    assert existing.read_bytes() == b"keep-me"
    assert job.output_path == output_folder / "M83 - Midnight City (1).flac"
    assert job.output_path.read_bytes() == b"lossless-data-tagged"
    await manager.shutdown()


async def test_dangling_output_symlink_is_skipped(tmp_path: Path) -> None:
    output_folder = tmp_path / "music" / "FSD"
    output_folder.mkdir(parents=True)
    existing = output_folder / "M83 - Midnight City.flac"
    existing.symlink_to(tmp_path / "missing.flac")
    manager = DownloadManager(
        FakeConfig(tmp_path / "music"),
        FakeMatcher(),
        FakeDownloader(tmp_path / "staging"),
        FakeTagger(),
    )

    try:
        job = await manager.enqueue(make_track(), "FSD")
        await asyncio.wait_for(manager.wait_until_idle(), timeout=2)

        assert existing.is_symlink()
        assert job.state is DownloadState.COMPLETED
        assert job.output_path == output_folder / "M83 - Midnight City (1).flac"
    finally:
        await manager.shutdown(cancel_pending=True)


async def test_long_unicode_names_fit_filesystem_components(tmp_path: Path) -> None:
    manager = DownloadManager(
        FakeConfig(tmp_path / "music"),
        FakeMatcher(),
        FakeDownloader(tmp_path / "staging"),
        FakeTagger(),
    )
    job = await manager.enqueue(
        make_track(title="🎵" * 100, artist="音" * 100), "曲" * 120
    )
    await manager.wait_until_idle()

    assert job.state is DownloadState.COMPLETED
    assert job.output_path is not None
    assert len(job.output_path.name.encode("utf-8")) <= 255
    assert len(job.output_path.parent.name.encode("utf-8")) <= 120
    assert job.output_path.read_bytes() == b"lossless-data-tagged"
    await manager.shutdown()


async def test_shutdown_cannot_strand_job_in_a_slow_enqueue_listener(
    tmp_path: Path,
) -> None:
    listener_started = asyncio.Event()
    release_listener = asyncio.Event()
    manager = DownloadManager(
        FakeConfig(tmp_path / "music"),
        FakeMatcher(),
        FakeDownloader(tmp_path / "staging"),
        FakeTagger(),
    )

    async def slow_listener(update) -> None:
        if update.state is DownloadState.QUEUED:
            listener_started.set()
            await release_listener.wait()

    manager.add_listener(slow_listener)
    enqueue_task = asyncio.create_task(manager.enqueue(make_track(), "FSD"))
    await listener_started.wait()
    await manager.shutdown(cancel_pending=True)
    release_listener.set()
    job = await enqueue_task

    assert job.state is DownloadState.FAILED
    assert "cancelled" in job.details
    assert manager.worker_count == 0


async def test_lossy_download_keeps_its_supported_extension(tmp_path: Path) -> None:
    mp3_match = MatchOutcome(
        result=make_result("M83 - Midnight City.mp3"),
        score=100.0,
    )
    manager = DownloadManager(
        FakeConfig(tmp_path / "music"),
        FakeMatcher({"mp3-track": mp3_match}),
        FakeDownloader(tmp_path / "staging"),
        FakeTagger(),
    )

    job = await manager.enqueue(make_track("mp3-track"), "FSD")
    await manager.wait_until_idle()

    assert job.state is DownloadState.COMPLETED
    assert job.output_path == tmp_path / "music" / "FSD" / "M83 - Midnight City.mp3"
    await manager.shutdown()


async def test_connection_and_timeout_errors_get_three_retries(tmp_path: Path) -> None:
    downloader = FakeDownloader(
        tmp_path / "staging",
        failures=[
            SoulseekConnectionError("peer dropped"),
            SoulseekTimeoutError("peer stalled"),
            ConnectionError("socket reset"),
        ],
    )
    updates = []
    manager = DownloadManager(
        FakeConfig(tmp_path / "music"), FakeMatcher(), downloader, FakeTagger()
    )
    manager.add_listener(updates.append)

    job = await manager.enqueue(make_track(), "FSD")
    await manager.wait_until_idle()

    assert job.state is DownloadState.COMPLETED
    assert downloader.calls == 4
    assert job.attempts == 4
    assert sum("retrying" in update.details for update in updates) == 3
    await manager.shutdown()


async def test_retry_exhaustion_and_queue_full_have_actionable_reasons(
    tmp_path: Path,
) -> None:
    timeout_downloader = FakeDownloader(
        tmp_path / "timeout-staging",
        failures=[SoulseekTimeoutError("stalled") for _ in range(4)],
    )
    timeout_manager = DownloadManager(
        FakeConfig(tmp_path / "timeout-music"),
        FakeMatcher(),
        timeout_downloader,
        FakeTagger(),
    )
    timeout_job = await timeout_manager.enqueue(make_track(), "FSD")
    await timeout_manager.wait_until_idle()

    assert timeout_job.state is DownloadState.FAILED
    assert timeout_downloader.calls == 4
    assert timeout_job.details == "Failed: Connection timeout after 4 download attempt(s)"
    await timeout_manager.shutdown()

    queue_downloader = FakeDownloader(
        tmp_path / "queue-staging",
        failures=[SoulseekQueueFullError("uploader queue limit")],
    )
    queue_manager = DownloadManager(
        FakeConfig(tmp_path / "queue-music"),
        FakeMatcher(),
        queue_downloader,
        FakeTagger(),
    )
    queue_job = await queue_manager.enqueue(make_track("queued"), "FSD")
    await queue_manager.wait_until_idle()

    assert queue_job.state is DownloadState.FAILED
    assert queue_downloader.calls == 1
    assert queue_job.details == "Failed: Soulseek uploader queue is full"
    await queue_manager.shutdown()


async def test_match_and_tag_failures_do_not_stop_later_jobs(tmp_path: Path) -> None:
    no_lossless = MatchOutcome(
        result=None,
        failure_code=MatchFailure.NO_FLAC,
        details="Only MP3 files were returned.",
    )

    class SelectiveTagger(FakeTagger):
        async def tag_file(self, path: str | Path, track: Track) -> Path:
            if track.spotify_id == "tag-failure":
                self.calls.append((Path(path), track.spotify_id))
                raise TaggingError("invalid FLAC stream")
            return await super().tag_file(path, track)

    matcher = FakeMatcher({"no-match": no_lossless})
    tagger = SelectiveTagger()
    manager = DownloadManager(
        FakeConfig(tmp_path / "music", concurrent_downloads=1),
        matcher,
        FakeDownloader(tmp_path / "staging"),
        tagger,
    )
    no_match, tag_failure, success = await manager.enqueue_many(
        [
            make_track("no-match"),
            make_track("tag-failure"),
            make_track("success"),
        ],
        "FSD",
    )
    await manager.wait_until_idle()

    assert no_match.state is DownloadState.FAILED
    assert "No file in the selected format found" in no_match.details
    assert tag_failure.state is DownloadState.FAILED
    assert tag_failure.details == "Failed: Metadata tagging error: invalid FLAC stream"
    # A failed tag remains only in staging; it is never presented as a final file.
    assert tag_failure.output_path is None
    assert success.state is DownloadState.COMPLETED
    await manager.shutdown()


async def test_lossy_bitrate_failure_has_actionable_reason(tmp_path: Path) -> None:
    bitrate_failure = MatchOutcome(
        result=None,
        failure_code=MatchFailure.BITRATE_TOO_LOW,
        details="Highest reported bitrate was 192 kbps; minimum is 256 kbps.",
    )
    manager = DownloadManager(
        FakeConfig(tmp_path / "music"),
        FakeMatcher({"low-bitrate": bitrate_failure}),
        FakeDownloader(tmp_path / "staging"),
        FakeTagger(),
    )

    job = await manager.enqueue(make_track("low-bitrate"), "FSD")
    await manager.wait_until_idle()

    assert job.state is DownloadState.FAILED
    assert "below the minimum bitrate" in job.details
    assert "192 kbps" in job.details
    await manager.shutdown()


async def test_configured_concurrency_and_idle_downsize(tmp_path: Path) -> None:
    config = FakeConfig(tmp_path / "music", concurrent_downloads=2)
    downloader = FakeDownloader(tmp_path / "staging", delay=0.02)
    manager = DownloadManager(config, FakeMatcher(), downloader, FakeTagger())
    await manager.enqueue_many(
        [make_track(str(index)) for index in range(4)], "FSD"
    )

    await manager.wait_until_idle()

    assert downloader.peak_active == 2
    assert manager.worker_count == 2

    config.set_concurrency(1)
    await manager.start()
    assert manager.worker_count == 1
    await manager.shutdown()


async def test_jobs_keep_playlist_identity_and_track_occurrence(tmp_path: Path) -> None:
    manager = DownloadManager(
        FakeConfig(tmp_path / "music", concurrent_downloads=1),
        FakeMatcher(),
        FakeDownloader(tmp_path / "staging"),
        FakeTagger(),
    )

    jobs = await manager.enqueue_many(
        [make_track("first"), make_track("second")],
        "FSD Same Name",
        playlist_id="spotify-playlist-id",
        track_indices=[2, 5],
    )

    assert [job.playlist_id for job in jobs] == [
        "spotify-playlist-id",
        "spotify-playlist-id",
    ]
    assert [job.playlist_track_index for job in jobs] == [2, 5]
    await manager.shutdown(cancel_pending=True)


async def test_listener_exception_isolated_from_job(tmp_path: Path) -> None:
    delivered = []

    def broken_listener(_update) -> None:
        raise RuntimeError("GUI was closed")

    manager = DownloadManager(
        FakeConfig(tmp_path / "music"),
        FakeMatcher(),
        FakeDownloader(tmp_path / "staging"),
        FakeTagger(),
    )
    manager.add_listener(broken_listener)
    manager.add_listener(delivered.append)

    job = await manager.enqueue(make_track(), "FSD")
    await manager.wait_until_idle()

    assert job.state is DownloadState.COMPLETED
    assert delivered[-1].state is DownloadState.COMPLETED
    await manager.shutdown()


@pytest.mark.parametrize("concurrency", [0, 6])
async def test_rejects_worker_counts_outside_one_to_five(
    tmp_path: Path, concurrency: int
) -> None:
    manager = DownloadManager(
        FakeConfig(tmp_path / "music", concurrent_downloads=concurrency),
        FakeMatcher(),
        FakeDownloader(tmp_path / "staging"),
        FakeTagger(),
    )

    with pytest.raises(ValueError, match="between 1 and 5"):
        await manager.start()
