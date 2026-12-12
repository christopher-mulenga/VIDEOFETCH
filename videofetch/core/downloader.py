
"""
Download engine for VideoFetch.

This module wraps the ``yt-dlp`` Python library to download videos and
extract audio. It is deliberately free of any GUI, database or download
manager concerns, and performs no work at import time.

Public API:
    DownloadError             -- base exception for download failures.
    InvalidDownloadURLError   -- raised when the supplied URL is rejected.
    DownloadCancelledError    -- raised when a download is cancelled.
    ProgressInfo              -- dataclass describing download progress.
    DownloadResult            -- dataclass describing a successful download.
    DownloadEngine            -- main engine class.

The engine is designed to be driven from a background thread: ``download``
blocks until the download finishes, fails or is cancelled, while
``cancel`` may be called from any thread.
"""

from __future__ import annotations

import math
import os
import threading
from dataclasses import dataclass
from typing import Any, Callable, Mapping

import yt_dlp

from videofetch.core.formats import build_format_selector
from videofetch.utils.validators import normalize_url, validate_url

# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class DownloadError(Exception):
    """Base exception for all download-engine failures."""


class InvalidDownloadURLError(DownloadError):
    """Raised when the supplied URL fails validation or normalisation."""


class DownloadCancelledError(DownloadError):
    """Raised when a download is cancelled by the caller."""


# ---------------------------------------------------------------------------
# Data containers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProgressInfo:
    """
    Snapshot of download progress.

    Progress events may describe an individual stream when yt-dlp downloads
    separate video and audio streams, so percentages can restart or jump
    between streams. Consumers should treat progress as indicative rather
    than monotonic across the whole download.

    Attributes:
        status: yt-dlp progress status (e.g. ``"downloading"``).
        percent: Completion percentage in the range 0-100, or None.
        downloaded_bytes: Bytes downloaded so far, or None.
        total_bytes: Total bytes if known, or None.
        speed: Bytes per second, or None.
        eta: Estimated seconds remaining, or None.
    """

    status: str
    percent: float | None
    downloaded_bytes: int | None
    total_bytes: int | None
    speed: float | None
    eta: int | None


@dataclass(frozen=True)
class DownloadResult:
    """
    Outcome of a successful download.

    Attributes:
        filepath: Absolute path to the final output file.
        title: The media title, if known.
        url: The normalised source URL.
    """

    filepath: str
    title: str | None
    url: str


# ---------------------------------------------------------------------------
# Callback type aliases
# ---------------------------------------------------------------------------

ProgressCallback = Callable[[ProgressInfo], None]
"""Called periodically with progress snapshots."""

CompletionCallback = Callable[[DownloadResult], None]
"""Called once on successful completion."""


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _safe_call(callback: Callable[..., Any] | None, *args: Any) -> None:
    """
    Invoke *callback* with *args*, swallowing any exception it raises.

    This guarantees that a faulty caller callback can never crash the
    download engine or leave a download in an inconsistent state.
    """
    if callback is None:
        return
    try:
        callback(*args)
    except Exception:  # noqa: BLE001 - deliberately broad: isolate caller
        pass


def _coerce_int(value: Any) -> int | None:
    """Return *value* as int when safely possible, otherwise None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _coerce_float(value: Any) -> float | None:
    """
    Return *value* as a finite float when safely possible, otherwise None.

    Booleans are rejected. Non-finite values (NaN, positive infinity,
    negative infinity) are rejected via ``math.isfinite``.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            result = float(value)
        except (OverflowError, ValueError):
            return None
        if not math.isfinite(result):
            return None
        return result
    return None


def _build_progress_info(data: Mapping[str, Any]) -> ProgressInfo:
    """Translate a raw yt-dlp progress hook mapping into a ProgressInfo."""
    downloaded = _coerce_int(data.get("downloaded_bytes"))
    total = _coerce_int(data.get("total_bytes"))
    if total is None:
        total = _coerce_int(data.get("total_bytes_estimate"))

    percent: float | None = None
    if downloaded is not None and total is not None and total > 0:
        percent = max(0.0, min(100.0, (downloaded / total) * 100.0))

    return ProgressInfo(
        status=str(data.get("status", "")),
        percent=percent,
        downloaded_bytes=downloaded,
        total_bytes=total,
        speed=_coerce_float(data.get("speed")),
        eta=_coerce_int(data.get("eta")),
    )


