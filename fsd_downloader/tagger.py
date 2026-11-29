"""Multi-format audio metadata and Spotify cover-art tagging."""

from __future__ import annotations

import asyncio
import base64
import inspect
from collections.abc import Awaitable, Callable, MutableMapping
from pathlib import Path
from typing import TypeAlias

from .config_manager import SUPPORTED_AUDIO_FORMATS
from .models import Track


MAX_COVER_BYTES = 15 * 1024 * 1024
Cover: TypeAlias = tuple[bytes, str]
CoverFetcher: TypeAlias = Callable[[str], Awaitable[Cover]]


class TaggingError(RuntimeError):
    """Raised when metadata or artwork cannot be applied safely."""


class Tagger:
    """Apply Spotify metadata to every audio format offered in Settings."""

    def __init__(
        self,
        *,
        cover_fetcher: CoverFetcher | None = None,
        request_timeout_seconds: float = 20.0,
        max_cover_bytes: int = MAX_COVER_BYTES,
    ) -> None:
        self._cover_fetcher = cover_fetcher
        self._request_timeout = request_timeout_seconds
        self._max_cover_bytes = max_cover_bytes

    async def tag_file(self, path: str | Path, track: Track) -> Path:
        """Fetch optional artwork and tag ``path`` without blocking the event loop."""

        audio_path = Path(path)
        extension = audio_path.suffix.lower()
        if extension not in SUPPORTED_AUDIO_FORMATS:
            raise TaggingError(f"Unsupported audio format: {extension or 'none'}")
        if not audio_path.is_file():
            raise TaggingError(f"Downloaded file does not exist: {audio_path}")

        cover: Cover | None = None
        if track.cover_url:
            try:
                cover = await self._fetch_cover(track.cover_url)
            except TaggingError:
                raise
            except Exception as exc:
                raise TaggingError(f"Unable to download Spotify cover art: {exc}") from exc

        try:
            handlers = {
                ".flac": self._tag_flac,
                ".wav": self._tag_wav,
                ".mp3": self._tag_mp3,
                ".m4a": self._tag_mp4,
                ".ogg": self._tag_ogg,
                ".opus": self._tag_ogg,
            }
            await asyncio.to_thread(handlers[extension], audio_path, track, cover)
        except TaggingError:
            raise
        except Exception as exc:
            raise TaggingError(f"Unable to tag {audio_path.name}: {exc}") from exc
        return audio_path

    async def _fetch_cover(self, url: str) -> Cover:
        if self._cover_fetcher is not None:
            cover = self._cover_fetcher(url)
            if inspect.isawaitable(cover):
                data, mime = await cover
            else:  # type: ignore[misc] - convenient injected test doubles
                data, mime = cover  # type: ignore[assignment]
            return self._validate_cover(data, mime)

        try:
            import aiohttp
        except ImportError as exc:  # pragma: no cover - packaging/install failure
            raise TaggingError("The aiohttp dependency is not installed.") from exc

        timeout = aiohttp.ClientTimeout(total=self._request_timeout)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, allow_redirects=True) as response:
                    response.raise_for_status()
                    declared_size = response.content_length
                    if declared_size is not None and declared_size > self._max_cover_bytes:
                        raise TaggingError("Spotify cover art exceeds the 15 MB safety limit.")
                    chunks: list[bytes] = []
                    received = 0
                    async for chunk in response.content.iter_chunked(64 * 1024):
                        received += len(chunk)
                        if received > self._max_cover_bytes:
                            raise TaggingError("Spotify cover art exceeds the 15 MB safety limit.")
                        chunks.append(chunk)
                    mime = response.headers.get("Content-Type", "").split(";", 1)[0]
        except TaggingError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise TaggingError(f"Unable to download Spotify cover art: {exc}") from exc

        return self._validate_cover(b"".join(chunks), mime)

    def _validate_cover(self, data: bytes, mime: str) -> Cover:
        if not data:
            raise TaggingError("Spotify returned empty cover art.")
        if len(data) > self._max_cover_bytes:
            raise TaggingError("Spotify cover art exceeds the 15 MB safety limit.")

        normalized_mime = mime.lower().strip()
        if data.startswith(b"\xff\xd8\xff"):
            detected_mime = "image/jpeg"
        elif data.startswith(b"\x89PNG\r\n\x1a\n"):
            detected_mime = "image/png"
        else:
            raise TaggingError("Spotify cover art is not a JPEG or PNG image.")
        if normalized_mime and normalized_mime not in {
            "image/jpeg",
            "image/jpg",
            "image/png",
            "application/octet-stream",
        }:
            raise TaggingError(f"Unexpected cover-art content type: {normalized_mime}")
        return data, detected_mime

    @staticmethod
    def _tag_flac(path: Path, track: Track, cover: Cover | None) -> None:
        try:
            from mutagen.flac import FLAC, Picture
        except ImportError as exc:  # pragma: no cover - packaging/install failure
            raise TaggingError("The mutagen dependency is not installed.") from exc

        audio = FLAC(path)
        if audio.tags is None:
            audio.add_tags()
        assert audio.tags is not None
        Tagger._write_vorbis_tags(audio.tags, track)
        # A Soulseek file may carry unrelated donor artwork. Spotify metadata
        # is authoritative, so absence of Spotify art means no embedded art.
        audio.clear_pictures()
        if cover is not None:
            data, mime = cover
            picture = Picture()
            picture.type = 3  # front cover
            picture.mime = mime
            picture.desc = "Cover"
            picture.data = data
            audio.add_picture(picture)
        audio.save()

    @staticmethod
    def _tag_wav(path: Path, track: Track, cover: Cover | None) -> None:
        try:
            from mutagen.wave import WAVE
        except ImportError as exc:  # pragma: no cover - packaging/install failure
            raise TaggingError("The mutagen dependency is not installed.") from exc

        audio = WAVE(path)
        Tagger._write_id3_tags(audio, track, cover)

    @staticmethod
    def _tag_mp3(path: Path, track: Track, cover: Cover | None) -> None:
        try:
            from mutagen.mp3 import MP3
        except ImportError as exc:  # pragma: no cover - packaging/install failure
            raise TaggingError("The mutagen dependency is not installed.") from exc

        audio = MP3(path)
        Tagger._write_id3_tags(audio, track, cover)

    @staticmethod
    def _write_id3_tags(audio: object, track: Track, cover: Cover | None) -> None:
        try:
            from mutagen.id3 import APIC, TALB, TDRC, TIT2, TPE1, TPE2, TRCK
        except ImportError as exc:  # pragma: no cover - packaging/install failure
            raise TaggingError("The mutagen dependency is not installed.") from exc

        if getattr(audio, "tags", None) is None:
            audio.add_tags()  # type: ignore[attr-defined]
        tags = audio.tags  # type: ignore[attr-defined]
        assert tags is not None

        for frame_id in ("TIT2", "TPE1", "TPE2", "TALB", "TDRC", "TRCK", "APIC"):
            tags.delall(frame_id)

        replacements = {
            "TIT2": TIT2(encoding=3, text=[track.title]),
            "TPE1": TPE1(encoding=3, text=list(track.artists) or [track.artist]),
            "TPE2": TPE2(encoding=3, text=[track.album_artist or track.artist]),
            "TALB": TALB(encoding=3, text=[track.album]),
        }
        if track.release_date:
            replacements["TDRC"] = TDRC(encoding=3, text=[track.release_date])
        if track.track_number is not None:
            replacements["TRCK"] = TRCK(encoding=3, text=[str(track.track_number)])

        for frame in replacements.values():
            tags.add(frame)
        if cover is not None:
            data, mime = cover
            tags.add(
                APIC(
                    encoding=3,
                    mime=mime,
                    type=3,
                    desc="Cover",
                    data=data,
                )
            )
        audio.save()  # type: ignore[attr-defined]

    @staticmethod
    def _tag_mp4(path: Path, track: Track, cover: Cover | None) -> None:
        try:
            from mutagen.mp4 import MP4, MP4Cover
        except ImportError as exc:  # pragma: no cover - packaging/install failure
            raise TaggingError("The mutagen dependency is not installed.") from exc

        audio = MP4(path)
        if audio.tags is None:
            audio.add_tags()
        tags = audio.tags
        assert tags is not None

        for key in ("\xa9nam", "\xa9ART", "aART", "\xa9alb", "\xa9day", "trkn", "covr"):
            tags.pop(key, None)
        tags["\xa9nam"] = [track.title]
        tags["\xa9ART"] = list(track.artists) or [track.artist]
        tags["aART"] = [track.album_artist or track.artist]
        tags["\xa9alb"] = [track.album]
        if track.release_date:
            tags["\xa9day"] = [track.release_date]
        if track.track_number is not None:
            tags["trkn"] = [(track.track_number, 0)]
        if cover is not None:
            data, mime = cover
            image_format = (
                MP4Cover.FORMAT_PNG if mime == "image/png" else MP4Cover.FORMAT_JPEG
            )
            tags["covr"] = [MP4Cover(data, imageformat=image_format)]
        audio.save()

    @staticmethod
    def _tag_ogg(path: Path, track: Track, cover: Cover | None) -> None:
        try:
            from mutagen.flac import Picture
            from mutagen.oggopus import OggOpus
            from mutagen.oggvorbis import OggVorbis
        except ImportError as exc:  # pragma: no cover - packaging/install failure
            raise TaggingError("The mutagen dependency is not installed.") from exc

        audio_type = OggOpus if path.suffix.casefold() == ".opus" else OggVorbis
        audio = audio_type(path)
        if audio.tags is None:
            audio.add_tags()
        assert audio.tags is not None
        Tagger._write_vorbis_tags(audio.tags, track)

        if cover is not None:
            data, mime = cover
            picture = Picture()
            picture.type = 3
            picture.mime = mime
            picture.desc = "Cover"
            picture.data = data
            encoded = base64.b64encode(picture.write()).decode("ascii")
            audio["metadata_block_picture"] = [encoded]
        audio.save()

    @staticmethod
    def _write_vorbis_tags(
        tags: MutableMapping[str, list[str]], track: Track
    ) -> None:
        """Replace shared FLAC/Ogg fields, including legacy donor artwork."""

        for field in (
            "title",
            "artist",
            "album",
            "albumartist",
            "date",
            "year",
            "tracknumber",
            "metadata_block_picture",
            "coverart",
            "coverartmime",
        ):
            if field in tags:
                del tags[field]
        tags["title"] = [track.title]
        tags["artist"] = list(track.artists) or [track.artist]
        tags["album"] = [track.album]
        tags["albumartist"] = [track.album_artist or track.artist]
        if track.release_date:
            tags["date"] = [track.release_date]
        if track.year:
            tags["year"] = [track.year]
        if track.track_number is not None:
            tags["tracknumber"] = [str(track.track_number)]


# Specification terminology alias.
TagEngine = Tagger
