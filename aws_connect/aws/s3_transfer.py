"""boto3-backed S3 transfer engine running on a background QThread.

Supports three operation types, all multithreaded with a configurable worker
count:

* ``download`` — copy selected objects/folders to a local directory.
* ``upload``   — copy selected local files/folders to a bucket prefix.
* ``sync``     — mirror a local directory and a remote prefix in either
  direction, optionally deleting extraneous files at the destination.

Individual-file transfers use plain copy semantics; whole-folder transfers and
the dedicated sync operation skip unchanged files (compared by size and
modification time).
"""

import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from boto3.s3.transfer import TransferConfig
from PyQt6.QtCore import QThread, pyqtSignal

from .s3_paths import download_path

logger = logging.getLogger(__name__)


class TransferCancelled(Exception):
    """Raised internally to abort an in-flight transfer."""


def _norm_mtime(dt):
    """Return a POSIX timestamp for a (possibly tz-aware) datetime, or 0."""
    if dt is None:
        return 0.0
    try:
        return dt.timestamp()
    except (OSError, OverflowError, ValueError):
        return 0.0


class S3TransferWorker(QThread):
    """Run an S3 transfer operation off the UI thread.

    Signals:
        progress(done_bytes, total_bytes, current_name)
        file_done(name)
        completed(summary_dict)
        failed(exception)
    """

    progress = pyqtSignal("qlonglong", "qlonglong", str)
    file_done = pyqtSignal(str)
    completed = pyqtSignal(dict)
    failed = pyqtSignal(object)

    def __init__(self, s3client, op, threads=8, parent=None):
        super().__init__(parent)
        self._s3 = s3client
        self._op = op
        self._threads = max(1, int(threads))
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._done_bytes = 0
        self._total_bytes = 0
        self._files_done = 0
        self._files_total = 0
        self._skipped = 0

    # -- public API ----------------------------------------------------

    def cancel(self):
        """Request cancellation; in-flight files abort at the next callback."""
        self._cancel.set()

    @property
    def cancelled(self):
        return self._cancel.is_set()

    # -- thread entry --------------------------------------------------

    def run(self):
        try:
            op_type = self._op.get("type")
            if op_type == "download":
                summary = self._run_download()
            elif op_type == "upload":
                summary = self._run_upload()
            elif op_type == "sync":
                summary = self._run_sync()
            else:
                raise ValueError(f"Unknown transfer operation: {op_type}")
            self.completed.emit(summary)
        except TransferCancelled:
            self.completed.emit({"cancelled": True, "files": self._files_done, "skipped": self._skipped})
        except Exception as e:  # noqa: BLE001 — surface to UI
            self.failed.emit(e)

    # -- progress bookkeeping ------------------------------------------

    def _add_progress(self, n, name):
        if self._cancel.is_set():
            raise TransferCancelled()
        with self._lock:
            self._done_bytes += n
            done = self._done_bytes
        self.progress.emit(done, self._total_bytes, name)

    def _make_callback(self, name):
        def _cb(bytes_amount):
            self._add_progress(bytes_amount, name)

        return _cb

    def _config(self):
        return TransferConfig(max_concurrency=self._threads)

    def _check_cancel(self):
        if self._cancel.is_set():
            raise TransferCancelled()

    # -- download ------------------------------------------------------

    def _run_download(self):
        bucket = self._op["bucket"]
        base_prefix = self._op.get("base_prefix", "")
        dest_dir = self._op["dest_dir"]
        skip_unchanged = self._op.get("skip_unchanged", False)

        # Build the flat file plan: (key, local_path, size, last_modified)
        plan = []
        for sel in self._op.get("selections", []):
            self._check_cancel()
            if sel.get("type") == "folder":
                prefix = sel["prefix"]
                for obj in self._s3.list_all_objects(bucket, prefix):
                    plan.append(
                        (
                            obj["Key"],
                            download_path(dest_dir, obj["Key"], base_prefix),
                            obj.get("Size", 0),
                            obj.get("LastModified"),
                        )
                    )
            else:
                key = sel["key"]
                plan.append(
                    (key, download_path(dest_dir, key, base_prefix), sel.get("size", 0), sel.get("last_modified"))
                )

        return self._execute_downloads(bucket, plan, skip_unchanged)

    def _execute_downloads(self, bucket, plan, skip_unchanged):
        # Filter unchanged files when requested.
        filtered = []
        for key, local_path, size, last_modified in plan:
            if skip_unchanged and self._local_is_current(local_path, size, last_modified):
                self._skipped += 1
                continue
            filtered.append((key, local_path, size))

        self._total_bytes = sum(s for _, _, s in filtered)
        self._files_total = len(filtered)
        client = self._s3.client_for_bucket(bucket)
        config = self._config()

        def _download_one(item):
            key, local_path, _size = item
            self._check_cancel()
            os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
            name = os.path.basename(local_path)
            try:
                client.download_file(bucket, key, local_path, Callback=self._make_callback(name), Config=config)
            except TransferCancelled:
                self._cleanup_partial(local_path)
                raise
            return name

        return self._run_pool(filtered, _download_one)

    def _local_is_current(self, local_path, size, last_modified):
        try:
            st = os.stat(local_path)
        except OSError:
            return False
        if st.st_size != size:
            return False
        return st.st_mtime >= _norm_mtime(last_modified)

    @staticmethod
    def _cleanup_partial(path):
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            logger.debug("Could not remove partial file %s", path)

    # -- upload --------------------------------------------------------

    def _run_upload(self):
        bucket = self._op["bucket"]
        dest_prefix = self._op.get("dest_prefix", "")
        skip_unchanged = self._op.get("skip_unchanged", False)

        # Build the flat file plan: (local_path, key, size)
        plan = []
        for path in self._op.get("paths", []):
            self._check_cancel()
            if os.path.isdir(path):
                root_name = os.path.basename(os.path.normpath(path))
                for dirpath, _dirs, filenames in os.walk(path):
                    for fname in filenames:
                        local = os.path.join(dirpath, fname)
                        rel = os.path.relpath(local, path)
                        key = dest_prefix + root_name + "/" + rel.replace(os.sep, "/")
                        plan.append((local, key, os.path.getsize(local)))
            elif os.path.isfile(path):
                key = dest_prefix + os.path.basename(path)
                plan.append((path, key, os.path.getsize(path)))

        return self._execute_uploads(bucket, plan, skip_unchanged)

    def _execute_uploads(self, bucket, plan, skip_unchanged):
        client = self._s3.client_for_bucket(bucket)
        remote_index = {}
        if skip_unchanged:
            remote_index = self._remote_object_index(bucket, plan)

        filtered = []
        for local, key, size in plan:
            remote = remote_index.get(key)
            if (
                skip_unchanged
                and remote is not None
                and remote.get("Size", 0) == size
                and _norm_mtime(remote.get("LastModified")) >= os.path.getmtime(local)
            ):
                self._skipped += 1
                continue
            filtered.append((local, key, size))

        self._total_bytes = sum(s for _, _, s in filtered)
        self._files_total = len(filtered)
        config = self._config()

        def _upload_one(item):
            local, key, _size = item
            self._check_cancel()
            name = os.path.basename(local)
            client.upload_file(local, bucket, key, Callback=self._make_callback(name), Config=config)
            return name

        return self._run_pool(filtered, _upload_one)

    def _remote_object_index(self, bucket, plan):
        """Map existing remote keys to metadata for prefixes touched by plan."""
        prefixes = set()
        for _local, key, _size in plan:
            prefixes.add(key.rsplit("/", 1)[0] + "/" if "/" in key else "")
        index = {}
        for prefix in prefixes:
            for obj in self._s3.list_all_objects(bucket, prefix):
                index[obj["Key"]] = obj
        return index

    # -- sync ----------------------------------------------------------

    def _run_sync(self):
        bucket = self._op["bucket"]
        direction = self._op["direction"]  # "down" or "up"
        if direction not in ("down", "up"):
            raise ValueError(f"Unknown sync direction: {direction}")
        local_dir = self._op["local_dir"]
        remote_prefix = self._op.get("remote_prefix", "")
        if remote_prefix and not remote_prefix.endswith("/"):
            remote_prefix += "/"
        delete_extraneous = self._op.get("delete_extraneous", False)

        remote = {
            obj["Key"][len(remote_prefix) :]: obj
            for obj in self._s3.list_all_objects(bucket, remote_prefix)
            if obj["Key"][len(remote_prefix) :]
        }
        local = {}
        if os.path.isdir(local_dir):
            for dirpath, _dirs, filenames in os.walk(local_dir):
                for fname in filenames:
                    full = os.path.join(dirpath, fname)
                    rel = os.path.relpath(full, local_dir).replace(os.sep, "/")
                    local[rel] = full

        if direction == "down":
            return self._sync_download(bucket, remote_prefix, local_dir, remote, local, delete_extraneous)
        return self._sync_upload(bucket, remote_prefix, local_dir, remote, local, delete_extraneous)

    def _sync_download(self, bucket, remote_prefix, local_dir, remote, local, delete_extraneous):
        plan = []
        for rel, obj in remote.items():
            local_path = download_path(local_dir, rel)
            if self._local_is_current(local_path, obj.get("Size", 0), obj.get("LastModified")):
                self._skipped += 1
                continue
            plan.append((obj["Key"], local_path, obj.get("Size", 0)))

        self._total_bytes = sum(s for _, _, s in plan)
        self._files_total = len(plan)
        client = self._s3.client_for_bucket(bucket)
        config = self._config()

        def _download_one(item):
            key, local_path, _size = item
            self._check_cancel()
            os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
            name = os.path.basename(local_path)
            try:
                client.download_file(bucket, key, local_path, Callback=self._make_callback(name), Config=config)
            except TransferCancelled:
                self._cleanup_partial(local_path)
                raise
            return name

        summary = self._run_pool(plan, _download_one)
        if delete_extraneous and not self._cancel.is_set():
            removed = 0
            for rel, full in local.items():
                if rel not in remote:
                    try:
                        os.remove(full)
                        removed += 1
                    except OSError:
                        logger.debug("Could not delete extraneous local file %s", full)
            summary["deleted"] = removed
        return summary

    def _sync_upload(self, bucket, remote_prefix, local_dir, remote, local, delete_extraneous):
        plan = []
        for rel, full in local.items():
            size = os.path.getsize(full)
            obj = remote.get(rel)
            if (
                obj is not None
                and obj.get("Size", 0) == size
                and _norm_mtime(obj.get("LastModified")) >= os.path.getmtime(full)
            ):
                self._skipped += 1
                continue
            plan.append((full, remote_prefix + rel, size))

        self._total_bytes = sum(s for _, _, s in plan)
        self._files_total = len(plan)
        client = self._s3.client_for_bucket(bucket)
        config = self._config()

        def _upload_one(item):
            full, key, _size = item
            self._check_cancel()
            name = os.path.basename(full)
            client.upload_file(full, bucket, key, Callback=self._make_callback(name), Config=config)
            return name

        summary = self._run_pool(plan, _upload_one)
        if delete_extraneous and not self._cancel.is_set():
            extraneous = [remote_prefix + rel for rel in remote if rel not in local]
            if extraneous:
                summary["deleted"] = self._s3.delete_keys(bucket, extraneous)
        return summary

    # -- shared pool runner --------------------------------------------

    def _run_pool(self, items, func):
        if not items:
            return {"files": 0, "bytes": 0, "skipped": self._skipped, "cancelled": False}
        errors = []
        with ThreadPoolExecutor(max_workers=self._threads) as executor:
            futures = {executor.submit(func, item): item for item in items}
            for future in as_completed(futures):
                if self._cancel.is_set():
                    break
                try:
                    name = future.result()
                except TransferCancelled:
                    break
                except Exception as e:  # noqa: BLE001
                    errors.append(e)
                    continue
                with self._lock:
                    self._files_done += 1
                self.file_done.emit(name)
        if errors and not self._cancel.is_set():
            raise errors[0]
        return {
            "files": self._files_done,
            "bytes": self._done_bytes,
            "skipped": self._skipped,
            "cancelled": self._cancel.is_set(),
        }
