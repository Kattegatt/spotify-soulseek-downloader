"""Persistent application settings with operating-system keychain credentials."""

from __future__ import annotations

import json
import math
import os
import tempfile
import threading
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Protocol


SERVICE_NAME = "fsd-downloader"
SPOTIFY_CLIENT_ID = "spotify_client_id"
SPOTIFY_CLIENT_SECRET = "spotify_client_secret"
SPOTIFY_TOKEN_CACHE = "spotify_oauth_token"
SOULSEEK_USERNAME = "soulseek_username"
SOULSEEK_PASSWORD = "soulseek_password"
LOSSLESS_AUDIO_FORMATS = frozenset({".flac", ".wav"})
LOSSY_AUDIO_FORMATS = frozenset({".m4a", ".mp3", ".ogg", ".opus"})
SUPPORTED_AUDIO_FORMATS = LOSSLESS_AUDIO_FORMATS | LOSSY_AUDIO_FORMATS

SENSITIVE_KEYS = frozenset(
    {
        SPOTIFY_CLIENT_ID,
        SPOTIFY_CLIENT_SECRET,
        SPOTIFY_TOKEN_CACHE,
        SOULSEEK_USERNAME,
        SOULSEEK_PASSWORD,
    }
)


class ConfigError(RuntimeError):
    """Raised when settings or credentials cannot be persisted safely."""


class CredentialStore(Protocol):
    def get_password(self, service_name: str, username: str) -> str | None: ...

    def set_password(self, service_name: str, username: str, password: str) -> None: ...

    def delete_password(self, service_name: str, username: str) -> None: ...


class KeyringCredentialStore:
    """Lazy keyring adapter so importing the config module stays side-effect free."""

    @staticmethod
    def _keyring():
        try:
            import keyring
        except ImportError as exc:  # pragma: no cover - packaging/install failure
            raise ConfigError("The keyring dependency is not installed.") from exc
        return keyring

    def get_password(self, service_name: str, username: str) -> str | None:
        return self._keyring().get_password(service_name, username)

    def set_password(self, service_name: str, username: str, password: str) -> None:
        self._keyring().set_password(service_name, username, password)

    def delete_password(self, service_name: str, username: str) -> None:
        try:
            self._keyring().delete_password(service_name, username)
        except self._keyring().errors.PasswordDeleteError:
            pass


