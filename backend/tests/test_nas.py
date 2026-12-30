"""Moving the storages between the local disk and the NAS, against tools/fake_rcc.py.

    python tests/test_nas.py
"""

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ["GANIL_DATA_DIR"] = tempfile.mkdtemp()
os.environ["RCC_PORT"] = "16917"
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

import fake_rcc  # noqa: E402
from app import config, nas, rcc, settings  # noqa: E402
from app.runs import scan_data_files, with_nas  # noqa: E402

HOME = {"Storage[0]": "/local/run/mutant", "Storage[1]": "\\local\\run\\cobo0"}


def test_move():
    server = fake_rcc.serve(16917)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    top = Path(tempfile.mkdtemp()).resolve() / "raw"
    real_root, real_free = nas._daq_root, nas.MIN_FREE
    config.RCC_PORT, config.NAS_DIR, nas.MIN_FREE = 16917, "", 0
    nas._daq_root = lambda: ""
    st = fake_rcc.STATE
    st.update(sm=1, ecc=None, narval=None, path=dict(HOME), actor_path={})
    try:
        w = rcc.Watch()
        # No NAS set: nothing is asked, nothing offered.
        s = w.read()
        assert s["nas"] is None and s["place_blocked"] is None and s["storage_place"] is None
        assert not w.move("nas", "t")["ok"] and st["path"] == HOME

        config.NAS_DIR = str(top)
        nas.look()                                   # the folder is not there yet
        s = w.read()
        assert s["storage_place"] == "local" and "not there" in s["place_blocked"]["nas"], s["place_blocked"]
        assert not w.move("nas", "t")["ok"] and st["path"] == HOME
        top.mkdir()
        nas.look()

        # Broken up: only the run control's copy is set; Init gives it to the actors.
        got = w.move("nas", "t")
        assert got["ok"], got
        assert st["path"] == {"Storage[0]": f"{top}/mutant", "Storage[1]": f"{top}/cobo0"} and not st["actor_path"]
        assert (top / "cobo0").is_dir() and not list(top.rglob(".ganil*"))
        assert got["rcc"]["storage_place"] == "nas" and got["rcc"]["place_blocked"]["nas"]
        got = w.move("local", "t")
        assert got["ok"] and st["path"] == HOME, st["path"]          # as they were written, backslashes too

        # NARVAL up: the actors keep the folder of their Init, so nothing is moved (run 512 went to the
        # disk while the page said NAS). NARVAL broken up, moved, initialized: they write there.
        assert w.command("init", "t")["ok"]
        got = w.move("nas", "t")
        assert got["blocked"] and "NARVAL breakup first" in got["reply"] and st["path"] == HOME, got["reply"]
        assert w.command("narval-breakup", "t")["ok"]
        assert w.move("nas", "t")["ok"] and w.command("narval-init", "t")["ok"]
        assert st["actor_path"] == st["path"] and nas.on_nas(st["actor_path"]["Storage[1]"])
        assert w.read()["blocked"]["start"] is None

        # A run going: not moved.
        assert w.command("start", "t")["ok"]
        got = w.move("local", "t")
        assert got["blocked"] and "is going" in got["reply"] and st["path"]["Storage[1]"] == f"{top}/cobo0"
        assert w.command("stop", "t")["ok"]

        # The NAS away: no Start onto it; the way back to the disk is open and does not touch it.
        nas._state["at"] = time.time() - 100
        s = w.read()
        assert "does not answer" in s["blocked"]["start"]
        assert not w.command("start", "t")["ok"]
        assert w.command("narval-breakup", "t")["ok"] and w.read()["place_blocked"]["local"] is None
        hang, nas.try_write = nas.try_write, None
        assert w.move("local", "t")["ok"] and w.command("narval-init", "t")["ok"]
        assert st["actor_path"]["Storage[1]"] == HOME["Storage[1]"]
        nas.try_write = hang
        assert w.read()["blocked"]["start"] is None

        # One storage refuses: all are put back.
        assert w.command("narval-breakup", "t")["ok"]
        nas.look()
        st["stuck"].add("Storage[1]")
        got = w.move("nas", "t")
        assert not got["ok"] and "put back as it was" in got["reply"] and st["path"] == HOME, got["reply"]

        # Different places: no Start until one is picked.
        st["path"]["Storage[0]"] = f"{top}/mutant"
        assert w.command("narval-init", "t")["ok"]
        s = w.read()
        assert s["storage_place"] == "mixed" and "different places" in s["blocked"]["start"]
        assert w.command("narval-breakup", "t")["ok"]
        assert w.move("local", "t")["ok"] and st["path"] == HOME

        # The container does not see it, though this machine does.
        nas._daq_root = lambda: "/no/such/root"
        nas.look()
        assert "container does not see" in w.read()["place_blocked"]["nas"]
    finally:
        server.shutdown()
        nas._daq_root, nas.MIN_FREE, config.NAS_DIR = real_root, real_free, ""


def test_a_hanging_nas_holds_nobody():
    gate = threading.Event()
    t0 = time.time()
    for _ in range(2):                               # the second does not start another thread on it
        try:
            nas.bounded(gate.wait, 0.3)
            raise AssertionError("did not time out")
        except nas.NasError as err:
            assert "does not answer" in str(err)
    assert time.time() - t0 < 2 and sum(t.name == "nas-look" for t in threading.enumerate()) == 1
    gate.set()
    assert nas.bounded(lambda: 7, 2) == 7


def test_files_once():
    a, b = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
    one, two = "run_0007.dat.28-12-26_12h13m44s", "run_0008.dat.28-12-26_12h23m44s"
    for top, name in ((a, one), (b, one), (b, two)):
        (top / "cobo0").mkdir(exist_ok=True)
        (top / "cobo0" / name).write_bytes(b"x")
    got = with_nas(scan_data_files(a), scan_data_files(b))
    assert [(f.run, f.on_nas) for f in got] == [(7, False), (8, True)]


def test_folder_name():
    assert settings.nas_folder("/nas/x/raw/") == "/nas/x/raw" and settings.nas_folder("") == ""
    for bad in ("nas/x", "/nas", "/etc/x", "/nas/../etc/x", "/nas/a b", "/nas/$(x)"):
        try:
            settings.nas_folder(bad)
        except ValueError:
            continue
        raise AssertionError(bad)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("nas: ok")
