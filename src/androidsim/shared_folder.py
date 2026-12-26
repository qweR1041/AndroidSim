"""Bidirectional shared folder bridge between Windows 11 host and Android guest."""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from .adb import AdbClient, AdbError, posix_quote
from .config import AndroidSimConfig
from .sandbox import SandboxEnforcer, SandboxViolationError


@dataclass
class SyncEntry:
    size: int
    mtime: float
    sha256: str = ""


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_temp_or_ignored(rel_posix: str) -> bool:
    name = rel_posix.rsplit("/", 1)[-1]
    low = name.lower()
    if name.startswith("~$") or name.startswith("."):
        return True
    if low in {"thumbs.db", "desktop.ini"} or low.endswith((".tmp", ".part", ".crdownload")):
        return True
    return False


class _HostChangeHandler(FileSystemEventHandler):
    def __init__(self, bridge: "SharedFolderBridge") -> None:
        self.bridge = bridge

    def on_created(self, event: Any) -> None:
        if not event.is_directory:
            self.bridge.enqueue_host_path(Path(event.src_path))

    def on_modified(self, event: Any) -> None:
        if not event.is_directory:
            self.bridge.enqueue_host_path(Path(event.src_path))


class SharedFolderBridge:
    """Two-way file sync between `config.shared_dir` and `config.android_shared_dir`."""

    def __init__(self, config: AndroidSimConfig, adb: AdbClient, sandbox: SandboxEnforcer) -> None:
        self.config = config
        self.adb = adb
        self.sandbox = sandbox
        self.host_dir = config.shared_dir.resolve()
        self.android_dir = config.android_shared_dir.rstrip("/")
        self._manifest_path = config.runtime_home / "shared_sync_state.json"
        self._lock = threading.Lock()
        self._known_host: dict[str, SyncEntry] = {}
        self._known_guest: dict[str, int] = {}
        self._pending_host: set[Path] = set()
        self._stop_event = threading.Event()
        self._observer: Observer | None = None
        self._thread: threading.Thread | None = None
        self._load_manifest()

    def _load_manifest(self) -> None:
        if not self._manifest_path.is_file():
            return
        try:
            raw = json.loads(self._manifest_path.read_text(encoding="utf-8"))
            for k, v in (raw.get("host") or {}).items():
                self._known_host[k] = SyncEntry(int(v["size"]), float(v["mtime"]), str(v.get("sha256", "")))
            for k, v in (raw.get("guest") or {}).items():
                self._known_guest[k] = int(v)
        except Exception:
            pass

    def _save_manifest_unlocked(self) -> None:
        try:
            self._manifest_path.parent.mkdir(parents=True, exist_ok=True)
            data = {
                "host": {k: asdict(v) for k, v in self._known_host.items()},
                "guest": self._known_guest,
            }
            self._manifest_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def ensure_ready(self) -> None:
        self.host_dir.mkdir(parents=True, exist_ok=True)
        if self.adb.is_online():
            self.adb.shell(f"mkdir -p {posix_quote(self.android_dir)}")

    def list_host_files(self) -> list[dict[str, object]]:
        self.host_dir.mkdir(parents=True, exist_ok=True)
        items: list[dict[str, object]] = []
        for path in sorted(self.host_dir.rglob("*")):
            if path.is_file():
                rel = path.relative_to(self.host_dir).as_posix()
                if _is_temp_or_ignored(rel):
                    continue
                st = path.stat()
                items.append({"path": rel, "size": st.st_size, "mtime": st.st_mtime})
        return items

    def list_android_files(self) -> list[dict[str, object]]:
        if not self.adb.is_online():
            return []
        q_dir = posix_quote(self.android_dir)
        cmd = f"if [ -d {q_dir} ]; then find {q_dir} -type f -exec stat -c '%s|%Y|%n' {{}} + 2>/dev/null; fi"
        res = self.adb.shell(cmd)
        if not res.ok or not res.stdout:
            return []
        items: list[dict[str, object]] = []
        prefix = self.android_dir + "/"
        for line in res.stdout.splitlines():
            parts = line.split("|", 2)
            if len(parts) != 3:
                continue
            size_s, mtime_s, full_path = parts
            if not full_path.startswith(prefix):
                continue
            rel = full_path[len(prefix) :]
            if _is_temp_or_ignored(rel):
                continue
            try:
                items.append({"path": rel, "size": int(size_s), "mtime": int(mtime_s)})
            except ValueError:
                continue
        return items

    def push_file(self, relative_path: str) -> dict[str, object]:
        """Push a file from host shared folder into Android shared folder and trigger media scan."""
        host_file = self.sandbox.validate_shared_path(relative_path, check_extension=False)
        if not host_file.is_file():
            raise FileNotFoundError(f"Host shared file not found: {relative_path}")
        self.sandbox.validate_file_size(host_file)

        rel_posix = host_file.relative_to(self.host_dir).as_posix()
        remote_path = f"{self.android_dir}/{rel_posix}"
        remote_parent = remote_path.rsplit("/", 1)[0]
        self.adb.shell(f"mkdir -p {posix_quote(remote_parent)}", check=True)
        self.adb.push(host_file, remote_path)
        file_uri = f"file://{remote_path}"
        self.adb.shell(
            f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d {posix_quote(file_uri)}"
        )

        st = host_file.stat()
        with self._lock:
            self._known_host[rel_posix] = SyncEntry(st.st_size, st.st_mtime, _sha256_file(host_file))
            self._known_guest[rel_posix] = st.st_size
            self._save_manifest_unlocked()
        return {"direction": "host_to_android", "path": rel_posix, "remote_path": remote_path, "size": st.st_size}

    def _precheck_remote_file_size(self, remote_path: str) -> None:
        """Verify remote file size on Android BEFORE pulling it onto the Windows host disk."""
        max_bytes = self.config.sandbox.max_shared_file_mb * 1024 * 1024
        res = self.adb.shell(f"stat -c '%s' {posix_quote(remote_path)} 2>/dev/null")
        if res.ok and res.stdout.strip().isdigit():
            remote_size = int(res.stdout.strip())
            if remote_size > max_bytes:
                raise SandboxViolationError(
                    f"Remote file exceeds sandbox limit ({self.config.sandbox.max_shared_file_mb} MB): {remote_path}"
                )

    def pull_file(self, relative_path: str) -> dict[str, object]:
        """Pull a file from Android shared folder into host shared folder (sandbox pre- & post-validated)."""
        host_file = self.sandbox.validate_shared_path(relative_path, check_extension=True)
        rel_posix = host_file.relative_to(self.host_dir).as_posix()
        remote_path = f"{self.android_dir}/{rel_posix}"

        self._precheck_remote_file_size(remote_path)
        self.adb.pull(remote_path, host_file)
        try:
            self.sandbox.validate_file_size(host_file)
        except SandboxViolationError:
            host_file.unlink(missing_ok=True)
            raise

        st = host_file.stat()
        with self._lock:
            self._known_host[rel_posix] = SyncEntry(st.st_size, st.st_mtime, _sha256_file(host_file))
            self._known_guest[rel_posix] = st.st_size
            self._save_manifest_unlocked()
        return {"direction": "android_to_host", "path": rel_posix, "local_path": str(host_file), "size": st.st_size}

    def sync_once(self) -> dict[str, list[str]]:
        """Perform one bidirectional reconciliation pass."""
        pushed: list[str] = []
        pulled: list[str] = []
        skipped: list[str] = []

        if not self.adb.is_online():
            return {"pushed": pushed, "pulled": pulled, "skipped": skipped}

        self.ensure_ready()
        host_files = {item["path"]: item for item in self.list_host_files()}
        guest_files = {item["path"]: item for item in self.list_android_files()}

        # 1. Host -> Android
        for rel, info in host_files.items():
            assert isinstance(rel, str)
            local_path = self.host_dir / rel
            try:
                self.sandbox.validate_file_size(local_path)
            except SandboxViolationError:
                skipped.append(rel)
                continue
            prev = self._known_host.get(rel)
            size = int(info["size"])  # type: ignore[arg-type]
            mtime = float(info["mtime"])  # type: ignore[arg-type]
            if rel not in guest_files or prev is None or prev.size != size or abs(prev.mtime - mtime) > 0.5:
                try:
                    self.push_file(rel)
                    pushed.append(rel)
                except (AdbError, SandboxViolationError, OSError):
                    skipped.append(rel)

        # 2. Android -> Host
        guest_files = {item["path"]: item for item in self.list_android_files()}
        for rel, info in guest_files.items():
            assert isinstance(rel, str)
            g_size = int(info["size"])  # type: ignore[arg-type]
            prev_g_size = self._known_guest.get(rel)
            if rel not in host_files or (prev_g_size is not None and prev_g_size != g_size):
                try:
                    self.pull_file(rel)
                    pulled.append(rel)
                except (AdbError, SandboxViolationError, OSError):
                    skipped.append(rel)

        return {"pushed": pushed, "pulled": pulled, "skipped": skipped}

    def enqueue_host_path(self, path: Path) -> None:
        with self._lock:
            self._pending_host.add(path)

    def start_background_sync(self, interval_sec: float = 8.0) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self.host_dir.mkdir(parents=True, exist_ok=True)
        handler = _HostChangeHandler(self)
        self._observer = Observer()
        self._observer.schedule(handler, str(self.host_dir), recursive=True)
        self._observer.start()

        def _loop() -> None:
            while not self._stop_event.is_set():
                try:
                    pending: list[Path] = []
                    with self._lock:
                        pending = list(self._pending_host)
                        self._pending_host.clear()
                    for p in pending:
                        if p.is_file() and self.adb.is_online():
                            try:
                                rel = p.resolve().relative_to(self.host_dir).as_posix()
                                if not _is_temp_or_ignored(rel):
                                    self.push_file(rel)
                            except Exception:
                                pass
                    if self.adb.is_online():
                        self.sync_once()
                except Exception:
                    pass
                self._stop_event.wait(interval_sec)

        self._thread = threading.Thread(target=_loop, name="AndroidSim-SharedSync", daemon=True)
        self._thread.start()

    def stop_background_sync(self) -> None:
        self._stop_event.set()
        if self._observer:
            self._observer.stop()
            self._observer.join(timeout=3.0)
            self._observer = None
        if self._thread:
            self._thread.join(timeout=3.0)
            self._thread = None
