"""The configuration kept at each run start, and what changed since.

    python tests/test_changes.py
"""

import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

os.environ["GANIL_DATA_DIR"] = tempfile.mkdtemp()
from app import changes, config, rcc  # noqa: E402

FILE = """<Setup id="C"><Node id="CoBo">
<Instance id="*"><AsAd id="*"><mult>2</mult><gain>1pC</gain></AsAd></Instance>
<Instance id="5"><AsAd id="*"><mult>2</mult></AsAd><ch id="0"><t>3</t></ch><ch id="1"><t>3</t></ch><ch id="2"><t>3</t></ch></Instance>
</Node></Setup>"""
IDS = {"describe": "D", "prepare": "A", "configure": "A"}
disk = {"D": "<Setup><x>1</x></Setup>", "A": FILE, "B": FILE}
now = {"ecc_config": IDS, "reachable": True, "state": {"code": 2, "transition": 0},
       "equipment": [{"name": "ECC", "type": "eccore", "state": {"code": 2}}]}
rcc.watch.last = lambda: now
rcc.ecc_file = lambda step, name: {"path": f"/c/{'describe' if step == 'describe' else 'configure'}-{name}.xcfg", "text": disk[name]}


def run(n):
    changes.record(SimpleNamespace(run=n, started=datetime.now(timezone.utc)))


def test_changes():
    assert changes.since_last_run()["run"] is None              # nothing kept yet
    run(1)
    assert changes.since_last_run() == {"run": 1, "text": "", "count": 0, "pending": False}

    # one value (prepare reads the same file: said once), and the same change over channels as one
    before = disk["A"]
    disk["A"] = before.replace("<AsAd id=\"*\"><mult>2</mult></AsAd>", "<AsAd id=\"*\"><mult>4</mult></AsAd>").replace("<t>3</t>", "<t>7</t>")
    got = changes.since_last_run()
    assert got["text"] == "CoBo[5] mult 2 -> 4; CoBo[5] ch[0-2] t 3 -> 7", got

    # saved with the ECC up: pending, and a run started so is kept with what the ECC runs with
    backup = Path(config.DATA_DIR) / "backup"
    backup.write_text(before)
    rcc._set_in_use_changed({"files": {"/c/configure-A.xcfg": {"backup": str(backup)}}})
    assert changes.since_last_run()["pending"]
    run(2)
    assert changes.since_last_run()["count"] == 2
    rcc._set_in_use_changed(None)                                # an Init
    run(3)
    assert changes.since_last_run()["count"] == 0

    # an override equal to the default changes nothing; one that differs is told against the default
    disk["A"] = disk["A"].replace("<ch id=\"0\">", "<AsAd id=\"1\"><gain>1pC</gain></AsAd><ch id=\"0\">")
    assert changes.since_last_run()["count"] == 0, changes.since_last_run()
    disk["A"] = disk["A"].replace("<AsAd id=\"1\"><gain>1pC", "<AsAd id=\"1\"><gain>240fC")
    assert changes.since_last_run()["text"] == "CoBo[5] AsAd[1] gain 1pC -> 240fC"

    # another set selected: its name, then its values; a long list is cut
    run(4)
    now["ecc_config"] = {**IDS, "prepare": "B", "configure": "B"}
    disk["B"] = disk["A"]
    assert changes.since_last_run()["text"] == "config A -> B"
    disk["B"] = "<Setup>" + "".join(f"<v{i}>1</v{i}>" for i in range(30)) + "</Setup>"
    got = changes.since_last_run()
    assert got["text"].count("; ") == changes.MAX_ITEMS and got["text"].endswith(f"and {got['count'] - changes.MAX_ITEMS} more"), got

    # a step whose file cannot be read: the others are kept; comparing without a file is an error
    # History: every kept run against the one before it, only those that differ
    history = {k.split("@")[0]: v for k, v in changes.by_run().items()}
    assert set(history) == {"3", "4"}, history           # run 2 still ran with run 1's file
    assert history["3"] == {"since": 2, "items": ["CoBo[5] mult 2 -> 4", "CoBo[5] ch[0-2] t 3 -> 7"]}
    assert history["4"]["items"] == ["CoBo[5] AsAd[1] gain 1pC -> 240fC"]

    good = rcc.ecc_file

    def no_prepare(step, name):
        if step == "prepare":
            raise rcc.RCCError("not found")
        return good(step, name)
    rcc.ecc_file = no_prepare
    run(5)
    assert changes.since_last_run()["count"] == 0 and set(changes._kept()[-1]["files"]) == {"describe", "configure"}
    rcc.ecc_file = good
    del disk["B"]
    try:
        changes.since_last_run()
        raise AssertionError("a missing file went unsaid")
    except (KeyError, rcc.RCCError):
        pass


if __name__ == "__main__":
    test_changes()
    print("ok")
