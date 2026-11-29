"""Native asynchronous Soulseek search and download integration.

The adapter intentionally exposes only the small surface the rest of the
application needs.  ``aioslsk`` is imported lazily when a native client is
created, which keeps module import side-effect free and lets unit tests inject
an in-memory client.

Soulseek search replies contain one peer-level result with many files.  The
public :meth:`SoulseekService.search` method flattens those replies into the
application's file-level :class:`~fsd_downloader.models.SearchResult` model.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import math
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TypeAlias
from weakref import WeakValueDictionary

from .config_manager import (
    ConfigManager,
    SOULSEEK_PASSWORD,
    SOULSEEK_USERNAME,
)
from .models import SearchResult


class SoulseekError(RuntimeError):
    """Base class for actionable Soulseek service failures."""


# The longer name is retained as a friendly import for callers that follow the
# naming used by ``SpotifyServiceError``.
SoulseekServiceError = SoulseekError


class SoulseekConnectionError(SoulseekError):
    """Raised when the native client cannot connect or authenticate."""


class SoulseekTimeoutError(SoulseekError):
    """Raised when a network operation or active transfer stops responding."""


class SoulseekTransferError(SoulseekError):
    """Raised when a peer rejects, aborts, or otherwise fails a transfer."""


class SoulseekQueueFullError(SoulseekTransferError):
    """Raised when an uploader leaves a download queued past the limit."""


class _SearchManager(Protocol):
    async def search(self, query: str) -> Any: ...

    def remove_request(self, request: Any) -> None: ...


class _TransferManager(Protocol):
    async def download(self, username: str, filename: str) -> Any: ...

    async def abort(self, transfer: Any) -> None: ...


class _SoulseekClient(Protocol):
    searches: _SearchManager
    transfers: _TransferManager

    async def start(self, connect: bool = True) -> None: ...

    async def login(self) -> Any: ...

    async def stop(self) -> None: ...


ProgressCallback: TypeAlias = Callable[
    [int, int, int | None], Awaitable[None] | None
]
ClientFactory: TypeAlias = Callable[[Any], _SoulseekClient]


@dataclass(frozen=True, slots=True)
class _ConnectionContext:
    username: str
    password: str
    listen_port: int
    download_path: Path
    timeout: float

    @property
    def signature(self) -> tuple[str, bytes, int, str, float]:
        return (
            self.username,
            hashlib.sha256(self.password.encode("utf-8")).digest(),
            self.listen_port,
            str(self.download_path),
            self.timeout,
        )


# Soulseek protocol file-attribute identifiers.  Keeping the wire values here
# also makes flattening tolerant of simple test doubles and older aioslsk
# objects whose mapping keys are plain integers rather than AttributeKey.
_BITRATE_ATTRIBUTE = 0
_DURATION_ATTRIBUTE = 1
_SAMPLE_RATE_ATTRIBUTE = 4
_BIT_DEPTH_ATTRIBUTE = 5


class SoulseekService:
    """Connect to Soulseek using the current native ``aioslsk`` client.

    Credentials and runtime preferences are read from ``ConfigManager`` every
    time a client is started.  They are passed only to an in-memory aioslsk
    ``Settings`` object; this service does not create credential or transfer
    cache files.

    Args:
        config_manager: Source of keychain credentials and non-secret settings.
        client: Optional already-created client, primarily for tests.
        client_factory: Optional replacement for ``SoulSeekClient``.  It is
            called with a fully configured native aioslsk ``Settings`` object.
        poll_interval: Transfer/search polling cadence in seconds.
        result_quiet_period: Stop collecting after this long without a new
        result once at least one file in a selected format has appeared. Replies
        containing only unselected formats continue until the configured timeout.
    """

    def __init__(
        self,
        config_manager: ConfigManager,
        *,
        client: _SoulseekClient | None = None,
        client_factory: ClientFactory | None = None,
        poll_interval: float = 0.25,
        result_quiet_period: float = 3.0,
    ) -> None:
        if client is not None and client_factory is not None:
            raise ValueError("Provide either client or client_factory, not both.")
        if poll_interval < 0:
            raise ValueError("poll_interval cannot be negative.")
        if result_quiet_period < 0:
            raise ValueError("result_quiet_period cannot be negative.")

        self._config = config_manager
        self._injected_client = client
        self._client_factory = client_factory
        self._client: _SoulseekClient | None = None
        self._started = False
        self._logged_in = False
        self._active_connection_signature: (
            tuple[str, bytes, int, str, float] | None
        ) = None
        self._poll_interval = poll_interval
        self._result_quiet_period = result_quiet_period
        self._lifecycle_lock = asyncio.Lock()
        self._transfer_locks: WeakValueDictionary[tuple[str, str], asyncio.Lock] = (
            WeakValueDictionary()
        )

    @property
    def is_connected(self) -> bool:
        """Whether this service has successfully started and logged in."""

        return (
            self._client is not None
            and self._started
            and self._logged_in
            # Native aioslsk clears session after a server disconnect. Simple
            # injected clients can omit this attribute entirely.
            and getattr(self._client, "session", True) is not None
        )

    @property
    def is_authenticated(self) -> bool:
        """Alias used by UI code for consistency with SpotifyService."""

        return self.is_connected

    async def start(self) -> None:
        """Create and start the native client without logging in."""

        async with self._lifecycle_lock:
            await self._start_locked()

    async def login(self) -> None:
        """Authenticate a started client using credentials from the keychain."""

        await self.connect()

    async def connect(self) -> None:
        """Start the client, connect its sockets, and authenticate."""

        async with self._lifecycle_lock:
            context = await self._connection_context()
            await self._connect_locked(context)

    async def _connect_locked(self, context: _ConnectionContext) -> None:
        if (
            self.is_connected
            and self._active_connection_signature == context.signature
        ):
            return
        if self._client is not None and (
            self._active_connection_signature != context.signature
            or self._logged_in
        ):
            await self._stop_locked(suppress_errors=False)
        await self._start_locked(context)
        try:
            await self._login_locked(context)
        except BaseException:
            await self._stop_locked(suppress_errors=True)
            raise

    async def disconnect(self) -> None:
        """Stop all native background tasks and forget in-memory credentials."""

        async with self._lifecycle_lock:
            await self._stop_locked(suppress_errors=False)

    async def test_connection(self) -> bool:
        """Verify the configured account, preserving an existing connection."""

        async with self._lifecycle_lock:
            was_connected = self.is_connected
            await self._connect_locked(await self._connection_context())
            if not was_connected:
                await self._stop_locked(suppress_errors=False)
        return True

    async def search(self, query: str) -> list[SearchResult]:
        """Search the network and return flattened file-level results.

        A network search does not have a protocol-level "finished" response.
        Results are collected until the configured timeout, or until peers have
        replied and no further peer batch arrives during ``result_quiet_period``.
        """

        cleaned_query = query.strip() if isinstance(query, str) else ""
        if not cleaned_query:
            raise SoulseekError("A Soulseek search query is required.")

        if not self.is_connected:
            await self.connect()
        client = self._require_client()
        timeout = self._operation_timeout()
        request: Any | None = None
        try:
            request = await asyncio.wait_for(
                client.searches.search(cleaned_query), timeout=timeout
            )
            await self._collect_search_window(request, timeout)
            return self._flatten_search_request(request)
        except asyncio.CancelledError:
            raise
        except TimeoutError as exc:
            raise SoulseekTimeoutError(
                f'Soulseek search timed out for "{cleaned_query}".'
            ) from exc
        except SoulseekError:
            raise
        except Exception as exc:
            message = _safe_exception_message(exc)
            suffix = f": {message}" if message else ""
            raise SoulseekConnectionError(
                f'Unable to search Soulseek for "{cleaned_query}"{suffix}'
            ) from exc
        finally:
            if request is not None:
                self._remove_search_request(client, request)

    async def download(
        self,
        result: SearchResult,
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        """Download one search result and return its actual local file path.

        Progress callbacks receive ``(percent, bytes_per_second,
        queue_position)`` and may be synchronous or asynchronous.  The queue
        and active-transfer stall timers use the configured search timeout so
        an unresponsive peer cannot occupy a worker indefinitely.
        """

        username = result.username.strip() if isinstance(result.username, str) else ""
        remote_path = self._remote_path(result)
        if not username or not remote_path:
            raise SoulseekTransferError(
                "The Soulseek result is missing an uploader or remote file path."
            )

        # aioslsk returns one mutable Transfer per peer/path. Let the first
        # caller finish polling before a duplicate job requeues the transfer.
        key = (username, remote_path)
        lock = self._transfer_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._transfer_locks[key] = lock
        async with lock:
            return await self._download_one(
                result, username, remote_path, progress_callback
            )

    async def _download_one(
        self,
        result: SearchResult,
        username: str,
        remote_path: str,
        progress_callback: ProgressCallback | None,
    ) -> Path:
        if not self.is_connected:
            await self.connect()
        client = self._require_client()
        timeout = self._operation_timeout()
        transfer: Any | None = None
        try:
            transfer = await asyncio.wait_for(
                client.transfers.download(username, remote_path), timeout=timeout
            )
            return await self._poll_transfer(
                client,
                transfer,
                result,
                progress_callback,
                timeout=timeout,
            )
        except asyncio.CancelledError:
            if transfer is not None:
                await self._abort_transfer_safely(client, transfer)
            raise
        except SoulseekError:
            if transfer is not None:
                await self._abort_transfer_safely(client, transfer)
            raise
        except TimeoutError as exc:
            if transfer is not None:
                await self._abort_transfer_safely(client, transfer)
            raise SoulseekTimeoutError(
                f'Timed out starting download from "{username}".'
            ) from exc
        except Exception as exc:
            if transfer is not None:
                await self._abort_transfer_safely(client, transfer)
            message = _safe_exception_message(exc)
            suffix = f": {message}" if message else ""
            raise SoulseekTransferError(
                f'Unable to download "{remote_path}" from "{username}"{suffix}'
            ) from exc

    async def _start_locked(self, context: _ConnectionContext | None = None) -> None:
        if self._started and self._client is not None:
            return

        context = context or await self._connection_context()
        username = context.username
        password = context.password
        listen_port = context.listen_port
        download_path = context.download_path
        timeout = context.timeout

        # Directory creation is disk I/O; keep it away from the Qt event-loop
        # thread even though it is normally very quick.
        client: _SoulseekClient | None = None
        try:
            await asyncio.to_thread(download_path.mkdir, parents=True, exist_ok=True)
        except OSError as exc:
            raise SoulseekConnectionError(
                f"Unable to create Soulseek download folder {download_path}: {exc}"
            ) from exc

        try:
            if self._injected_client is not None:
                client = self._injected_client
                self._apply_runtime_settings(
                    client,
                    username=username,
                    password=password,
                    listen_port=listen_port,
                    download_path=download_path,
                    search_timeout=timeout,
                )
            else:
                native_settings = self._build_native_settings(
                    username=username,
                    password=password,
                    listen_port=listen_port,
                    download_path=download_path,
                    search_timeout=timeout,
                )
                client = (
                    self._client_factory(native_settings)
                    if self._client_factory is not None
                    else self._create_native_client(native_settings)
                )
            self._client = client
            await asyncio.wait_for(client.start(connect=True), timeout=timeout)
            self._started = True
            self._active_connection_signature = context.signature
        except asyncio.CancelledError:
            await self._cleanup_failed_start(client, timeout)
            self._client = None
            raise
        except TimeoutError as exc:
            await self._cleanup_failed_start(client, timeout)
            self._client = None
            raise SoulseekTimeoutError(
                "Timed out connecting to the Soulseek network."
            ) from exc
        except SoulseekError:
            await self._cleanup_failed_start(client, timeout)
            self._client = None
            raise
        except Exception as exc:
            await self._cleanup_failed_start(client, timeout)
            self._client = None
            message = _safe_exception_message(exc, username, password)
            suffix = f": {message}" if message else ""
            raise SoulseekConnectionError(
                f"Unable to connect to the Soulseek network{suffix}"
            ) from exc

    async def _login_locked(self, context: _ConnectionContext | None = None) -> None:
        if self._logged_in:
            return
        if self._client is None or not self._started:
            raise SoulseekConnectionError("The Soulseek client has not been started.")

        context = context or await self._connection_context()
        username = context.username
        password = context.password
        self._apply_runtime_settings(
            self._client,
            username=username,
            password=password,
            listen_port=context.listen_port,
            download_path=context.download_path,
            search_timeout=context.timeout,
        )
        try:
            await asyncio.wait_for(self._client.login(), timeout=context.timeout)
            self._logged_in = True
            self._active_connection_signature = context.signature
        except asyncio.CancelledError:
            raise
        except TimeoutError as exc:
            raise SoulseekTimeoutError("Soulseek login timed out.") from exc
        except Exception as exc:
            # Authentication errors in aioslsk contain the username.  Do not
            # surface the raw exception and never include either credential.
            raise SoulseekConnectionError(
                "Soulseek login failed. Check the username, password, and network settings."
            ) from exc

    async def _stop_locked(self, *, suppress_errors: bool) -> None:
        client = self._client
        if client is None:
            self._started = False
            self._logged_in = False
            self._active_connection_signature = None
            return

        error: BaseException | None = None
        try:
            if self._started:
                await asyncio.wait_for(client.stop(), timeout=self._operation_timeout())
        except asyncio.CancelledError:
            error = asyncio.CancelledError()
        except BaseException as exc:  # cleanup must still clear references
            error = exc
        finally:
            self._clear_client_credentials(client)
            self._client = None
            self._started = False
            self._logged_in = False
            self._active_connection_signature = None

        if error is not None and not suppress_errors:
            if isinstance(error, asyncio.CancelledError):
                raise error
            if isinstance(error, TimeoutError):
                raise SoulseekTimeoutError("Timed out disconnecting from Soulseek.") from error
            raise SoulseekConnectionError(
                f"Unable to disconnect cleanly from Soulseek: {_safe_exception_message(error)}"
            ) from error

    def _read_credentials(self) -> tuple[str, str]:
        username = self._config.get_credential(SOULSEEK_USERNAME).strip()
        password = self._config.get_credential(SOULSEEK_PASSWORD)
        if not username:
            raise SoulseekConnectionError(
                "Soulseek username is not configured. Add it in Settings first."
            )
        if not password:
            raise SoulseekConnectionError(
                "Soulseek password is not configured. Add it in Settings first."
            )
        return username, password

    def _read_connection_context(self) -> _ConnectionContext:
        username, password = self._read_credentials()
        settings = self._config.settings
        return _ConnectionContext(
            username=username,
            password=password,
            listen_port=int(settings.soulseek_listen_port),
            download_path=(
                Path(settings.download_folder).expanduser().resolve()
                / ".fsd-incomplete"
            ),
            timeout=float(settings.search_timeout_seconds),
        )

    async def _connection_context(self) -> _ConnectionContext:
        # System keychains may block or display an OS prompt. Never perform a
        # credential read on the qasync/Qt event-loop thread.
        return await asyncio.to_thread(self._read_connection_context)

    @classmethod
    async def _cleanup_failed_start(
        cls, client: _SoulseekClient | None, timeout: float
    ) -> None:
        if client is None:
            return
        try:
            await asyncio.wait_for(client.stop(), timeout=timeout)
        except BaseException:
            pass
        cls._clear_client_credentials(client)

    def _operation_timeout(self) -> float:
        timeout = float(self._config.settings.search_timeout_seconds)
        if timeout <= 0:  # AppSettings validation normally prevents this.
            raise SoulseekConnectionError("Soulseek timeout must be greater than zero.")
        return timeout

    def _require_client(self) -> _SoulseekClient:
        if not self.is_connected or self._client is None:
            raise SoulseekConnectionError(
                "Soulseek is not connected. Call connect() before searching or downloading."
            )
        return self._client

    @staticmethod
    def _build_native_settings(
        *,
        username: str,
        password: str,
        listen_port: int,
        download_path: Path,
        search_timeout: float,
    ) -> Any:
        try:
            from aioslsk.settings import (
                CredentialsSettings,
                ListeningSettings,
                NetworkSettings,
                RoomsSettings,
                SearchSendSettings,
                SearchSettings,
                Settings,
                SharesSettings,
                UpnpSettings,
            )
        except ImportError as exc:  # pragma: no cover - packaging failure
            raise SoulseekConnectionError(
                "The aioslsk dependency is not installed."
            ) from exc

        # Port zero asks the OS for an ephemeral obfuscated listener.  The user
        # supplied port remains the clear listener required by Settings.
        network = NetworkSettings(
            listening=ListeningSettings(port=listen_port, obfuscated_port=0),
            upnp=UpnpSettings(enabled=False),
        )
        return Settings(
            credentials=CredentialsSettings(username=username, password=password),
            network=network,
            searches=SearchSettings(
                send=SearchSendSettings(
                    store_results=True,
                    request_timeout=max(1, math.ceil(search_timeout)),
                )
            ),
            shares=SharesSettings(
                download=str(download_path),
                scan_on_start=False,
            ),
            rooms=RoomsSettings(auto_join=False),
        )

    @staticmethod
    def _create_native_client(settings: Any) -> _SoulseekClient:
        try:
            from aioslsk.client import SoulSeekClient
            from aioslsk.naming import NamingStrategy
        except ImportError as exc:  # pragma: no cover - packaging failure
            raise SoulseekConnectionError(
                "The aioslsk dependency is not installed."
            ) from exc

        class StagingName(NamingStrategy):
            def apply(
                self, remote_path: str, local_dir: str, local_filename: str
            ) -> tuple[str, str]:
                extension = Path(remote_path.replace("\\", "/")).suffix.lower()
                return local_dir, f"{uuid.uuid4().hex}{extension}"

        client = SoulSeekClient(settings)
        # Transfers from different peers may choose the same basename before
        # either file is opened. Final user-visible names are assigned later.
        client.shares.naming_strategies = [StagingName()]
        return client

    @staticmethod
    def _apply_runtime_settings(
        client: Any,
        *,
        username: str,
        password: str,
        listen_port: int,
        download_path: Path,
        search_timeout: float,
    ) -> None:
        """Refresh settings on an injected/reused native client when possible."""

        settings = getattr(client, "settings", None)
        if settings is None:
            return
        try:
            settings.credentials.username = username
            settings.credentials.password = password
            settings.network.listening.port = listen_port
            settings.shares.download = str(download_path)
            settings.shares.scan_on_start = False
            settings.searches.send.store_results = True
            settings.searches.send.request_timeout = max(1, math.ceil(search_timeout))
        except (AttributeError, TypeError, ValueError):
            # A lightweight injected client need not expose mutable aioslsk
            # Settings; its lifecycle behavior can still be exercised.
            return

    @staticmethod
    def _clear_client_credentials(client: Any) -> None:
        settings = getattr(client, "settings", None)
        if settings is None:
            return
        try:
            settings.credentials.username = ""
            settings.credentials.password = ""
        except (AttributeError, TypeError, ValueError):
            pass

    async def _collect_search_window(self, request: Any, timeout: float) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        result_count = len(_sequence(getattr(request, "results", ())))
        last_change = loop.time() if result_count else None

        while True:
            now = loop.time()
            if now >= deadline:
                return

            current_count = len(_sequence(getattr(request, "results", ())))
            if current_count != result_count:
                result_count = current_count
                last_change = now if current_count else None
            if (
                self._request_has_selected_format(request)
                and last_change is not None
                and now - last_change >= self._result_quiet_period
            ):
                return

            remaining = deadline - now
            sleep_for = min(
                self._poll_interval if self._poll_interval > 0 else 0,
                remaining,
            )
            await asyncio.sleep(sleep_for)

    def _request_has_selected_format(self, request: Any) -> bool:
        selected_formats = frozenset(
            getattr(self._config.settings, "download_formats", (".flac", ".wav"))
        )
        for peer_result in _sequence(getattr(request, "results", ())):
            for item in _sequence(getattr(peer_result, "shared_items", ())):
                filename = _clean_string(getattr(item, "filename", ""))
                if (
                    Path(filename.replace("\\", "/")).suffix.casefold()
                    in selected_formats
                ):
                    return True
        return False

    @staticmethod
    def _remove_search_request(client: _SoulseekClient, request: Any) -> None:
        try:
            client.searches.remove_request(request)
        except (AttributeError, KeyError, ValueError):
            # The configured aioslsk timer may already have removed it.
            pass

    @classmethod
    def _flatten_search_request(cls, request: Any) -> list[SearchResult]:
        flattened: list[SearchResult] = []
        for peer_result in _sequence(getattr(request, "results", ())):
            username = _clean_string(getattr(peer_result, "username", ""))
            if not username:
                continue
            ticket = getattr(peer_result, "ticket", None)
            has_free_slots = bool(getattr(peer_result, "has_free_slots", False))
            upload_speed = _nonnegative_int(getattr(peer_result, "avg_speed", 0))
            queue_length = _nonnegative_int(getattr(peer_result, "queue_size", 0))

            # Locked results are intentionally omitted: the current account
            # cannot request those files from the peer.
            for item in _sequence(getattr(peer_result, "shared_items", ())):
                filename = _clean_string(getattr(item, "filename", ""))
                if not filename:
                    continue
                attributes = cls._attribute_map(item)
                flattened.append(
                    SearchResult(
                        username=username,
                        filename=filename,
                        size=_nonnegative_int(getattr(item, "filesize", 0)),
                        duration_seconds=_optional_number(
                            cls._attribute(attributes, _DURATION_ATTRIBUTE)
                        ),
                        bitrate=_optional_positive_int(
                            cls._attribute(attributes, _BITRATE_ATTRIBUTE)
                        ),
                        bit_depth=_optional_positive_int(
                            cls._attribute(attributes, _BIT_DEPTH_ATTRIBUTE)
                        ),
                        sample_rate=_optional_positive_int(
                            cls._attribute(attributes, _SAMPLE_RATE_ATTRIBUTE)
                        ),
                        free_upload_slots=has_free_slots,
                        upload_speed=upload_speed,
                        queue_length=queue_length,
                        token=ticket,
                        raw={
                            "remote_path": filename,
                            "aioslsk_result": peer_result,
                            "aioslsk_file": item,
                        },
                    )
                )
        return flattened

    @staticmethod
    def _attribute_map(item: Any) -> Mapping[Any, Any]:
        getter = getattr(item, "get_attribute_map", None)
        if callable(getter):
            try:
                mapping = getter()
                if isinstance(mapping, Mapping):
                    return mapping
            except (TypeError, ValueError):
                pass

        attributes: dict[Any, Any] = {}
        for attribute in _sequence(getattr(item, "attributes", ())):
            key = getattr(attribute, "key", None)
            if key is not None:
                attributes[key] = getattr(attribute, "value", None)
        return attributes

    @staticmethod
    def _attribute(attributes: Mapping[Any, Any], target: int) -> Any:
        if target in attributes:
            return attributes[target]
        for key, value in attributes.items():
            key_value = getattr(key, "value", None)
            if key_value == target:
                return value
        return None

    @staticmethod
    def _remote_path(result: SearchResult) -> str:
        raw = result.raw if isinstance(result.raw, Mapping) else {}
        direct = _clean_string(raw.get("remote_path"))
        if direct:
            return direct
        native_file = raw.get("aioslsk_file")
        native_path = _clean_string(getattr(native_file, "filename", ""))
        return native_path or _clean_string(result.filename)

    async def _poll_transfer(
        self,
        client: _SoulseekClient,
        transfer: Any,
        result: SearchResult,
        callback: ProgressCallback | None,
        *,
        timeout: float,
    ) -> Path:
        loop = asyncio.get_running_loop()
        last_activity = loop.time()
        last_bytes = _nonnegative_int(getattr(transfer, "bytes_transfered", 0))
        last_state = ""
        last_update: tuple[int, int, int | None] | None = None

        while True:
            state = _transfer_state_name(transfer)
            transferred = _nonnegative_int(getattr(transfer, "bytes_transfered", 0))
            total = _nonnegative_int(getattr(transfer, "filesize", 0)) or result.size
            speed = _transfer_speed(transfer)
            queue_position = _optional_nonnegative_int(
                getattr(transfer, "place_in_queue", None)
            )
            progress = _percent(transferred, total)

            update = (progress, speed, queue_position)
            if update != last_update:
                await _notify_progress(callback, *update)
                last_update = update

            now = loop.time()
            if transferred != last_bytes or state != last_state:
                last_bytes = transferred
                last_state = state
                last_activity = now

            if state == "COMPLETE":
                local_path = _clean_string(getattr(transfer, "local_path", ""))
                if not local_path:
                    raise SoulseekTransferError(
                        f'Download from "{result.username}" completed without a local path.'
                    )
                await _notify_progress(callback, 100, speed, None)
                return Path(local_path)

            if state == "FAILED":
                reason = (
                    _clean_string(getattr(transfer, "fail_reason", ""))
                    or "peer rejected the transfer"
                )
                if _looks_like_queue_failure(reason):
                    raise SoulseekQueueFullError(
                        f'Uploader "{result.username}" could not accept the queued file: {reason}'
                    )
                raise SoulseekTransferError(
                    f'Download from "{result.username}" failed: {reason}'
                )

            if state == "ABORTED":
                reason = _clean_string(getattr(transfer, "abort_reason", "")) or "transfer aborted"
                raise SoulseekTransferError(
                    f'Download from "{result.username}" was aborted: {reason}'
                )

            if state == "PAUSED":
                raise SoulseekTransferError(
                    f'Download from "{result.username}" was unexpectedly paused.'
                )

            if now - last_activity >= timeout:
                if state in {"QUEUED", "VIRGIN"}:
                    position = (
                        f" (queue position {queue_position})"
                        if queue_position is not None
                        else ""
                    )
                    raise SoulseekQueueFullError(
                        f'Uploader "{result.username}" remained queued for '
                        f"{timeout:g} seconds{position}."
                    )
                raise SoulseekTimeoutError(
                    f'Download from "{result.username}" made no progress for '
                    f"{timeout:g} seconds."
                )

            await asyncio.sleep(self._poll_interval)

    async def _abort_transfer_safely(self, client: _SoulseekClient, transfer: Any) -> None:
        try:
            await asyncio.wait_for(
                client.transfers.abort(transfer), timeout=self._operation_timeout()
            )
        except BaseException:
            # Preserve the original, actionable error.  The native client's
            # eventual disconnect still cancels any remaining transfer task.
            pass


# Compatibility with projects that capitalize the network name as SoulSeek.
SoulSeekService = SoulseekService


def _sequence(value: Any) -> Sequence[Any]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return value
    return ()


def _clean_string(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _nonnegative_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def _optional_positive_int(value: Any) -> int | None:
    number = _nonnegative_int(value)
    return number if number > 0 else None


def _optional_nonnegative_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return None


def _optional_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _percent(transferred: int, total: int) -> int:
    if total <= 0:
        return 0
    return max(0, min(100, int(transferred * 100 / total)))


def _transfer_state_name(transfer: Any) -> str:
    state = getattr(transfer, "state", None)
    value = getattr(state, "VALUE", state)
    name = getattr(value, "name", value)
    if not isinstance(name, str):
        return "UNKNOWN"
    return name.rsplit(".", 1)[-1].upper()


def _transfer_speed(transfer: Any) -> int:
    getter = getattr(transfer, "get_speed", None)
    try:
        value = getter() if callable(getter) else getattr(transfer, "speed", 0)
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


async def _notify_progress(
    callback: ProgressCallback | None,
    progress: int,
    speed: int,
    queue_position: int | None,
) -> None:
    if callback is None:
        return
    response = callback(progress, speed, queue_position)
    if inspect.isawaitable(response):
        await response


def _looks_like_queue_failure(reason: str) -> bool:
    lowered = reason.casefold()
    return "queue" in lowered or "slot" in lowered


def _safe_exception_message(exc: BaseException, *secrets: str) -> str:
    message = str(exc).strip()
    for secret in secrets:
        if secret:
            message = message.replace(secret, "[redacted]")
    return message
