**Document Version:** 1.0.0
**Target Environment:** Cross-Platform Desktop (Windows / macOS / Linux)
**Primary Stack Recommendation:** Python 3.11+ (PyQt6 / PySide6, Spotipy, Mutagen, RapidFuzz, Asyncio) or Node.js/Electron.

---

## 1. Executive Summary & Objectives

**FSD Downloader** is a minimalist desktop utility that bridges a user's Spotify library with quality-ranked audio files available on the Soulseek peer-to-peer network.

### Core Value Proposition:

- **Automated Curation:** Scans user's Spotify account for playlists titled with the prefix **`dl`** (e.g., `dl - Synthwave`, `dl 2026 Hits`).
- **Configurable Audio Quality:** Supports `.flac`, `.wav`, `.mp3`, `.m4a`, `.ogg`, and `.opus`, prioritizing lossless and higher-quality candidates.
- **Full Metadata & Tagging:** Automatically injects metadata (Artist, Title, Album, Release Year, Track Number) and high-resolution cover art fetched from Spotify into supported downloaded audio files.
- **Non-Developer Friendly:** GUI for configuring credentials without touching configuration files or code.
- **Granular Error Diagnostics:** Precise failure status for tracks that cannot be downloaded (e.g., _No selected format_, _Bitrate too low_, _Uploader queued_, _Network timeout_).

---

## 2. System Architecture & Components

The application follows a modular, event-driven desktop architecture:

```
+-----------------------------------------------------------------------+
|                             GUI Layer                                 |
|               (PyQt6 / PySide6 or Electron/React)                    |
|  +-----------------------+  +--------------------------------------+  |
|  | Settings / Auth Panel |  | Tracklist Dashboard & Progress Bar   |  |
|  +-----------------------+  +--------------------------------------+  |
+-----------------------------------^-----------------------------------+
                                    | Signals / State Updates
+-----------------------------------|-----------------------------------+
|                            Core Engine                                |
|                                                                       |
|  +---------------------+   +---------------------+   +-------------+  |
|  |    SpotifyClient    |   |    MatchEngine      |   | TagEngine   |  |
|  |  (OAuth2 / Spotipy) |   |    (RapidFuzz)      |   |  (Mutagen)  |  |
|  +----------+----------+   +----------+----------+   +------+------+  |
|             |                         |                     |         |
|             v                         v                     v         |
|  +-----------------------------------------------------------------+  |
|  |                      DownloadManager Engine                     |  |
|  |             (Asyncio Queue, Retry Logic, Throttle)              |  |
|  +------------------------------------+----------------------------+  |
+---------------------------------------|-------------------------------+
                                        v Socket Protocols / REST
+-----------------------------------------------------------------------+
|                     Soulseek Peer-to-Peer Network                     |
|           (Native Protocol Implementation or Headless slskd)          |
+-----------------------------------------------------------------------+
```

---

## 3. Module Specifications

### 3.1 Settings & Authentication Module (`ConfigManager`)

- **Spotify Auth:**
  - Uses OAuth2 PKCE or Authorization Code Flow with local listener (`http://localhost:8888/callback`).
  - Requires `user-library-read` and `playlist-read-private` scopes.
  - Inputs: `Spotify Client ID`, `Spotify Client Secret`.
- **Soulseek Auth:**
  - Inputs: `Soulseek Username`, `Soulseek Password`, `Listen Port` (default: 2242).
- **Storage & Security:**
  - System Keychain (`keyring` in Python or `keytar` in Electron) for credentials.
  - Local JSON (`~/.fsd_downloader/settings.json`) for non-sensitive preferences (Download path, concurrent downloads limit, search timeout).

### 3.2 Spotify Integration Module (`SpotifyService`)

- **Playlist Discovery:**
  - Queries all user-owned and followed playlists via `/v1/me/playlists`.
  - Filters playlists where `title.strip().lower().startswith("dl")`.
- **Track Parsing:**
  - Extracts: Track Name, Primary Artist, Featured Artists, Album Name, Release Date, Duration (ms), Album Art URL.
  - Handles pagination for playlists exceeding 100 tracks.

### 3.3 Search & Fuzzy Matching Engine (`MatchEngine`)

- **Search Query Builder:**
  - Primary Query: `{Artist} - {Title}`
  - Fallback Query (if 0 results): `{Title}`
- **Format & Quality Filtering:**
  - **Configurable Format Whitelist:** `.flac`, `.wav`, `.mp3`, `.m4a`, `.ogg`, `.opus`; at least one format must remain selected.
  - **Lossy Bitrate Filter:** Optional minimum bitrate for `.mp3`, `.m4a`, `.ogg`, and `.opus`; lossless formats bypass this filter.
  - **Bit Depth / Sample Rate:** Prefer 24-bit/96kHz or 16-bit/44.1kHz.