def _existing_file(path: str, output_dir: str) -> str | None:
    """
    Resolve *path* to an absolute existing file path, or return None.

    Handles:
      - Absolute paths (used as-is).
      - Bare filenames relative to *output_dir*.
      - Relative paths that already include *output_dir* as a prefix.
      - Paths relative to the process working directory.

    The output directory is never duplicated: if a relative path already
    points inside *output_dir*, it is not joined again. The resolved path
    is returned only if it exists and is a regular file.
    """
    if not path:
        return None

    if os.path.isabs(path):
        absolute = os.path.normpath(path)
        return absolute if os.path.isfile(absolute) else None

    normalized_output = os.path.normpath(output_dir)
    normalized_path = os.path.normpath(path)

    # Candidate 1: path already includes the output directory prefix.
    # This avoids "downloads/downloads/file.ext" duplication.
    if normalized_path.startswith(normalized_output + os.sep) or (
        normalized_path == normalized_output
    ):
        candidate = os.path.abspath(normalized_path)
        if os.path.isfile(candidate):
            return candidate

    # Candidate 2: bare filename / subpath relative to output_dir.
    candidate = os.path.abspath(os.path.join(output_dir, normalized_path))
    if os.path.isfile(candidate):
        return candidate

    # Candidate 3: path relative to the process working directory.
    candidate = os.path.abspath(normalized_path)
    if os.path.isfile(candidate):
        return candidate

    return None


def _final_audio_filepath(info: Mapping[str, Any], output_dir: str) -> str | None:
    """
    Resolve the final extracted audio filepath from yt-dlp metadata.

    Only post-processing results from yt-dlp are trusted. The original
    downloaded media file (``_filename``) is never used, because FFmpeg
    typically changes the extension during audio extraction.

    Sources, in order of reliability:
      1. ``requested_downloads[*].filepath`` — post-processed outputs.
      2. Top-level ``filepath`` — present only when yt-dlp confirms the
         final path after post-processing.

    Returns:
        The absolute path to the final audio file, or None if it cannot be
        reliably established.
    """
    requested = info.get("requested_downloads")
    if isinstance(requested, list):
        for entry in requested:
            if isinstance(entry, Mapping):
                candidate = entry.get("filepath")
                if isinstance(candidate, str):
                    resolved = _existing_file(candidate, output_dir)
                    if resolved:
                        return resolved

    candidate = info.get("filepath")
    if isinstance(candidate, str):
        resolved = _existing_file(candidate, output_dir)
        if resolved:
            return resolved

    return None


def _final_video_filepath(
    info: Mapping[str, Any],
    output_dir: str,
    pre_postprocess: str | None,
) -> str | None:
    """
    Resolve the final video filepath from yt-dlp metadata.

    Sources, in order:
      1. ``requested_downloads[*].filepath``.
      2. Top-level ``filepath``.
      3. ``_filename``.
      4. Pre-postprocess path if it still exists on disk.
    """
    requested = info.get("requested_downloads")
    if isinstance(requested, list):
        for entry in requested:
            if isinstance(entry, Mapping):
                candidate = entry.get("filepath")
                if isinstance(candidate, str):
                    resolved = _existing_file(candidate, output_dir)
                    if resolved:
                        return resolved

    candidate = info.get("filepath")
    if isinstance(candidate, str):
        resolved = _existing_file(candidate, output_dir)
        if resolved:
            return resolved

    filename = info.get("_filename")
    if isinstance(filename, str):
        resolved = _existing_file(filename, output_dir)
        if resolved:
            return resolved

    if pre_postprocess:
        resolved = _existing_file(pre_postprocess, output_dir)
        if resolved:
            return resolved

    return None


def _resolve_final_filepath(
    info: Mapping[str, Any],
    output_dir: str,
    pre_postprocess: str | None,
    download_type: str,
) -> str | None:
    """
    Resolve the final output file path from yt-dlp metadata.

    Dispatches to audio-specific or video-specific resolution. For audio,
    only confirmed post-processing results are trusted; the original
    downloaded media file is never returned. For video, the pre-postprocess
    path is a last-resort fallback when it still exists.

    Args:
        info: The final info dict returned by yt-dlp.
        output_dir: The configured output directory.
        pre_postprocess: A previously observed path before post-processing.
        download_type: ``"video"`` or ``"audio"``.

    Returns:
        The absolute path to the final file, or None if it cannot be
        determined reliably.
    """
    if download_type == "audio":
        return _final_audio_filepath(info, output_dir)
    return _final_video_filepath(info, output_dir, pre_postprocess)


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


