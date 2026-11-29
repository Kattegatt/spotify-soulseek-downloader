from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path

from fsd_downloader.config_manager import (
    ConfigError,
    ConfigManager,
    SERVICE_NAME,
    SOULSEEK_PASSWORD,
    SPOTIFY_CLIENT_ID,
    SPOTIFY_TOKEN_CACHE,
)
from fsd_downloader.spotify_service import SpotifyService


class MemoryCredentialStore:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}

    def get_password(self, service_name: str, username: str) -> str | None:
        return self.values.get((service_name, username))

    def set_password(self, service_name: str, username: str, password: str) -> None:
        self.values[(service_name, username)] = password

    def delete_password(self, service_name: str, username: str) -> None:
        self.values.pop((service_name, username), None)


class ConfigManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.config_dir = Path(self.temporary_directory.name)
        self.store = MemoryCredentialStore()
        self.manager = ConfigManager(self.config_dir, self.store)

    def test_settings_round_trip_and_credentials_never_enter_json(self) -> None:
        self.manager.save_credentials(
            spotify_client_id="client-123",
            soulseek_password="not-for-json",
        )
        saved = self.manager.update_settings(
            download_folder=str(self.config_dir / "music"),
            concurrent_downloads=4,
            download_formats=(".flac",),
            match_score_threshold=86,
            duration_tolerance_enabled=False,
            duration_tolerance_seconds=9.5,
            lossy_bitrate_filter_enabled=False,
            minimum_lossy_bitrate_kbps=320,
        )

        payload = json.loads(self.manager.settings_path.read_text(encoding="utf-8"))
        serialized = self.manager.settings_path.read_text(encoding="utf-8")

        self.assertEqual(saved.concurrent_downloads, 4)
        self.assertEqual(saved.download_formats, (".flac",))
        self.assertEqual(payload["download_formats"], [".flac"])
        self.assertEqual(payload["download_folder"], str(self.config_dir / "music"))
        self.assertNotIn("client-123", serialized)
        self.assertNotIn("not-for-json", serialized)
        self.assertEqual(
            self.store.values[(SERVICE_NAME, SPOTIFY_CLIENT_ID)], "client-123"
        )
        self.assertEqual(
            self.store.values[(SERVICE_NAME, SOULSEEK_PASSWORD)], "not-for-json"
        )

        reloaded = ConfigManager(self.config_dir, self.store)
        self.assertEqual(reloaded.settings.concurrent_downloads, 4)
        self.assertEqual(reloaded.settings.download_formats, (".flac",))
        self.assertEqual(reloaded.settings.match_score_threshold, 86.0)
        self.assertFalse(reloaded.settings.duration_tolerance_enabled)
        self.assertEqual(reloaded.settings.duration_tolerance_seconds, 9.5)
        self.assertFalse(reloaded.settings.lossy_bitrate_filter_enabled)
        self.assertEqual(reloaded.settings.minimum_lossy_bitrate_kbps, 320)
        self.assertEqual(reloaded.get_credential(SPOTIFY_CLIENT_ID), "client-123")

    def test_empty_credential_deletes_keychain_item(self) -> None:
        self.manager.set_credential(SPOTIFY_CLIENT_ID, "value")
        self.manager.set_credential(SPOTIFY_CLIENT_ID, "")
        self.assertEqual(self.manager.get_credential(SPOTIFY_CLIENT_ID), "")

    def test_changing_spotify_client_id_invalidates_cached_oauth_token(self) -> None:
        self.manager.save_credentials(spotify_client_id="first-client")
        self.manager.set_credential(SPOTIFY_TOKEN_CACHE, "cached-refresh-token")

        self.manager.save_credentials(spotify_client_id="second-client")

        self.assertEqual(self.manager.get_credential(SPOTIFY_CLIENT_ID), "second-client")
        self.assertEqual(self.manager.get_credential(SPOTIFY_TOKEN_CACHE), "")

    def test_resaving_same_spotify_client_id_preserves_cached_token(self) -> None:
        self.manager.save_credentials(spotify_client_id="same-client")
        self.manager.set_credential(SPOTIFY_TOKEN_CACHE, "cached-refresh-token")

        self.manager.save_credentials(spotify_client_id="same-client")

        self.assertEqual(
            self.manager.get_credential(SPOTIFY_TOKEN_CACHE), "cached-refresh-token"
        )

    def test_spotipy_cache_round_trip_and_late_refresh_after_client_change(self) -> None:
        service = SpotifyService(self.manager)
        redirect = self.manager.settings.spotify_redirect_uri
        self.manager.save_credentials(spotify_client_id="first")
        first = service._create_auth_manager("first", redirect).cache_handler
        first.save_token_to_cache({"refresh_token": "one"})
        self.assertEqual(first.get_cached_token(), {"refresh_token": "one"})

        self.manager.set_credential(SPOTIFY_CLIENT_ID, "second")
        second = service._create_auth_manager("second", redirect).cache_handler
        self.assertIsNone(second.get_cached_token())
        second.save_token_to_cache({"refresh_token": "two"})
        first.save_token_to_cache({"refresh_token": "stale"})
        self.assertIsNone(first.get_cached_token())
        self.assertEqual(second.get_cached_token(), {"refresh_token": "two"})

    def test_rejects_invalid_preferences(self) -> None:
        with self.assertRaisesRegex(ConfigError, "between 1 and 5"):
            self.manager.update_settings(concurrent_downloads=6)
        with self.assertRaisesRegex(ConfigError, "listen port"):
            self.manager.update_settings(soulseek_listen_port=70_000)
        for invalid_concurrency in (2.5, True, float("nan")):
            with self.subTest(concurrent_downloads=invalid_concurrency):
                with self.assertRaisesRegex(ConfigError, "whole number"):
                    self.manager.update_settings(
                        concurrent_downloads=invalid_concurrency
                    )
        for invalid_port in (2242.5, False, float("inf")):
            with self.subTest(soulseek_listen_port=invalid_port):
                with self.assertRaisesRegex(ConfigError, "whole number"):
                    self.manager.update_settings(soulseek_listen_port=invalid_port)
        for invalid_timeout in (float("nan"), float("inf"), True):
            with self.subTest(search_timeout_seconds=invalid_timeout):
                with self.assertRaisesRegex(ConfigError, "Search timeout"):
                    self.manager.update_settings(
                        search_timeout_seconds=invalid_timeout
                    )
        for invalid_formats in ((), (".aac",), "flac"):
            with self.subTest(download_formats=invalid_formats):
                with self.assertRaisesRegex(ConfigError, "format"):
                    self.manager.update_settings(download_formats=invalid_formats)
        for invalid_score in (-1, 101, float("nan"), True):
            with self.subTest(match_score_threshold=invalid_score):
                with self.assertRaisesRegex(ConfigError, "Match score"):
                    self.manager.update_settings(
                        match_score_threshold=invalid_score
                    )
        for invalid_tolerance in (-0.1, 301, float("inf"), True):
            with self.subTest(duration_tolerance_seconds=invalid_tolerance):
                with self.assertRaisesRegex(ConfigError, "Duration tolerance"):
                    self.manager.update_settings(
                        duration_tolerance_seconds=invalid_tolerance
                    )
        with self.assertRaisesRegex(ConfigError, "true or false"):
            self.manager.update_settings(duration_tolerance_enabled=1)
        with self.assertRaisesRegex(ConfigError, "true or false"):
            self.manager.update_settings(lossy_bitrate_filter_enabled=1)
        for invalid_bitrate in (31, 1001, 255.5, True):
            with self.subTest(minimum_lossy_bitrate_kbps=invalid_bitrate):
                with self.assertRaisesRegex(ConfigError, "Minimum lossy bitrate"):
                    self.manager.update_settings(
                        minimum_lossy_bitrate_kbps=invalid_bitrate
                    )

    def test_normalizes_valid_numeric_settings(self) -> None:
        settings = self.manager.update_settings(
            concurrent_downloads="3",
            soulseek_listen_port="3344",
            search_timeout_seconds="12.5",
            download_formats=["FLAC", ".WAV", ".MP3", ".flac"],
            match_score_threshold="82.5",
            duration_tolerance_seconds="4.5",
            minimum_lossy_bitrate_kbps="320",
        )

        self.assertEqual(settings.concurrent_downloads, 3)
        self.assertIsInstance(settings.concurrent_downloads, int)
        self.assertEqual(settings.soulseek_listen_port, 3344)
        self.assertIsInstance(settings.soulseek_listen_port, int)
        self.assertTrue(math.isclose(settings.search_timeout_seconds, 12.5))
        self.assertIsInstance(settings.search_timeout_seconds, float)
        self.assertEqual(settings.download_formats, (".flac", ".wav", ".mp3"))
        self.assertEqual(settings.match_score_threshold, 82.5)
        self.assertEqual(settings.duration_tolerance_seconds, 4.5)
        self.assertEqual(settings.minimum_lossy_bitrate_kbps, 320)

    def test_rejects_plaintext_credential_leak(self) -> None:
        self.manager.settings_path.write_text(
            json.dumps({"spotify_client_id": "leaked"}), encoding="utf-8"
        )
        with self.assertRaisesRegex(ConfigError, "Sensitive values"):
            ConfigManager(self.config_dir, self.store)


if __name__ == "__main__":
    unittest.main()
