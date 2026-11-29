from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from fsd_downloader.config_manager import SPOTIFY_CLIENT_ID
from fsd_downloader.spotify_service import (
    REQUIRED_SPOTIFY_SCOPES,
    SpotifyService,
    SpotifyServiceError,
)


class FakeConfig:
    def __init__(
        self,
        client_id: str = "client-from-keyring",
        redirect_uri: str = "http://127.0.0.1:8888/callback",
    ) -> None:
        self.client_id = client_id
        self.settings = SimpleNamespace(spotify_redirect_uri=redirect_uri)
        self.credential_reads: list[str] = []

    def get_credential(self, name: str) -> str:
        self.credential_reads.append(name)
        return self.client_id


class FakeSpotifyClient:
    def __init__(
        self,
        *,
        playlist_pages: list[dict[str, Any]] | None = None,
        track_pages: list[dict[str, Any]] | None = None,
    ) -> None:
        self.profile = {"id": "listener", "display_name": "Test Listener"}
        self.playlist_pages = playlist_pages or [{"items": [], "next": None}]
        self.track_pages = track_pages or [{"items": [], "next": None}]
        self._next_pages: list[dict[str, Any]] = []
        self.current_user_thread: int | None = None
        self.playlist_request: tuple[str, int, int, tuple[str, ...]] | None = None

    def current_user(self) -> dict[str, Any]:
        self.current_user_thread = threading.get_ident()
        return self.profile

    def current_user_playlists(self, *, limit: int, offset: int) -> dict[str, Any]:
        assert (limit, offset) == (50, 0)
        self._next_pages = list(self.playlist_pages[1:])
        return self.playlist_pages[0]

    def playlist_items(
        self,
        playlist_id: str,
        *,
        limit: int,
        offset: int,
        additional_types: tuple[str, ...],
    ) -> dict[str, Any]:
        self.playlist_request = (playlist_id, limit, offset, additional_types)
        self._next_pages = list(self.track_pages[1:])
        return self.track_pages[0]

    def next(self, result: dict[str, Any]) -> dict[str, Any] | None:
        return self._next_pages.pop(0) if self._next_pages else None


def make_service(
    client: FakeSpotifyClient,
    config: FakeConfig | None = None,
) -> tuple[SpotifyService, FakeConfig, dict[str, Any]]:
    resolved_config = config or FakeConfig()
    auth_calls: dict[str, Any] = {}

    def auth_factory(**kwargs: Any) -> object:
        auth_calls.update(kwargs)
        return object()

    service = SpotifyService(
        resolved_config,  # type: ignore[arg-type]
        auth_manager_factory=auth_factory,
        client_factory=lambda **kwargs: client,
    )
    return service, resolved_config, auth_calls


@pytest.mark.asyncio
async def test_login_uses_dynamic_pkce_config_and_runs_off_event_loop_thread() -> None:
    config = FakeConfig(client_id="  dynamic-client-id  ")
    client = FakeSpotifyClient()
    service, _, auth_calls = make_service(client, config)
    event_loop_thread = threading.get_ident()

    profile = await service.login()

    assert profile == client.profile
    assert service.is_authenticated
    assert config.credential_reads == [SPOTIFY_CLIENT_ID]
    assert auth_calls == {
        "client_id": "dynamic-client-id",
        "redirect_uri": "http://127.0.0.1:8888/callback",
        "scope": " ".join(REQUIRED_SPOTIFY_SCOPES),
        "open_browser": True,
    }
    assert client.current_user_thread != event_loop_thread


