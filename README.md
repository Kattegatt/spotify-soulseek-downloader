# FSD Downloader

FSD Downloader is a desktop app that reads your Spotify playlists, searches
Soulseek for matching audio files, and tags completed downloads with Spotify
metadata. The app shows playlists whose names start with `dl`, such as
`dl - Synthwave` or `DL Jazz`. The prefix is case-insensitive and leading
spaces are ignored.

## Install and launch

You need Git, Python 3.11 or later, a Spotify account with access to a Spotify
Developer app, and a Soulseek account.

Clone the repository:

```sh
git clone https://github.com/Kattegatt/spotify-soulseek-downloader.git
cd spotify-soulseek-downloader
```

On macOS or Linux:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/fsd-downloader
```

On Windows (PowerShell):

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\fsd-downloader.exe
```

For subsequent launches, run the last command for your platform from the
repository directory.

## Configure Spotify and Soulseek

1. In the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard),
   create or open an app with Web API access. In the app settings, add
   `http://127.0.0.1:8888/callback` as a Redirect URI and save it. If FSD
   Downloader displays a different URI in **Settings**, use that exact value.
2. Copy the Spotify app's **Client ID** into FSD Downloader's **Settings**.
   Leave **Client Secret** blank. The app authenticates using PKCE.
3. Enter your Soulseek username and password, select a download folder, and
   click **Save Settings**.
4. Click **Login to Spotify** and complete authorization in your browser.
   Click **Test Connection** to verify your Soulseek credentials.

For an app in Spotify Development Mode, the app owner needs Premium and other
listeners must be added to the app's user list before they can use it.
See [Spotify quota modes](https://developer.spotify.com/documentation/web-api/concepts/quota-modes).

Credentials are stored in the system keyring. Local preferences are stored in
`~/.fsd_downloader/settings.json`.

## Download tracks

1. In Spotify, create or rename a playlist so its name starts with `dl`.
2. In FSD Downloader, click **Refresh** and select the playlist.
3. Check the tracks you want and click **Download Checked**, or click
   **Download All** to queue the entire playlist.
4. Follow progress in the download queue. Files are saved in a subfolder named
   after the playlist inside your configured download folder.

## Run tests

From the repository directory with the virtual environment active:

```sh
python -m pip install -e '.[dev]'
python -m pytest
```
