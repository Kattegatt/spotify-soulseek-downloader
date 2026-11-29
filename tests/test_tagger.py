from __future__ import annotations

import wave
from pathlib import Path

import pytest
from mutagen.flac import VCFLACDict
from mutagen.wave import WAVE
from mutagen.id3 import APIC, TDRC, TRCK

from fsd_downloader.models import Track
from fsd_downloader.tagger import Tagger, TaggingError


@pytest.fixture
def track() -> Track:
    return Track(
        spotify_id="spotify-1",
        title="Midnight City",
        artists=("M83", "Guest"),
        album="Hurry Up, We're Dreaming",
        duration_ms=244_000,
        cover_url="https://i.scdn.co/image/cover",
        release_date="2011-10-18",
        track_number=2,
        album_artist="M83",
    )


def make_wav(path: Path) -> None:
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(44_100)
        output.writeframes(b"\x00\x00" * 100)


async def test_tags_wav_metadata_and_cover_art(tmp_path: Path, track: Track) -> None:
    path = tmp_path / "download.wav"
    make_wav(path)
    calls: list[str] = []

    async def fetch_cover(url: str) -> tuple[bytes, str]:
        calls.append(url)
        return b"\x89PNG\r\n\x1a\nsmall-test-image", "image/png"

    result = await Tagger(cover_fetcher=fetch_cover).tag_file(path, track)
    audio = WAVE(result)

    assert result == path
    assert calls == [track.cover_url]
    assert str(audio.tags["TIT2"]) == track.title
    assert list(audio.tags["TPE1"].text) == ["M83", "Guest"]
    assert str(audio.tags["TALB"]) == track.album
    assert str(audio.tags["TDRC"]) == track.release_date
    assert str(audio.tags["TRCK"]) == "2"
    assert audio.tags.getall("APIC")[0].mime == "image/png"


async def test_rejects_unsupported_extension(tmp_path: Path, track: Track) -> None:
    path = tmp_path / "track.aac"
    path.write_bytes(b"not audio")

    with pytest.raises(TaggingError, match="Unsupported audio format"):
        await Tagger().tag_file(path, track)


@pytest.mark.parametrize(
    ("extension", "handler_name"),
    [
        (".flac", "_tag_flac"),
        (".wav", "_tag_wav"),
        (".mp3", "_tag_mp3"),
        (".m4a", "_tag_mp4"),
        (".ogg", "_tag_ogg"),
        (".opus", "_tag_ogg"),
    ],
)
async def test_dispatches_every_supported_audio_format(
    tmp_path: Path,
    track: Track,
    monkeypatch: pytest.MonkeyPatch,
    extension: str,
    handler_name: str,
) -> None:
    path = tmp_path / f"track{extension}"
    path.write_bytes(b"audio-placeholder")
    calls: list[tuple[Path, Track, object]] = []

    def handler(audio_path: Path, metadata: Track, cover: object) -> None:
        calls.append((audio_path, metadata, cover))

    async def fetch_cover(_url: str) -> tuple[bytes, str]:
        return b"\x89PNG\r\n\x1a\nsmall-test-image", "image/png"

    monkeypatch.setattr(Tagger, handler_name, staticmethod(handler))

    result = await Tagger(cover_fetcher=fetch_cover).tag_file(path, track)

    assert result == path
    assert calls == [(path, track, (b"\x89PNG\r\n\x1a\nsmall-test-image", "image/png"))]


async def test_rejects_invalid_cover_payload(tmp_path: Path, track: Track) -> None:
    path = tmp_path / "download.wav"
    make_wav(path)

    async def invalid_cover(_url: str) -> tuple[bytes, str]:
        return b"not-an-image", "text/plain"

    with pytest.raises(TaggingError, match="not a JPEG or PNG"):
        await Tagger(cover_fetcher=invalid_cover).tag_file(path, track)


async def test_missing_spotify_optional_metadata_clears_donor_wav_values(
    tmp_path: Path,
) -> None:
    path = tmp_path / "donor.wav"
    make_wav(path)
    donor = WAVE(path)
    donor.add_tags()
    assert donor.tags is not None
    donor.tags.add(TDRC(encoding=3, text=["1999-01-01"]))
    donor.tags.add(TRCK(encoding=3, text=["99"]))
    donor.tags.add(
        APIC(
            encoding=3,
            mime="image/png",
            type=3,
            desc="Wrong cover",
            data=b"\x89PNG\r\n\x1a\nwrong",
        )
    )
    donor.save()
    spotify_track = Track(
        spotify_id="local-track",
        title="Local Track",
        artists=("Artist",),
        album="Playlist Import",
        duration_ms=60_000,
    )

    await Tagger().tag_file(path, spotify_track)

    tagged = WAVE(path)
    assert tagged.tags is not None
    assert tagged.tags.getall("TDRC") == []
    assert tagged.tags.getall("TRCK") == []
    assert tagged.tags.getall("APIC") == []


