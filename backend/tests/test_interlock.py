"""The run-control interlock (rcc.gates), state by state, and the next run's note.

    python tests/test_interlock.py
"""

import os
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

os.environ["GANIL_DATA_DIR"] = tempfile.mkdtemp()
os.environ["RCC_PORT"] = "16915"
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

import fake_rcc  # noqa: E402
from app import rcc  # noqa: E402

VERBS = ["init", "breakup", "ecc-init", "ecc-breakup", "storage-on", "storage-off", "start", "stop"]


def snap(code, ecc, transition=0, error=0, storage=(True, True)):
    return {"reachable": True, "run_number": 7,
            "state": {"code": code, "name": rcc.STATES[code], "transition": transition, "error": error},
            "equipment": [{"name": "ECC", "type": "eccore", "state": {"code": ecc}}]
            + [{"name": f"Storage[{i}]", "type": "storage", "state": {"code": code}, "storage_on": on} for i, on in enumerate(storage)]}


def allowed(s):
    return sorted(v for v, why in rcc.gates(s).items() if why is None)


def test_states():
    O, I, R, RUN, P, E = 0, 1, 2, 3, 4, 5
    # 1, 3, 4: broken up -- Init (no Breakup, no ECC keys, no Start/Stop), and storage off while it is on
    assert allowed(snap(I, I)) == ["init", "storage-off"]
    assert allowed(snap(O, O, storage=(False, False))) == ["init", "storage-on"]
    assert allowed(snap(I, R)) == ["init", "storage-off"]          # ECC keys off even if the ECC says READY
    assert allowed(snap(I, I, storage=())) == ["init"]              # no storage actor: no storage keys
    # 2: the ECC alone broken up -- ECC init, and storage
    assert allowed(snap(R, I)) == ["ecc-init", "storage-off"]
    assert allowed(snap(R, O, storage=(True, False))) == ["ecc-init", "storage-off", "storage-on"]
    # 1: initialized -- Breakup, not Init; Start when READY; the storage key that changes something
    assert allowed(snap(R, R)) == sorted(["breakup", "ecc-breakup", "storage-off", "start"])
    assert allowed(snap(R, R, storage=(False, False))) == sorted(["breakup", "ecc-breakup", "storage-on", "start"])
    # 5: a run going -- Stop only
    assert allowed(snap(RUN, RUN)) == ["stop"]
    assert allowed(snap(P, P)) == ["stop"]
    # an error: the way out only; a transition: nothing; unreachable: nothing
    assert allowed(snap(E, R)) == ["breakup", "ecc-breakup", "storage-off"]
    assert allowed(snap(R, R, error=3)) == ["breakup", "ecc-breakup", "storage-off"]
    assert allowed(snap(R, R, transition=1)) == []                   # Init, Breakup, Stop under way: storage too
    assert "storage-on" not in allowed(snap(RUN, RUN, storage=(False, False)))
    assert allowed({"reachable": False, "error": "no answer"}) == []
    # every refusal says why
    assert all(isinstance(why, str) and why for v, why in rcc.gates(snap(RUN, RUN)).items() if v != "stop")


def test_refused_on_the_server():
    server = fake_rcc.serve(16915)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        fake_rcc.STATE.update(sm=1, ecc=None, run=100)
        watch = rcc.Watch()
        for verb in ("breakup", "start", "stop", "ecc-init", "storage-on"):    # broken up (storage is on)
            out = watch.command(verb, "t")
            assert out["blocked"] and not out["ok"], (verb, out)
        assert watch.command("init", "t")["ok"]
        assert watch.command("init", "t")["blocked"]                         # initialized: no second Init
        assert watch.command("start", "t")["ok"]
        for verb in ("breakup", "storage-on", "ecc-breakup", "start"):       # running: Stop only
            assert watch.command(verb, "t")["blocked"], verb
        assert watch.command("stop", "t")["ok"]
        assert watch.command("ecc-breakup", "t")["ok"]
        for verb in ("init", "breakup", "start"):                            # the ECC alone broken up
            assert watch.command(verb, "t")["blocked"], verb
        assert watch.command("ecc-init", "t")["ok"]
        assert watch.read()["blocked"]["start"] is None                      # the page reads the same gates
        assert "refused" in rcc.audit()[1]["reply"]
    finally:
        server.shutdown()


def test_next_note():
    """A note written for the next run goes to the first run that starts after
    it, however started -- here, a run the GUI started with no note."""
    from app import monitor as m
    from app.runs import Attempt

    before = Attempt(run=1, started=datetime.fromtimestamp(1000, timezone.utc))
    rcc.notes = lambda: [{"at": 1500.0, "note": "beam on target", "next": True}]
    gui = Attempt(run=2, started=datetime.fromtimestamp(2000, timezone.utc))
    later = Attempt(run=3, started=datetime.fromtimestamp(3000, timezone.utc))
    mon = m.Monitor()
    mon._attempts = [before, gui, later]
    mon._attach_page_notes()
    assert (before.note, gui.note, later.note) == ("", "beam on target", "")

    # A GUI note is kept, the page's comes after it; a newer note replaces an unused older one.
    rcc.notes = lambda: [{"at": 1500.0, "note": "old", "next": True}, {"at": 1600.0, "note": "new", "next": True}]
    gui = Attempt(run=2, started=datetime.fromtimestamp(2000, timezone.utc), note="from the GUI")
    mon._attempts = [gui]
    mon._attach_page_notes()
    assert gui.note == "from the GUI\nnew"


if __name__ == "__main__":
    test_states()
    test_refused_on_the_server()
    test_next_note()
    print("ok")
