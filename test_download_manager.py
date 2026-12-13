"""
Focused tests for VideoFetch DownloadManager.

Uses a simulated download engine. No YouTube connection or network access
is required.
"""

import threading
import time
import unittest
from unittest.mock import patch

from videofetch.core.downloader import DownloadCancelledError
from videofetch.core.download_manager import (
    DownloadManager,
    DownloadState,
)


class FakeDownloadEngine:
    """Simulates a download that can be released or cancelled."""

    lock = threading.Lock()
    release_all = threading.Event()
    started_count = 0
    active_count = 0
    max_active = 0

    @classmethod
    def reset(cls):
        with cls.lock:
            cls.started_count = 0
            cls.active_count = 0
            cls.max_active = 0
        cls.release_all = threading.Event()

    def __init__(self, output_dir):
        self.output_dir = output_dir
        self.cancel_event = threading.Event()

    def cancel(self):
        self.cancel_event.set()

    def download(
        self,
        url,
        download_type="video",
        quality="best",
        progress_callback=None,
    ):
        with self.lock:
            type(self).started_count += 1
            type(self).active_count += 1
            type(self).max_active = max(
                type(self).max_active,
                type(self).active_count,
            )

        try:
            while not self.release_all.wait(0.01):
                if self.cancel_event.is_set():
                    raise DownloadCancelledError("Simulated cancellation")

            if self.cancel_event.is_set():
                raise DownloadCancelledError("Simulated cancellation")

            return object()

        finally:
            with self.lock:
                type(self).active_count -= 1


class BlockingConstructionEngine:
    """Pauses engine construction to expose manager cancellation races."""

    constructor_entered = threading.Event()
    allow_constructor = threading.Event()
    download_started = threading.Event()

    @classmethod
    def reset(cls):
        cls.constructor_entered = threading.Event()
        cls.allow_constructor = threading.Event()
        cls.download_started = threading.Event()

    def __init__(self, output_dir):
        self.output_dir = output_dir
        self.cancel_event = threading.Event()

        type(self).constructor_entered.set()

        if not type(self).allow_constructor.wait(timeout=5):
            raise RuntimeError("Test did not release engine construction")

    def cancel(self):
        self.cancel_event.set()

    def download(
        self,
        url,
        download_type="video",
        quality="best",
        progress_callback=None,
    ):
        type(self).download_started.set()

        if self.cancel_event.is_set():
            raise DownloadCancelledError("Cancelled before download started")

        return object()


def wait_until(condition, timeout=5):
    """Wait for a condition without using fixed long sleeps."""
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)

    return condition()


