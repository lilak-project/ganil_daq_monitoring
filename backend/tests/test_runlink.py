"""GANIL as the run others attach to (lilak_daq): a follower subscribes, and is
pushed start and stop as the run-control log shows them.

    python tests/test_runlink.py      (portal venv, with lilak_daq installed)

The whole service runs on loopback under a temporary portal root, its logs in
a temporary acquisition tree; a stand-in follower is a bare RunLink.
"""

import os
import socket
import tempfile
import threading
import time
from pathlib import Path

root = Path(tempfile.mkdtemp())
acq = root / "acq"
(acq / "log").mkdir(parents=True)
(acq / "run").mkdir()
(acq / "log" / "rcc_gui.txt").write_text("")
(acq / "log" / "rcc.txt").write_text("")
os.environ.update(PORTAL_DATA_ROOT=str(root), PORTAL_SERVICE="ganil_daq_monitoring",
                  GANIL_ACQ_ROOT=str(acq), GANIL_DATA_DIR=str(root / "ganil_data"),
                  GANIL_POLL_INTERVAL="0.2", GANIL_START_SETTLE="0.2", RCC_PORT="1")

import uvicorn  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from lilak_daq import RunLink, _call  # noqa: E402


def serve(app, name):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    (root / name).mkdir(exist_ok=True)
    (root / name / ".port").write_text(str(port))
    (root / name / ".pid").write_text(str(os.getpid()))
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)


def wait(cond, what):
    for _ in range(100):
        if cond():
            return
        time.sleep(0.1)
    raise AssertionError(what)


def test_follow():
    from app.main import app as ganil

    serve(ganil, "ganil_daq_monitoring")

    # A follower: records what it is told, answers with its own run number.
    mine = {"state": "idle", "run": None, "started": None, "stopped": None}
    seen = []

    def on_event(event, payload):
        seen.append((event, payload["run"]))
        if event == "start":
            mine.update(state="running", run=f"m{payload['run']}", started=time.time(), linked=payload["key"])
        elif event == "stop":
            mine.update(state="idle", stopped=time.time())
        return mine["run"]

    follower = RunLink(root / "minicom" / "store", lambda: mine, on_event, me="minicom")
    app = FastAPI()
    app.include_router(follower.router())
    serve(app, "minicom")

    assert _call("portal://ganil_daq_monitoring/api/run")["state"] == "idle"
    follower.attach("ganil_daq_monitoring")
    assert "minicom" in _call("portal://ganil_daq_monitoring/api/run/link")["followers"]

    gui = acq / "log" / "rcc_gui.txt"
    with gui.open("a") as handle:
        handle.write("(10:00:00 - 29/11/2026) INFO - rcc_gui - Started run #301\nattach test\n"
                     "(10:00:01 - 29/11/2026) INFO - rcc_gui - (note closed)\n")
    wait(lambda: ("start", 301) in seen, f"start not pushed: {seen}")
    assert _call("portal://ganil_daq_monitoring/api/run")["state"] == "running"

    with gui.open("a") as handle:
        handle.write("(10:05:00 - 29/11/2026) INFO - rcc_gui - Stopped run #301\n")
    wait(lambda: ("stop", 301) in seen, f"stop not pushed: {seen}")

    # The follower's run number came back and is kept against GANIL's run, for History.
    from app import runlink
    wait(lambda: any(e["their_run"] == "m301" for v in runlink.links().values() for e in v), "link not kept")

    # Nobody but the attached leader may push to a follower; GANIL itself follows nobody.
    try:
        _call("portal://ganil_daq_monitoring/api/run/event", {"event": "start", "run": 1, "from": "x", "token": "y" * 20})
    except Exception as err:  # noqa: BLE001
        assert "403" in str(err), err
    else:
        raise AssertionError("GANIL accepted an event")


if __name__ == "__main__":
    test_follow()
    print("ok")