@pytest.mark.asyncio
async def test_login_rejects_missing_client_id_and_nonlocal_callback() -> None:
    missing_service, _, _ = make_service(FakeSpotifyClient(), FakeConfig(client_id=" "))
    with pytest.raises(SpotifyServiceError, match="Client ID is not configured"):
        await missing_service.login()

    remote_service, _, _ = make_service(
        FakeSpotifyClient(),
        FakeConfig(redirect_uri="https://example.com/callback"),
    )
    with pytest.raises(SpotifyServiceError, match="explicit loopback IP"):
        await remote_service.login()

    localhost_service, _, _ = make_service(
        FakeSpotifyClient(),
        FakeConfig(redirect_uri="http://localhost:8888/callback"),
    )
    with pytest.raises(SpotifyServiceError, match="explicit loopback IP"):
        await localhost_service.login()


@pytest.mark.asyncio
async def test_fsd_playlist_discovery_paginates_filters_and_parses_robustly() -> None:
    pages = [
        {
            "items": [
                {
                    "id": "fsd-1",
                    "name": "  dl - Synthwave  ",
                    "tracks": {"total": 123},
                    "owner": {"display_name": "DJ Test", "id": "owner-id"},
                    "images": [{"url": "https://img.test/fsd-1.jpg"}],
                },
                {"id": "other", "name": "FSD Road Trip", "tracks": {"total": 5}},
                None,
                {"id": None, "name": "dl Missing ID"},
            ],
            "next": "page-2",
        },
        {
            "items": [
                {
                    "id": "fsd-2",
                    "name": "DL2026 Hits",
                    "tracks": {"total": "42"},
                    "owner": {"display_name": "", "id": "fallback-owner"},
                    "images": [{"height": 640}, {"url": "https://img.test/fsd-2.jpg"}],
                },
                {"id": "prefix-only", "name": "aDL Mix", "tracks": {"total": 9}},
            ],
            "next": None,
        },
    ]
    client = FakeSpotifyClient(playlist_pages=pages)
    service, _, _ = make_service(client)
    await service.login()

    playlists = await service.get_fsd_playlists()

    assert [playlist.spotify_id for playlist in playlists] == ["fsd-1", "fsd-2"]
    assert playlists[0].name == "  dl - Synthwave  "
    assert playlists[0].track_count == 123
    assert playlists[0].owner_name == "DJ Test"
    assert playlists[0].image_url == "https://img.test/fsd-1.jpg"
    assert playlists[1].track_count == 42
    assert playlists[1].owner_name == "fallback-owner"
    assert playlists[1].image_url == "https://img.test/fsd-2.jpg"


@pytest.mark.asyncio
async def test_playlist_tracks_paginate_and_extract_full_metadata() -> None:
    pages = [
        {
            "items": [
                {
                    "track": {
                        "id": "track-1",
                        "type": "track",
                        "name": "Song One",
                        "artists": [{"name": "Main Artist"}, {"name": "Guest Artist"}],
                        "duration_ms": 245_321,
                        "track_number": 7,
                        "album": {
                            "name": "Album One",
                            "release_date": "2026-05-04",
                            "artists": [{"name": "Album Artist"}],
                            "images": [{"url": "https://img.test/cover.jpg"}],
                        },
                    }
                },
                {"track": None},
                {"track": {"id": "podcast", "type": "episode", "name": "Episode"}},
            ],
            "next": "tracks-page-2",
        },
        {
            "items": [
                {
                    "track": {
                        "id": None,
                        "uri": "spotify:local:artist:album:title:100",
                        "name": "Local Song",
                        "artists": [{"name": "Local Artist"}, None, {"name": " "}],
                        "duration_ms": "100000",
                        "track_number": "not-a-number",
                        "album": None,
                    }
                },
                {"track": {"id": "untitled", "name": " ", "artists": []}},
                "invalid-item",
            ],
            "next": None,
        },
    ]
    client = FakeSpotifyClient(track_pages=pages)
    service, _, _ = make_service(client)
    await service.login()

    tracks = await service.get_playlist_tracks(" playlist-id ")

    assert client.playlist_request == ("playlist-id", 50, 0, ("track",))
    assert len(tracks) == 2
    first = tracks[0]
    assert first.spotify_id == "track-1"
    assert first.title == "Song One"
    assert first.artists == ("Main Artist", "Guest Artist")
    assert first.artist == "Main Artist"
    assert first.featured_artists == ("Guest Artist",)
    assert first.album == "Album One"
    assert first.duration_ms == 245_321
    assert first.cover_url == "https://img.test/cover.jpg"
    assert first.release_date == "2026-05-04"
    assert first.year == "2026"
    assert first.track_number == 7
    assert first.album_artist == "Album Artist"

    local = tracks[1]
    assert local.spotify_id == "spotify:local:artist:album:title:100"
    assert local.artists == ("Local Artist",)
    assert local.duration_ms == 100_000
    assert local.album == ""
    assert local.cover_url is None
    assert local.track_number is None
    assert local.album_artist == "Local Artist"


