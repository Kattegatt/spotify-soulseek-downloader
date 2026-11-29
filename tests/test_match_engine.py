from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace

import pytest

from fsd_downloader.match_engine import MatchEngine
from fsd_downloader.models import MatchFailure, SearchResult, Track


@pytest.fixture
def track() -> Track:
    return Track(
        spotify_id="spotify-track-1",
        title="Midnight City",
        artists=("M83",),
        album="Hurry Up, We're Dreaming",
        duration_ms=244_000,
    )


def result(
    filename: str,
    *,
    username: str = "peer",
    duration: float | None = 244.0,
    free_slots: bool = True,
    speed: int = 1_000,
    bit_depth: int | None = 16,
    sample_rate: int | None = 44_100,
    bitrate: int | None = 320,
    queue_length: int = 0,
) -> SearchResult:
    return SearchResult(
        username=username,
        filename=filename,
        size=30_000_000,
        duration_seconds=duration,
        bitrate=bitrate,
        bit_depth=bit_depth,
        sample_rate=sample_rate,
        free_upload_slots=free_slots,
        upload_speed=speed,
        queue_length=queue_length,
    )


def test_rejects_every_unsupported_extension(
    track: Track,
) -> None:
    outcome = MatchEngine().match(
        track,
        [
            result("M83 - Midnight City.aac"),
            result("M83 - Midnight City.wma"),
            result("M83 - Midnight City.ape"),
            result("M83 - Midnight City.aiff"),
        ],
    )

    assert not outcome.matched
    assert outcome.failure_code is MatchFailure.NO_FLAC
    assert "FLAC" in outcome.details
    assert "WAV" in outcome.details


@pytest.mark.parametrize(
    "extension",
    ["flac", "FLAC", "wav", "WAV", "mp3", "MP3", "m4a", "ogg", "opus"],
)
def test_accepts_supported_formats_case_insensitively(
    track: Track, extension: str
) -> None:
    candidate = result(f"M83 - Midnight City.{extension}")

    outcome = MatchEngine(
        allowed_extensions=(f".{extension.casefold()}",)
    ).match(track, [candidate])

    assert outcome.matched
    assert outcome.result is candidate
    assert outcome.score == 100.0


def test_duration_filter_is_inclusive_at_six_seconds(track: Track) -> None:
    boundary = result("M83 - Midnight City.flac", duration=250.0)
    outside = result("M83 - Midnight City.flac", duration=250.01)

    accepted = MatchEngine().match(track, [boundary])
    rejected = MatchEngine().match(track, [outside])

    assert accepted.matched
    assert accepted.score == 85.0
    assert rejected.failure_code is MatchFailure.DURATION_MISMATCH
    assert "closest difference" in rejected.details


def test_missing_peer_duration_is_rejected_as_unverifiable(track: Track) -> None:
    candidate = result("M83 - Midnight City.flac", duration=None)

    outcome = MatchEngine().match(track, [candidate])

    assert not outcome.matched
    assert outcome.failure_code is MatchFailure.DURATION_UNKNOWN
    assert "none reported a duration" in outcome.details


def test_duration_filter_can_be_disabled(track: Track) -> None:
    candidate = result("M83 - Midnight City.flac", duration=None)

    outcome = MatchEngine(duration_tolerance_seconds=None).match(track, [candidate])

    assert outcome.matched
    assert outcome.result is candidate
    assert outcome.score == 100.0


def test_selected_formats_are_applied_strictly(track: Track) -> None:
    flac = result("M83 - Midnight City.flac")
    wav = result("M83 - Midnight City.wav")

    outcome = MatchEngine(allowed_extensions=(".wav",)).match(track, [flac, wav])

    assert outcome.matched
    assert outcome.result is wav


def test_runtime_settings_apply_without_recreating_matcher(track: Track) -> None:
    settings = SimpleNamespace(
        download_formats=(".flac",),
        match_score_threshold=90.0,
        duration_tolerance_enabled=True,
        duration_tolerance_seconds=6.0,
        lossy_bitrate_filter_enabled=True,
        minimum_lossy_bitrate_kbps=256,
    )
    engine = MatchEngine(settings_provider=lambda: settings)
    candidate = result("M83 - Midnight City.flac", duration=None)

    strict = engine.match(track, [candidate])
    settings.duration_tolerance_enabled = False
    relaxed = engine.match(track, [candidate])

    assert strict.failure_code is MatchFailure.DURATION_UNKNOWN
    assert relaxed.matched


