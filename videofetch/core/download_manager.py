"""
Download manager for VideoFetch.

This module owns queue management, worker threads, per-download state,
progress tracking, cancellation and concurrency control for the download
engine defined in ``videofetch.core.downloader``.

It does not perform downloads directly, does not use yt-dlp, does not
validate URLs, does not inspect media formats, does not touch SQLite and
contains no GUI code. All work is delegated to ``DownloadEngine``
instances, one per active download.

No network activity, worker threads or global state exist at import time.
"""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from enum import Enum
from typing import Callable

from videofetch.core.downloader import (
    DownloadCancelledError,
    DownloadEngine,
    DownloadError,
    DownloadResult,
    InvalidDownloadURLError,
    ProgressInfo,
)

# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class DownloadState(str, Enum):
    """Lifecycle states of a managed download."""

    PENDING = "pending"
    DOWNLOADING = "downloading"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


#: States that represent a finished download (no further transitions).
_TERMINAL_STATES = frozenset(
    {
        DownloadState.COMPLETED,
        DownloadState.FAILED,
        DownloadState.CANCELLED,
    }
)


# ---------------------------------------------------------------------------
# Callback type aliases
# ---------------------------------------------------------------------------

StateCallback = Callable[["DownloadRecord"], None]
"""Called when a record's state changes. Exceptions are swallowed."""

ProgressCallback = Callable[["DownloadRecord", ProgressInfo], None]
"""Called when a record receives progress. Exceptions are swallowed."""


# ---------------------------------------------------------------------------
# Record
# ---------------------------------------------------------------------------


@dataclass
class DownloadRecord:
    """
    Mutable per-download record.

    Instances are only mutated by the manager under its lock. External
    callers receive detached copies via the public retrieval methods.

    Attributes:
        download_id: Stable unique identifier.
        url: The original URL supplied by the caller.
        download_type: ``"video"`` or ``"audio"``.
        quality: Requested quality string.
        output_dir: Output directory for this download.
        state: Current lifecycle state.
        progress: Latest ProgressInfo, if any.
        result: Final DownloadResult on success.
        error: Error message on failure.
        error_type: Exception class name on failure, if known.
        cancel_requested: Set when cancellation was requested.
    """

    download_id: str
    url: str
    download_type: str
    quality: str
    output_dir: str
    state: DownloadState = DownloadState.PENDING
    progress: ProgressInfo | None = None
    result: DownloadResult | None = None
    error: str | None = None
    error_type: str | None = None
    cancel_requested: bool = False


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------