class DownloadEngine:
    """
    Thread-aware download engine built on top of yt-dlp.

    Instances are reusable: each call to :meth:`download` runs independently
    and cancellation only affects the currently running download on that
    instance. Create one engine per concurrent download when running
    multiple downloads in parallel.
    """

    def __init__(self, output_dir: str) -> None:
        """
        Create an engine bound to *output_dir*.

        The directory is not created here; it is created lazily when a
        download starts.

        Args:
            output_dir: Directory where files will be written.

        Raises:
            TypeError: if *output_dir* is not a string.
            ValueError: if *output_dir* is empty.
        """
        if not isinstance(output_dir, str):
            raise TypeError("output_dir must be a string")
        if not output_dir.strip():
            raise ValueError("output_dir must not be empty")
        self._output_dir = output_dir
        self._cancel_event = threading.Event()
        self._lock = threading.Lock()
        self._active = False
        self._accept_cancellation = False

    # -- public properties --------------------------------------------------

    @property
    def output_dir(self) -> str:
        """The output directory this engine writes to."""
        return self._output_dir

    @property
    def is_active(self) -> bool:
        """Whether a download is currently in progress."""
        with self._lock:
            return self._active

    # -- public API ---------------------------------------------------------

    def cancel(self) -> None:
        """
        Request cancellation of the currently running download.

        Acquires the engine lock so cancellation cannot race with activation,
        with clearing of the cancellation event, or with the completion
        decision. The cancellation event is set only while a download is
        active *and* still accepting cancellation, so a request that arrives
        after the completion decision has been committed is a genuine no-op.

        Safe to call from any thread.
        """
        with self._lock:
            if self._active and self._accept_cancellation:
                self._cancel_event.set()

    def download(
        self,
        url: str,
        download_type: str = "video",
        quality: str = "best",
        progress_callback: ProgressCallback | None = None,
        completion_callback: CompletionCallback | None = None,
    ) -> DownloadResult:
        """
        Download *url* using the given options.

        This method blocks until the download completes, fails, or is
        cancelled. Run it from a background thread to keep a GUI responsive.

        Args:
            url: A supported YouTube URL.
            download_type: ``"video"`` or ``"audio"`` (case-sensitive).
            quality: One of ``"best"``, ``"1080p"``, ``"720p"``,
                ``"480p"``, ``"360p"`` (case-sensitive).
            progress_callback: Optional callable receiving ProgressInfo.
                Exceptions raised by it are swallowed. Progress events may
                refer to individual video or audio streams.
            completion_callback: Optional callable receiving DownloadResult
                on success. Exceptions raised by it are swallowed.

        Returns:
            A DownloadResult describing the completed download.

        Raises:
            InvalidDownloadURLError: if *url* is not a valid supported URL.
            DownloadCancelledError: if :meth:`cancel` was called.
            DownloadError: for any other download failure, including
                filesystem errors while preparing the output directory.
            TypeError: for non-string URL/type/quality arguments.
            ValueError: for unsupported download types or quality values.
        """
        if not isinstance(url, str):
            raise TypeError("url must be a string")
        if not validate_url(url):
            raise InvalidDownloadURLError(
                f"Invalid or unsupported YouTube URL: {url!r}"
            )

        try:
            normalized_url = normalize_url(url)
        except ValueError as exc:
            raise InvalidDownloadURLError(str(exc)) from exc

        # build_format_selector validates download_type and quality,
        # raising TypeError/ValueError as documented.
        selector = build_format_selector(download_type, quality)

        # Activate under the lock and clear the cancellation event in the
        # same critical section so a concurrent cancel() cannot slip in
        # before activation or have its event cleared afterwards.
        with self._lock:
            if self._active:
                raise DownloadError(
                    "This DownloadEngine instance is already downloading; "
                    "create a separate engine for concurrent downloads."
                )
            self._cancel_event.clear()
            self._active = True
            self._accept_cancellation = True

        try:
            self._ensure_output_dir()
            return self._run_download(
                normalized_url, selector, download_type,
                progress_callback, completion_callback,
            )
        finally:
            with self._lock:
                self._accept_cancellation = False
                self._active = False

    # -- internals ----------------------------------------------------------

    def _ensure_output_dir(self) -> None:
        """
        Create the output directory if it does not exist.

        Raises:
            DownloadError: if the directory cannot be created or accessed.
        """
        try:
            os.makedirs(self._output_dir, exist_ok=True)
        except PermissionError as exc:
            raise DownloadError(
                f"Permission denied creating output directory "
                f"{self._output_dir!r}: {exc}"
            ) from exc
        except OSError as exc:
            raise DownloadError(
                f"Could not create output directory {self._output_dir!r}: {exc}"
            ) from exc

        if not os.path.isdir(self._output_dir):
            raise DownloadError(
                f"Output path is not a directory: {self._output_dir!r}"
            )
        if not os.access(self._output_dir, os.W_OK):
            raise DownloadError(
                f"Output directory is not writable: {self._output_dir!r}"
            )

    def _build_ydl_options(
        self,
        selector: str,
        download_type: str,
        progress_hook: Callable[[Mapping[str, Any]], None],
        postprocessor_hook: Callable[[Mapping[str, Any]], None],
    ) -> dict[str, Any]:
        """Construct the yt-dlp options dict for a download."""
        options: dict[str, Any] = {
            "format": selector,
            "outtmpl": os.path.join(self._output_dir, "%(title)s [%(id)s].%(ext)s"),
            "progress_hooks": [progress_hook],
            "postprocessor_hooks": [postprocessor_hook],
            "noprogress": True,
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "nooverwrites": True,
            "continuedl": True,
            "retries": 3,
            "fragment_retries": 3,
            "nocheckcertificate": False,
            "restrictfilenames": False,
            "windowsfilenames": True,
            "paths": {"home": self._output_dir},
        }

        if download_type == "audio":
            options["postprocessors"] = [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "best",
                    "preferredquality": "0",
                }
            ]
            options["format"] = "bestaudio/best"

        return options

    def _run_download(
        self,
        url: str,
        selector: str,
        download_type: str,
        progress_callback: ProgressCallback | None,
        completion_callback: CompletionCallback | None,
    ) -> DownloadResult:
        """Execute the yt-dlp download and translate outcomes to our API."""
        final_info: dict[str, Any] = {}
        pre_postprocess_path: str | None = None

        def progress_hook(data: Mapping[str, Any]) -> None:
            nonlocal pre_postprocess_path
            if self._cancel_event.is_set():
                raise yt_dlp.utils.DownloadCancelled("Cancelled by user")

            status = data.get("status")
            if status == "finished":
                info = data.get("info_dict")
                if isinstance(info, Mapping):
                    final_info.update(info)
                candidate = data.get("filename")
                if isinstance(candidate, str) and candidate:
                    pre_postprocess_path = candidate

            _safe_call(progress_callback, _build_progress_info(data))

        def postprocessor_hook(data: Mapping[str, Any]) -> None:
            if self._cancel_event.is_set():
                raise yt_dlp.utils.DownloadCancelled("Cancelled by user")

        options = self._build_ydl_options(
            selector, download_type, progress_hook, postprocessor_hook,
        )

        # Check for cancellation immediately before instantiating YoutubeDL
        # so a request that arrived during setup does not start yt-dlp work.
        if self._cancel_event.is_set():
            raise DownloadCancelledError("Download was cancelled")

        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(url, download=True)
                if isinstance(info, Mapping):
                    final_info.update(info)
        except yt_dlp.utils.DownloadCancelled as exc:
            raise DownloadCancelledError("Download was cancelled") from exc
        except yt_dlp.utils.DownloadError as exc:
            if self._cancel_event.is_set():
                raise DownloadCancelledError("Download was cancelled") from exc
            raise DownloadError(str(exc)) from exc
        except OSError as exc:
            raise DownloadError(f"File system error: {exc}") from exc
        except Exception as exc:  # noqa: BLE001 - translate unknown failures
            if self._cancel_event.is_set():
                raise DownloadCancelledError("Download was cancelled") from exc
            raise DownloadError(f"Download failed: {exc}") from exc

        # Atomic completion decision: under the lock, either honour a
        # cancellation that was accepted before this point, or commit the
        # decision by disabling further cancellation. The engine remains
        # active here; it is only deactivated in the download() finally
        # block after filepath resolution, result construction and the
        # completion callback have finished.
        with self._lock:
            if self._cancel_event.is_set():
                raise DownloadCancelledError("Download was cancelled")
            self._accept_cancellation = False

        # Post-decision: the engine is still active but no longer accepts
        # cancellation. Resolve the final path and report success.
        filepath = _resolve_final_filepath(
            final_info, self._output_dir, pre_postprocess_path, download_type,
        )
        if filepath is None:
            if download_type == "audio":
                raise DownloadError(
                    "Audio extraction completed but the final audio file "
                    "path could not be determined."
                )
            raise DownloadError(
                "Download completed but the final file path could not be "
                "determined."
            )

        title = final_info.get("title")
        result = DownloadResult(
            filepath=filepath,
            title=title if isinstance(title, str) else None,
            url=url,
        )
        _safe_call(completion_callback, result)
        return result