def test_lossy_bitrate_filter_rejects_low_and_unknown_values(track: Track) -> None:
    low = result("M83 - Midnight City.mp3", bitrate=192)
    unknown = result("M83 - Midnight City.ogg", bitrate=None)
    engine = MatchEngine(allowed_extensions=(".mp3", ".ogg"))

    low_outcome = engine.match(track, [low])
    unknown_outcome = engine.match(track, [unknown])

    assert low_outcome.failure_code is MatchFailure.BITRATE_TOO_LOW
    assert "192 kbps" in low_outcome.details
    assert unknown_outcome.failure_code is MatchFailure.BITRATE_UNKNOWN


def test_lossy_bitrate_filter_can_be_disabled(track: Track) -> None:
    candidate = result("M83 - Midnight City.mp3", bitrate=None)

    outcome = MatchEngine(
        allowed_extensions=(".mp3",),
        minimum_lossy_bitrate_kbps=None,
    ).match(track, [candidate])

    assert outcome.matched


def test_lossless_formats_ignore_lossy_bitrate_minimum(track: Track) -> None:
    candidate = result("M83 - Midnight City.flac", bitrate=None)

    outcome = MatchEngine(minimum_lossy_bitrate_kbps=1000).match(
        track, [candidate]
    )

    assert outcome.matched


def test_quality_priority_prefers_lossless_then_higher_lossy_bitrate(
    track: Track,
) -> None:
    exact_mp3 = result(
        "M83 - Midnight City.mp3",
        bitrate=320,
        bit_depth=None,
    )
    less_exact_flac = result(
        "M83 - Midnight City Radio Edit.flac",
        bitrate=900,
    )
    mp3_256 = result(
        "M83 - Midnight City.mp3",
        username="mp3-256",
        bitrate=256,
        bit_depth=None,
    )
    mp3_320 = result(
        "M83 - Midnight City.mp3",
        username="mp3-320",
        bitrate=320,
        bit_depth=None,
    )
    engine = MatchEngine(
        score_threshold=70,
        allowed_extensions=(".flac", ".mp3"),
    )

    lossless_outcome = engine.match(track, [exact_mp3, less_exact_flac])
    lossy_outcome = engine.match(track, [mp3_256, mp3_320])

    assert lossless_outcome.result is less_exact_flac
    assert lossy_outcome.result is mp3_320


def test_reports_low_score_with_best_candidate_score(track: Track) -> None:
    candidate = result("Completely Different - Unrelated Song.flac")

    outcome = MatchEngine().match(track, [candidate])

    assert not outcome.matched
    assert outcome.failure_code is MatchFailure.LOW_SCORE
    assert outcome.score < 80
    assert "minimum required score is 80.00" in outcome.details


def test_ranking_uses_slots_then_quality_then_speed_for_equal_scores(
    track: Track,
) -> None:
    no_slot = result(
        "M83 - Midnight City.flac",
        username="no-slot",
        free_slots=False,
        speed=10_000,
        bit_depth=32,
        sample_rate=192_000,
    )
    free_low_quality = result(
        "M83 - Midnight City.flac",
        username="free-low-quality",
        free_slots=True,
        speed=20_000,
        bit_depth=16,
        sample_rate=44_100,
    )
    free_high_quality_slow = result(
        "M83 - Midnight City.flac",
        username="free-high-quality-slow",
        free_slots=True,
        speed=1_000,
        bit_depth=24,
        sample_rate=96_000,
    )
    free_high_quality_fast = result(
        "M83 - Midnight City.flac",
        username="free-high-quality-fast",
        free_slots=True,
        speed=2_000,
        bit_depth=24,
        sample_rate=96_000,
    )

    outcome = MatchEngine().match(
        track,
        [
            no_slot,
            free_low_quality,
            free_high_quality_slow,
            free_high_quality_fast,
        ],
    )

    assert outcome.result is free_high_quality_fast


