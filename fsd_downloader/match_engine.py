"""Multi-format Soulseek result filtering and quality-aware fuzzy matching.

The matcher is deliberately independent from a particular Soulseek client.  A
service exposing an asynchronous ``search(query)`` method can be injected for
end-to-end searching, while :meth:`MatchEngine.match` can be used on already
collected results (and in deterministic unit tests).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
import math
from typing import Protocol

from rapidfuzz import fuzz, utils

from .config_manager import LOSSLESS_AUDIO_FORMATS, SUPPORTED_AUDIO_FORMATS
from .models import MatchFailure, MatchOutcome, SearchResult, Track


class SearchService(Protocol):
    """Minimal interface required from a Soulseek search service."""

    def search(self, query: str) -> Awaitable[Sequence[SearchResult]]:
        """Return the results for *query*."""


class MatcherSettings(Protocol):
    """Runtime settings consumed by the matcher without coupling it to config I/O."""

    download_formats: tuple[str, ...]
    match_score_threshold: float
    duration_tolerance_enabled: bool
    duration_tolerance_seconds: float
    lossy_bitrate_filter_enabled: bool
    minimum_lossy_bitrate_kbps: int


@dataclass(frozen=True, slots=True)
class _ScoredResult:
    result: SearchResult
    score: float
    artist_score: float
    title_score: float
    duration_score: float


@dataclass(frozen=True, slots=True)
class _EffectiveSettings:
    allowed_extensions: frozenset[str]
    score_threshold: float
    duration_tolerance: float | None
    minimum_lossy_bitrate_kbps: int | None


class MatchEngine:
    """Choose the best-quality eligible Soulseek result for a Spotify track."""

    ALLOWED_EXTENSIONS = SUPPORTED_AUDIO_FORMATS
    DEFAULT_ALLOWED_EXTENSIONS = frozenset({".flac", ".wav", ".mp3"})
    DEFAULT_SCORE_THRESHOLD = 80.0
    DEFAULT_DURATION_TOLERANCE_SECONDS = 6.0

    def __init__(
        self,
        search_service: SearchService | None = None,
        *,
        score_threshold: float = DEFAULT_SCORE_THRESHOLD,
        duration_tolerance_seconds: float | None = DEFAULT_DURATION_TOLERANCE_SECONDS,
        allowed_extensions: Iterable[str] = DEFAULT_ALLOWED_EXTENSIONS,
        minimum_lossy_bitrate_kbps: int | None = 256,
        settings_provider: Callable[[], MatcherSettings] | None = None,
    ) -> None:
        if not 0 <= score_threshold <= 100:
            raise ValueError("score_threshold must be between 0 and 100")
        if duration_tolerance_seconds is not None and (
            not math.isfinite(duration_tolerance_seconds)
            or duration_tolerance_seconds < 0
        ):
            raise ValueError("duration_tolerance_seconds must be finite and non-negative")
        if minimum_lossy_bitrate_kbps is not None and not (
            32 <= minimum_lossy_bitrate_kbps <= 1000
        ):
            raise ValueError("minimum_lossy_bitrate_kbps must be between 32 and 1000")

        self._search_service = search_service
        self.score_threshold = float(score_threshold)
        self.duration_tolerance_seconds = (
            None
            if duration_tolerance_seconds is None
            else float(duration_tolerance_seconds)
        )
        self.allowed_extensions = self._normalize_extensions(allowed_extensions)
        self.minimum_lossy_bitrate_kbps = minimum_lossy_bitrate_kbps
        self._settings_provider = settings_provider

    @staticmethod
    def primary_query(track: Track) -> str:
        """Build the preferred ``Artist - Title`` Soulseek query."""

        return f"{track.artist} - {track.title}"

    @staticmethod
    def fallback_query(track: Track) -> str:
        """Build the title-only fallback query."""

        return track.title

    async def search_and_match(self, track: Track) -> MatchOutcome:
        """Search Soulseek and return the best match for *track*.

        The title-only fallback is intentionally issued only when the primary
        query has no results, matching the search strategy in the product
        specification.
        """

        if self._search_service is None:
            raise RuntimeError("A search service is required for search_and_match()")

        primary_results = list(
            await self._search_service.search(self.primary_query(track)) or ()
        )
        if primary_results:
            return self.match(track, primary_results)

        fallback_results = list(
            await self._search_service.search(self.fallback_query(track)) or ()
        )
        return self.match(track, fallback_results)

    async def find_match(self, track: Track) -> MatchOutcome:
        """Alias for :meth:`search_and_match` used by queue workers."""

        return await self.search_and_match(track)

    def match(
        self, track: Track, results: Iterable[SearchResult]
    ) -> MatchOutcome:
        """Filter, score, and rank previously collected search *results*."""

        settings = self._effective_settings()

        candidates = [
            result
            for result in results
            if result.extension in settings.allowed_extensions
        ]
        if not candidates:
            formats = " or ".join(
                extension.removeprefix(".").upper()
                for extension in sorted(settings.allowed_extensions)
            )
            return MatchOutcome(
                result=None,
                failure_code=MatchFailure.NO_FLAC,
                details=(
                    f"No files in the selected format(s) ({formats}) were found "
                    "in the search results."
                ),
            )

        bitrate_matches: list[SearchResult] = []
        bitrate_rejections: list[SearchResult] = []
        bitrate_unknown: list[SearchResult] = []
        for candidate in candidates:
            if (
                candidate.extension in LOSSLESS_AUDIO_FORMATS
                or settings.minimum_lossy_bitrate_kbps is None
            ):
                bitrate_matches.append(candidate)
            elif candidate.bitrate is None:
                bitrate_unknown.append(candidate)
            elif candidate.bitrate < settings.minimum_lossy_bitrate_kbps:
                bitrate_rejections.append(candidate)
            else:
                bitrate_matches.append(candidate)

        if not bitrate_matches:
            if bitrate_rejections:
                best_bitrate = max(
                    candidate.bitrate or 0 for candidate in bitrate_rejections
                )
                unknown_note = (
                    f" {len(bitrate_unknown)} additional candidate(s) did not report "
                    "a bitrate."
                    if bitrate_unknown
                    else ""
                )
                return MatchOutcome(
                    result=None,
                    failure_code=MatchFailure.BITRATE_TOO_LOW,
                    details=(
                        f"Lossy files were found, but the highest reported bitrate was "
                        f"{best_bitrate} kbps; the configured minimum is "
                        f"{settings.minimum_lossy_bitrate_kbps} kbps.{unknown_note}"
                    ),
                )
            return MatchOutcome(
                result=None,
                failure_code=MatchFailure.BITRATE_UNKNOWN,
                details=(
                    "Lossy files were found, but none reported a bitrate that could "
                    "be checked against the configured minimum."
                ),
            )

        duration_matches: list[SearchResult] = (
            list(bitrate_matches) if settings.duration_tolerance is None else []
        )
        duration_rejections: list[tuple[SearchResult, float]] = []
        duration_unknown: list[SearchResult] = []
        if settings.duration_tolerance is not None:
            for candidate in bitrate_matches:
                difference = self._duration_difference(track, candidate)
                if difference is None:
                    duration_unknown.append(candidate)
                    continue
                if difference > settings.duration_tolerance:
                    duration_rejections.append((candidate, difference))
                    continue
                duration_matches.append(candidate)

        if not duration_matches:
            if not duration_rejections:
                return MatchOutcome(
                    result=None,
                    failure_code=MatchFailure.DURATION_UNKNOWN,
                    details=(
                        "Audio files were found, but none reported a duration "
                        "that could be verified against Spotify."
                    ),
                )
            closest_difference = min(
                difference for _candidate, difference in duration_rejections
            )
            unknown_note = (
                f" {len(duration_unknown)} additional candidate(s) had no duration metadata."
                if duration_unknown
                else ""
            )
            return MatchOutcome(
                result=None,
                failure_code=MatchFailure.DURATION_MISMATCH,
                details=(
                    "Audio files were found, but none were within "
                    f"±{settings.duration_tolerance:g}s of the Spotify "
                    f"duration (closest difference: {closest_difference:.2f}s)."
                    f"{unknown_note}"
                ),
            )

        scored = [
            self._score(track, candidate, settings.duration_tolerance)
            for candidate in duration_matches
        ]
        passing = [
            candidate
            for candidate in scored
            if candidate.score >= settings.score_threshold
        ]
        if not passing:
            best = max(scored, key=lambda candidate: candidate.score)
            return MatchOutcome(
                result=None,
                score=round(best.score, 2),
                failure_code=MatchFailure.LOW_SCORE,
                details=(
                    f"Best audio candidate scored {best.score:.2f}; "
                    f"minimum required score is {settings.score_threshold:.2f}."
                ),
            )

        available = [
            candidate
            for candidate in passing
            if candidate.result.free_upload_slots
        ]
        if not available:
            best = min(passing, key=self._sort_key)
            return MatchOutcome(
                result=None,
                score=round(best.score, 2),
                failure_code=MatchFailure.QUEUE_FULL,
                details=(
                    "Matching audio files were found, but none of their "
                    "uploaders currently has a free slot."
                ),
            )

        best = min(available, key=self._sort_key)
        return MatchOutcome(
            result=best.result,
            score=round(best.score, 2),
            details=(
                f"Matched with score {best.score:.2f} "
                f"(artist {best.artist_score:.2f}, title {best.title_score:.2f}, "
                f"duration {best.duration_score:.2f}); selected "
                f"{self._quality_description(best.result)}."
            ),
        )

    def score(self, track: Track, result: SearchResult) -> float:
        """Return the weighted metadata score for a candidate.

        Callers that use this helper directly should still apply the extension
        and duration filters via :meth:`match` before selecting a result.
        """

        settings = self._effective_settings()
        return round(
            self._score(track, result, settings.duration_tolerance).score,
            2,
        )

    def _score(
        self,
        track: Track,
        result: SearchResult,
        duration_tolerance: float | None,
    ) -> _ScoredResult:
        candidate_artist, candidate_title, stem = self._filename_parts(
            result.filename, expected_artist=track.artist
        )

        artist_score = max(
            self._ratio(track.artist, candidate_artist),
            self._ratio(track.artist, stem),
        )
        title_score = max(
            self._ratio(track.title, candidate_title),
            self._ratio(track.title, stem),
        )
        duration_score = self._duration_score(
            track, result, duration_tolerance
        )

        score = (
            (0.50 * artist_score)
            + (0.35 * title_score)
            + (0.15 * duration_score)
        )
        return _ScoredResult(
            result=result,
            score=score,
            artist_score=artist_score,
            title_score=title_score,
            duration_score=duration_score,
        )

    @staticmethod
    def _ratio(target: str, candidate: str) -> float:
        if not target.strip() or not candidate.strip():
            return 0.0
        return float(
            fuzz.token_sort_ratio(target, candidate, processor=utils.default_process)
        )

    @staticmethod
    def _filename_parts(
        filename: str, *, expected_artist: str = ""
    ) -> tuple[str, str, str]:
        # Soulseek commonly sends Windows-style paths even to Unix clients.
        basename = filename.replace("\\", "/").rsplit("/", 1)[-1]
        stem = basename.rsplit(".", 1)[0] if "." in basename else basename
        stem = stem.strip()
        # Numeric artist names such as "10 Years" and "311" are not track
        # prefixes. Check the known artist before applying the heuristic.
        leading_artist = stem.split(" - ", 1)[0]
        if not expected_artist or utils.default_process(leading_artist) != utils.default_process(expected_artist):
            stem = MatchEngine._strip_track_number(stem)

        if " - " not in stem:
            return stem, stem, stem

        candidate_artist, candidate_title = stem.split(" - ", 1)
        return candidate_artist.strip(), candidate_title.strip(), stem

    @staticmethod
    def _strip_track_number(value: str) -> str:
        """Remove a conventional leading track number without altering titles."""

        index = 0
        while index < len(value) and value[index].isdigit():
            index += 1
        if index == 0 or index > 3 or index == len(value):
            return value

        separator_index = index
        while separator_index < len(value) and value[separator_index] in ".-_ ":
            separator_index += 1
        if separator_index == index:
            return value
        return value[separator_index:].lstrip()

    @staticmethod
    def _duration_difference(
        track: Track, result: SearchResult
    ) -> float | None:
        if (
            result.duration_seconds is None
            or not math.isfinite(result.duration_seconds)
            or result.duration_seconds <= 0
            or track.duration_ms <= 0
        ):
            return None
        return abs((track.duration_ms / 1000.0) - result.duration_seconds)

    def _duration_score(
        self,
        track: Track,
        result: SearchResult,
        duration_tolerance: float | None,
    ) -> float:
        if duration_tolerance is None:
            return 100.0
        difference = self._duration_difference(track, result)
        if difference is None:
            return 0.0
        if duration_tolerance == 0:
            return 100.0 if difference == 0 else 0.0
        return max(
            0.0,
            100.0 * (1.0 - (difference / duration_tolerance)),
        )

    def _effective_settings(self) -> _EffectiveSettings:
        if self._settings_provider is None:
            return _EffectiveSettings(
                allowed_extensions=self.allowed_extensions,
                score_threshold=self.score_threshold,
                duration_tolerance=self.duration_tolerance_seconds,
                minimum_lossy_bitrate_kbps=self.minimum_lossy_bitrate_kbps,
            )

        settings = self._settings_provider()
        extensions = self._normalize_extensions(settings.download_formats)
        score_threshold = float(settings.match_score_threshold)
        duration_tolerance = (
            float(settings.duration_tolerance_seconds)
            if settings.duration_tolerance_enabled
            else None
        )
        minimum_lossy_bitrate = (
            int(getattr(settings, "minimum_lossy_bitrate_kbps", 256))
            if bool(getattr(settings, "lossy_bitrate_filter_enabled", True))
            else None
        )
        return _EffectiveSettings(
            allowed_extensions=extensions,
            score_threshold=score_threshold,
            duration_tolerance=duration_tolerance,
            minimum_lossy_bitrate_kbps=minimum_lossy_bitrate,
        )

    @classmethod
    def _normalize_extensions(cls, extensions: Iterable[str]) -> frozenset[str]:
        normalized = frozenset(
            extension.strip().casefold()
            if extension.strip().startswith(".")
            else f".{extension.strip().casefold()}"
            for extension in extensions
            if isinstance(extension, str) and extension.strip()
        )
        if not normalized:
            raise ValueError("allowed_extensions must contain at least one format")
        unsupported = normalized.difference(cls.ALLOWED_EXTENSIONS)
        if unsupported:
            raise ValueError(
                "unsupported allowed extension(s): " + ", ".join(sorted(unsupported))
            )
        return normalized

    @staticmethod
    def _sort_key(candidate: _ScoredResult) -> tuple[object, ...]:
        result = candidate.result
        # Availability and metadata thresholds are enforced before ranking.
        # Lossless formats win over lossy formats, then audio properties decide
        # quality. Similarity breaks quality ties, followed by peer performance.
        if result.extension in LOSSLESS_AUDIO_FORMATS:
            quality = (
                -1,
                -(result.bit_depth or 0),
                -(result.sample_rate or 0),
                -candidate.score,
                -(result.bitrate or 0),
            )
        else:
            quality = (
                0,
                -(result.bitrate or 0),
                -(result.sample_rate or 0),
                -candidate.score,
                0,
            )
        return quality + (
            -result.upload_speed,
            result.queue_length,
            result.username.casefold(),
            result.filename.casefold(),
        )

    @staticmethod
    def _quality_description(result: SearchResult) -> str:
        format_name = result.extension.removeprefix(".").upper()
        properties: list[str] = []
        if result.extension in LOSSLESS_AUDIO_FORMATS:
            properties.append("lossless")
        if result.bit_depth:
            properties.append(f"{result.bit_depth}-bit")
        if result.sample_rate:
            properties.append(f"{result.sample_rate / 1000:g} kHz")
        if result.bitrate:
            properties.append(f"{result.bitrate} kbps")
        suffix = f" ({', '.join(properties)})" if properties else ""
        return f"{format_name}{suffix}"


__all__ = ["MatchEngine", "SearchService"]
