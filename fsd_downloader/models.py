"""Shared domain models used by services and the GUI."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class Playlist:
    spotify_id: str
    name: str
    track_count: int
    owner_name: str = ""
    image_url: str | None = None


@dataclass(frozen=True, slots=True)
class Track:
    spotify_id: str
    title: str
    artists: tuple[str, ...]
    album: str
    duration_ms: int
    cover_url: str | None = None
    release_date: str = ""
    track_number: int | None = None
    album_artist: str = ""

    @property
    def artist(self) -> str:
        return self.artists[0] if self.artists else "Unknown Artist"

    @property
    def featured_artists(self) -> tuple[str, ...]:
        return self.artists[1:]

    @property
    def year(self) -> str:
        return self.release_date[:4] if len(self.release_date) >= 4 else ""


@dataclass(frozen=True, slots=True)
class SearchResult:
    username: str
    filename: str
    size: int
    duration_seconds: float | None = None
    bitrate: int | None = None
    bit_depth: int | None = None
    sample_rate: int | None = None
    free_upload_slots: bool = False
    upload_speed: int = 0
    queue_length: int = 0
    token: str | int | None = None
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @property
    def extension(self) -> str:
        return Path(self.filename).suffix.lower()


class MatchFailure(StrEnum):
    NO_FLAC = "ERR_NO_FLAC"
    BITRATE_TOO_LOW = "ERR_BITRATE_TOO_LOW"
    BITRATE_UNKNOWN = "ERR_BITRATE_UNKNOWN"
    LOW_SCORE = "ERR_LOW_SCORE"
    DURATION_MISMATCH = "ERR_DURATION_MISMATCH"
    DURATION_UNKNOWN = "ERR_DURATION_UNKNOWN"
    QUEUE_FULL = "ERR_QUEUE_FULL"


@dataclass(frozen=True, slots=True)
class MatchOutcome:
    result: SearchResult | None
    score: float = 0.0
    failure_code: MatchFailure | None = None
    details: str = ""

    @property
    def matched(self) -> bool:
        return self.result is not None


class DownloadState(StrEnum):
    IDLE = "IDLE"
    QUEUED = "QUEUED"
    SEARCHING = "SEARCHING"
    DOWNLOADING = "DOWNLOADING"
    TAGGING = "TAGGING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


@dataclass(slots=True)
class DownloadJob:
    job_id: str
    playlist_name: str
    track: Track
    state: DownloadState = DownloadState.IDLE
    progress: int = 0
    speed_bytes_per_second: int = 0
    details: str = ""
    output_path: Path | None = None
    attempts: int = 0
    playlist_id: str = ""
    playlist_track_index: int | None = None


@dataclass(frozen=True, slots=True)
class DownloadUpdate:
    job_id: str
    state: DownloadState
    progress: int = 0
    speed_bytes_per_second: int = 0
    details: str = ""
    output_path: Path | None = None
