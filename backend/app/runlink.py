"""The GANIL run as the portal's run signal: other services attach and follow it.

NEON.md "Control services" / portal issue 43, through the shared `lilak_daq`
package: `GET /api/run` answers the run going (or the last one), and every
follower that subscribed (`POST /api/run/subscribe`) is pushed `start` and
`stop` the moment this service sees a run begin or end, and `init` when an
Init is sent from here.

The run boundary is the one the Run tab shows: read from the run-control logs
(monitor.py), so a run started from the GUI, a script or this page is followed
the same way. GANIL leads; it follows nobody, so an event sent to it is refused.

Each follower's answer (its own run number) is kept in `run_links.jsonl`
beside this service's data, so History can say which of their runs a GANIL
run produced.
"""

import json
import logging
import threading
import time

from . import config

log = logging.getLogger("ganil.runlink")

try:
    from lilak_daq import OPEN_PATHS, RunLink
except ImportError:  # the portal venv without the shared package: no attach, the rest works
    RunLink, OPEN_PATHS = None, set()
    log.warning("lilak_daq is not installed: other services cannot attach to this one")

_monitor = None
_links_lock = threading.Lock()


def _state() -> dict:
    """`{state, run, started, stopped}`: the run going, else the last one."""
    if _monitor is None:
        return {"state": "idle", "run": None, "started": None, "stopped": None}
    latest = next(iter(_monitor.attempts(limit=1)), None)
    if latest is None:
        return {"state": "idle", "run": None, "started": None, "stopped": None}
    return {
        "state": "running" if latest.is_live else "idle",
        "run": latest.run,
        "started": latest.started.isoformat(),
        "stopped": latest.stopped.isoformat() if latest.stopped else None,
    }


def _on_event(event: str, payload: dict):
    """GANIL leads; it does not follow (the package refuses unless attached)."""
    return None


def _links_file():
    return config.DATA_DIR / "run_links.jsonl"


def _on_linked(follower: str, reply: dict) -> None:
    """A follower answered a push with its own run: keep it against ours."""
    state = _state()
    line = {"at": time.time(), "run": state.get("run"), "started": state.get("started"),
            "follower": follower, "their_run": reply.get("run")}
    with _links_lock:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with _links_file().open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line) + "\n")


def links() -> dict[str, list[dict]]:
    """`{"<run>@<started>": [{follower, their_run}, …]}` for History."""
    out: dict[str, list[dict]] = {}
    try:
        lines = _links_file().read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for raw in lines:
        try:
            line = json.loads(raw)
        except ValueError:
            continue
        if line.get("their_run") is None:
            continue
        key = f"{line['run']}@{line['started']}"
        entries = out.setdefault(key, [])
        entries[:] = [e for e in entries if e["follower"] != line["follower"]] + [
            {"follower": line["follower"], "their_run": line["their_run"]}]
    return out


link = RunLink(config.DATA_DIR, _state, _on_event, _on_linked) if RunLink else None


def install(monitor) -> None:
    """Announce the run boundaries monitor.py sees."""
    global _monitor
    _monitor = monitor
    if link is None:
        return
    monitor.on_run_started.append(lambda attempt: link.announce("start", attempt.run))
    monitor.on_run_ended.append(lambda attempt: link.announce("stop", attempt.run))
