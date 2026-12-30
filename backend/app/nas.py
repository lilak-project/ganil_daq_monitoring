"""The other place the DAQ may write its runs: a NAS folder (`config.NAS_DIR`; empty: no such choice).

Every storage actor writes `<its folder>` on this machine's disk, or `<NAS_DIR>/<the same folder's
name>` (cobo0, mutant...). rcc.py changes the path; this module says whether the NAS may be used.

The NAS is an NFS mount that waits for ever when its server is away ("hard"), so nothing here is
asked from the page's or the watch's own thread: one worker thread looks, the others read what it
last found, and an old answer counts as none.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from . import config
from .runs import DataFile, scan_data_files

log = logging.getLogger("ganil.nas")

#: An answer older than this counts as "does not answer".
STALE_S = 30
#: Below this much room no run is started onto the NAS.
MIN_FREE = 50e9
#: Programs of the DAQ that live where the storage actors do: one of them shows whether the NAS is there too.
INSIDE = ("gnarval_mfm_storer", "RunControlServer")

_lock = threading.Lock()
_state: dict = {"dir": "", "at": 0.0, "error": "not looked at yet", "free": None, "files": []}
_busy: threading.Thread | None = None


class NasError(RuntimeError):
    pass


def bounded(fn, timeout: float):
    """fn() in the one worker thread. A look still hanging is not joined by another."""
    global _busy
    out: dict = {}

    def run():
        try:
            out["value"] = fn()
        except Exception as err:  # noqa: BLE001 -- handed to the caller below
            out["error"] = err

    deadline = time.time() + timeout
    while True:
        with _lock:
            before = _busy
            if before is None or not before.is_alive():
                mine = _busy = threading.Thread(target=run, name="nas-look", daemon=True)
                mine.start()
                break
        before.join(max(0.0, deadline - time.time()))
        if before.is_alive():
            raise NasError("the NAS does not answer")
    mine.join(max(0.0, deadline - time.time()))
    if mine.is_alive():
        raise NasError("the NAS does not answer")
    if "error" in out:
        raise out["error"] if isinstance(out["error"], NasError) else NasError(f"the NAS: {out['error']}")
    return out["value"]


# ── paths ────────────────────────────────────────────────────────────────────

def norm(path: str | None) -> str:
    """A storage path as the RCC holds it: some are written with backslashes."""
    return (path or "").replace("\\", "/").rstrip("/")


def on_nas(path: str | None) -> bool:
    return bool(config.NAS_DIR) and norm(path).startswith(config.NAS_DIR + "/")


def there(path: str) -> str:
    """The NAS folder for a storage that writes `path` on this machine's disk."""
    name = norm(path).rsplit("/", 1)[-1]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise NasError(f"not a storage folder: {path!r}")
    return f"{config.NAS_DIR}/{name}"


def place(paths: list[str | None]) -> str | None:
    """local | nas | mixed, or None when the run control does not say."""
    if not paths or any(not p for p in paths):
        return None
    where = {on_nas(p) for p in paths}
    return "mixed" if len(where) > 1 else "nas" if where == {True} else "local"


def _book() -> Path:
    return config.DATA_DIR / "storage_paths.json"


def _books() -> dict:
    try:
        return json.loads(_book().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def remember(paths: dict[str, str]) -> None:
    """Each storage's own path, kept before it is moved to the NAS: the way back."""
    data = _books()
    data[str(config.ACQ_ROOT)] = {**remembered(), **paths}
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _book().with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(_book())


def remembered() -> dict[str, str]:
    return _books().get(str(config.ACQ_ROOT)) or {}


# ── is it there, for this service and for the DAQ ────────────────────────────

def _daq_root() -> str:
    """The DAQ's own view of the disks: "" on a machine without /proc (nothing in a container),
    /proc/<pid>/root of one of its programs otherwise. The host having the NAS says nothing about the container."""
    if not os.path.isdir("/proc/self"):
        return ""
    ours = os.stat("/proc/self/ns/mnt").st_ino
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            args = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
            if any(name in args for name in INSIDE) and os.stat(f"/proc/{pid}/ns/mnt").st_ino != ours:
                return f"/proc/{pid}/root"
        except OSError:
            continue
    raise NasError("the DAQ's programs are not up: cannot tell whether they see the NAS")


def _look() -> dict:
    folder = config.NAS_DIR
    if not os.path.isdir(folder):
        raise NasError(f"{folder} is not there on this machine")
    if not os.path.isdir(_daq_root() + folder):
        raise NasError(f"the DAQ's container does not see {folder}")
    return {"free": shutil.disk_usage(folder).free, "files": scan_data_files(Path(folder))}


def look() -> None:
    """One look, kept for view() and files()."""
    folder = config.NAS_DIR
    if not folder:
        return
    try:
        found, error = bounded(_look, 10), None
    except NasError as err:
        found, error = {"free": None}, str(err)
    if error and error != _state["error"]:
        log.warning("%s", error)
    if _state["dir"] != folder:
        found.setdefault("files", [])
    _state.update({"dir": folder, "at": time.time(), "error": error, **found})


def view() -> dict | None:
    """What the page and the interlock go by; None: no NAS is set."""
    if not config.NAS_DIR:
        return None
    s = dict(_state)
    error = s["error"]
    if s["dir"] != config.NAS_DIR:
        error = "not looked at yet"
    elif time.time() - s["at"] > STALE_S:
        error = "the NAS does not answer"
    elif not error and s["free"] < MIN_FREE:
        error = f"the NAS has only {s['free'] / 1e9:.0f} GB free"
    return {"dir": config.NAS_DIR, "ok": not error, "error": error, "free": s["free"]}


def files() -> list[DataFile]:
    """The run files last seen on the NAS (kept while it is away)."""
    return _state["files"] if config.NAS_DIR and _state["dir"] == config.NAS_DIR else []


def try_write(folders: list[str]) -> None:
    """Every folder made, written to, and the file seen from the DAQ's side; NasError otherwise."""
    def go():
        root = _daq_root()
        for folder in folders:
            os.makedirs(folder, exist_ok=True)
            probe = os.path.join(folder, f".ganil-{uuid.uuid4().hex}")
            try:
                with open(probe, "wb") as f:
                    f.write(b"\0" * 1_000_000)
                    f.flush()
                    os.fsync(f.fileno())
                if not os.path.exists(root + probe):
                    raise NasError(f"the DAQ's container does not see {folder}")
            finally:
                if os.path.exists(probe):
                    os.unlink(probe)
    bounded(go, 20)


_stop = threading.Event()


def _run(busy) -> None:
    while not _stop.is_set():
        try:
            look()
        except Exception:  # noqa: BLE001 -- the look must go on
            log.exception("NAS look")
        _stop.wait(3 if busy() else 10)


def start(busy) -> None:
    """`busy()`: are runs written there now (then it looks more often: the live run's size comes from it)."""
    _stop.clear()
    threading.Thread(target=_run, args=(busy,), name="nas-watch", daemon=True).start()


def stop() -> None:
    _stop.set()