- **Fuzzy Matching Algorithm:**
  1. **Filename Score:** Compare `{Artist} - {Title}` with candidate filename using Levenshtein ratio (`rapidfuzz.fuzz.token_sort_ratio`). Target $\ge 80\%$.
  2. **Duration Tolerance:** Compare Spotify duration vs. Soulseek file duration. Acceptable variance: $\pm 6$ seconds.
  3. **Ranking Formula:**
     $$ ext{Score} = (0.50 imes ext{ArtistScore}) + (0.35 imes ext{TitleScore}) + (0.15 imes ext{DurationScore})$$
  4. Among passing candidates, prioritize lossless format, then stronger audio properties or lossy bitrate, then match score and peer speed.

### 3.4 Download Manager (`DownloadManager`)

- Concurrency: Configurable worker threads/tasks (Default: 2 simultaneous downloads).
- State Transitions:
  `IDLE` $
ightarrow$ `QUEUED` $
ightarrow$ `SEARCHING` $
ightarrow$ `DOWNLOADING` $
ightarrow$ `TAGGING` $
ightarrow$ `COMPLETED` / `FAILED`.
- Automatic retry mechanism (max 3 retries per track on connection drop).

### 3.5 Tagging & Organization Engine (`TagEngine`)

- Post-download processing using `mutagen`.
- Embeds:
  - **Title, Artist, Album, Album Artist, Year, Track Number**.
  - **Cover Art:** Downloads Spotify album art and embeds it using the native metadata mechanism for each supported format.
- Output file renaming pattern:
  `{DownloadFolder}/{PlaylistName}/{Artist} - {Title}.{SelectedExtension}`

---

## 4. UI / UX Design Specification

### 4.1 Navigation Structure

1. **Tabs Header:** `[Dashboard]` | `[Playlists]` | `[Settings]` | `[Logs]`
2. **Settings Screen:**
   - Spotify Client ID & Secret input fields + "Login to Spotify" status button.
   - Soulseek Username & Password fields + "Test Soulseek Connection" button.
   - Output Directory Picker.
   - Maximum Parallel Downloads (Slider: 1 - 5).
3. **Playlists Screen:**
   - Left Pane: Filtered `FSD` Playlists (displays total tracks count, refresh button).
   - Center Table:
     - Columns: `[ ]` (Checkbox), `Title`, `Artist`, `Album`, `Duration`, `Status`, `Speed`, `Progress`, `Details / Reason`.
   - Bottom Bar:
     - "Select All", "Deselect All", "Download Selected", "Download All".

### 4.2 Track Status & Error Messages

| Status Badge           | Color  | Description / Cause                       |
| ---------------------- | ------ | ----------------------------------------- |
| **Pending**            | Gray   | Waiting in download queue                 |
| **Searching**          | Yellow | Querying Soulseek for selected formats    |
| **Downloading**        | Blue   | Receiving file chunks (shows speed & %)   |
| **Tagging**            | Purple | Injecting Spotify metadata & cover art    |
| **Completed**          | Green  | Successfully saved and tagged             |
| **Failed: No Match**   | Red    | No eligible selected-format match found   |
| **Failed: Queue Full** | Red    | Soulseek peer queued request indefinitely |
| **Failed: Timeout**    | Red    | Peer disconnected during transfer         |

---

## 5. Technical Requirements & Security

1. **Python Dependencies:**
   - `PyQt6` / `PySide6` (GUI)
   - `spotipy` (Spotify API)
   - `rapidfuzz` (Fuzzy matching)
   - `mutagen` (Audio metadata tagging)
   - `requests` / `aiohttp` (HTTP & image downloads)
   - `keyring` (Secure credential storage)
   - `pysoulseek` or `slskd-api` (Soulseek client interaction)
2. **Error Resilience:**
   - App must NOT crash if Spotify token expires during a batch download (auto-refresh token).
   - App must gracefully log socket errors from individual Soulseek peers without stopping the remaining queue.

---

## 6. Acceptance Criteria

- [ ] User can launch the app, enter Spotify & Soulseek credentials, and save them.
- [ ] Clicking "Refresh Playlists" loads ONLY playlists with "dl" prefix from user's Spotify account.
- [ ] Clicking on a matching Spotify playlist displays all its tracks with correct artist, title, and duration.
- [ ] Downloading a track searches Soulseek, picks a `.flac`/`.wav` file matching criteria, downloads it, and tags it with Spotify metadata + cover art.
- [ ] If a track is not available in FLAC format on Soulseek, the status clearly updates to `Failed: Track not found in FLAC format`.
- [ ] Standard non-technical users can perform all operations entirely through the GUI.
