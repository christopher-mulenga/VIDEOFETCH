
"""
Format inspection and yt-dlp format-selection helpers for VideoFetch.

This module is responsible exclusively for:
  - Generating yt-dlp format-selection expressions.
  - Inspecting available media formats from yt-dlp metadata.
  - Detecting which supported quality levels are available.

It performs no network requests, no downloads and no file operations,
and depends only on the Python standard library.
"""

from __future__ import annotations

import math
from typing import Any, Mapping

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: Supported download types (case-sensitive).
_SUPPORTED_DOWNLOAD_TYPES = frozenset({"video", "audio"})

#: Supported explicit quality values mapped to their maximum height.
_SUPPORTED_QUALITIES: dict[str, int] = {
    "best": 0,  # 0 means "no cap"; handled specially below.
    "1080p": 1080,
    "720p": 720,
    "480p": 480,
    "360p": 360,
}

#: Height thresholds used to detect available qualities, highest first.
_QUALITY_HEIGHTS: tuple[tuple[str, int], ...] = (
    ("1080p", 1080),
    ("720p", 720),
    ("480p", 480),
    ("360p", 360),
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _validate_download_type(download_type: object) -> None:
    """
    Validate *download_type*.

    Raises:
        TypeError: if *download_type* is not a string.
        ValueError: if *download_type* is not a supported value.
    """
    if not isinstance(download_type, str):
        raise TypeError(
            f"download_type must be a string, got {type(download_type).__name__}"
        )
    if download_type not in _SUPPORTED_DOWNLOAD_TYPES:
        supported = ", ".join(sorted(_SUPPORTED_DOWNLOAD_TYPES))
        raise ValueError(
            f"Unsupported download_type {download_type!r}; expected one of: {supported}"
        )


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


def _coerce_str(value: Any) -> str | None:
    """Return *value* as a non-empty stripped string, otherwise None."""
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _codec_present(value: Any) -> bool:
    """
    Return True if a codec field indicates an actual codec.

    A codec is considered present when it is a non-empty string other than
    the literal ``"none"``. Missing values, ``None``, empty strings and
    ``"none"`` are all treated as "no codec".
    """
    if not isinstance(value, str):
        return False
    normalized = value.strip().lower()
    return bool(normalized) and normalized != "none"


def _is_video_format(fmt: Mapping[str, Any]) -> bool:
    """
    Return True if *fmt* is explicitly a video format.

    A format is a video format only when ``vcodec`` is a real codec.
    An explicit ``vcodec="none"`` is never a video format, even if a
    height value is present. Missing/unknown codec information is not
    sufficient to classify a format as video.
    """
    return _codec_present(fmt.get("vcodec"))


def _is_audio_format(fmt: Mapping[str, Any]) -> bool:
    """
    Return True if *fmt* is explicitly an audio format.

    A format is an audio format only when ``acodec`` is a real codec.
    An explicit ``acodec="none"`` is never an audio format. Missing or
    unknown codec information is not sufficient to classify a format
    as audio.
    """
    return _codec_present(fmt.get("acodec"))


def _extract_video_bitrate(fmt: Mapping[str, Any]) -> float | None:
    """
    Extract a video bitrate from *fmt*.

    Prefers ``tbr`` (total bitrate) and falls back to ``vbr`` (video
    bitrate). Missing or non-numeric values yield None.
    """
    bitrate = _coerce_float(fmt.get("tbr"))
    if bitrate is None:
        bitrate = _coerce_float(fmt.get("vbr"))
    return bitrate


def _extract_audio_bitrate(fmt: Mapping[str, Any]) -> float | None:
    """
    Extract an audio bitrate from *fmt*.

    Prefers ``abr`` (audio bitrate) and falls back to ``tbr`` (total
    bitrate). Missing or non-numeric values yield None.
    """
    bitrate = _coerce_float(fmt.get("abr"))
    if bitrate is None:
        bitrate = _coerce_float(fmt.get("tbr"))
    return bitrate


def _usable_formats(info_dict: Any) -> list[Mapping[str, Any]]:
    """
    Return the list of format mappings from *info_dict*, filtering out
    entries that are not mappings. Never raises.
    """
    if not isinstance(info_dict, Mapping):
        return []
    formats = info_dict.get("formats")
    if not isinstance(formats, list):
        return []
    return [fmt for fmt in formats if isinstance(fmt, Mapping)]


def _video_sort_key(entry: dict[str, Any]) -> tuple[int, float]:
    """Sort key for video formats: height then bitrate, highest first."""
    height = entry.get("height")
    bitrate = entry.get("bitrate")
    return (
        height if isinstance(height, int) else -1,
        bitrate if isinstance(bitrate, (int, float)) else -1.0,
    )


def _audio_sort_key(entry: dict[str, Any]) -> tuple[float]:
    """Sort key for audio formats: bitrate, highest first."""
    bitrate = entry.get("bitrate")
    return (bitrate if isinstance(bitrate, (int, float)) else -1.0,)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_format_selector(
    download_type: str = "video",
    quality: str = "best",
) -> str:
    """
    Build a yt-dlp format-selection expression.

    Args:
        download_type: Either ``"video"`` or ``"audio"`` (case-sensitive).
        quality: One of ``"best"``, ``"1080p"``, ``"720p"``, ``"480p"``,
            ``"360p"`` (case-sensitive). Ignored for audio downloads except
            for validation.

    Returns:
        A yt-dlp-compatible format selector string.

    Raises:
        TypeError: if either argument is not a string.
        ValueError: if either argument is not a supported value.
    """
    _validate_download_type(download_type)

    if not isinstance(quality, str):
        raise TypeError(
            f"quality must be a string, got {type(quality).__name__}"
        )
    if quality not in _SUPPORTED_QUALITIES:
        supported = ", ".join(_SUPPORTED_QUALITIES)
        raise ValueError(
            f"Unsupported quality {quality!r}; expected one of: {supported}"
        )

    if download_type == "audio":
        # Best audio-only stream, falling back to the best combined format.
        return "bestaudio/best"

    if quality == "best":
        # Best video + best audio, fall back to best combined.
        return "bestvideo+bestaudio/best"

    height = _SUPPORTED_QUALITIES[quality]
    # Best video at or below the requested height, merged with best audio;
    # fall back to the best combined format at or below that height.
    return (
        f"bestvideo[height<={height}]+bestaudio/"
        f"best[height<={height}]"
    )


def get_format_options(
    info_dict: Mapping[str, Any],
    download_type: str = "video",
) -> list[dict[str, Any]]:
    """
    Extract and normalise usable format entries from yt-dlp metadata.

    Args:
        info_dict: The metadata mapping from yt-dlp (may be empty/malformed).
        download_type: Either ``"video"`` or ``"audio"`` (case-sensitive).

    Returns:
        A list of dictionaries with a fixed structure. Video results are
        sorted by height (then bitrate) descending; audio results by
        bitrate descending. Returns an empty list if no usable formats exist.

    Raises:
        TypeError: if *download_type* is not a string.
        ValueError: if *download_type* is not supported.
    """
    _validate_download_type(download_type)

    results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for fmt in _usable_formats(info_dict):
        format_id = _coerce_str(fmt.get("format_id"))
        if format_id is None or format_id in seen_ids:
            continue

        has_video = _is_video_format(fmt)
        has_audio = _is_audio_format(fmt)

        if download_type == "video":
            # Only explicit video formats (video-only or combined) qualify.
            if not has_video:
                continue
            bitrate = _extract_video_bitrate(fmt)
        else:
            # Only explicit audio formats (audio-only or combined) qualify.
            if not has_audio:
                continue
            bitrate = _extract_audio_bitrate(fmt)

        filesize = _coerce_int(fmt.get("filesize"))
        if filesize is None:
            filesize = _coerce_int(fmt.get("filesize_approx"))

        entry: dict[str, Any] = {
            "format_id": format_id,
            "ext": _coerce_str(fmt.get("ext")),
            "resolution": _coerce_str(fmt.get("resolution")),
            "height": _coerce_int(fmt.get("height")),
            "fps": _coerce_float(fmt.get("fps")),
            "filesize": filesize,
            "vcodec": _coerce_str(fmt.get("vcodec")),
            "acodec": _coerce_str(fmt.get("acodec")),
            "bitrate": bitrate,
            "format_note": _coerce_str(fmt.get("format_note")),
        }
        results.append(entry)
        seen_ids.add(format_id)

    if download_type == "video":
        results.sort(key=_video_sort_key, reverse=True)
    else:
        results.sort(key=_audio_sort_key, reverse=True)

    return results


def get_available_qualities(info_dict: Mapping[str, Any]) -> list[str]:
    """
    Determine which supported video quality levels are available.

    A quality level is considered available if at least one video format
    has that height or higher. Results are ordered highest to lowest.
    ``"best"`` is never included.

    Args:
        info_dict: The metadata mapping from yt-dlp (may be empty/malformed).

    Returns:
        A descending list of available quality strings, or ``[]``.
    """
    max_height: int | None = None

    for fmt in _usable_formats(info_dict):
        if not _is_video_format(fmt):
            continue
        height = _coerce_int(fmt.get("height"))
        if height is None or height <= 0:
            continue
        if max_height is None or height > max_height:
            max_height = height

    if max_height is None:
        return []

    return [label for label, threshold in _QUALITY_HEIGHTS if max_height >= threshold]


# ---------------------------------------------------------------------------
# Suggested test plan (no network required)
# ---------------------------------------------------------------------------
#
# --- Format selector ---
# 1. build_format_selector("video", "best") -> "bestvideo+bestaudio/best"
# 2. build_format_selector("video", "1080p") contains "height<=1080"
#    (similarly for 720p, 480p, 360p).
# 3. build_format_selector("audio", "best") -> "bestaudio/best"
# 4. build_format_selector("tv", "best") raises ValueError.
# 5. build_format_selector("video", "4k") raises ValueError.
# 6. build_format_selector(1, "best") / (.., 2) raise TypeError.
#
# --- Classification ---
# 7. Video-only format (vcodec="avc1", acodec="none", height=720):
#    appears in get_format_options(info, "video"); absent from "audio".
# 8. Audio-only format (vcodec="none", acodec="opus"):
#    appears in "audio"; absent from "video".
# 9. Combined format (vcodec="avc1", acodec="mp4a"):
#    appears in both "video" and "audio".
# 10. Audio-only format with unexpected height (vcodec="none",
#     acodec="opus", height=1080): must NOT appear in "video" results.
# 11. Missing codec info (no vcodec, no acodec): excluded from both.
# 12. vcodec="none" with height present: not a video format.
#
# --- Bitrate extraction ---
# 13. Video format with tbr=1500, vbr=1400 -> bitrate 1500.0.
# 14. Video format with only vbr=1400 -> bitrate 1400.0.
# 15. Audio format with abr=128, tbr=140 -> bitrate 128.0.
# 16. Audio format with only tbr=140 -> bitrate 140.0.
# 17. Missing/invalid bitrates -> bitrate None, no crash.
#
# --- Non-finite numeric safety ---
# 18. bitrate=float("nan") -> bitrate None.
# 19. bitrate=float("inf") -> bitrate None.
# 20. bitrate=float("-inf") -> bitrate None.
# 21. fps=float("nan") -> fps None.
#
# --- Sorting ---
# 22. Video results sorted by height desc, then bitrate desc.
# 23. Audio results sorted by bitrate desc.
#
# --- Metadata safety ---
# 24. get_format_options({}) == []
# 25. get_format_options({"formats": []}) == []
# 26. Duplicate format_ids collapsed.
# 27. filesize_approx used when filesize missing.
# 28. Non-mapping format entries ignored.
#
# --- Qualities ---
# 29. get_available_qualities({}) == []
# 30. Heights [1080, 720, 480, 360] -> all four labels, descending.
# 31. Only height 720 -> ["720p", "480p", "360p"].
# 32. Audio-only formats (vcodec="none") do not contribute qualities.