"""
Validation helpers for VideoFetch.

Provides YouTube URL validation and normalization plus basic text validation.
Uses only the Python standard library and makes no network requests.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

# Explicit allowlist of valid YouTube hostnames.
_ALLOWED_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "youtu.be",
}

# Schemes we explicitly support.
_ALLOWED_SCHEMES = {"https", "http"}

# Default port per supported scheme (None means "no explicit port").
_DEFAULT_PORTS = {"https": 443, "http": 80}

# Path prefixes whose first segment is the video ID.
_PATH_PREFIXES = {"shorts", "live"}

# Characters allowed in a YouTube video ID.
_ID_ALLOWED = set(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
)


def _is_valid_video_id(video_id: object) -> bool:
    """Return True if *video_id* is exactly 11 allowed ASCII characters."""
    if not isinstance(video_id, str) or len(video_id) != 11:
        return False
    return all(ch in _ID_ALLOWED for ch in video_id)


def _get_single_query_value(query: dict[str, list[str]], key: str) -> str | None:
    """
    Return the single value for *key*, or None if absent or ambiguous.

    Ambiguity (more than one value) is treated as invalid and returns None.
    """
    values = query.get(key)
    if not values or len(values) != 1:
        return None
    return values[0]


def _extract_video_id(parsed) -> str | None:
    """Extract the video ID from a parsed YouTube URL, or return None."""
    host = (parsed.hostname or "").lower()

    # youtu.be/VIDEO_ID
    if host == "youtu.be":
        segments = [s for s in parsed.path.split("/") if s]
        if len(segments) == 1 and _is_valid_video_id(segments[0]):
            return segments[0]
        return None

    # youtube.com/watch?v=VIDEO_ID
    if parsed.path in ("/watch", "/watch/"):
        query = parse_qs(parsed.query, keep_blank_values=True)
        video_id = _get_single_query_value(query, "v")
        if video_id is not None and _is_valid_video_id(video_id):
            return video_id
        return None

    # youtube.com/shorts/VIDEO_ID or youtube.com/live/VIDEO_ID
    segments = [s for s in parsed.path.split("/") if s]
    if len(segments) == 2 and segments[0] in _PATH_PREFIXES:
        if _is_valid_video_id(segments[1]):
            return segments[1]

    return None


def _has_empty_port(netloc: str) -> bool:
    """
    Return True if *netloc* contains an explicitly empty port.

    Detects authority forms such as ``host:`` (with nothing after the colon)
    that ``urlparse`` otherwise treats as "no port". The supplied *netloc*
    must already be the parsed netloc (without scheme, path, query or
    fragment). Bracketed IPv6 authority structures are handled safely:
    only a trailing colon after the closing ``]`` (or after a normal host)
    is treated as an empty port.
    """
    if not netloc:
        return False

    # Strip userinfo if present (credentials are rejected elsewhere, but
    # we must not misread a colon inside userinfo as an empty port).
    if "@" in netloc:
        netloc = netloc.rsplit("@", 1)[1]

    # Bracketed IPv6: the port, if any, comes after the closing ']'.
    if netloc.startswith("["):
        close = netloc.find("]")
        if close == -1:
            # Malformed IPv6 — let urlparse/hostname handling reject it.
            return False
        host_part = netloc[close + 1:]
        # host_part is either "" (no port), ":" (empty port) or ":PORT".
        return host_part == ":"

    # Normal host: a trailing colon with nothing after it is an empty port.
    return netloc.endswith(":")


def _parse_and_check(url: str):
    """
    Parse and structurally validate *url*.

    Returns the parsed result if the URL is an accepted YouTube URL,
    otherwise None. Never raises on malformed input, including malformed
    IPv6 structures and invalid ports.
    """
    # Reject control characters, whitespace and backslashes up front;
    # these can confuse URL parsing and are never valid in accepted URLs.
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        return None
    if "\\" in url:
        return None

    try:
        parsed = urlparse(url)
        # Reject explicitly empty ports using the parsed netloc.
        if _has_empty_port(parsed.netloc):
            return None
        # Accessing .port can raise ValueError for invalid port strings;
        # accessing .hostname can raise ValueError for malformed IPv6.
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    except TypeError:
        return None

    # Scheme must be explicitly allowed.
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        return None

    # Reject embedded credentials.
    if parsed.username is not None or parsed.password is not None:
        return None

    # Hostname must match the allowlist exactly.
    if not hostname:
        return None
    if hostname.lower() not in _ALLOWED_HOSTS:
        return None

    # Reject arbitrary ports: only the scheme's default (or none) is allowed.
    if port is not None:
        default = _DEFAULT_PORTS.get(parsed.scheme.lower())
        if default is None or port != default:
            return None

    return parsed


def validate_url(url: str) -> bool:
    """
    Return True only for supported YouTube video URLs.

    Supports:
      - https://www.youtube.com/watch?v=VIDEO_ID
      - https://youtu.be/VIDEO_ID
      - https://www.youtube.com/shorts/VIDEO_ID
      - https://www.youtube.com/live/VIDEO_ID
      - https://m.youtube.com/watch?v=VIDEO_ID

    Additional query parameters (list, index, t, ...) are tolerated.
    Ambiguous video IDs (duplicate ``v`` parameters) are rejected.
    Whitespace anywhere in the URL (including surrounding) is rejected.
    No network requests are made.
    """
    if not isinstance(url, str) or not url:
        return False

    parsed = _parse_and_check(url)
    if parsed is None:
        return False

    return _extract_video_id(parsed) is not None


def normalize_url(url: str) -> str:
    """
    Validate *url* and return a clean, HTTPS YouTube URL.

    - Preserves the video ID.
    - Drops tracking/unnecessary query parameters.
    - Keeps parameters needed to identify the video (v, list, index, t).
    - Preserves the Shorts/live path without adding a ``v`` parameter.
    - Canonicalizes youtu.be links to the standard watch URL.
    - Whitespace anywhere in the URL (including surrounding) is rejected.

    Raises:
        ValueError: if the URL is not a valid supported YouTube URL.
    """
    if not isinstance(url, str) or not url:
        raise ValueError("URL must be a non-empty string.")

    parsed = _parse_and_check(url)
    if parsed is None:
        raise ValueError(f"Invalid or unsupported YouTube URL: {url!r}")

    video_id = _extract_video_id(parsed)
    if video_id is None:
        raise ValueError(f"Could not extract a video ID from URL: {url!r}")

    host = (parsed.hostname or "").lower()

    # youtu.be/VIDEO_ID -> standard watch URL (always HTTPS).
    if host == "youtu.be":
        return f"https://www.youtube.com/watch?v={video_id}"

    segments = [s for s in parsed.path.split("/") if s]

    # Shorts and live URLs: keep the path, drop query parameters entirely.
    if len(segments) == 2 and segments[0] in _PATH_PREFIXES:
        path = "/" + "/".join(segments)
        return urlunparse(("https", "www.youtube.com", path, "", "", ""))

    # Standard watch URL: keep useful query parameters and force v=video_id.
    query = parse_qs(parsed.query, keep_blank_values=True)
    filtered: dict[str, str] = {}
    for key in ("list", "index", "t"):
        values = query.get(key)
        if values and len(values) == 1 and values[0] != "":
            filtered[key] = values[0]
    filtered["v"] = video_id

    new_query = urlencode(filtered)
    path = "/watch"

    return urlunparse(("https", "www.youtube.com", path, "", new_query, ""))


def validate_text(value: str, field_name: str = "Input") -> bool:
    """
    Return True if *value* is a non-empty, non-whitespace-only string.

    Args:
        value: The value to validate.
        field_name: Used only for documentation clarity by callers.
    """
    if not isinstance(value, str):
        return False
    return bool(value.strip())


# Suggested test plan (manual/unit tests, no network required):
#
# valid_urls = [
#     "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
#     "https://youtube.com/watch?v=dQw4w9WgXcQ&list=PL123&index=2&t=30s",
#     "https://youtu.be/dQw4w9WgXcQ",
#     "https://www.youtube.com/shorts/dQw4w9WgXcQ",
#     "https://www.youtube.com/live/dQw4w9WgXcQ",
#     "https://m.youtube.com/watch?v=dQw4w9WgXcQ",
#     "http://www.youtube.com/watch?v=dQw4w9WgXcQ",
#     "https://www.youtube.com:443/watch?v=dQw4w9WgXcQ",
# ]
#
# invalid_urls = [
#     "https://youtube.com.evil.com/watch?v=dQw4w9WgXcQ",
#     "https://www.youtube.com/watch?v=",
#     "https://www.youtube.com/watch?v=short",
#     "https://www.youtube.com/watch?v=dQw4w9WgXcQ&v=abcdefghijk",
#     "https://www.youtube.com/watch?v=dQw4w9WgXcQ&v=",
#     "https://www.youtube.com/",
#     "https://www.youtube.com:/watch?v=dQw4w9WgXcQ",
#     "https://www.youtube.com:8080/watch?v=dQw4w9WgXcQ",
#     "https://[::1/watch?v=dQw4w9WgXcQ",
#     "https://[::1]:/watch?v=dQw4w9WgXcQ",
#     "https://www.youtube.com:abc/watch?v=dQw4w9WgXcQ",
#     "ftp://youtube.com/watch?v=dQw4w9WgXcQ",
#     "https://user:pass@youtube.com/watch?v=dQw4w9WgXcQ",
#     "https://notyoutube.com/watch?v=dQw4w9WgXcQ",
#     "javascript:alert(1)",
#     "  https://www.youtube.com/watch?v=dQw4w9WgXcQ  ",
#     "https://www.youtube.com/watch?v=dQw4w9WgXcQ ",
#     "",
#     None,
#     123,
# ]
#
# normalize_url("https://youtu.be/dQw4w9WgXcQ?si=tracking") ->
#     "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
# normalize_url("http://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL1&utm_source=x")
#     -> "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL1"
# normalize_url("https://www.youtube.com/shorts/dQw4w9WgXcQ?feature=share")
#     -> "https://www.youtube.com/shorts/dQw4w9WgXcQ"
# normalize_url("  https://www.youtube.com/watch?v=dQw4w9WgXcQ  ")
#     -> raises ValueError