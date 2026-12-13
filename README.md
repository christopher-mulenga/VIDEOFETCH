# VideoFetch

VideoFetch is a Python desktop application for downloading YouTube videos and extracting audio. It uses Tkinter for the interface, yt-dlp for media retrieval, and SQLite for local download history and settings.

## Current capabilities

- YouTube watch, Shorts, live and short-link URL validation.
- Video and audio download modes with selectable video quality.
- Background download workers with a concurrency limit in the core manager.
- Queue state, progress reporting and cancellation.
- Local SQLite persistence for download metadata and application settings.

## Requirements

- Python 3.10 or later.
- yt-dlp, installed from requirements.txt.
- FFmpeg recommended for merging separate video/audio streams and audio extraction. It must be available on PATH.
- Tkinter, included with most standard Windows Python installations.

## Setup on Windows

Open PowerShell in the repository folder:

    py -m venv .venv
    .\.venv\Scripts\Activate.ps1
    python -m pip install --upgrade pip
    python -m pip install -r requirements.txt
    python main.py

If activation is blocked, use the environment interpreter directly:

    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
    .\.venv\Scripts\python.exe main.py

## Run tests

    python -m unittest discover -s tests -v
    python -m unittest test_download_manager test_downloader_cancellation -v

Tests use mocks and temporary directories; they do not download real media.

## Data locations

- Database: %APPDATA%\VideoFetch\videofetch.sqlite3
- Default downloads: %USERPROFILE%\Videos\VideoFetch

The database stores metadata and settings. Media files remain in the selected output directory.

## Project layout

    main.py
    requirements.txt
    videofetch/
      config.py
      core/       downloader, manager and format selection
      data/       SQLite persistence
      ui/         Tkinter application and pages
      utils/      URL and input validation
    tests/        database tests

## Legal and platform considerations

Use VideoFetch only for media you own, have permission to download, or are otherwise legally entitled to save. Respect copyright, platform terms and local law. VideoFetch is an independent project and is not affiliated with YouTube.
