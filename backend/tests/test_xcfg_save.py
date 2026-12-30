"""Saving edited ECC values: in place, backed up, refused when it should be.

    python tests/test_xcfg_save.py
"""

import hashlib
import os
import tarfile
import tempfile

os.environ["GANIL_DATA_DIR"] = tempfile.mkdtemp()
from app import rcc, xcfg  # noqa: E402

FILE = b"""<?xml version="1.0" encoding="UTF-8"?>
<Setup id="Conditions">
\t<!-- the threshold -->
\t<Node id="CoBo">
\t\t<Instance id="*">
\t\t\t<readoutDepth unit="buckets" range="[0, 512]">256</readoutDepth>
\t\t\t<Gain range="{120fC, 240fC}">120fC</Gain>
\t\t</Instance>
\t\t<Instance id="3"><isActive>true</isActive></Instance>
\t</Node>
</Setup>
"""
PATH = "/home/x/configurefiles/configure/configure-T.xcfg"
store = {"data": FILE}
like = tarfile.TarInfo("configure-T.xcfg")
like.uid, like.gid, like.mode = 1000, 1000, 0o644
rcc._docker_get = lambda path, limit=0: (store["data"], like)
rcc._docker_put = lambda path, data, info: store.update(data=data, put=(info.uid, info.mode))
rcc.ecc_file = lambda step, name: {"path": PATH, "text": store["data"].decode(), "sha": hashlib.sha256(store["data"]).hexdigest()}


def sha():
    return hashlib.sha256(store["data"]).hexdigest()


def test_save():
    star = [["Node", "CoBo"], ["Instance", "*"]]
    out = rcc.ecc_save("configure", "T", sha(), [{"keys": star + [["readoutDepth", ""]], "value": "500"},
                                                 {"keys": star + [["Gain", ""]], "value": "240fC"}], "t")
    assert out["changed"] == 2
    assert store["data"] == FILE.replace(b">256<", b">500<").replace(b">120fC<", b">240fC<")  # nothing else moved
    assert store["put"] == (1000, 0o644)                                                    # owner and mode kept
    assert open(out["backup"], "rb").read() == FILE
    root = xcfg.parse(store["data"])
    assert xcfg.search(root, [("Node", "CoBo"), ("Instance", "3"), ("readoutDepth", "")]).value == "500"

    for edits, why in (
        ([{"keys": star + [["readoutDepth", ""]], "value": "600"}], "outside"),         # out of range
        ([{"keys": star + [["Gain", ""]], "value": "1pC"}], "outside"),                  # not in the enum
        ([{"keys": [["Node", "CoBo"], ["Instance", "3"], ["readoutDepth", ""]], "value": "1"}], "override it first"),
        # emptied: `<x></x>` would be read as an object, and the value be gone
        ([{"keys": [["Node", "CoBo"], ["Instance", "3"], ["isActive", ""]], "value": " "}], "an empty value"),
        ([{"keys": [["Node", "CoBo"], ["Instance", "3"], ["Gain", ""]], "value": "", "op": "override"}], "an empty value"),
    ):
        try:
            rcc.ecc_save("configure", "T", sha(), edits, "t")
        except ValueError as err:
            assert why in str(err), err
        else:
            raise AssertionError(f"accepted {edits}")
    try:
        rcc.ecc_save("configure", "T", "stale", [{"keys": star + [["readoutDepth", ""]], "value": "1"}], "t")
    except rcc.RCCError as err:
        assert "changed since" in str(err)
    else:
        raise AssertionError("saved over a file that changed")


def test_in_use():
    """A file of the set in use, saved while the ECC is initialized: "Init to apply",
    and the copy it runs with can be put back."""
    store["data"] = FILE
    star = [["Node", "CoBo"], ["Instance", "*"]]
    ecc = {"name": "ECC", "type": "eccore", "state": {"code": 2}}
    rcc.watch._last = {"reachable": True, "state": {"code": 1, "name": "IDLE", "transition": 0, "error": 0},
                       "equipment": [ecc], "ecc_config": {"configure": "T"}}
    out = rcc.ecc_save("configure", "T", sha(), [{"keys": star + [["readoutDepth", ""]], "value": "100"}], "t")
    assert out["in_use"] is False and rcc.in_use_changed() is None            # broken up: nothing in use
    rcc.watch._last["state"]["code"] = 2                                       # initialized
    out = rcc.ecc_save("configure", "T", sha(), [{"keys": star + [["readoutDepth", ""]], "value": "200"}], "t")
    assert out["in_use"] is True
    rcc.ecc_save("configure", "T", sha(), [{"keys": star + [["readoutDepth", ""]], "value": "300"}], "t")
    assert list(rcc.in_use_changed()["files"]) == [PATH]
    assert rcc.revert_in_use("t")["reverted"] == ["configure-T.xcfg"]
    assert b">100<" in store["data"] and rcc.in_use_changed() is None         # back to the copy in use
    try:
        rcc.revert_in_use("t")
    except rcc.RCCError:
        pass
    else:
        raise AssertionError("reverted with nothing changed")


