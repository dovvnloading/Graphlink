"""Read-only local file/folder ingestion jobs for a workspace's knowledge collection.

Work (including directory walks, parsers, hashing/chunking and SQLite) runs
off the websocket event loop. All writes go to Graphlink's knowledge.db,
never to the folder a user selected through a native OS picker.
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from uuid import uuid4

from backend.attachments import AttachmentError, MAX_DOCUMENT_TEXT_CHARS
from backend.events import SessionBus
from backend.knowledge_chunking import chunk_text
from backend.knowledge_ingest import (
    IngestError, extract_text, file_extractor_version, is_supported_knowledge_file, snapshot_knowledge_file,
)
from backend.knowledge_store import (
    _connect, get_or_create_workspace_collection, known_watched_files, reconcile_watched_files,
    set_watched_folder_sync_result, track_watched_file, upsert_file_with_chunks,
)

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_JOB_BYTES = 500 * 1024 * 1024
MAX_JOB_FILES = 10_000
_EXCLUDED_DIRS = {
    ".git", "node_modules", "venv", ".venv", "virtualenv", ".virtualenv",
    "env", ".env", "venvs", ".venvs", "virtualenvs", "site-packages",
    "__pypackages__", "__pycache__", ".tox", ".mypy_cache", ".pytest_cache",
    ".hg", ".svn", ".idea",
}
_FINAL = {"completed", "cancelled", "failed"}


def _excluded_path(relative: Path) -> bool:
    return any(
        part.startswith(".") or part.casefold() in _EXCLUDED_DIRS
        for part in relative.parts
    )


@dataclass
class KnowledgeIngestJob:
    job_id: str
    kind: str
    workspace_id: int | None
    watched_folder_id: int | None = None
    status: str = "queued"
    files_total: int = 0
    files_processed: int = 0
    bytes_total: int = 0
    bytes_processed: int = 0
    added: int = 0
    updated: int = 0
    removed: int = 0
    duplicates: int = 0
    unchanged: int = 0
    skipped: int = 0
    failed_files: int = 0
    last_file: str = ""
    error: str = ""
    warnings: list[str] = field(default_factory=list)
    # Worker-only scan observations include oversized files, which must not
    # be mistaken for deletions. scan_complete is false for unreadable paths.
    observed_paths: set[str] = field(default_factory=set, repr=False)
    scan_root: Path | None = field(default=None, repr=False)
    # Canonical path equality alone cannot catch an unlink/recreate or rename
    # of a watched root at the same pathname.
    scan_root_identity: tuple[int, int] | None = field(default=None, repr=False)
    scan_complete: bool = True
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def change(self, **updates: object) -> None:
        with self.lock:
            for key, value in updates.items():
                setattr(self, key, value)

    def increment(self, **counts: int) -> None:
        with self.lock:
            for key, value in counts.items():
                setattr(self, key, getattr(self, key) + value)

    def warn(self, message: str) -> None:
        with self.lock:
            if len(self.warnings) < 10:
                self.warnings.append(message)

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "jobId": self.job_id, "kind": self.kind, "workspaceId": self.workspace_id,
                "watchedFolderId": self.watched_folder_id, "status": self.status, "filesTotal": self.files_total,
                "filesProcessed": self.files_processed,
                "bytesTotal": self.bytes_total, "bytesProcessed": self.bytes_processed,
                "added": self.added, "updated": self.updated, "removed": self.removed,
                "duplicates": self.duplicates,
                "unchanged": self.unchanged, "skipped": self.skipped,
                "failedFiles": self.failed_files, "lastFile": self.last_file,
                "error": self.error, "warnings": list(self.warnings),
                "cancelRequested": self.cancel_event.is_set(),
            }


def _collect_files(
    path: Path | list[Path], folder: bool, job: KnowledgeIngestJob, *, allowed_root: Path | None = None,
) -> list[tuple[Path, int]]:
    """Preflight the entire batch before any store mutation.

    Resolved paths stay within the chosen folder, even for symlink entries.
    Visit each real directory once (in-folder symlink cycles cannot loop).
    Over-limit jobs fail without partially importing their early files.
    Oversized individual files are skipped, and counted in the progress.
    """
    root = allowed_root.resolve(strict=True) if allowed_root is not None else None
    if folder:
        if isinstance(path, list):
            raise IngestError("A folder import accepts one selected directory.")
        root = path.expanduser().resolve(strict=True)
        if not root.is_dir():
            raise IngestError("The selected folder is not a directory.")
        if os.path.normcase(str(path.expanduser().absolute())) != os.path.normcase(str(root)):
            # Intents canonicalize the picker grant before scheduling. Never
            # rebase an already approved folder onto a new symlink target.
            raise IngestError("Selected or watched folder was redirected; reselect it.")

    job.scan_root = root
    if root is not None:
        info = root.stat()
        job.scan_root_identity = (info.st_dev, info.st_ino)
    else:
        job.scan_root_identity = None
    found: list[tuple[Path, int]] = []
    seen_files: set[Path] = set()
    checked = 0
    bytes_total = 0

    def add_file(candidate: Path) -> None:
        nonlocal checked, bytes_total
        if not is_supported_knowledge_file(candidate):
            return
        checked += 1
        if checked > MAX_JOB_FILES:
            raise IngestError("Import exceeds the 10,000-file job limit.")
        real = candidate.resolve(strict=True)
        if root is not None and not real.is_relative_to(root):
            if folder:
                job.increment(skipped=1)
                return
            raise IngestError("File is no longer inside the authorized workspace.")
        if folder and root is not None and _excluded_path(real.relative_to(root)):
            job.increment(skipped=1)
            return
        if real in seen_files:
            return
        seen_files.add(real)
        job.observed_paths.add(str(real))
        size = real.stat().st_size
        if size > MAX_FILE_BYTES:
            job.increment(skipped=1)
            job.warn(f"Skipped oversized file: {candidate.name} (25 MiB limit).")
            return
        bytes_total += size
        if bytes_total > MAX_JOB_BYTES:
            raise IngestError("Import exceeds the 500 MiB job limit.")
        found.append((real, size))

    if not folder:
        selected = path if isinstance(path, list) else [path]
        for item in selected:
            resolved = item.expanduser().resolve(strict=True)
            if root is None and resolved != item.expanduser().absolute():
                # The native picker/attachment path is canonicalized at its
                # call site. A later symlink cannot change that grant.
                raise IngestError("Selected file was redirected; reselect it.")
            if not resolved.is_file():
                raise IngestError("A selected file is not a regular file.")
            add_file(resolved)
    else:
        stack = [root]
        visited: set[Path] = set()
        while stack:
            if job.cancel_event.is_set():
                return []
            current = stack.pop()
            resolved_dir = current.resolve(strict=True)
            if resolved_dir in visited or not resolved_dir.is_relative_to(root):
                continue
            visited.add(resolved_dir)
            try:
                with os.scandir(current) as iterator:
                    entries = sorted(iterator, key=lambda entry: entry.name.casefold())
            except OSError as exc:
                job.change(scan_complete=False)
                job.increment(skipped=1)
                job.warn(f"Skipped unreadable directory {current.name}: {exc}")
                continue
            for entry in entries:
                if job.cancel_event.is_set():
                    return []
                candidate = Path(entry.path)
                try:
                    if entry.is_dir(follow_symlinks=True):
                        if entry.name.startswith(".") or entry.name.casefold() in _EXCLUDED_DIRS:
                            continue
                        target = candidate.resolve(strict=True)
                        if target.is_relative_to(root) and not _excluded_path(target.relative_to(root)):
                            stack.append(target)
                        else:
                            job.increment(skipped=1)
                        continue
                    if entry.name.startswith("."):
                        continue  # do not inadvertently import .env, secrets, or metadata
                    if entry.is_file(follow_symlinks=True):
                        add_file(candidate)
                except (OSError, RuntimeError) as exc:
                    job.change(scan_complete=False)
                    job.increment(skipped=1)
                    job.warn(f"Skipped unreadable item {entry.name}: {exc}")

    job.change(files_total=len(found), bytes_total=bytes_total)
    return found


class KnowledgeIngestManager:
    """One active job per session; completed jobs remain queryable on reconnect."""

    def __init__(
        self, bus: SessionBus, db_path: Path,
        on_completed: Callable[[int | None], object] | None = None,
    ):
        self._bus = bus
        self._db_path = db_path
        self._on_completed = on_completed
        self._jobs: dict[str, KnowledgeIngestJob] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._last_event = 0.0

    def snapshot(self) -> dict:
        return {"jobs": [job.snapshot() for job in self._jobs.values()]}

    def start(
        self, path: str | list[str], *, folder: bool, workspace_id: int | None,
        watched_folder_id: int | None = None,
        allowed_root: Path | None = None,
    ) -> dict:
        if any(job.snapshot()["status"] not in _FINAL for job in self._jobs.values()):
            raise IngestError("An import is already running in this window.")
        # Callers must resolve paths through a native picker, a staged
        # attachment ID, or an authorized workspace root before starting.
        for job_id, old in list(self._jobs.items()):
            if len(self._jobs) <= 10:
                break
            if old.snapshot()["status"] in _FINAL:
                del self._jobs[job_id]
        job = KnowledgeIngestJob(
            uuid4().hex, "watched-folder" if watched_folder_id is not None else ("folder" if folder else "file"),
            workspace_id, watched_folder_id=watched_folder_id,
        )
        self._jobs[job.job_id] = job
        self._loop = asyncio.get_running_loop()
        selected = [Path(value) for value in path] if isinstance(path, list) else Path(path)
        task = asyncio.create_task(asyncio.to_thread(self._run, job, selected, folder, allowed_root))
        self._tasks[job.job_id] = task
        task.add_done_callback(lambda _, job_id=job.job_id: self._tasks.pop(job_id, None))
        self._emit(force=True)
        return {"jobId": job.job_id, "status": "queued"}

    def cancel(self, job_id: str) -> dict:
        job = self._jobs.get(job_id)
        if job is None:
            raise IngestError("Unknown import job.")
        if job.snapshot()["status"] not in _FINAL:
            job.cancel_event.set()
            self._emit(force=True)
        return job.snapshot()

    def _emit(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_event < 0.15:
            return
        self._last_event = now
        if self._loop is None:
            return

        def publish() -> None:
            asyncio.create_task(self._bus.publish("knowledge-ingest"))

        try:
            self._loop.call_soon_threadsafe(publish)
        except RuntimeError:
            pass  # the session/event loop was disposed during shutdown

    def _run(
        self, job: KnowledgeIngestJob, path: Path | list[Path], folder: bool,
        allowed_root: Path | None = None,
    ) -> None:
        # A folder can contain thousands of files. Opening/migrating SQLite
        # per file used to dominate ingestion even though each file's write
        # is already independently transaction-safe.
        ingest_connection = None

        def check_authorized_root() -> Path | None:
            root = job.scan_root
            if root is None:
                return None
            try:
                info = root.stat()
                same_root = (
                    root.resolve(strict=True) == root
                    and (info.st_dev, info.st_ino) == job.scan_root_identity
                )
            except (OSError, RuntimeError) as exc:
                job.change(scan_complete=False)
                raise IngestError("Authorized folder disappeared during import.") from exc
            if not same_root:
                job.change(scan_complete=False)
                raise IngestError("Authorized folder was replaced or redirected during import.")
            return root

        try:
            job.change(status="scanning")
            self._emit(force=True)
            files = _collect_files(path, folder, job, allowed_root=allowed_root)
            check_authorized_root()  # reject a root swapped during enumeration
            if job.cancel_event.is_set():
                job.change(status="cancelled")
                return
            job.change(status="running")
            self._emit(force=True)
            collection_id = (
                get_or_create_workspace_collection(self._db_path, job.workspace_id)
                if job.workspace_id is not None else 0
            )
            watch_id = job.watched_folder_id
            known = known_watched_files(self._db_path, watch_id, collection_id) if watch_id is not None else {}
            present = set(job.observed_paths)
            ingest_connection = _connect(self._db_path)
            for file, planned_size in files:
                if job.cancel_event.is_set():
                    break
                try:
                    # Pin the authorized root and canonical file from
                    # preflight; never rebase either after a link swap.
                    root = check_authorized_root()
                    actual = file.resolve(strict=True)
                    if actual != file or (root is not None and (
                        not actual.is_relative_to(root)
                        or (folder and _excluded_path(actual.relative_to(root)))
                    )):
                        job.change(scan_complete=False)
                        raise IngestError("File changed into a link or left the authorized folder.")
                    before = actual.stat()
                    if before.st_size != planned_size:
                        raise IngestError("File changed since the import was scanned; retry the import.")
                    if before.st_size > MAX_FILE_BYTES:
                        raise IngestError("File exceeds the 25 MiB limit.")
                    extractor_version = file_extractor_version(actual)
                    stamp = (before.st_size, before.st_mtime_ns, extractor_version)
                    if watch_id is not None and known.get(str(actual)) == stamp:
                        # Reuse only a current-extractor stamp whose source is
                        # still indexed. Legacy HTML must be parsed again even
                        # if neither its size nor its modification time changed.
                        job.increment(unchanged=1)
                    else:
                        # Parse an immutable, private snapshot opened without
                        # following any symlinks, including swapped parents.
                        with snapshot_knowledge_file(actual) as snapshot:
                            text, mime = extract_text(snapshot)
                        check_authorized_root()  # before writing indexed content
                        if actual.stat().st_size != before.st_size or actual.stat().st_mtime_ns != before.st_mtime_ns:
                            raise IngestError("File changed while being read; retry the import.")
                        if len(text) > MAX_DOCUMENT_TEXT_CHARS:
                            raise IngestError("Extracted text exceeds the indexing limit.")
                        if not text.strip():
                            raise IngestError("File contains no indexable text.")
                        chunks = chunk_text(text)
                        if not chunks:
                            raise IngestError("File contains no indexable text.")
                        if job.cancel_event.is_set():
                            break
                        result = upsert_file_with_chunks(
                            self._db_path, source_uri=str(actual), title=actual.name,
                            mime=mime, text=text, chunks=chunks, collection_id=collection_id,
                            size_bytes=planned_size, connection=ingest_connection,
                        )
                        if watch_id is not None:
                            track_watched_file(
                                self._db_path, watch_id, str(actual),
                                size_bytes=before.st_size, mtime_ns=before.st_mtime_ns,
                                extractor_version=extractor_version,
                            )
                        key = {
                            "added": "added", "updated": "updated", "duplicate": "duplicates",
                            "unchanged": "unchanged",
                        }[result.action]
                        job.increment(**{key: 1})
                except (OSError, AttachmentError, IngestError, RuntimeError, ValueError) as exc:
                    job.increment(failed_files=1)
                    job.warn(f"{file.name}: {exc}")
                job.increment(files_processed=1, bytes_processed=planned_size)
                job.change(last_file=file.name)
                self._emit()
            if not job.cancel_event.is_set() and watch_id is not None:
                # Never prune the original watch's index if that path now
                # identifies a different directory, even without a symlink.
                check_authorized_root()
                # Only unreadable entries make a scan incomplete. Oversized
                # and deliberately excluded items do not hide other deletions;
                # observed_paths also retains the names of oversized files.
                removed = reconcile_watched_files(
                    self._db_path, watch_id, collection_id, present,
                    prune=job.scan_complete,
                )
                job.increment(removed=removed)
            if job.cancel_event.is_set():
                job.change(status="cancelled")
            elif (
                self._on_completed is None or self._loop is None
                or not (job.snapshot()["added"] or job.snapshot()["updated"])
            ):
                job.change(status="completed")
            # A changed import stays "running" until its loop callback has
            # scheduled downstream work; callers must not see "completed"
            # while an automatic embedding run is still pending.
        except (OSError, IngestError, RuntimeError) as exc:
            job.change(status="cancelled" if job.cancel_event.is_set() else "failed", error=str(exc))
        except Exception:
            # Do not expose untrusted parser stack traces on the websocket.
            job.change(status="failed", error="Import failed unexpectedly. See graphlink.log.")
            import logging
            logging.getLogger(__name__).exception("knowledge import job failed")
        finally:
            if ingest_connection is not None:
                ingest_connection.close()
            if job.watched_folder_id is not None:
                row = job.snapshot()
                if row["status"] != "cancelled":
                    error = row["error"]
                    if row["failedFiles"]:
                        error = (
                            f'{row["failedFiles"]} file(s) failed: ' + "; ".join(row["warnings"][:3])
                        )
                    elif row["skipped"] and not error:
                        error = f'{row["skipped"]} item(s) skipped during watched folder scan.'
                    try:
                        set_watched_folder_sync_result(
                            self._db_path, job.watched_folder_id,
                            completed=row["status"] == "completed", error=error,
                        )
                    except Exception:
                        import logging
                        logging.getLogger(__name__).exception("could not persist watched folder sync result")
            self._emit(force=True)
            outcome = job.snapshot()
            if outcome["status"] == "running" and self._on_completed is not None and self._loop is not None:
                # The worker's DB connection is closed at this point. Run the
                # follow-up on the owning loop *before* reporting completion:
                # otherwise a manual resume can race the automatic embedding
                # schedule and create a duplicate job.
                def finish_on_loop() -> None:
                    try:
                        self._on_completed(job.workspace_id)
                    except Exception:
                        import logging
                        logging.getLogger(__name__).exception("knowledge import completion callback failed")
                    finally:
                        job.change(status="completed")
                        self._emit(force=True)

                try:
                    self._loop.call_soon_threadsafe(finish_on_loop)
                except RuntimeError:
                    # A disposed session cannot schedule more embeddings.
                    job.change(status="completed")
                    self._emit(force=True)