# ---------------------------------------------------------------------------
# Suggested test plan (no real network access required)
# ---------------------------------------------------------------------------
#
# Use unittest.mock.patch to replace yt_dlp.YoutubeDL and simulate hooks.
#
# --- Format selection and validation ---
# 1.  download(valid_url, "video", "best") invokes YoutubeDL with a format
#     string returned by build_format_selector and returns DownloadResult.
# 2.  Each quality ("1080p", "720p", "480p", "360p") produces a selector
#     containing the correct height cap.
# 3.  download(valid_url, "audio") sets postprocessors with FFmpegExtractAudio
#     and uses "bestaudio/best".
# 4.  Invalid URL (e.g. "https://example.com") raises InvalidDownloadURLError.
# 5.  Invalid download_type / quality propagates TypeError/ValueError.
# 6.  Non-string url raises TypeError.
#
# --- Output directory ---
# 7.  Directory is NOT created on engine construction.
# 8.  Directory is created lazily on first download.
# 9.  Simulated PermissionError from os.makedirs surfaces as DownloadError.
#
# --- Overwrite protection ---
# 10. The yt-dlp options dict passed to YoutubeDL contains
#     "nooverwrites": True.
# 11. The obsolete "overwrites" key is not present in the options dict.
#
# --- Audio final filepath ---
# 12. Audio extraction where the original intermediate file still exists:
#     the intermediate file is NOT returned.
# 13. Audio extraction where the final file has a different extension:
#     the final path is returned.
# 14. Audio extraction where neither requested_downloads nor filepath
#     resolve: DownloadError is raised.
# 15. Missing final audio output (file deleted after extraction):
#     DownloadError is raised.
#
# --- Video final filepath ---
# 16. requested_downloads[*].filepath is preferred when it exists.
# 17. Falls back to top-level filepath, then _filename, then the
#     pre-postprocess path when it still exists.
#
# --- Relative path resolution ---
# 18. With output_dir="downloads", a relative path "video.mp4" resolves
#     to "downloads/video.mp4", not the process CWD.
# 19. A relative path that already includes output_dir is not duplicated.
# 20. Absolute paths are preserved and confirmed with os.path.isfile.
# 21. A path relative to the process CWD (outside output_dir) is resolved
#     against the CWD as a last resort.
# 22. Missing final output file -> DownloadError.
#
# --- Progress ---
# 23. progress_hook receives ProgressInfo with correct percent/bytes/eta.
# 24. Non-finite/invalid progress values produce None fields, no crash.
# 25. A raising progress callback does not crash the engine.
#
# --- Callbacks ---
# 26. completion_callback receives DownloadResult; a raising callback does
#     not prevent the result from being returned.
#
# --- Cancellation timing ---
# 27. cancel() before activation (no download active) is a no-op.
# 28. cancel() during a simulated progress hook raises
#     DownloadCancelledError, not success.
# 29. cancel() during post-processing raises DownloadCancelledError.
# 30. Cancellation requested immediately before YoutubeDL is instantiated
#     raises DownloadCancelledError without constructing YoutubeDL.
# 31. Cancellation requested immediately after yt-dlp returns but before
#     the completion decision is honoured: DownloadCancelledError is raised
#     and success is not reported.
# 32. Cancellation after the completion decision is ignored.
# 33. Concurrent cancel() calls do not deadlock.
# 34. Concurrent cancel() and download() calls yield a consistent outcome.
# 35. Two engines run concurrent downloads; cancelling one leaves the other
#     unaffected.
#
# --- Active-state reporting and post-decision lifecycle ---
# 36. is_active is True while a download is running and False after success.
# 37. is_active is False after a failure.
# 38. is_active is False after cancellation.
# 39. A cancel() after the completion decision does not flip is_active or
#     affect the reported result.
# 40. The engine remains active during filepath resolution and result
#     construction; a second download started at that moment is rejected
#     with DownloadError.
# 41. The engine remains active while the completion callback is running;
#     a second download started from inside the callback is rejected.
# 42. The finally block cannot mark a subsequent download inactive:
#     simulate a delayed first download whose finally block runs after a
#     second download has been started on the same engine (only possible
#     if activation were allowed — verify it is not), and confirm is_active
#     reflects the second download correctly.
#
# --- Failure isolation ---
# 43. After a failed download, a subsequent download on the same engine
#     succeeds.
# 44. After a cancelled download, a subsequent download on the same engine
#     succeeds.
# 45. Simulated DownloadError from YoutubeDL surfaces as DownloadError.
# 46. Simulated PermissionError surfaces as DownloadError.
# 47. An unexpected ordinary exception from yt-dlp surfaces as DownloadError
#     with the original exception as __cause__.
#
# Because the module never touches the network at import time, tests can
# construct a DownloadEngine without side effects.