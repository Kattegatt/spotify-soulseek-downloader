from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aioslsk.protocol.primitives import Attribute, FileData
from aioslsk.search.model import (
    SearchRequest as NativeSearchRequest,
    SearchResult as NativeSearchResult,
)

from fsd_downloader.config_manager import SOULSEEK_PASSWORD, SOULSEEK_USERNAME
from fsd_downloader.models import SearchResult
from fsd_downloader.soulseek_service import (
    SoulseekConnectionError,
    SoulseekQueueFullError,
    SoulseekService,
    SoulseekTimeoutError,
    SoulseekTransferError,
)


def transfer_state(name: str) -> Any:
    return SimpleNamespace(VALUE=SimpleNamespace(name=name))


class FakeConfig:
    def __init__(
        self,
        download_folder: Path,
        *,
        username: str = "native-user",
        password: str = "native-password",
        timeout: float = 0.1,
        port: int = 2242,
        download_formats: tuple[str, ...] = (".flac", ".wav"),
    ) -> None:
        self.credentials = {
            SOULSEEK_USERNAME: username,
            SOULSEEK_PASSWORD: password,
        }
        self.credential_reads: list[str] = []
        self.settings = SimpleNamespace(
            download_folder=str(download_folder),
            soulseek_listen_port=port,
            search_timeout_seconds=timeout,
            download_formats=download_formats,
        )

    def get_credential(self, name: str) -> str:
        self.credential_reads.append(name)
        return self.credentials[name]


class FakeSearches:
    def __init__(self, request: Any | None = None) -> None:
        self.request = request or SimpleNamespace(results=[])
        self.queries: list[str] = []
        self.removed: list[Any] = []

    async def search(self, query: str) -> Any:
        self.queries.append(query)
        return self.request

    def remove_request(self, request: Any) -> None:
        self.removed.append(request)


class FakeTransfers:
    def __init__(self, transfer: Any | None = None) -> None:
        self.transfer = transfer
        self.requests: list[tuple[str, str]] = []
        self.aborted: list[Any] = []

    async def download(self, username: str, filename: str) -> Any:
        self.requests.append((username, filename))
        if self.transfer is None:
            raise AssertionError("No fake transfer was configured")
        return self.transfer

    async def abort(self, transfer: Any) -> None:
        self.aborted.append(transfer)


class FakeClient:
    def __init__(
        self,
        settings: Any | None = None,
        *,
        searches: Any | None = None,
        transfers: Any | None = None,
    ) -> None:
        if settings is not None:
            self.settings = settings
        self.searches = searches or FakeSearches()
        self.transfers = transfers or FakeTransfers()
        self.start_calls: list[bool] = []
        self.login_calls = 0
        self.stop_calls = 0

    async def start(self, connect: bool = True) -> None:
        self.start_calls.append(connect)

    async def login(self) -> None:
        self.login_calls += 1

    async def stop(self) -> None:
        self.stop_calls += 1


@pytest.mark.asyncio
async def test_connect_builds_current_native_settings_from_dynamic_config(
    tmp_path: Path,
) -> None:
    config = FakeConfig(tmp_path / "downloads", port=3456, timeout=1.2)
    captured: list[Any] = []
    client: FakeClient | None = None

    def factory(settings: Any) -> FakeClient:
        nonlocal client
        captured.append(settings)
        client = FakeClient(settings)
        return client

    service = SoulseekService(config, client_factory=factory)
    await service.connect()

    assert client is not None
    assert service.is_connected
    assert client.start_calls == [True]
    assert client.login_calls == 1
    native = captured[0]
    assert native.credentials.username == "native-user"
    assert native.credentials.password == "native-password"
    assert native.network.listening.port == 3456
    assert native.network.listening.obfuscated_port == 0
    assert native.shares.download == str(
        (tmp_path / "downloads" / ".fsd-incomplete").resolve()
    )
    assert native.shares.scan_on_start is False
    assert native.searches.send.request_timeout == 2
    assert config.credential_reads == [
        SOULSEEK_USERNAME,
        SOULSEEK_PASSWORD,
    ]

    await service.disconnect()
    assert client.stop_calls == 1
    assert not service.is_connected
    assert native.credentials.username == ""
    assert native.credentials.password == ""