@dataclass(frozen=True, slots=True)
class AppSettings:
    download_folder: str = str(Path.home() / "Music" / "FSD Downloader")
    concurrent_downloads: int = 2
    search_timeout_seconds: float = 30.0
    soulseek_listen_port: int = 2242
    spotify_redirect_uri: str = "http://127.0.0.1:8888/callback"
    download_formats: tuple[str, ...] = (".flac", ".wav", ".mp3")
    match_score_threshold: float = 80.0
    duration_tolerance_enabled: bool = True
    duration_tolerance_seconds: float = 6.0
    lossy_bitrate_filter_enabled: bool = True
    minimum_lossy_bitrate_kbps: int = 256

    def validated(self) -> AppSettings:
        if not isinstance(self.download_folder, (str, os.PathLike)):
            raise ConfigError("Download folder must be a filesystem path.")
        raw_folder = os.fspath(self.download_folder).strip()
        if not raw_folder:
            raise ConfigError("Download folder cannot be empty.")
        folder = str(Path(raw_folder).expanduser())

        concurrent_downloads = _validated_integer(
            self.concurrent_downloads, "Concurrent downloads"
        )
        if not 1 <= concurrent_downloads <= 5:
            raise ConfigError("Concurrent downloads must be between 1 and 5.")

        if isinstance(self.search_timeout_seconds, bool):
            raise ConfigError("Search timeout must be a finite number greater than zero.")
        try:
            search_timeout = float(self.search_timeout_seconds)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ConfigError(
                "Search timeout must be a finite number greater than zero."
            ) from exc
        if not math.isfinite(search_timeout) or search_timeout <= 0:
            raise ConfigError("Search timeout must be greater than zero.")

        download_formats = _validated_download_formats(self.download_formats)

        match_score = _validated_finite_number(
            self.match_score_threshold, "Match score"
        )
        if not 0 <= match_score <= 100:
            raise ConfigError("Match score must be between 0 and 100.")

        if not isinstance(self.duration_tolerance_enabled, bool):
            raise ConfigError("Duration tolerance enabled must be true or false.")
        duration_tolerance = _validated_finite_number(
            self.duration_tolerance_seconds, "Duration tolerance"
        )
        if not 0 <= duration_tolerance <= 300:
            raise ConfigError(
                "Duration tolerance must be between 0 and 300 seconds."
            )

        if not isinstance(self.lossy_bitrate_filter_enabled, bool):
            raise ConfigError("Lossy bitrate filter enabled must be true or false.")
        minimum_lossy_bitrate = _validated_integer(
            self.minimum_lossy_bitrate_kbps, "Minimum lossy bitrate"
        )
        if not 32 <= minimum_lossy_bitrate <= 1000:
            raise ConfigError(
                "Minimum lossy bitrate must be between 32 and 1000 kbps."
            )

        listen_port = _validated_integer(
            self.soulseek_listen_port, "Soulseek listen port"
        )
        if not 1 <= listen_port <= 65535:
            raise ConfigError("Soulseek listen port must be between 1 and 65535.")

        if (
            not isinstance(self.spotify_redirect_uri, str)
            or not self.spotify_redirect_uri.strip()
        ):
            raise ConfigError("Spotify redirect URI cannot be empty.")
        return replace(
            self,
            download_folder=folder,
            concurrent_downloads=concurrent_downloads,
            search_timeout_seconds=search_timeout,
            soulseek_listen_port=listen_port,
            spotify_redirect_uri=self.spotify_redirect_uri.strip(),
            download_formats=download_formats,
            match_score_threshold=match_score,
            duration_tolerance_seconds=duration_tolerance,
            minimum_lossy_bitrate_kbps=minimum_lossy_bitrate,
        )


