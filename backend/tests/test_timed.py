"""Timed runs and the automatic next run, against the fake run control.

    python tests/test_timed.py
"""

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ["GANIL_DATA_DIR"] = tempfile.mkdtemp()
os.environ["RCC_PORT"] = "16916"
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

import fake_rcc  # noqa: E402
from app import rcc, timed  # noqa: E402

RUNNING, READY = 3, 2


def code():
    return rcc.watch.read()["state"]["code"]


def test_timed():
    server = fake_rcc.serve(16916)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        fake_rcc.STATE.update(sm=2, ecc=None, run=200)
        w = rcc.watch

        # A timed run stops itself at the deadline.
        assert timed.start(60, "t")["ok"] and code() == RUNNING
        timed.tick(w.read())
        assert code() == RUNNING and 55 < timed.view()["remaining"] <= 60
        timed.set_remaining(600, "t")                               # longer
        assert timed.view()["remaining"] > 590
        timed.set_remaining(0, "t")                                 # shorter, to now: stops
        assert code() == READY and timed.view() is None
        assert rcc.audit()[0]["who"] == "timer"

        # Stop by hand: stops now, and the timer goes with it.
        timed.start(60, "t")
        assert w.command("stop", "t")["ok"] and timed.view() is None

        # Cancel the timer: the run goes on.
        timed.start(60, "t")
        timed.cancel("t")
        timed.tick(w.read())
        assert code() == RUNNING and timed.view() is None
        w.command("stop", "t")

        # The automatic next run: gap 30 s by default, its countdown shown, two more runs.
        timed.start(60, "t", repeat={"count": 2})
        assert timed.view()["repeat"] == {"gap": 30.0, "count": 2}
        timed.set_remaining(0, "t")
        v = timed.view()
        assert code() == READY and 29 < v["next_in"] <= 30 and "remaining" not in v
        s = timed.load(); s["next_start_at"] = time.time(); timed._save(s)   # the gap has passed
        timed.tick(w.read())
        assert code() == RUNNING and timed.view()["repeat"]["count"] == 1 and timed.view()["remaining"] > 55
        timed.set_remaining(0, "t")
        assert timed.view()["next_in"] > 0
        timed.cancel_next("t")                                      # and it starts nothing
        assert timed.view() is None and code() == READY

        # Last run of a count: nothing waits after it.
        timed.start(60, "t", repeat={"count": 0})
        timed.set_remaining(0, "t")
        assert timed.view() is None

        # A run stopped elsewhere (the GUI) clears the timer once it shows.
        timed.start(60, "t", repeat={"gap": 5})
        fake_rcc.STATE["sm"] = READY
        s = timed.load(); s["since"] -= 20; timed._save(s)
        timed.tick(w.read())
        assert timed.view() is None
    finally:
        server.shutdown()


def test_start_note():
    """A note in the box goes with Start, with a note already waiting kept before it."""
    rcc.set_next_note("saved first", "t")
    waiting = rcc.next_note()
    assert waiting["note"] == "saved first"
    rcc.next_note = lambda: waiting                               # no monitor here: the note still waits
    rcc.set_next_note(f"{waiting['note']}\ntyped", "t", at=time.time() - 2)
    last = [n for n in rcc.notes() if n.get("next")][-1]
    assert last["note"] == "saved first\ntyped" and last["at"] < time.time() - 1