def test_flac_replaces_owned_tags_and_clears_donor_art(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeFlac:
        def __init__(self) -> None:
            self.tags = VCFLACDict()
            for key, value in {
                "date": ["1999"],
                "year": ["1999"],
                "tracknumber": ["99"],
                "coverart": ["old embedded image"],
                "coverartmime": ["image/jpeg"],
                "metadata_block_picture": ["old embedded picture"],
            }.items():
                self.tags[key] = value
            self.pictures = [object()]
            self.saved = False

        def __contains__(self, key: str) -> bool:
            return key in self.tags

        def __delitem__(self, key: str) -> None:
            del self.tags[key]

        def __setitem__(self, key: str, value: list[str]) -> None:
            self.tags[key] = value

        def clear_pictures(self) -> None:
            self.pictures.clear()

        def add_picture(self, picture: object) -> None:
            self.pictures.append(picture)

        def save(self) -> None:
            self.saved = True

    fake = FakeFlac()
    monkeypatch.setattr("mutagen.flac.FLAC", lambda _path: fake)
    spotify_track = Track(
        spotify_id="local-track",
        title="Local Track",
        artists=("Artist",),
        album="Playlist Import",
        duration_ms=60_000,
    )

    Tagger._tag_flac(Path("ignored.flac"), spotify_track, None)

    assert fake.tags["title"] == ["Local Track"]
    assert fake.tags["artist"] == ["Artist"]
    assert "date" not in fake.tags
    assert "year" not in fake.tags
    assert "tracknumber" not in fake.tags
    assert "coverart" not in fake.tags
    assert "coverartmime" not in fake.tags
    assert "metadata_block_picture" not in fake.tags
    assert fake.pictures == []
    assert fake.saved


def test_mp4_replaces_owned_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeMp4:
        def __init__(self) -> None:
            self.tags = {"\xa9day": ["1999"], "trkn": [(99, 0)], "covr": [b"old"]}
            self.saved = False

        def save(self) -> None:
            self.saved = True

    fake = FakeMp4()
    monkeypatch.setattr("mutagen.mp4.MP4", lambda _path: fake)
    spotify_track = Track(
        spotify_id="m4a-track",
        title="M4A Track",
        artists=("Artist",),
        album="Album",
        duration_ms=60_000,
    )

    Tagger._tag_mp4(Path("ignored.m4a"), spotify_track, None)

    assert fake.tags["\xa9nam"] == ["M4A Track"]
    assert fake.tags["\xa9ART"] == ["Artist"]
    assert "\xa9day" not in fake.tags
    assert "trkn" not in fake.tags
    assert "covr" not in fake.tags
    assert fake.saved


@pytest.mark.parametrize(
    ("extension", "class_path"),
    [(".ogg", "mutagen.oggvorbis.OggVorbis"), (".opus", "mutagen.oggopus.OggOpus")],
)
def test_ogg_and_opus_replace_owned_metadata(
    monkeypatch: pytest.MonkeyPatch,
    extension: str,
    class_path: str,
) -> None:
    class FakeOgg:
        def __init__(self) -> None:
            self.tags = {"date": ["1999"], "metadata_block_picture": ["old"]}
            self.saved = False

        def __contains__(self, key: str) -> bool:
            return key in self.tags

        def __delitem__(self, key: str) -> None:
            del self.tags[key]

        def __setitem__(self, key: str, value: list[str]) -> None:
            self.tags[key] = value

        def save(self) -> None:
            self.saved = True

    fake = FakeOgg()
    monkeypatch.setattr(class_path, lambda _path: fake)
    spotify_track = Track(
        spotify_id="ogg-track",
        title="Ogg Track",
        artists=("Artist",),
        album="Album",
        duration_ms=60_000,
    )

    Tagger._tag_ogg(Path(f"ignored{extension}"), spotify_track, None)

    assert fake.tags["title"] == ["Ogg Track"]
    assert fake.tags["artist"] == ["Artist"]
    assert "date" not in fake.tags
    assert "metadata_block_picture" not in fake.tags
    assert fake.saved