@pytest.mark.asyncio
async def test_connect_rejects_missing_credentials_without_starting_client(
    tmp_path: Path,
) -> None:
    config = FakeConfig(tmp_path, username=" ")
    client = FakeClient()
    service = SoulseekService(config, client=client)

    with pytest.raises(SoulseekConnectionError, match="username is not configured"):
        await service.connect()
    assert client.start_calls == []


@pytest.mark.asyncio
async def test_changed_connection_settings_force_fresh_login(tmp_path: Path) -> None:
    config = FakeConfig(tmp_path, username="first-user", password="first-password")
    clients: list[FakeClient] = []

    def factory(settings: Any) -> FakeClient:
        client = FakeClient(settings)
        clients.append(client)
        return client

    service = SoulseekService(config, client_factory=factory)
    await service.connect()
    config.credentials[SOULSEEK_USERNAME] = "second-user"
    config.credentials[SOULSEEK_PASSWORD] = "second-password"
    config.settings.soulseek_listen_port = 3344

    assert await service.test_connection()

    assert len(clients) == 2
    assert clients[0].stop_calls == 1
    assert clients[1].login_calls == 1
    assert clients[1].settings.credentials.username == "second-user"
    assert clients[1].settings.network.listening.port == 3344
    assert service.is_connected


@pytest.mark.asyncio
async def test_partial_start_failure_stops_constructed_client(tmp_path: Path) -> None:
    class FailingStartClient(FakeClient):
        async def start(self, connect: bool = True) -> None:
            self.start_calls.append(connect)
            raise RuntimeError("listener failed after startup began")

    client = FailingStartClient()
    service = SoulseekService(FakeConfig(tmp_path), client=client)

    with pytest.raises(SoulseekConnectionError, match="Unable to connect"):
        await service.connect()

    assert client.stop_calls == 1
    assert not service.is_connected


@pytest.mark.asyncio
async def test_search_flattens_current_aioslsk_peer_batches_and_attributes(
    tmp_path: Path,
) -> None:
    public_file = FileData(
        unknown=1,
        filename=r"Lossless\Artist - Track.flac",
        filesize=123_456,
        extension="flac",
        attributes=[
            Attribute(1, 245),
            Attribute(0, 1411),
            Attribute(4, 96_000),
            Attribute(5, 24),
        ],
    )
    locked_file = FileData(1, r"Locked\secret.flac", 5, "flac", [])
    peer = NativeSearchResult(
        ticket=77,
        username="peer-user",
        has_free_slots=True,
        avg_speed=987_654,
        queue_size=3,
        shared_items=[public_file],
        locked_results=[locked_file],
    )
    request = NativeSearchRequest(ticket=77, query="Artist Track", results=[peer])
    searches = FakeSearches(request)
    client = FakeClient(searches=searches)
    service = SoulseekService(
        FakeConfig(tmp_path),
        client=client,
        poll_interval=0,
        result_quiet_period=0,
    )
    await service.connect()

    results = await service.search("  Artist Track  ")

    assert searches.queries == ["Artist Track"]
    assert searches.removed == [request]
    assert len(results) == 1
    result = results[0]
    assert result.username == "peer-user"
    assert result.filename == r"Lossless\Artist - Track.flac"
    assert result.size == 123_456
    assert result.duration_seconds == 245
    assert result.bitrate == 1411
    assert result.sample_rate == 96_000
    assert result.bit_depth == 24
    assert result.free_upload_slots is True
    assert result.upload_speed == 987_654
    assert result.queue_length == 3
    assert result.token == 77
    assert result.raw["remote_path"] == result.filename
    assert result.raw["aioslsk_result"] is peer
    assert result.raw["aioslsk_file"] is public_file


@pytest.mark.asyncio
async def test_search_start_timeout_is_actionable(tmp_path: Path) -> None:
    class HangingSearches(FakeSearches):
        async def search(self, query: str) -> Any:
            await asyncio.Event().wait()

    client = FakeClient(searches=HangingSearches())
    service = SoulseekService(
        FakeConfig(tmp_path, timeout=0.01), client=client, poll_interval=0.001
    )
    await service.connect()

    with pytest.raises(SoulseekTimeoutError, match="search timed out"):
        await service.search("never replies")