class DownloadManagerTests(unittest.TestCase):

    def setUp(self):
        FakeDownloadEngine.reset()
        self.engine_patch = patch(
            "videofetch.core.download_manager.DownloadEngine",
            FakeDownloadEngine,
        )
        self.engine_patch.start()

        self.manager = DownloadManager(
            default_output_dir="test_downloads",
            max_concurrent=2,
        )

    def tearDown(self):
        FakeDownloadEngine.release_all.set()
        self.manager.shutdown(wait=True)
        self.engine_patch.stop()


    def test_cancellation_during_engine_creation(self):
        """Cancellation during construction must reach the new engine."""

        BlockingConstructionEngine.reset()

        with patch(
            "videofetch.core.download_manager.DownloadEngine",
            BlockingConstructionEngine,
        ):
            download_id = self.manager.add_download(
                "https://example.com/video/construction-race"
            )

            self.assertTrue(
                BlockingConstructionEngine.constructor_entered.wait(5),
                "The worker did not enter engine construction",
            )

            self.assertTrue(self.manager.cancel(download_id))

            BlockingConstructionEngine.allow_constructor.set()

            self.assertTrue(
                wait_until(
                    lambda: self.manager.get_download(download_id).state
                    == DownloadState.CANCELLED
                ),
                "Cancellation was not honoured after engine registration",
            )

            self.assertFalse(
                BlockingConstructionEngine.download_started.is_set(),
                "The engine started downloading despite pre-start cancellation",
            )


    def test_concurrency_limit(self):
        """The manager must not exceed its configured worker limit."""

        ids = [
            self.manager.add_download(f"https://example.com/video/{i}")
            for i in range(3)
        ]

        self.assertTrue(
            wait_until(lambda: FakeDownloadEngine.started_count >= 2),
            "Two downloads did not start",
        )

        status = self.manager.queue_status()

        self.assertEqual(status["running"], 2)
        self.assertEqual(status["pending"], 1)
        self.assertEqual(FakeDownloadEngine.max_active, 2)

        FakeDownloadEngine.release_all.set()

        self.assertTrue(
            wait_until(
                lambda: all(
                    self.manager.get_download(download_id).state
                    == DownloadState.COMPLETED
                    for download_id in ids
                )
            ),
            "All downloads did not complete",
        )

        self.assertEqual(self.manager.queue_status()["running"], 0)
        self.assertLessEqual(FakeDownloadEngine.max_active, 2)

    
    def test_pending_download_cancellation(self):
        """A pending download must be cancelled without starting."""

        first_id = self.manager.add_download(
            "https://example.com/video/first"
        )

        second_id = self.manager.add_download(
            "https://example.com/video/second"
        )

        self.assertTrue(
            wait_until(lambda: FakeDownloadEngine.started_count == 2)
        )

        third_id = self.manager.add_download(
            "https://example.com/video/third"
        )

        third = self.manager.get_download(third_id)
        self.assertEqual(third.state, DownloadState.PENDING)

        self.assertTrue(self.manager.cancel(third_id))

        third = self.manager.get_download(third_id)
        self.assertEqual(third.state, DownloadState.CANCELLED)

        # Only the first two downloads should have started.
        self.assertEqual(FakeDownloadEngine.started_count, 2)

        FakeDownloadEngine.release_all.set()

        self.assertTrue(
            wait_until(
                lambda: (
                    self.manager.get_download(first_id).state
                    == DownloadState.COMPLETED
                    and self.manager.get_download(second_id).state
                    == DownloadState.COMPLETED
                )
            )
        )

        self.assertEqual(self.manager.queue_status()["running"], 0)

    def test_active_download_cancellation(self):
        """An active download must be cancelled successfully."""

        download_id = self.manager.add_download(
            "https://example.com/video/active"
        )

        self.assertTrue(
            wait_until(lambda: FakeDownloadEngine.started_count == 1),
            "The download did not start",
        )

        download = self.manager.get_download(download_id)
        self.assertEqual(download.state, DownloadState.DOWNLOADING)

        self.assertTrue(self.manager.cancel(download_id))

        self.assertTrue(
            wait_until(
                lambda: self.manager.get_download(download_id).state
                == DownloadState.CANCELLED
            ),
            "The active download was not cancelled",
        )

        self.assertEqual(FakeDownloadEngine.started_count, 1)
        self.assertEqual(self.manager.queue_status()["running"], 0)

    def test_shutdown_cancels_work_and_rejects_new_downloads(self):
        """Shutdown must cancel outstanding work and reject new downloads."""

        first_id = self.manager.add_download(
            "https://example.com/video/first"
        )

        second_id = self.manager.add_download(
            "https://example.com/video/second"
        )

        self.assertTrue(
            wait_until(lambda: FakeDownloadEngine.started_count == 2),
            "The active downloads did not start",
        )

        third_id = self.manager.add_download(
            "https://example.com/video/third"
        )

        self.assertEqual(
            self.manager.get_download(third_id).state,
            DownloadState.PENDING,
        )

        self.manager.shutdown(wait=True)

        for download_id in (first_id, second_id, third_id):
            self.assertEqual(
                self.manager.get_download(download_id).state,
                DownloadState.CANCELLED,
                f"Download {download_id} was not cancelled",
            )

        with self.assertRaises(RuntimeError):
            self.manager.add_download(
                "https://example.com/video/after-shutdown"
            )

if __name__ == "__main__":
    unittest.main(verbosity=2)