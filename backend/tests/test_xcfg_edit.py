"""Override and unset in an .xcfg (xcfg.override / xcfg.unset): an inherited
value made an object's own, and taken out again, the rest of the file untouched.

    python tests/test_xcfg_edit.py
"""

from app import xcfg

FILE = b"""<?xml version="1.0" encoding="UTF-8"?>
<Setup id="Conditions">
\t<Node id="CoBo">
\t\t<Instance id="*">
\t\t\t<readoutDepth unit="buckets" range="[0, 512]">256</readoutDepth>
\t\t\t<AsAd id="*">
\t\t\t\t<Gain range="{120fC, 240fC}">120fC</Gain>
\t\t\t</AsAd>
\t\t\t<AsAd id="0"/>
\t\t\t<AsAd id="1"/>
\t\t</Instance>
\t\t<Instance id="3"><isActive>true</isActive></Instance>
\t</Node>
</Setup>
"""


def value(raw, keys):
    node, level = xcfg._config(xcfg.parse(raw), keys)
    return node.value, level


def test_override_and_unset():
    depth = [("Node", "CoBo"), ("Instance", "3"), ("readoutDepth", "")]
    gain3 = [("Node", "CoBo"), ("Instance", "3"), ("AsAd", "1"), ("Gain", "")]
    gain0 = [("Node", "CoBo"), ("Instance", "*"), ("AsAd", "0"), ("Gain", "")]
    assert value(FILE, depth) == ("256", 1)

    a = xcfg.override(FILE, depth, "500")                       # into a one-line object
    assert value(a, depth) == ("500", 0)
    assert value(a, [("Node", "CoBo"), ("Instance", "*"), ("readoutDepth", "")]) == ("256", 0)
    node = xcfg._config(xcfg.parse(a), depth)[0]
    assert node.attrs.get("range") == "[0, 512]" and node.attrs.get("unit") == "buckets"   # carried over

    b = xcfg.override(a, gain3, "240fC")                        # the missing AsAd[1] made too
    assert value(b, gain3) == ("240fC", 0)
    assert value(b, [("Node", "CoBo"), ("Instance", "3"), ("AsAd", "0"), ("Gain", "")])[0] == "120fC"

    c = xcfg.override(b, gain0, "240fC")                        # into an empty <AsAd id="0"/>
    assert value(c, gain0) == ("240fC", 0)
    assert c.startswith(FILE[:FILE.index(b'<AsAd id="0"/>')])    # everything before it as it was

    d = xcfg.unset(c, depth)                                    # back to the default
    assert value(d, depth) == ("256", 1)
    assert xcfg.unset(xcfg.unset(d, gain0), gain3) .count(b"Gain") == FILE.count(b"Gain")

    for raw, keys, why in ((a, depth, "already"), (FILE, [("Node", "CoBo"), ("Instance", "*"), ("readoutDepth", "")], "already")):
        try:
            xcfg.override(raw, keys, "1")
        except ValueError as err:
            assert why in str(err), err
        else:
            raise AssertionError("overrode an own value")
    try:
        xcfg.unset(FILE, [("Node", "CoBo"), ("Instance", "*"), ("readoutDepth", "")])  # nothing under it
    except ValueError as err:
        assert "no default" in str(err)
    else:
        raise AssertionError("took out a value with no default")


if __name__ == "__main__":
    test_override_and_unset()
    print("ok")
