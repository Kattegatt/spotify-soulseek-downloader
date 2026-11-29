"""Asynchronous download queue orchestration for FSD Downloader.

The manager deliberately depends on the small public interfaces exposed by the
matcher, Soulseek service, and tagger.  This keeps network implementation
details out of the queue and makes the complete pipeline straightforward to
exercise with deterministic test doubles.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import re
import shutil
import unicodedata
import uuid
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path
from typing import Any, Protocol, TypeAlias

from .config_manager import ConfigManager, SUPPORTED_AUDIO_FORMATS
from .models import (
    DownloadJob,
    DownloadState,
    DownloadUpdate,
    MatchFailure,
    MatchOutcome,
    SearchResult,
    Track,
)
from .soulseek_service import (
    SoulseekConnectionError,
    SoulseekQueueFullError,
    SoulseekTimeoutError,
    SoulseekTransferError,
)
from .tagger import TaggingError


LOGGER = logging.getLogger(__name__)

MAX_DOWNLOAD_RETRIES = 3
MIN_WORKERS = 1
MAX_WORKERS = 5
MAX_FILENAME_BYTES = 255

_INVALID_FILENAME_CHARACTERS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{number}" for number in range(1, 10)}
    | {f"LPT{number}" for number in range(1, 10)}
)


class Matcher(Protocol):
    async def search_and_match(self, track: Track) -> MatchOutcome: ...


ProgressCallback: TypeAlias = Callable[[int, int, int | None], Any]


class Downloader(Protocol):
    async def download(
        self,
        result: SearchResult,
        progress_callback: ProgressCallback | None = None,
    ) -> Path: ...


class FileTagger(Protocol):
    async def tag_file(self, path: str | Path, track: Track) -> Path: ...


Listener: TypeAlias = Callable[[DownloadUpdate], Awaitable[None] | None]


class _OrganizationError(RuntimeError):
    """Internal marker used to distinguish placement from tagging failures."""


_ALLOWED_TRANSITIONS: dict[DownloadState, frozenset[DownloadState]] = {
    DownloadState.IDLE: frozenset({DownloadState.QUEUED}),
    DownloadState.QUEUED: frozenset(
        {DownloadState.SEARCHING, DownloadState.FAILED}
    ),
    DownloadState.SEARCHING: frozenset(
        {DownloadState.DOWNLOADING, DownloadState.FAILED}
    ),
    DownloadState.DOWNLOADING: frozenset(
        {DownloadState.TAGGING, DownloadState.FAILED}
    ),
    DownloadState.TAGGING: frozenset(
        {DownloadState.COMPLETED, DownloadState.FAILED}
    ),
    DownloadState.COMPLETED: frozenset(),
    DownloadState.FAILED: frozenset(),
}


class DownloadManager:
    """Run track downloads concurrently without blocking the GUI event loop.

    Call :meth:`enqueue` (or :meth:`enqueue_many`) from a qasync slot, then call
    :meth:`start`.  :meth:`wait_until_idle` is useful for batch completion and
    tests; it also starts workers if needed.  Listener exceptions are logged
    and isolated so UI code cannot bring down a worker.
    """

    def __init__(
        self,
        config_manager: ConfigManager,
        match_engine: Matcher,
        soulseek_service: Downloader,
        tagger: FileTagger,
        *,
        retry_backoff_seconds: float = 0.0,
        job_id_factory: Callable[[], str] | None = None,
    ) -> None:
        if retry_backoff_seconds < 0:
            raise ValueError("retry_backoff_seconds cannot be negative")

        self._config_manager = config_manager
        self._match_engine = match_engine
        self._soulseek_service = soulseek_service
        self._tagger = tagger
        self._retry_backoff_seconds = float(retry_backoff_seconds)
        self._job_id_factory = job_id_factory or (lambda: uuid.uuid4().hex)

        self._queue: asyncio.Queue[DownloadJob] = asyncio.Queue()
        self._workers: list[asyncio.Task[None]] = []
        self._active_workers: set[asyncio.Task[None]] = set()
        self._listeners: list[Listener] = []
        self._jobs: dict[str, DownloadJob] = {}
        self._reserved_paths: set[Path] = set()
        self._destination_lock = asyncio.Lock()
        self._lifecycle_lock = asyncio.Lock()
        self._closing = False
        self._closed = False

    @property
    def jobs(self) -> tuple[DownloadJob, ...]:
        """Return jobs in enqueue order."""

        return tuple(self._jobs.values())

    @property
    def worker_count(self) -> int:
        """Return the number of live queue workers."""

        return sum(not worker.done() for worker in self._workers)

    @property
    def is_running(self) -> bool:
        return self.worker_count > 0 and not self._closed

    def get_job(self, job_id: str) -> DownloadJob | None:
        return self._jobs.get(job_id)

    def add_listener(self, listener: Listener) -> None:
        """Register a state/progress callback once."""

        if listener not in self._listeners:
            self._listeners.append(listener)

    def remove_listener(self, listener: Listener) -> None:
        """Remove a previously registered callback, if present."""

        try:
            self._listeners.remove(listener)
        except ValueError:
            pass

    async def enqueue(
        self,
        track: Track,
        playlist_name: str,
        *,
        playlist_id: str = "",
        playlist_track_index: int | None = None,
    ) -> DownloadJob:
        """Put one track in the queue and publish its ``QUEUED`` state."""

        if self._closing or self._closed:
            raise RuntimeError("DownloadManager is shutting down")
        if not isinstance(track, Track):
            raise TypeError("track must be a Track")
        if playlist_track_index is not None and (
            isinstance(playlist_track_index, bool)
            or not isinstance(playlist_track_index, int)
            or playlist_track_index < 0
        ):
            raise ValueError("playlist_track_index must be a non-negative integer")

        job = DownloadJob(
            job_id=self._new_job_id(),
            playlist_name=str(playlist_name),
            track=track,
            playlist_id=str(playlist_id),
            playlist_track_index=playlist_track_index,
        )
        self._jobs[job.job_id] = job
        # Queue admission must not yield: a slow listener or cancellation may
        # otherwise let shutdown finish before this accepted job is queued.
        job.state = DownloadState.QUEUED
        job.details = "Waiting in queue"
        self._queue.put_nowait(job)
        await self._notify(self._snapshot(job))
        return job

    async def enqueue_many(
        self,
        tracks: Iterable[Track],
        playlist_name: str,
        *,
        playlist_id: str = "",
        track_indices: Iterable[int] | None = None,
    ) -> list[DownloadJob]:
        """Enqueue all *tracks* while preserving their input order."""

        track_list = list(tracks)
        indices = (
            [None] * len(track_list)
            if track_indices is None
            else list(track_indices)
        )
        if len(indices) != len(track_list):
            raise ValueError("track_indices must contain one index per track")
        jobs: list[DownloadJob] = []
        for track, track_index in zip(track_list, indices, strict=True):
            jobs.append(
                await self.enqueue(
                    track,
                    playlist_name,
                    playlist_id=playlist_id,
                    playlist_track_index=track_index,
                )
            )
        return jobs

    async def start(self) -> None:
        """Start the configured number (1--5) of background workers.

        The value is read when this method is called rather than cached at
        construction, so Settings changes made before a batch starts take
        effect immediately.
        """

        async with self._lifecycle_lock:
            if self._closing or self._closed:
                raise RuntimeError("DownloadManager is shutting down")

            self._workers = [worker for worker in self._workers if not worker.done()]
            desired = self._configured_worker_count()

            # Settings can change between batches.  It is safe to cancel excess
            # workers when every worker is idle (they are blocked on Queue.get).
            # We never cancel an in-flight transfer merely to apply a lower
            # concurrency preference.
            if (
                len(self._workers) > desired
                and not self._active_workers
                and self._queue.empty()
            ):
                excess = self._workers[desired:]
                self._workers = self._workers[:desired]
                for worker in excess:
                    worker.cancel()
                await asyncio.gather(*excess, return_exceptions=True)

            for index in range(len(self._workers), desired):
                worker = asyncio.create_task(
                    self._worker(), name=f"fsd-download-worker-{index + 1}"
                )
                self._workers.append(worker)

    async def wait_until_idle(self) -> tuple[DownloadJob, ...]:
        """Wait until every currently queued job has reached a terminal state."""

        if self._closed:
            return self.jobs
        if not self._closing:
            await self.start()
        elif not self._workers and not self._queue.empty():
            raise RuntimeError("DownloadManager shut down before its queue drained")

        await self._queue.join()
        return self.jobs

    async def wait(self) -> tuple[DownloadJob, ...]:
        """Compatibility alias for :meth:`wait_until_idle`."""

        return await self.wait_until_idle()

    async def shutdown(self, *, cancel_pending: bool = False) -> None:
        """Stop workers, optionally cancelling jobs that have not completed.

        Graceful shutdown is the default: queued and active work is allowed to
        finish.  ``cancel_pending=True`` is intended for an immediate GUI exit;
        queued and active jobs receive an explicit failed/cancelled update.
        The method is idempotent.
        """

        async with self._lifecycle_lock:
            if self._closed:
                return
            self._closing = True
            self._workers = [worker for worker in self._workers if not worker.done()]
            if not self._workers and not self._queue.empty() and not cancel_pending:
                desired = self._configured_worker_count()
                for index in range(desired):
                    self._workers.append(
                        asyncio.create_task(
                            self._worker(),
                            name=f"fsd-download-worker-{index + 1}",
                        )
                    )

        if cancel_pending:
            await self._cancel_waiting_jobs()
            for worker in self._workers:
                worker.cancel()
        else:
            await self._queue.join()
            for worker in self._workers:
                worker.cancel()

        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()

        async with self._lifecycle_lock:
            self._closed = True

    async def _worker(self) -> None:
        while True:
            job = await self._queue.get()
            current_worker = asyncio.current_task()
            if current_worker is not None:
                self._active_workers.add(current_worker)
            try:
                await self._process_job(job)
            except asyncio.CancelledError:
                if job.state not in {DownloadState.COMPLETED, DownloadState.FAILED}:
                    await self._fail(job, "Failed: Download cancelled")
                raise
            except Exception as exc:  # pragma: no cover - final containment barrier
                LOGGER.exception("Unexpected worker failure for job %s", job.job_id)
                if job.state not in {DownloadState.COMPLETED, DownloadState.FAILED}:
                    await self._fail(job, self._failure_reason(job, exc))
            finally:
                if current_worker is not None:
                    self._active_workers.discard(current_worker)
                self._queue.task_done()

    async def _process_job(self, job: DownloadJob) -> None:
        try:
            await self._transition(
                job,
                DownloadState.SEARCHING,
                progress=0,
                speed=0,
                details=f"Searching Soulseek for {job.track.artist} - {job.track.title}",
            )
            outcome = await self._match_engine.search_and_match(job.track)
            if not outcome.matched or outcome.result is None:
                await self._fail(job, self._match_failure_reason(outcome))
                return

            result = outcome.result
            await self._transition(
                job,
                DownloadState.DOWNLOADING,
                progress=0,
                speed=0,
                details=f"Downloading from {result.username}",
            )
            source_path = await self._download_with_retries(job, result)
            await self._transition(
                job,
                DownloadState.TAGGING,
                progress=100,
                speed=0,
                details="Adding Spotify metadata and cover art",
            )
            tagged_path = await self._tagger.tag_file(source_path, job.track)
            tagged_source = Path(tagged_path) if tagged_path is not None else source_path
            try:
                output_path = await self._organize_download(
                    job, tagged_source, result.extension
                )
            except Exception as exc:
                raise _OrganizationError(str(exc)) from exc
            job.output_path = output_path

            await self._transition(
                job,
                DownloadState.COMPLETED,
                progress=100,
                speed=0,
                details=f"Saved to {job.output_path}",
                output_path=job.output_path,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._fail(job, self._failure_reason(job, exc))

    async def _download_with_retries(
        self, job: DownloadJob, result: SearchResult
    ) -> Path:
        total_attempts = MAX_DOWNLOAD_RETRIES + 1

        async def progress_callback(
            percent: int, speed_bytes_per_second: int, queue_position: int | None
        ) -> None:
            if job.state is not DownloadState.DOWNLOADING:
                return
            progress = min(100, max(0, self._safe_int(percent)))
            speed = max(0, self._safe_int(speed_bytes_per_second))
            details = f"Downloading from {result.username}"
            if queue_position is not None and self._safe_int(queue_position) > 0:
                details = (
                    "Waiting for uploader "
                    f"(queue position {self._safe_int(queue_position)})"
                )
            await self._update_current(
                job,
                progress=progress,
                speed=speed,
                details=details,
            )

        for attempt in range(1, total_attempts + 1):
            job.attempts = attempt
            try:
                downloaded = await self._soulseek_service.download(
                    result, progress_callback
                )
                path = Path(downloaded)
                if not await asyncio.to_thread(path.is_file):
                    raise FileNotFoundError(
                        f"Soulseek reported completion but no file exists at {path}"
                    )
                return path
            except self._retryable_errors() as exc:
                if attempt >= total_attempts:
                    raise
                await self._update_current(
                    job,
                    speed=0,
                    details=(
                        f"{self._brief_download_error(exc)}; retrying "
                        f"({attempt} of {MAX_DOWNLOAD_RETRIES})"
                    ),
                )
                if self._retry_backoff_seconds:
                    await asyncio.sleep(self._retry_backoff_seconds * attempt)

        raise AssertionError("download retry loop exited unexpectedly")

    async def _organize_download(
        self, job: DownloadJob, source_path: Path, source_extension: str
    ) -> Path:
        extension = source_extension.casefold()
        if extension not in SUPPORTED_AUDIO_FORMATS:
            raise ValueError(f"Refusing unexpected download extension: {extension}")

        base_folder = Path(
            self._config_manager.settings.download_folder
        ).expanduser().resolve()
        playlist_component = sanitize_path_component(
            job.playlist_name, fallback="Untitled Playlist", max_length=120
        )
        playlist_folder = (base_folder / playlist_component).resolve()
        if not playlist_folder.is_relative_to(base_folder):
            raise OSError("Playlist output path escapes the configured download folder")
        await asyncio.to_thread(playlist_folder.mkdir, parents=True, exist_ok=True)

        artist = sanitize_path_component(
            job.track.artist, fallback="Unknown Artist", max_length=100
        )
        title = sanitize_path_component(
            job.track.title, fallback="Untitled", max_length=100
        )
        stem = f"{artist} - {title}"

        while True:
            destination = await self._reserve_destination(
                playlist_folder, stem, extension
            )
            try:
                await asyncio.to_thread(
                    self._copy_exclusive_and_remove_source,
                    source_path,
                    destination,
                )
                return destination
            except FileExistsError:
                # Another process may create the path after our existence check.
                # Select another numbered filename instead of overwriting it.
                continue
            finally:
                async with self._destination_lock:
                    self._reserved_paths.discard(destination)

    async def _reserve_destination(
        self, folder: Path, stem: str, extension: str
    ) -> Path:
        async with self._destination_lock:
            suffix = 0
            while True:
                suffix_text = "" if suffix == 0 else f" ({suffix})"
                stem_budget = MAX_FILENAME_BYTES - len(
                    (suffix_text + extension).encode("utf-8")
                )
                numbered_stem = _truncate_utf8(stem, stem_budget) + suffix_text
                candidate = folder / f"{numbered_stem}{extension}"
                # exists() follows symlinks and returns False for a dangling
                # link, but exclusive creation still fails for that pathname.
                if candidate not in self._reserved_paths and not os.path.lexists(candidate):
                    self._reserved_paths.add(candidate)
                    return candidate
                suffix += 1

    @staticmethod
    def _copy_exclusive_and_remove_source(source: Path, destination: Path) -> None:
        source = Path(source)
        if not source.is_file():
            raise FileNotFoundError(f"Downloaded file does not exist: {source}")

        descriptor = os.open(
            destination,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
        descriptor_open = True
        try:
            with source.open("rb") as input_handle:
                with os.fdopen(descriptor, "wb") as output_handle:
                    descriptor_open = False
                    shutil.copyfileobj(input_handle, output_handle, length=1024 * 1024)
                    output_handle.flush()
                    os.fsync(output_handle.fileno())
        except BaseException:
            if descriptor_open:
                os.close(descriptor)
            try:
                destination.unlink()
            except FileNotFoundError:
                pass
            raise

        try:
            source.unlink()
        except OSError:
            # The organized copy is complete and durable.  Failure to clean up a
            # service staging file should not turn a successful download into a
            # failed user job.
            LOGGER.warning("Unable to remove Soulseek staging file %s", source)

    async def _cancel_waiting_jobs(self) -> None:
        while True:
            try:
                job = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            try:
                if job.state is DownloadState.QUEUED:
                    await self._fail(job, "Failed: Download cancelled")
            finally:
                self._queue.task_done()

    async def _transition(
        self,
        job: DownloadJob,
        state: DownloadState,
        *,
        progress: int | None = None,
        speed: int | None = None,
        details: str | None = None,
        output_path: Path | None = None,
    ) -> None:
        if state not in _ALLOWED_TRANSITIONS[job.state]:
            raise RuntimeError(f"Invalid download state transition: {job.state} -> {state}")
        job.state = state
        if progress is not None:
            job.progress = min(100, max(0, int(progress)))
        if speed is not None:
            job.speed_bytes_per_second = max(0, int(speed))
        if details is not None:
            job.details = details
        if output_path is not None:
            job.output_path = Path(output_path)
        await self._notify(self._snapshot(job))

    async def _update_current(
        self,
        job: DownloadJob,
        *,
        progress: int | None = None,
        speed: int | None = None,
        details: str | None = None,
    ) -> None:
        if progress is not None:
            job.progress = min(100, max(0, int(progress)))
        if speed is not None:
            job.speed_bytes_per_second = max(0, int(speed))
        if details is not None:
            job.details = details
        await self._notify(self._snapshot(job))

    async def _fail(self, job: DownloadJob, details: str) -> None:
        if job.state in {DownloadState.COMPLETED, DownloadState.FAILED}:
            return
        await self._transition(
            job,
            DownloadState.FAILED,
            speed=0,
            details=details,
            output_path=job.output_path,
        )

    async def _notify(self, update: DownloadUpdate) -> None:
        for listener in tuple(self._listeners):
            try:
                result = listener(update)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                LOGGER.exception(
                    "Download listener failed while handling job %s", update.job_id
                )

    @staticmethod
    def _snapshot(job: DownloadJob) -> DownloadUpdate:
        return DownloadUpdate(
            job_id=job.job_id,
            state=job.state,
            progress=job.progress,
            speed_bytes_per_second=job.speed_bytes_per_second,
            details=job.details,
            output_path=job.output_path,
        )

    def _new_job_id(self) -> str:
        job_id = str(self._job_id_factory())
        if not job_id or job_id in self._jobs:
            raise RuntimeError("job_id_factory returned an empty or duplicate job id")
        return job_id

    def _configured_worker_count(self) -> int:
        count = int(self._config_manager.settings.concurrent_downloads)
        if not MIN_WORKERS <= count <= MAX_WORKERS:
            raise ValueError(
                f"concurrent_downloads must be between {MIN_WORKERS} and {MAX_WORKERS}"
            )
        return count

    @staticmethod
    def _retryable_errors() -> tuple[type[BaseException], ...]:
        return (
            SoulseekConnectionError,
            SoulseekTimeoutError,
            ConnectionError,
            TimeoutError,
        )

    @staticmethod
    def _brief_download_error(exc: BaseException) -> str:
        if isinstance(exc, (SoulseekTimeoutError, TimeoutError)):
            return "Connection timeout"
        return "Soulseek connection lost"

    @staticmethod
    def _match_failure_reason(outcome: MatchOutcome) -> str:
        summaries = {
            MatchFailure.NO_FLAC: "Failed: No file in the selected format found",
            MatchFailure.BITRATE_TOO_LOW: (
                "Failed: Available lossy files were below the minimum bitrate"
            ),
            MatchFailure.BITRATE_UNKNOWN: (
                "Failed: Available lossy files had no verifiable bitrate"
            ),
            MatchFailure.LOW_SCORE: "Failed: Audio match score was too low",
            MatchFailure.DURATION_MISMATCH: (
                "Failed: Audio match was outside the configured duration tolerance"
            ),
            MatchFailure.DURATION_UNKNOWN: (
                "Failed: Audio match had no verifiable duration"
            ),
            MatchFailure.QUEUE_FULL: "Failed: Soulseek uploader queue is full",
        }
        summary = summaries.get(outcome.failure_code, "Failed: No suitable match found")
        return f"{summary} — {outcome.details}" if outcome.details else summary

    @staticmethod
    def _failure_reason(job: DownloadJob, exc: BaseException) -> str:
        message = str(exc).strip()

        if isinstance(exc, SoulseekQueueFullError):
            return "Failed: Soulseek uploader queue is full"
        if isinstance(exc, (SoulseekTimeoutError, TimeoutError)):
            if job.state is DownloadState.SEARCHING:
                return "Failed: Soulseek search timed out"
            if job.state is DownloadState.DOWNLOADING:
                return (
                    "Failed: Connection timeout after "
                    f"{job.attempts} download attempt(s)"
                )
        if isinstance(exc, (SoulseekConnectionError, ConnectionError)):
            if job.state is DownloadState.SEARCHING:
                return "Failed: Unable to connect to Soulseek while searching"
            if job.state is DownloadState.DOWNLOADING:
                return (
                    "Failed: Soulseek connection lost after "
                    f"{job.attempts} download attempt(s)"
                )
        if isinstance(exc, SoulseekTransferError):
            suffix = f": {message}" if message else ""
            return f"Failed: Soulseek transfer error{suffix}"
        if isinstance(exc, _OrganizationError):
            suffix = f": {message}" if message else ""
            return f"Failed: Unable to save downloaded file{suffix}"
        if isinstance(exc, TaggingError) or job.state is DownloadState.TAGGING:
            suffix = f": {message}" if message else ""
            return f"Failed: Metadata tagging error{suffix}"
        if isinstance(exc, OSError) and job.state is DownloadState.DOWNLOADING:
            suffix = f": {message}" if message else ""
            return f"Failed: Unable to save downloaded file{suffix}"

        suffix = f": {message}" if message else ""
        return f"Failed: Unexpected error{suffix}"

    @staticmethod
    def _safe_int(value: object) -> int:
        try:
            return int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            return 0


def sanitize_path_component(
    value: str, *, fallback: str, max_length: int = 120
) -> str:
    """Return a portable component bounded by UTF-8 bytes, not code points."""

    if max_length < 1:
        raise ValueError("max_length must be positive")

    normalized = unicodedata.normalize("NFC", str(value))
    sanitized = _INVALID_FILENAME_CHARACTERS.sub("_", normalized)
    sanitized = " ".join(sanitized.split()).strip(" .")
    if not sanitized or sanitized in {".", ".."}:
        sanitized = fallback

    # Windows treats reserved device names as special even with an extension.
    if sanitized.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        sanitized = f"_{sanitized}"

    sanitized = _truncate_utf8(sanitized, max_length).rstrip(" .")
    return sanitized or _truncate_utf8(fallback, max_length) or "_"


def _truncate_utf8(value: str, max_bytes: int) -> str:
    """Truncate whole Unicode characters to a filesystem component budget."""

    return value.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")


__all__ = [
    "DownloadManager",
    "Listener",
    "MAX_DOWNLOAD_RETRIES",
    "sanitize_path_component",
]
