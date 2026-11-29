"""Spotify authentication and playlist metadata access.

The public API is asynchronous even though Spotipy is synchronous.  Every
Spotipy operation runs in ``asyncio.to_thread`` so callers can safely use this
service from the Qt event loop (via qasync) without freezing the interface.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any, Protocol
from urllib.parse import urlparse

from .config_manager import ConfigManager, SPOTIFY_CLIENT_ID
from .models import Playlist, Track


REQUIRED_SPOTIFY_SCOPES = ("user-library-read", "playlist-read-private")


class SpotifyServiceError(RuntimeError):
    """Raised when Spotify authentication or API access fails."""


class _SpotifyClient(Protocol):
    def current_user(self) -> Mapping[str, Any]: ...

    def current_user_playlists(self, *, limit: int, offset: int) -> Mapping[str, Any]: ...

    def playlist_items(
        self,
        playlist_id: str,
        *,
        limit: int,
        offset: int,
        additional_types: tuple[str, ...],
    ) -> Mapping[str, Any]: ...

    def next(self, result: Mapping[str, Any]) -> Mapping[str, Any] | None: ...


Factory = Callable[..., Any]


class SpotifyService:
    """Authenticate with Spotify and load matching playlists and their tracks.

    ``auth_manager_factory`` and ``client_factory`` are dependency-injection
    hooks used by the test suite.  Production callers should omit them; the
    Spotipy classes are imported lazily so importing this module remains free
    of browser, network, and filesystem side effects.

    Spotify's PKCE flow deliberately does not use a client secret.  A desktop
    application cannot keep one confidential, and the client ID is always read
    from :class:`ConfigManager` at login time rather than cached in this object.
    """

    def __init__(
        self,
        config_manager: ConfigManager,
        *,
        auth_manager_factory: Factory | None = None,
        client_factory: Factory | None = None,
    ) -> None:
        self._config = config_manager
        self._auth_manager_factory = auth_manager_factory
        self._client_factory = client_factory
        self._client: _SpotifyClient | None = None
        self._auth_manager: Any | None = None
        self._session_generation = 0
        # State queries and logout run on the UI thread, so they must never
        # wait for the lock held by a slow network request.
        self._state_lock = threading.Lock()
        # Spotipy can refresh a token during any API request.  Serializing its
        # use prevents two worker threads from racing to update the token.
        self._client_lock = threading.RLock()

    @property
    def is_authenticated(self) -> bool:
        """Whether a Spotify client completed login successfully."""

        with self._state_lock:
            return self._client is not None

    async def login(self) -> dict[str, Any]:
        """Run Spotify's browser-based PKCE flow and return the user profile.

        Spotipy starts a local HTTP callback listener for the configured
        redirect URI and automatically refreshes expired access tokens.
        """

        with self._state_lock:
            self._session_generation += 1
            generation = self._session_generation

        # A cancelled to_thread call cannot stop its worker. Publish only after
        # the await completes so cancellation can never restore a session.
        auth_manager, client, profile = await asyncio.to_thread(self._login_sync)
        with self._state_lock:
            if generation != self._session_generation:
                raise SpotifyServiceError("Spotify login was superseded or logged out.")
            self._auth_manager = auth_manager
            self._client = client
        return profile

    async def get_fsd_playlists(self) -> list[Playlist]:
        """Return every followed/owned playlist whose trimmed name starts with dl."""

        return await asyncio.to_thread(self._get_fsd_playlists_sync)

    async def get_playlist_tracks(self, playlist_id: str) -> list[Track]:
        """Return all parseable music tracks in ``playlist_id``."""

        if not isinstance(playlist_id, str) or not playlist_id.strip():
            raise SpotifyServiceError("A Spotify playlist ID is required.")
        return await asyncio.to_thread(self._get_playlist_tracks_sync, playlist_id.strip())

    def logout(self) -> None:
        """Forget the in-memory Spotify session."""

        with self._state_lock:
            self._session_generation += 1
            self._client = None
            self._auth_manager = None

    def _login_sync(self) -> tuple[Any, _SpotifyClient, dict[str, Any]]:
        client_id = self._config.get_credential(SPOTIFY_CLIENT_ID).strip()
        if not client_id:
            raise SpotifyServiceError(
                "Spotify Client ID is not configured. Add it in Settings before logging in."
            )

        redirect_uri = _clean_string(self._config.settings.spotify_redirect_uri)
        self._validate_local_redirect_uri(redirect_uri)

        try:
            auth_manager = self._create_auth_manager(client_id, redirect_uri)
            client = self._create_client(auth_manager)
            profile = client.current_user()
            if not isinstance(profile, Mapping):
                raise SpotifyServiceError("Spotify returned an invalid user profile.")
        except SpotifyServiceError:
            raise
        except Exception as exc:
            raise SpotifyServiceError(f"Spotify login failed: {exc}") from exc

        return auth_manager, client, dict(profile)

    def _create_auth_manager(self, client_id: str, redirect_uri: str) -> Any:
        kwargs = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": " ".join(REQUIRED_SPOTIFY_SCOPES),
            "open_browser": True,
        }
        if self._auth_manager_factory is not None:
            return self._auth_manager_factory(**kwargs)

        try:
            from spotipy.cache_handler import CacheHandler
            from spotipy.oauth2 import SpotifyPKCE
        except ImportError as exc:  # pragma: no cover - packaging/install failure
            raise SpotifyServiceError("The spotipy dependency is not installed.") from exc

        config = self._config

        class KeyringCacheHandler(CacheHandler):
            """Persist OAuth tokens in the same OS keychain as credentials."""

            def get_cached_token(self) -> dict[str, Any] | None:
                serialized = config.get_spotify_token_cache(client_id=client_id)
                if not serialized:
                    return None
                try:
                    token = json.loads(serialized)
                except (TypeError, ValueError, json.JSONDecodeError):
                    return None
                return token if isinstance(token, dict) else None

            def save_token_to_cache(self, token_info: dict[str, Any]) -> None:
                config.set_spotify_token_cache(
                    json.dumps(token_info, separators=(",", ":"), sort_keys=True),
                    client_id=client_id,
                )

        # Spotipy's default handler writes a plaintext .cache file.  A custom
        # keyring handler keeps access and refresh tokens encrypted at rest and
        # allows automatic refresh across application launches.
        return SpotifyPKCE(cache_handler=KeyringCacheHandler(), **kwargs)

    def _create_client(self, auth_manager: Any) -> _SpotifyClient:
        if self._client_factory is not None:
            return self._client_factory(auth_manager=auth_manager)
        try:
            import spotipy
        except ImportError as exc:  # pragma: no cover - packaging/install failure
            raise SpotifyServiceError("The spotipy dependency is not installed.") from exc
        return spotipy.Spotify(auth_manager=auth_manager)

    def _get_fsd_playlists_sync(self) -> list[Playlist]:
        with self._client_lock:
            client = self._require_client()
            try:
                first_page = client.current_user_playlists(limit=50, offset=0)
                playlists: list[Playlist] = []
                for raw_playlist in self._iter_page_items(
                    client, first_page, resource_name="playlists"
                ):
                    playlist = self._parse_playlist(raw_playlist)
                    if playlist is not None and playlist.name.strip().lower().startswith("dl"):
                        playlists.append(playlist)
                return playlists
            except SpotifyServiceError:
                raise
            except Exception as exc:
                raise SpotifyServiceError(f"Unable to load Spotify playlists: {exc}") from exc

    def _get_playlist_tracks_sync(self, playlist_id: str) -> list[Track]:
        with self._client_lock:
            client = self._require_client()
            try:
                first_page = client.playlist_items(
                    playlist_id,
                    limit=50,
                    offset=0,
                    additional_types=("track",),
                )
                tracks: list[Track] = []
                for item in self._iter_page_items(client, first_page, resource_name="tracks"):
                    track = self._parse_track_item(item)
                    if track is not None:
                        tracks.append(track)
                return tracks
            except SpotifyServiceError:
                raise
            except Exception as exc:
                raise SpotifyServiceError(
                    f"Unable to load tracks for Spotify playlist {playlist_id}: {exc}"
                ) from exc

    def _require_client(self) -> _SpotifyClient:
        with self._state_lock:
            if self._client is None:
                raise SpotifyServiceError("Spotify is not authenticated. Call login() first.")
            return self._client

    @staticmethod
    def _iter_page_items(
        client: _SpotifyClient,
        first_page: Mapping[str, Any],
        *,
        resource_name: str,
    ) -> Iterator[Any]:
        page: Mapping[str, Any] | None = first_page
        seen_next_urls: set[str] = set()

        while page is not None:
            if not isinstance(page, Mapping):
                raise SpotifyServiceError(
                    f"Spotify returned an invalid {resource_name} response."
                )

            items = page.get("items", [])
            if items is None:
                items = []
            if not isinstance(items, Sequence) or isinstance(items, (str, bytes, bytearray)):
                raise SpotifyServiceError(
                    f"Spotify returned invalid items in the {resource_name} response."
                )
            yield from items

            next_url = page.get("next")
            if not next_url:
                return
            marker = str(next_url)
            if marker in seen_next_urls:
                raise SpotifyServiceError(
                    f"Spotify repeated a {resource_name} pagination URL."
                )
            seen_next_urls.add(marker)
            page = client.next(page)
            if page is None:
                raise SpotifyServiceError(
                    f"Spotify did not return the next {resource_name} page."
                )

    @staticmethod
    def _parse_playlist(raw: Any) -> Playlist | None:
        if not isinstance(raw, Mapping):
            return None
        spotify_id = _clean_string(raw.get("id"))
        name = raw.get("name")
        if not spotify_id or not isinstance(name, str) or not name.strip():
            return None

        # Spotify renamed the playlist summary field from ``tracks`` to
        # ``items`` in February 2026.  Prefer the current schema while keeping
        # the deprecated field as a compatibility fallback for older clients.
        item_summary = raw.get("items")
        if not isinstance(item_summary, Mapping):
            item_summary = raw.get("tracks")
        track_count = (
            _nonnegative_int(item_summary.get("total"))
            if isinstance(item_summary, Mapping)
            else 0
        )
        owner = raw.get("owner")
        owner_name = ""
        if isinstance(owner, Mapping):
            owner_name = _clean_string(owner.get("display_name")) or _clean_string(owner.get("id"))

        return Playlist(
            spotify_id=spotify_id,
            name=name,
            track_count=track_count,
            owner_name=owner_name,
            image_url=_first_image_url(raw.get("images")),
        )

    @staticmethod
    def _parse_track_item(item: Any) -> Track | None:
        if not isinstance(item, Mapping):
            return None
        # The same migration renamed each playlist entry's ``track`` field to
        # ``item``.  Spotipy 2.26+ already uses the new /items endpoint.
        raw_track = item.get("item")
        if not isinstance(raw_track, Mapping):
            raw_track = item.get("track")
        if not isinstance(raw_track, Mapping):
            return None
        # Spotify playlist endpoints can contain podcast episodes.  The app is
        # an audio-track downloader, so explicitly exclude them even if an API
        # response ignores the requested additional_types filter.
        if raw_track.get("type") not in (None, "track"):
            return None

        title = raw_track.get("name")
        if not isinstance(title, str) or not title.strip():
            return None

        raw_artists = raw_track.get("artists")
        artists = _artist_names(raw_artists)

        raw_album = raw_track.get("album")
        album: Mapping[str, Any] = raw_album if isinstance(raw_album, Mapping) else {}
        album_artists = _artist_names(album.get("artists"))

        spotify_id = _clean_string(raw_track.get("id")) or _clean_string(raw_track.get("uri"))
        track_number = _positive_int(raw_track.get("track_number"))

        return Track(
            spotify_id=spotify_id,
            title=title,
            artists=artists,
            album=_clean_string(album.get("name")),
            duration_ms=_nonnegative_int(raw_track.get("duration_ms")),
            cover_url=_first_image_url(album.get("images")),
            release_date=_clean_string(album.get("release_date")),
            track_number=track_number,
            album_artist=album_artists[0] if album_artists else (artists[0] if artists else ""),
        )

    @staticmethod
    def _validate_local_redirect_uri(redirect_uri: str) -> None:
        try:
            parsed = urlparse(redirect_uri)
            port = parsed.port
        except ValueError:
            parsed = None
            port = None
        if parsed is None or (
            parsed.scheme != "http"
            or parsed.hostname != "127.0.0.1"
            or not port
            or not parsed.path
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise SpotifyServiceError(
                "Spotify redirect URI must use the explicit loopback IP 127.0.0.1 "
                "over HTTP with a port and path "
                "(for example, http://127.0.0.1:8888/callback)."
            )


def _clean_string(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _artist_names(value: Any) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return ()
    names: list[str] = []
    for artist in value:
        if not isinstance(artist, Mapping):
            continue
        name = _clean_string(artist.get("name"))
        if name:
            names.append(name)
    return tuple(names)


def _first_image_url(value: Any) -> str | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return None
    for image in value:
        if not isinstance(image, Mapping):
            continue
        url = _clean_string(image.get("url"))
        if url:
            return url
    return None


def _nonnegative_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, parsed)


def _positive_int(value: Any) -> int | None:
    parsed = _nonnegative_int(value)
    return parsed if parsed > 0 else None