@pytest.mark.asyncio
async def test_spotify_2026_playlist_items_schema_is_parsed() -> None:
    playlist_pages = [
        {
            "items": [
                {
                    "id": "fsd-current",
                    "name": "dl Current API",
                    "items": {"total": 2},
                    # Prefer the current field if Spotify temporarily returns
                    # both the new and deprecated summaries.
                    "tracks": {"total": 999},
                    "owner": {"display_name": "Current Listener"},
                }
            ],
            "next": None,
        }
    ]
    track_pages = [
        {
            "items": [
                {
                    "item": {
                        "id": "current-track-1",
                        "type": "track",
                        "name": "Current Song",
                        "artists": [{"name": "Current Artist"}],
                        "duration_ms": 180_000,
                        "album": {
                            "name": "Current Album",
                            "artists": [{"name": "Current Artist"}],
                            "images": [],
                        },
                    }
                },
                {
                    "item": {
                        "id": "episode",
                        "type": "episode",
                        "name": "Not a music track",
                    }
                },
                {"item": None},
            ],
            "next": "current-page-2",
        },
        {
            "items": [
                {
                    "item": {
                        "id": "current-track-2",
                        "type": "track",
                        "name": "Second Current Song",
                        "artists": [{"name": "Second Artist"}],
                        "duration_ms": 200_000,
                        "album": {"name": "Second Album", "artists": [], "images": []},
                    }
                }
            ],
            "next": None,
        },
    ]
    client = FakeSpotifyClient(
        playlist_pages=playlist_pages,
        track_pages=track_pages,
    )
    service, _, _ = make_service(client)
    await service.login()

    playlists = await service.get_fsd_playlists()
    tracks = await service.get_playlist_tracks("fsd-current")

    assert len(playlists) == 1
    assert playlists[0].track_count == 2
    assert client.playlist_request == ("fsd-current", 50, 0, ("track",))
    assert [track.spotify_id for track in tracks] == [
        "current-track-1",
        "current-track-2",
    ]
    assert tracks[0].title == "Current Song"
    assert tracks[0].album == "Current Album"


@pytest.mark.asyncio
async def test_calls_require_login_and_validate_playlist_id() -> None:
    service, _, _ = make_service(FakeSpotifyClient())

    with pytest.raises(SpotifyServiceError, match="not authenticated"):
        await service.get_fsd_playlists()
    with pytest.raises(SpotifyServiceError, match="playlist ID is required"):
        await service.get_playlist_tracks("  ")


@pytest.mark.asyncio
async def test_spotify_api_failures_are_wrapped_with_actionable_context() -> None:
    class FailingClient(FakeSpotifyClient):
        def current_user_playlists(self, *, limit: int, offset: int) -> dict[str, Any]:
            raise TimeoutError("request timed out")

    service, _, _ = make_service(FailingClient())
    await service.login()

    with pytest.raises(SpotifyServiceError, match="Unable to load Spotify playlists") as error:
        await service.get_fsd_playlists()
    assert isinstance(error.value.__cause__, TimeoutError)


def test_logout_forgets_session() -> None:
    client = FakeSpotifyClient()
    service, _, _ = make_service(client)
    asyncio.run(service.login())

    service.logout()

    assert not service.is_authenticated