def test_review_round():
    """lilak portal review 2026-12-03: A1 a stop refused is tried again, A2 a timer never
    stops another run, A3 lengths are finite and bounded, repeat checked."""
    server = fake_rcc.serve(16917)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        rcc.config.RCC_PORT = 16917
        fake_rcc.STATE.update(sm=2, ecc=None, run=300)
        w = rcc.watch
        # A3
        for bad in (float("nan"), float("inf"), -5, 0, 10 ** 9, "x"):
            try:
                timed.start(bad, "t")
            except ValueError:
                pass
            else:
                raise AssertionError(f"length {bad!r} taken")
        for rep in ([1, 2], {"count": -1}, {"count": 1.5}, {"gap": float("inf")}, {"count": True}):
            try:
                timed.start(60, "t", repeat=rep)
            except ValueError:
                pass
            else:
                raise AssertionError(f"repeat {rep!r} taken")
        assert code() == READY and timed.view() is None              # nothing started by a refused call
        # A2: the run's number is kept; another run going is never stopped
        timed.start(60, "t")
        assert timed.load()["run"] == 300
        fake_rcc.STATE["run"] = 301                                   # someone else's run now
        s = timed.load(); s["deadline"] = time.time() - 1; timed._save(s)
        timed.tick(w.read())
        assert code() == RUNNING and timed.view() is None              # dropped, not stopped
        assert "dropped" in rcc.audit()[0]["reply"]
        w.command("stop", "t")
        # A1: a stop that fails keeps the timer, and is tried again
        fake_rcc.STATE["run"] = 302
        timed.start(60, "t")
        real = w.command
        w.command = lambda verb, who, note="": {"ok": False, "blocked": True, "reply": "in a transition", "rcc": w.last()}
        s = timed.load(); s["deadline"] = time.time() - 1; timed._save(s)
        timed.tick(w.read())
        timed.tick(w.read())
        assert timed.load()["tries"] == 2 and code() == RUNNING
        assert any("stop not done (try 1)" in e["reply"] for e in rcc.audit(20))
        w.command = real
        timed.tick(w.read())                                          # the next one goes through
        assert code() == READY and timed.view() is None
        # set_remaining checks too
        timed.start(60, "t")
        for bad in (float("nan"), float("inf")):
            try:
                timed.set_remaining(bad, "t")
            except ValueError:
                pass
            else:
                raise AssertionError("time left taken")
        timed.set_remaining(0, "t")
        assert code() == READY
    finally:
        rcc.config.RCC_PORT = 16916
        server.shutdown()


def test_guards():
    """A4: no xcfg write during a transition; no moving the experiment under a run or a timer."""
    from app import settings
    rcc.watch._last = {"reachable": True, "state": {"code": 2, "transition": 1},
                       "equipment": [{"name": "ECC", "type": "eccore", "state": {"code": 2, "transition": 0}}]}
    assert "transition" in rcc.writes_blocked()
    try:
        rcc.ecc_undo("configure", "x", "y", "t")
    except rcc.RCCError as err:
        assert "transition" in str(err)
    else:
        raise AssertionError("written in a transition")
    rcc.watch._last["state"]["transition"] = 0
    rcc.watch._last["equipment"][0]["state"]["transition"] = 1
    assert "ECC" in rcc.writes_blocked()
    rcc.watch._last["equipment"][0]["state"]["transition"] = 0
    assert rcc.writes_blocked() is None
    cur = settings.current()
    settings.guard({"rcc_port": cur["rcc_port"], "rcc_poll": 9}, running=True, timed=False)   # no change: fine
    for running, timed_ in ((True, False), (False, True)):
        try:
            settings.guard({"rcc_port": int(cur["rcc_port"]) + 1}, running=running, timed=timed_)
        except PermissionError:
            pass
        else:
            raise AssertionError("port changed under a run")
    settings.guard({"rcc_port": int(cur["rcc_port"]) + 1}, running=False, timed=False)


def test_put_whole():
    """A4: a configuration file on this machine is replaced whole (temp file, rename), mode kept."""
    import os
    folder = tempfile.mkdtemp()
    path = os.path.join(folder, "configure-T.xcfg")
    open(path, "wb").write(b"old")
    os.chmod(path, 0o640)
    before = rcc.config.CONFIG_DIR
    rcc.config.CONFIG_DIR = folder
    try:
        rcc._put(path, b"new contents", None)
        assert open(path, "rb").read() == b"new contents" and os.stat(path).st_mode & 0o777 == 0o640
        assert os.listdir(folder) == ["configure-T.xcfg"]                # no temp file left
    finally:
        rcc.config.CONFIG_DIR = before


if __name__ == "__main__":
    test_timed()
    test_start_note()
    test_review_round()
    test_guards()
    test_put_whole()
    print("ok")
