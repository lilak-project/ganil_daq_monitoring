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


if __name__ == "__main__":
    test_timed()
    test_start_note()
    print("ok")