def test_rejects_matching_files_when_no_uploader_has_a_free_slot(
    track: Track,
) -> None:
    queued = result(
        "M83 - Midnight City.flac",
        username="busy-peer",
        free_slots=False,
        speed=100_000,
    )

    outcome = MatchEngine().match(track, [queued])

    assert not outcome.matched
    assert outcome.failure_code is MatchFailure.QUEUE_FULL
    assert outcome.score == 100.0
    assert "free slot" in outcome.details


def test_available_uploader_wins_even_when_busy_peer_scores_higher(
    track: Track,
) -> None:
    busy_exact = result(
        "M83 - Midnight City.flac",
        username="busy-peer",
        free_slots=False,
    )
    available = result(
        "M83 - Midnight City Radio Edit.flac",
        username="available-peer",
        free_slots=True,
    )

    outcome = MatchEngine(score_threshold=70).match(
        track, [busy_exact, available]
    )

    assert outcome.result is available


def test_ranking_is_deterministic_when_all_numeric_fields_tie(
    track: Track,
) -> None:
    peer_z = result("M83 - Midnight City.flac", username="z-peer")
    peer_a = result("M83 - Midnight City.flac", username="a-peer")
    engine = MatchEngine()

    forward = engine.match(track, [peer_z, peer_a])
    reverse = engine.match(track, [peer_a, peer_z])

    assert forward.result is peer_a
    assert reverse.result is peer_a


class FakeSearchService:
    def __init__(self, responses: dict[str, Sequence[SearchResult]]) -> None:
        self.responses = responses
        self.queries: list[str] = []

    async def search(self, query: str) -> Sequence[SearchResult]:
        self.queries.append(query)
        return self.responses.get(query, ())


async def test_search_uses_primary_query_without_unneeded_fallback(
    track: Track,
) -> None:
    candidate = result(r"Music\M83 - Midnight City.flac")
    service = FakeSearchService({"M83 - Midnight City": [candidate]})

    outcome = await MatchEngine(service).search_and_match(track)

    assert outcome.result is candidate
    assert service.queries == ["M83 - Midnight City"]


async def test_search_uses_title_fallback_when_primary_has_no_results(
    track: Track,
) -> None:
    candidate = result("01 - M83 - Midnight City.flac")
    service = FakeSearchService({"Midnight City": [candidate]})

    outcome = await MatchEngine(service).find_match(track)

    assert outcome.matched
    assert service.queries == ["M83 - Midnight City", "Midnight City"]


async def test_search_without_any_lossless_result_returns_no_flac(
    track: Track,
) -> None:
    service = FakeSearchService({})

    outcome = await MatchEngine(service).search_and_match(track)

    assert outcome.failure_code is MatchFailure.NO_FLAC
    assert service.queries == ["M83 - Midnight City", "Midnight City"]


async def test_search_requires_an_injected_service(track: Track) -> None:
    with pytest.raises(RuntimeError, match="search service"):
        await MatchEngine().search_and_match(track)


@pytest.mark.parametrize("artist", ["10 Years", "21 Savage", "100 gecs", "311"])
def test_numeric_artist_names_are_not_stripped_as_track_numbers(artist: str) -> None:
    track = Track("numeric-artist", "Song Name", (artist,), "Album", 244_000)
    candidate = result(f"{artist} - Song Name.flac")

    outcome = MatchEngine(score_threshold=100).match(track, [candidate])

    assert outcome.result is candidate
    assert outcome.score == 100


@pytest.mark.parametrize("duration", [float("nan"), float("inf"), 0.0, -1.0])
def test_invalid_peer_duration_is_unverifiable(track: Track, duration: float) -> None:
    outcome = MatchEngine().match(
        track, [result("M83 - Midnight City.flac", duration=duration)]
    )

    assert outcome.failure_code is MatchFailure.DURATION_UNKNOWN


@pytest.mark.parametrize("tolerance", [float("nan"), float("inf"), -1.0])
def test_invalid_duration_tolerance_is_rejected(tolerance: float) -> None:
    with pytest.raises(ValueError, match="finite and non-negative"):
        MatchEngine(duration_tolerance_seconds=tolerance)
