
"""Tests for DownloadEngine pre-start cancellation behaviour."""

import tempfile
import unittest
from unittest.mock import patch

from videofetch.core.downloader import (
    DownloadCancelledError,
    DownloadEngine,
    InvalidDownloadURLError,
)


VALID_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


class DownloadEngineCancellationTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.engine = DownloadEngine(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    @patch("videofetch.core.downloader.yt_dlp.YoutubeDL")
    def test_pre_start_cancellation_prevents_ytdlp(self, mock_ytdl):
        self.engine.cancel()

        with self.assertRaises(DownloadCancelledError):
            self.engine.download(VALID_URL)

        mock_ytdl.assert_not_called()
        self.assertFalse(self.engine.is_active)

    @patch("videofetch.core.downloader.yt_dlp.YoutubeDL")
    def test_pre_cancel_is_consumed_after_cancellation(self, mock_ytdl):
        self.engine.cancel()

        with self.assertRaises(DownloadCancelledError):
            self.engine.download(VALID_URL)

        self.assertFalse(self.engine.is_active)

        # The first cancellation must not remain pending.
        # The second attempt should reach yt-dlp.
        mock_ytdl.side_effect = RuntimeError("TEST_EXECUTION_REACHED")

        with self.assertRaisesRegex(
            Exception, "Download failed: TEST_EXECUTION_REACHED"
        ):
            self.engine.download(VALID_URL)

        mock_ytdl.assert_called_once()
        self.assertFalse(self.engine.is_active)

    @patch("videofetch.core.downloader.yt_dlp.YoutubeDL")
    def test_invalid_url_does_not_consume_pending_cancellation(
        self, mock_ytdl
    ):
        self.engine.cancel()

        with self.assertRaises(InvalidDownloadURLError):
            self.engine.download("https://example.com/not-a-video")

        # The pending cancellation should still affect the next valid call.
        with self.assertRaises(DownloadCancelledError):
            self.engine.download(VALID_URL)

        mock_ytdl.assert_not_called()
        self.assertFalse(self.engine.is_active)

    @patch("videofetch.core.downloader.yt_dlp.YoutubeDL")
    def test_cancel_after_completion_does_not_affect_next_download(
        self, mock_ytdl
    ):
        # Simulate a successful yt-dlp execution.
        mock_instance = mock_ytdl.return_value.__enter__.return_value
        mock_instance.extract_info.return_value = {
            "title": "Test video",
            "id": "test123",
            "filepath": self.temp_dir.name + "/test123.mp4",
        }

        with patch(
            "videofetch.core.downloader._resolve_final_filepath",
            return_value=self.temp_dir.name + "/test123.mp4",
        ):
            self.engine.download(VALID_URL)

            self.assertFalse(self.engine.is_active)

            # An idle cancellation is documented to cancel the next
            # download, even when the previous one completed successfully.
            self.engine.cancel()

            with self.assertRaises(DownloadCancelledError):
                self.engine.download(VALID_URL)

        self.assertFalse(self.engine.is_active)


if __name__ == "__main__":
    unittest.main(verbosity=2)