class DownloadManager:
    """
    Thread-safe download queue and worker manager.

    Responsibilities:
      - Accept download requests and assign stable IDs.
      - Queue pending downloads and start them when worker capacity frees up.
      - Create one ``DownloadEngine`` per active download.
      - Track state and progress per download.
      - Route cancellation to the correct engine (or cancel a pending item).
      - Notify callers via callbacks without holding internal locks.

    Pending downloads do not consume worker threads: only items actively
    downloading occupy a slot in the executor. Newly queued items are
    dispatched as slots free up.
    """

    def __init__(
        self,
        default_output_dir: str,
        max_concurrent: int = 2,
        state_callback: StateCallback | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> None:
        """
        Create a manager.

        Args:
            default_output_dir: Output directory used when a request does
                not supply one.
            max_concurrent: Maximum simultaneous active downloads.
            state_callback: Optional callback invoked on state changes.
            progress_callback: Optional callback invoked on progress.

        Raises:
            TypeError: if *default_output_dir* is not a string or
                *max_concurrent* is not an int.
            ValueError: if *default_output_dir* is empty or
                *max_concurrent* is less than 1.
        """
        if not isinstance(default_output_dir, str):
            raise TypeError("default_output_dir must be a string")
        if not default_output_dir.strip():
            raise ValueError("default_output_dir must not be empty")
        if not isinstance(max_concurrent, int) or isinstance(max_concurrent, bool):
            raise TypeError("max_concurrent must be an int")
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be at least 1")

        self._default_output_dir = default_output_dir
        self._max_concurrent = max_concurrent
        self._state_callback = state_callback
        self._progress_callback = progress_callback

        self._lock = threading.Lock()
        self._records: dict[str, DownloadRecord] = {}
        self._engines: dict[str, DownloadEngine] = {}
        self._pending_order: list[str] = []
        self._futures: dict[str, Future[None]] = {}
        # Download IDs whose worker slot has been acquired and not yet
        # released. Used solely for exact running-count accounting.
        self._dispatched: set[str] = set()
        # Thread identifiers of workers currently executing _run_worker.
        # Guarded by ``self._lock``. Used by shutdown() to detect whether
        # it is being called from one of the manager's own workers.
        self._worker_thread_ids: set[int] = set()
        self._running_count = 0
        self._shutdown = False

        # Executor is created lazily so importing and constructing a manager
        # does not spawn worker threads until the first download starts.
        # It is never set back to None, so every shutdown() call can invoke
        # its ``shutdown()`` method. ThreadPoolExecutor.shutdown is
        # idempotent: the first call initiates teardown, later calls with
        # wait=True still block until the workers drain.
        self._executor: ThreadPoolExecutor | None = None

    # -- public API: enqueue ------------------------------------------------

    def add_download(
        self,
        url: str,
        download_type: str = "video",
        quality: str = "best",
        output_dir: str | None = None,
    ) -> str:
        """
        Add a download request and return its stable ID.

        Args:
            url: A supported YouTube URL.
            download_type: ``"video"`` or ``"audio"``.
            quality: One of the supported quality strings.
            output_dir: Optional override of the manager's default directory.

        Returns:
            The newly assigned download ID.

        Raises:
            RuntimeError: if the manager has been shut down.
            TypeError: if *url* is not a string or *output_dir* is neither
                a string nor None.
            ValueError: if *url* is empty or *output_dir* is an empty string.
        """
        if not isinstance(url, str):
            raise TypeError("url must be a string")
        if not url.strip():
            raise ValueError("url must not be empty")
        if output_dir is not None and not isinstance(output_dir, str):
            raise TypeError("output_dir must be a string or None")
        if output_dir is not None and not output_dir.strip():
            raise ValueError("output_dir must not be empty")

        resolved_dir = output_dir if output_dir is not None else self._default_output_dir
        download_id = uuid.uuid4().hex
        snapshot: DownloadRecord | None = None

        with self._lock:
            if self._shutdown:
                raise RuntimeError("DownloadManager has been shut down")
            record = DownloadRecord(
                download_id=download_id,
                url=url,
                download_type=download_type,
                quality=quality,
                output_dir=resolved_dir,
            )
            self._records[download_id] = record
            self._pending_order.append(download_id)
            snapshot = _clone_record(record)

        self._notify_state(snapshot)
        self._dispatch_pending()
        return download_id

    # -- public API: cancellation ------------------------------------------

    def cancel(self, download_id: str) -> bool:
        """
        Cancel a pending or active download.

        - Pending downloads are removed from the queue and marked cancelled
          without starting a worker.
        - Active downloads are cancelled via their engine's ``cancel()``
          method. The state does not become cancelled until the engine
          confirms it.
        - Completed, failed or already-cancelled downloads are unaffected.

        Args:
            download_id: ID returned by :meth:`add_download`.

        Returns:
            True if a cancellation was requested or the item was already
            terminal; False if the ID is unknown.
        """
        snapshot: DownloadRecord | None = None
        engine: DownloadEngine | None = None

        with self._lock:
            record = self._records.get(download_id)
            if record is None:
                return False

            if record.state in _TERMINAL_STATES:
                return True

            if record.state == DownloadState.PENDING:
                if download_id in self._pending_order:
                    self._pending_order.remove(download_id)
                record.state = DownloadState.CANCELLED
                record.cancel_requested = True
                snapshot = _clone_record(record)
            else:
                # DOWNLOADING: record cancellation intent and route to the
                # engine if it is already registered. If the engine is not
                # yet registered, the worker will observe cancel_requested
                # under its registration lock and cancel before starting.
                # downloader.py's pre-start handshake (``_pre_cancel``)
                # ensures the request is honoured at download activation.
                record.cancel_requested = True
                engine = self._engines.get(download_id)

        if snapshot is not None:
            self._notify_state(snapshot)
        if engine is not None:
            engine.cancel()
        return True

    # -- public API: retrieval ---------------------------------------------

    def get_download(self, download_id: str) -> DownloadRecord | None:
        """Return a snapshot-copy of *download_id*'s record, or None."""
        with self._lock:
            record = self._records.get(download_id)
            if record is None:
                return None
            return _clone_record(record)

    def list_downloads(
        self,
        states: frozenset[DownloadState] | None = None,
    ) -> list[DownloadRecord]:
        """
        Return snapshot copies of all records, optionally filtered by state.

        Order follows insertion order.
        """
        with self._lock:
            records = list(self._records.values())
            if states is not None:
                records = [r for r in records if r.state in states]
            return [_clone_record(r) for r in records]

    def queue_status(self) -> dict[str, int]:
        """Return the number of records per state, plus worker info."""
        with self._lock:
            counts: dict[str, int] = {}
            for record in self._records.values():
                counts[record.state.value] = counts.get(record.state.value, 0) + 1
            counts["max_concurrent"] = self._max_concurrent
            counts["running"] = self._running_count
            counts["pending"] = counts.get("pending", 0)
            return counts

    def counts_by_state(self) -> dict[DownloadState, int]:
        """Return a mapping of state to record count."""
        with self._lock:
            counts: dict[DownloadState, int] = {state: 0 for state in DownloadState}
            for record in self._records.values():
                counts[record.state] += 1
            return counts

    # -- public API: removal ------------------------------------------------

    def remove(self, download_id: str) -> bool:
        """
        Remove a terminal record.

        Only completed, failed or cancelled downloads can be removed. Active
        and pending downloads return False and remain untouched.

        Returns:
            True if a record was removed; False otherwise.
        """
        with self._lock:
            record = self._records.get(download_id)
            if record is None:
                return False
            if record.state not in _TERMINAL_STATES:
                return False
            del self._records[download_id]
            self._futures.pop(download_id, None)
            return True

    def remove_terminal(self) -> int:
        """Remove all completed, failed and cancelled records. Returns count."""
        with self._lock:
            to_remove = [
                download_id
                for download_id, record in self._records.items()
                if record.state in _TERMINAL_STATES
            ]
            for download_id in to_remove:
                del self._records[download_id]
                self._futures.pop(download_id, None)
            return len(to_remove)

    # -- public API: shutdown ----------------------------------------------

    def shutdown(self, wait: bool = True) -> None:
        """
        Prevent new downloads and optionally wait for active ones.

        The first call performs one-time manager teardown:

        * Sets ``_shutdown`` so new downloads are rejected.
        * Marks every pending record ``CANCELLED`` and fires state callbacks.
        * Marks every active record ``cancel_requested`` and calls
          ``engine.cancel()`` on each registered engine. Thanks to
          ``downloader.py``'s pre-start handshake (``_pre_cancel``), engines
          registered but not yet started also observe the cancellation.

        Subsequent calls do **not** repeat engine cancellation or state
        callbacks; only executor shutdown is evaluated per call.

        Every call — first or subsequent — independently decides whether it
        must wait. If an executor exists, ``executor.shutdown()`` is always
        invoked:

        * ``wait=True`` when the caller asked to wait and is *not* one of
          this manager's worker threads.
        * ``wait=False`` when the caller is a manager worker thread, even if
          it asked to wait (a thread cannot join itself).
        * ``wait=False`` when the caller explicitly passed ``wait=False``.

        Because the executor reference is retained and
        ``ThreadPoolExecutor.shutdown`` is idempotent, a later external
        ``shutdown(wait=True)`` still blocks until all workers have drained,
        even if an earlier call used ``wait=False``.

        After shutdown, :meth:`add_download` raises ``RuntimeError``.
        """
        cancelled_snapshots: list[DownloadRecord] = []
        engines_to_cancel: list[DownloadEngine] = []
        executor: ThreadPoolExecutor | None
        called_from_worker: bool

        with self._lock:
            if not self._shutdown:
                self._shutdown = True

                # Cancel all pending items.
                for download_id in list(self._pending_order):
                    record = self._records.get(download_id)
                    if record is not None and record.state == DownloadState.PENDING:
                        record.state = DownloadState.CANCELLED
                        record.cancel_requested = True
                        cancelled_snapshots.append(_clone_record(record))
                self._pending_order.clear()

                # Mark active records so their engines will be cancelled.
                for record in self._records.values():
                    if record.state == DownloadState.DOWNLOADING:
                        record.cancel_requested = True

                # Collect registered engines for one-time cancellation.
                engines_to_cancel = list(self._engines.values())

            executor = self._executor
            called_from_worker = threading.get_ident() in self._worker_thread_ids

        # Notify callbacks outside the lock (first call only).
        for snapshot in cancelled_snapshots:
            self._notify_state(snapshot)

        # Cancel active engines outside the lock (first call only).
        for engine in engines_to_cancel:
            try:
                engine.cancel()
            except Exception:  # noqa: BLE001 - shutdown must not raise
                pass

        # Every call invokes executor.shutdown() if an executor exists.
        # The executor reference is never cleared, so a later external
        # wait=True call still blocks on drain. Never called under the lock.
        if executor is not None:
            effective_wait = wait and not called_from_worker
            executor.shutdown(wait=effective_wait)

    # -- internals ---------------------------------------------------------

    def _get_executor(self) -> ThreadPoolExecutor:
        """
        Return the lazily created executor (thread-safe).

        After shutdown, the existing executor (if any) is returned so callers
        see a consistent object; submissions will fail with RuntimeError.
        No new executor is ever created after shutdown begins.
        """
        with self._lock:
            if self._executor is None:
                if self._shutdown:
                    raise RuntimeError("DownloadManager has been shut down")
                self._executor = ThreadPoolExecutor(
                    max_workers=self._max_concurrent,
                    thread_name_prefix="videofetch-dl",
                )
            return self._executor

    def _dispatch_pending(self) -> None:
        """Start as many pending downloads as capacity allows."""
        records_to_start: list[DownloadRecord] = []

        with self._lock:
            if self._shutdown:
                return
            while self._running_count < self._max_concurrent and self._pending_order:
                download_id = self._pending_order.pop(0)
                record = self._records.get(download_id)
                if record is None or record.state != DownloadState.PENDING:
                    continue
                record.state = DownloadState.DOWNLOADING
                self._running_count += 1
                self._dispatched.add(download_id)
                records_to_start.append(record)
            snapshots = [_clone_record(r) for r in records_to_start]

        if not snapshots:
            return

        # Notify state changes outside the lock.
        for snapshot in snapshots:
            self._notify_state(snapshot)

        # Submit to the executor. If submission fails, restore the record
        # to a terminal state and release its slot exactly once.
        for record in records_to_start:
            download_id = record.download_id
            try:
                executor = self._get_executor()
                future = executor.submit(self._run_worker, download_id)
            except RuntimeError:
                self._fail_dispatch(download_id)
                continue

            self._register_future(download_id, future)

    def _register_future(self, download_id: str, future: Future[None]) -> None:
        """
        Register *future* for *download_id* and attach a cleanup callback.

        The Future is stored under the manager lock. A done callback removes
        it only when the dictionary still holds this exact Future, so a
        newer Future for the same download cannot be accidentally removed.
        The Future may complete before or immediately after registration;
        the done callback handles both cases, and the store checks
        ``done()`` under the lock to avoid leaving a stale entry.
        """
        def _cleanup(fut: Future[None]) -> None:
            with self._lock:
                if self._futures.get(download_id) is fut:
                    del self._futures[download_id]

        with self._lock:
            if future.done():
                # Worker already finished; do not leave a stale entry.
                self._futures.pop(download_id, None)
                already_done = True
            else:
                self._futures[download_id] = future
                already_done = False

        if already_done:
            return

        future.add_done_callback(_cleanup)

    def _fail_dispatch(self, download_id: str) -> None:
        """
        Handle a dispatched job whose submission to the executor failed.

        The record is moved to the appropriate terminal state: CANCELLED if
        shutdown or cancellation was requested, FAILED otherwise. The
        worker slot is released exactly once via :meth:`_release_slot_locked`.
        """
        snapshot: DownloadRecord | None = None
        with self._lock:
            record = self._records.get(download_id)
            cancel_outcome = self._shutdown or (
                record is not None and record.cancel_requested
            )
            if record is not None and record.state not in _TERMINAL_STATES:
                if cancel_outcome:
                    record.state = DownloadState.CANCELLED
                    record.error = "Download cancelled before start"
                    record.error_type = "DownloadCancelledError"
                else:
                    record.state = DownloadState.FAILED
                    record.error = "Executor is not accepting new work"
                    record.error_type = "RuntimeError"
                snapshot = _clone_record(record)
            self._release_slot_locked(download_id)
        if snapshot is not None:
            self._notify_state(snapshot)
        self._dispatch_pending()

    def _release_slot_locked(self, download_id: str) -> None:
        """
        Release the worker slot for *download_id* (must hold the lock).

        Idempotent: only the first call for a given ID decrements the
        counter. Guarantees exactly-once accounting per dispatched job.
        """
        if download_id in self._dispatched:
            self._dispatched.discard(download_id)
            self._running_count -= 1

    def _run_worker(self, download_id: str) -> None:
        """Execute a single download using a dedicated engine."""
        thread_id = threading.get_ident()
        with self._lock:
            self._worker_thread_ids.add(thread_id)

        try:
            engine: DownloadEngine | None = None
            try:
                with self._lock:
                    record = self._records.get(download_id)
                    if record is None or record.state != DownloadState.DOWNLOADING:
                        return
                    url = record.url
                    download_type = record.download_type
                    quality = record.quality
                    output_dir = record.output_dir

                engine = DownloadEngine(output_dir)

                # Register the engine and re-check cancellation/shutdown
                # under the lock. This closes the race where cancel() or
                # shutdown() ran between the pre-read above and engine
                # creation. If either requested cancellation,
                # engine.cancel() records a pre-start cancellation intent
                # (``_pre_cancel`` in downloader.py) that download()
                # honours atomically at activation.
                with self._lock:
                    self._engines[download_id] = engine
                    current = self._records.get(download_id)
                    cancel_now = self._shutdown or (
                        current is not None and current.cancel_requested
                    )

                if cancel_now:
                    try:
                        engine.cancel()
                    except Exception:  # noqa: BLE001 - best-effort cancel
                        pass

                def progress_cb(info: ProgressInfo) -> None:
                    snapshot: DownloadRecord | None = None
                    with self._lock:
                        current = self._records.get(download_id)
                        if current is not None:
                            current.progress = info
                            snapshot = _clone_record(current)
                    if snapshot is not None:
                        self._notify_progress(snapshot, info)

                result = engine.download(
                    url,
                    download_type=download_type,
                    quality=quality,
                    progress_callback=progress_cb,
                )

                snapshot: DownloadRecord | None = None
                with self._lock:
                    current = self._records.get(download_id)
                    if current is not None and current.state not in _TERMINAL_STATES:
                        current.state = DownloadState.COMPLETED
                        current.result = result
                        current.error = None
                        current.error_type = None
                        snapshot = _clone_record(current)
                if snapshot is not None:
                    self._notify_state(snapshot)

            except InvalidDownloadURLError as exc:
                self._finalize_failure(download_id, exc, DownloadState.FAILED)
            except DownloadCancelledError as exc:
                self._finalize_failure(download_id, exc, DownloadState.CANCELLED)
            except DownloadError as exc:
                self._finalize_failure(download_id, exc, DownloadState.FAILED)
            except Exception as exc:  # noqa: BLE001 - last-resort worker guard
                self._finalize_failure(download_id, exc, DownloadState.FAILED)
            finally:
                if engine is not None:
                    with self._lock:
                        self._engines.pop(download_id, None)
                self._on_worker_finished(download_id)
        finally:
            # Guarantee thread-tracking cleanup cannot be skipped, even if
            # _on_worker_finished() raises unexpectedly.
            with self._lock:
                self._worker_thread_ids.discard(thread_id)

    def _finalize_failure(
        self,
        download_id: str,
        exc: BaseException,
        state: DownloadState,
    ) -> None:
        """Record a terminal failure or cancellation for *download_id*."""
        snapshot: DownloadRecord | None = None
        with self._lock:
            record = self._records.get(download_id)
            if record is None:
                return
            # A late failure must not overwrite a completed record.
            if record.state in _TERMINAL_STATES:
                return
            record.state = state
            record.error = str(exc) or exc.__class__.__name__
            record.error_type = exc.__class__.__name__
            snapshot = _clone_record(record)
        if snapshot is not None:
            self._notify_state(snapshot)

    def _on_worker_finished(self, download_id: str) -> None:
        """Release the worker slot and dispatch more work."""
        with self._lock:
            self._release_slot_locked(download_id)
        self._dispatch_pending()

    # -- callback dispatch --------------------------------------------------

    def _notify_state(self, snapshot: DownloadRecord) -> None:
        """Invoke the state callback with a detached snapshot."""
        callback = self._state_callback
        if callback is None:
            return
        try:
            callback(snapshot)
        except Exception:  # noqa: BLE001 - caller callbacks are isolated
            pass

    def _notify_progress(
        self,
        snapshot: DownloadRecord,
        info: ProgressInfo,
    ) -> None:
        """Invoke the progress callback with a detached snapshot."""
        callback = self._progress_callback
        if callback is None:
            return
        try:
            callback(snapshot, info)
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _clone_record(record: DownloadRecord) -> DownloadRecord:
    """Return a detached copy of *record* for safe external consumption."""
    return DownloadRecord(
        download_id=record.download_id,
        url=record.url,
        download_type=record.download_type,
        quality=record.quality,
        output_dir=record.output_dir,
        state=record.state,
        progress=record.progress,
        result=record.result,
        error=record.error,
        error_type=record.error_type,
        cancel_requested=record.cancel_requested,
    )