@pytest.mark.asyncio
async def test_lossy_first_reply_does_not_hide_later_lossless_result(
    tmp_path: Path,
) -> None:
    lossy_peer = SimpleNamespace(
        username="quick-peer",
        ticket=1,
        has_free_slots=True,
        avg_speed=10,
        queue_size=0,
        shared_items=[SimpleNamespace(filename="Artist - Track.mp3", filesize=10)],
    )
    lossless_peer = SimpleNamespace(
        username="lossless-peer",
        ticket=1,
        has_free_slots=True,
        avg_speed=20,
        queue_size=0,
        shared_items=[SimpleNamespace(filename="Artist - Track.flac", filesize=20)],
    )
    request = SimpleNamespace(results=[lossy_peer])
    searches = FakeSearches(request)
    service = SoulseekService(
        FakeConfig(tmp_path, timeout=0.05),
        client=FakeClient(searches=searches),
        poll_interval=0.001,
        result_quiet_period=0.002,
    )
    await service.connect()

    async def add_later_reply() -> None:
        await asyncio.sleep(0.006)
        request.results.append(lossless_peer)

    task = asyncio.create_task(add_later_reply())
    results = await service.search("Artist Track")
    await task

    assert any(result.filename.endswith(".flac") for result in results)


def test_search_quiet_window_uses_selected_audio_formats(tmp_path: Path) -> None:
    request = SimpleNamespace(
        results=[
            SimpleNamespace(
                shared_items=[
                    SimpleNamespace(filename="Artist - Track.flac"),
                    SimpleNamespace(filename="Artist - Track.mp3"),
                ]
            )
        ]
    )
    service = SoulseekService(
        FakeConfig(tmp_path, download_formats=(".wav",)),
        client=FakeClient(),
    )

    assert not service._request_has_selected_format(request)
    request.results[0].shared_items.append(
        SimpleNamespace(filename="Artist - Track.wav")
    )
    assert service._request_has_selected_format(request)


@pytest.mark.asyncio
async def test_download_uses_native_remote_path_polls_progress_and_returns_local_path(
    tmp_path: Path,
) -> None:
    output = tmp_path / "download.flac"

    class AdvancingTransfer:
        def __init__(self) -> None:
            self.state = transfer_state("QUEUED")
            self.filesize = 100
            self.bytes_transfered = 0
            self.place_in_queue = 4
            self.local_path: str | None = None

        def get_speed(self) -> float:
            return 50_000 if self.bytes_transfered else 0

    transfer = AdvancingTransfer()

    class AdvancingTransfers(FakeTransfers):
        async def download(self, username: str, filename: str) -> Any:
            value = await super().download(username, filename)
            asyncio.create_task(self.advance())
            return value

        async def advance(self) -> None:
            await asyncio.sleep(0.002)
            transfer.state = transfer_state("DOWNLOADING")
            transfer.place_in_queue = None
            transfer.bytes_transfered = 50
            await asyncio.sleep(0.002)
            output.write_bytes(b"x" * 100)
            transfer.local_path = str(output)
            transfer.bytes_transfered = 100
            transfer.state = transfer_state("COMPLETE")

    transfers = AdvancingTransfers(transfer)
    client = FakeClient(transfers=transfers)
    service = SoulseekService(
        FakeConfig(tmp_path, timeout=0.2), client=client, poll_interval=0.001
    )
    await service.connect()
    updates: list[tuple[int, int, int | None]] = []

    async def progress(percent: int, speed: int, queue: int | None) -> None:
        updates.append((percent, speed, queue))

    result = SearchResult(
        username="peer",
        filename="display-name.flac",
        size=100,
        raw={"remote_path": r"Remote\real-name.flac"},
    )
    path = await service.download(result, progress)

    assert path == output
    assert transfers.requests == [("peer", r"Remote\real-name.flac")]
    assert (0, 0, 4) in updates
    assert any(percent == 50 for percent, _, _ in updates)
    assert updates[-1][0] == 100