def test_override_unset():
    store["data"] = FILE
    rcc.watch._last = {"reachable": False}
    keys = [["Node", "CoBo"], ["Instance", "3"], ["readoutDepth", ""]]
    rcc.ecc_save("configure", "T", sha(), [{"keys": keys, "value": "300", "op": "override"},
                                           {"keys": [["Node", "CoBo"], ["Instance", "3"], ["Gain", ""]], "value": "240fC", "op": "override"}], "t")
    root = xcfg.parse(store["data"])
    assert xcfg._config(root, [tuple(k) for k in keys])[0].value == "300"
    assert xcfg._config(root, [("Node", "CoBo"), ("Instance", "3"), ("Gain", "")])[0].value == "240fC"
    try:
        rcc.ecc_save("configure", "T", sha(), [{"keys": keys, "value": "9999", "op": "set"}], "t")
    except ValueError as err:
        assert "outside" in str(err)
    rcc.ecc_save("configure", "T", sha(), [{"keys": keys, "op": "unset"}], "t")
    assert xcfg._config(xcfg.parse(store["data"]), [tuple(k) for k in keys])[1] == 1   # inherits again


def test_favorites():
    k = [["Node", "CoBo"], ["Instance", "*"], ["readoutDepth", ""]]
    assert rcc.set_xcfg_favorite("configure", k, True)["configure"] == [k]
    assert rcc.set_xcfg_favorite("configure", k, True)["configure"] == [k]          # once only
    assert rcc.set_xcfg_favorite("configure", k, False)["configure"] == []
    import threading
    many = [[["Node", "CoBo"], ["Instance", str(i)], ["x", ""]] for i in range(20)]
    ts = [threading.Thread(target=rcc.set_xcfg_favorite, args=("configure", m, True)) for m in many]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(map(str, rcc.xcfg_favorites()["configure"])) == sorted(map(str, many))   # none lost at once
    for bad in (("x", k), ("configure", "nope"), ("configure", [["a"]])):
        try:
            rcc.set_xcfg_favorite(bad[0], bad[1], True)
        except ValueError:
            pass
        else:
            raise AssertionError(bad)


def test_edit_and_undo():
    """Structural edits (ecc_edit) and Undo, one after another, on the same file."""
    store["data"] = FILE
    rcc.watch._last = {"reachable": False}
    inst = [["Node", "CoBo"], ["Instance", "3"]]
    a = rcc.ecc_edit("configure", "T", sha(), "new", {"keys": inst, "name": "nbEvent", "index": "", "kind": "int", "value": "100"}, "t")
    assert b"<nbEvent>100</nbEvent>" in store["data"] and a["sha"] == sha()
    rcc.ecc_edit("configure", "T", sha(), "rename", {"keys": inst + [["nbEvent", ""]], "name": "nbEvents", "index": ""}, "t")
    assert b"<nbEvents>100</nbEvents>" in store["data"]
    try:
        rcc.ecc_edit("configure", "T", "stale", "delete", {"keys": inst}, "t")
    except rcc.RCCError as err:
        assert "changed since" in str(err)
    else:
        raise AssertionError("a stale sha was taken")
    rcc.ecc_undo("configure", "T", sha(), "t")                    # back to before the rename
    assert b"<nbEvent>100</nbEvent>" in store["data"]
    rcc.ecc_undo("configure", "T", sha(), "t")                    # back to the start
    assert store["data"] == FILE
    rcc.ecc_redo("configure", "T", sha(), "t")                    # forward again: the new value
    assert b"<nbEvent>100</nbEvent>" in store["data"]
    rcc.ecc_redo("configure", "T", sha(), "t")                    # and the rename
    assert b"<nbEvents>100</nbEvents>" in store["data"]
    rcc.ecc_undo("configure", "T", sha(), "t")                    # undo after redo still works
    assert b"<nbEvent>100</nbEvent>" in store["data"]
    rcc.ecc_edit("configure", "T", sha(), "delete", {"keys": inst + [["nbEvent", ""]]}, "t")
    try:                                                          # a new change ends what could be redone
        rcc.ecc_redo("configure", "T", sha(), "t")
    except rcc.RCCError as err:
        assert "nothing to redo" in str(err)
    else:
        raise AssertionError("redone after a new change")
    assert [e["command"] for e in rcc.audit(6)][:3] == ["xcfg-edit", "xcfg-undo", "xcfg-redo"]


if __name__ == "__main__":
    test_save()
    test_in_use()
    test_override_unset()
    test_favorites()
    test_edit_and_undo()
    print("ok")