class ConfigManager:
    """Owns non-sensitive JSON settings and keychain-only credentials.

    A credential store may be injected for tests. No credential value is ever
    included in ``settings.json``.
    """

    def __init__(
        self,
        config_dir: Path | None = None,
        credential_store: CredentialStore | None = None,
    ) -> None:
        self.config_dir = (config_dir or Path.home() / ".fsd_downloader").expanduser()
        self.settings_path = self.config_dir / "settings.json"
        self._credentials = credential_store or KeyringCredentialStore()
        self._lock = threading.RLock()
        self._settings = self._load_settings()

    @property
    def settings(self) -> AppSettings:
        with self._lock:
            return self._settings

    def _load_settings(self) -> AppSettings:
        if not self.settings_path.exists():
            return AppSettings().validated()
        try:
            payload = json.loads(self.settings_path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("root value is not an object")
            allowed = {field.name for field in fields(AppSettings)}
            safe_payload = {key: value for key, value in payload.items() if key in allowed}
            leaked = SENSITIVE_KEYS.intersection(payload)
            if leaked:
                raise ConfigError(
                    "Sensitive values were found in settings.json; remove them and save "
                    "the credentials through the application."
                )
            return AppSettings(**safe_payload).validated()
        except ConfigError:
            raise
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ConfigError(f"Unable to read {self.settings_path}: {exc}") from exc

    def save_settings(self, settings: AppSettings | None = None) -> AppSettings:
        with self._lock:
            candidate = (settings or self._settings).validated()
            self.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                file_descriptor, temporary_name = tempfile.mkstemp(
                    prefix="settings-", suffix=".json.tmp", dir=self.config_dir
                )
                temporary_path = Path(temporary_name)
                with os.fdopen(file_descriptor, "w", encoding="utf-8") as handle:
                    json.dump(asdict(candidate), handle, indent=2, sort_keys=True)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.chmod(temporary_path, 0o600)
                temporary_path.replace(self.settings_path)
            except OSError as exc:
                raise ConfigError(f"Unable to save settings: {exc}") from exc
            finally:
                if "temporary_path" in locals() and temporary_path.exists():
                    temporary_path.unlink()
            self._settings = candidate
            return candidate

    def update_settings(self, **changes: object) -> AppSettings:
        allowed = {field.name for field in fields(AppSettings)}
        unknown = set(changes).difference(allowed)
        if unknown:
            raise ConfigError(f"Unknown setting(s): {', '.join(sorted(unknown))}")
        with self._lock:
            candidate = replace(self._settings, **changes)
            return self.save_settings(candidate)

    def get_credential(self, name: str) -> str:
        self._validate_credential_name(name)
        try:
            with self._lock:
                return self._credentials.get_password(SERVICE_NAME, name) or ""
        except Exception as exc:
            raise ConfigError(f"Unable to read {name} from the system keychain: {exc}") from exc

    def set_credential(self, name: str, value: str) -> None:
        self._validate_credential_name(name)
        try:
            with self._lock:
                if name == SPOTIFY_CLIENT_ID and value != self.get_credential(name):
                    self.set_credential(SPOTIFY_TOKEN_CACHE, "")
                if value:
                    self._credentials.set_password(SERVICE_NAME, name, value)
                else:
                    self._credentials.delete_password(SERVICE_NAME, name)
        except Exception as exc:
            raise ConfigError(f"Unable to save {name} in the system keychain: {exc}") from exc

    def save_credentials(self, **credentials: str) -> None:
        unknown = set(credentials).difference(SENSITIVE_KEYS)
        if unknown:
            raise ConfigError(f"Unknown credential(s): {', '.join(sorted(unknown))}")
        normalized = {
            name: value.strip() if name != SOULSEEK_PASSWORD else value
            for name, value in credentials.items()
        }
        with self._lock:
            for name, value in normalized.items():
                self.set_credential(name, value)

    def get_spotify_token_cache(self, *, client_id: str) -> str:
        with self._lock:
            if client_id != self.get_credential(SPOTIFY_CLIENT_ID).strip():
                return ""
            return self.get_credential(SPOTIFY_TOKEN_CACHE)

    def set_spotify_token_cache(self, value: str, *, client_id: str) -> None:
        with self._lock:
            if client_id == self.get_credential(SPOTIFY_CLIENT_ID).strip():
                self.set_credential(SPOTIFY_TOKEN_CACHE, value)

    @staticmethod
    def _validate_credential_name(name: str) -> None:
        if name not in SENSITIVE_KEYS:
            raise ConfigError(f"Unknown credential: {name}")


def _validated_integer(value: object, label: str) -> int:
    if isinstance(value, bool):
        raise ConfigError(f"{label} must be a whole number.")
    try:
        numeric = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(f"{label} must be a whole number.") from exc
    if not math.isfinite(numeric) or not numeric.is_integer():
        raise ConfigError(f"{label} must be a whole number.")
    return int(numeric)


def _validated_finite_number(value: object, label: str) -> float:
    if isinstance(value, bool):
        raise ConfigError(f"{label} must be a finite number.")
    try:
        numeric = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(f"{label} must be a finite number.") from exc
    if not math.isfinite(numeric):
        raise ConfigError(f"{label} must be a finite number.")
    return numeric


def _validated_download_formats(value: object) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise ConfigError("Download formats must be a list of audio formats.")

    normalized: list[str] = []
    for raw_format in value:
        if not isinstance(raw_format, str) or not raw_format.strip():
            raise ConfigError("Each download format must be a non-empty string.")
        extension = raw_format.strip().casefold()
        if not extension.startswith("."):
            extension = f".{extension}"
        if extension not in SUPPORTED_AUDIO_FORMATS:
            supported = ", ".join(
                item.removeprefix(".").upper()
                for item in sorted(SUPPORTED_AUDIO_FORMATS)
            )
            raise ConfigError(
                f"Unsupported download format: {extension}. Supported formats: {supported}."
            )
        if extension not in normalized:
            normalized.append(extension)

    if not normalized:
        raise ConfigError("Select at least one supported download format.")
    return tuple(normalized)