@pytest.mark.asyncio
async def test_simultaneous_jobs_for_the_same_remote_file_get_distinct_paths(tmp_path):
    transfer = SimpleNamespace()
    started = asyncio.Event()
    release = asyncio.Event()

    class ReusingTransfers(FakeTransfers):
        async def download(self, username: str, filename: str) -> Any:
            value = await super().download(username, filename)
            value.local_path = str(tmp_path / f"copy-{len(self.requests)}.flac")
            value.state = transfer_state("COMPLETE")
            return value

    async def pause_first(progress, speed, queue):
        started.set()
        await release.wait()

    transfers = ReusingTransfers(transfer)
    service = SoulseekService(FakeConfig(tmp_path), client=FakeClient(transfers=transfers))
    result = SearchResult("peer", "track.flac", 1)
    first = asyncio.create_task(service.download(result, pause_first))
    await asyncio.wait_for(started.wait(), timeout=1)
    second = asyncio.create_task(service.download(result))
    # Allow the other job to reach the native client if the transfer is unguarded.
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    release.set()
    assert await asyncio.gather(first, second) == [
        tmp_path / "copy-1.flac", tmp_path / "copy-2.flac"
    ]


@pytest.mark.asyncio
async def test_native_staging_names_are_unique_before_files_exist(tmp_path):
    settings = SoulseekService._build_native_settings(
        username="test", password="test", listen_port=2242,
        download_path=tmp_path, search_timeout=1,
    )
    client = SoulseekService._create_native_client(settings)
    first = client.shares.calculate_download_path(r"Album A\Track.FLAC")
    second = client.shares.calculate_download_path(r"Album B\Track.FLAC")
    assert first[0] == second[0] == str(tmp_path)
    assert first[1] != second[1]
    assert Path(first[1]).suffix == Path(second[1]).suffix == ".flac"


@pytest.mark.asyncio
async def test_download_reports_queue_timeout_and_aborts_transfer(tmp_path: Path) -> None:
    transfer = SimpleNamespace(
        state=transfer_state("QUEUED"),
        filesize=100,
        bytes_transfered=0,
        place_in_queue=12,
        get_speed=lambda: 0,
    )
    transfers = FakeTransfers(transfer)
    client = FakeClient(transfers=transfers)
    service = SoulseekService(
        FakeConfig(tmp_path, timeout=0.01), client=client, poll_interval=0.001
    )
    await service.connect()
    result = SearchResult(username="busy-peer", filename="song.flac", size=100)

    with pytest.raises(SoulseekQueueFullError, match="queue position 12"):
        await service.download(result)
    assert transfers.aborted == [transfer]


@pytest.mark.asyncio
async def test_download_distinguishes_stall_and_peer_failure(tmp_path: Path) -> None:
    stalled = SimpleNamespace(
        state=transfer_state("DOWNLOADING"),
        filesize=100,
        bytes_transfered=10,
        place_in_queue=None,
        get_speed=lambda: 0,
    )
    stalled_transfers = FakeTransfers(stalled)
    stalled_service = SoulseekService(
        FakeConfig(tmp_path, timeout=0.01),
        client=FakeClient(transfers=stalled_transfers),
        poll_interval=0.001,
    )
    await stalled_service.connect()
    result = SearchResult(username="peer", filename="song.flac", size=100)

    with pytest.raises(SoulseekTimeoutError, match="made no progress"):
        await stalled_service.download(result)
    assert stalled_transfers.aborted == [stalled]

    failed = SimpleNamespace(
        state=transfer_state("FAILED"),
        filesize=100,
        bytes_transfered=0,
        place_in_queue=None,
        fail_reason="File not shared.",
        get_speed=lambda: 0,
    )
    failed_service = SoulseekService(
        FakeConfig(tmp_path),
        client=FakeClient(transfers=FakeTransfers(failed)),
        poll_interval=0,
    )
    await failed_service.connect()
    with pytest.raises(SoulseekTransferError, match="File not shared"):
        await failed_service.download(result)
