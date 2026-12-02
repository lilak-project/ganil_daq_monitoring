"""Edit step 2 on an .xcfg (xcfg.py): override an object, new, delete, rename,
copy / paste, include, import, export -- each checked on the tree it leaves.

    python tests/test_xcfg_ops.py
(the library's own check of the same operations: ~/Research/cconfiged/tools/verify_ops.py)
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
K = lambda *p: [tuple(x.split(":")) if ":" in x else (x, "") for x in p]  # noqa: E731


def val(raw, keys):
    hit = xcfg._config(xcfg.parse(raw), keys)
    return (hit[0].value, hit[1]) if hit else None


def refused(fn, *a):
    try:
        fn(*a)
    except ValueError as err:
        return str(err)
    raise AssertionError(f"{fn.__name__}{a[1:]} was not refused")


def test_ops():
    inst3 = K("Node:CoBo", "Instance:3")
    # override an object: an empty copy, values still inherited
    a = xcfg.override(FILE, K("Node:CoBo", "Instance:3", "AsAd:1"))
    assert xcfg.exact(xcfg.parse(a), K("Node:CoBo", "Instance:3", "AsAd:1")) is not None
    assert val(a, K("Node:CoBo", "Instance:3", "AsAd:1", "Gain")) == ("120fC", 1)
    # override a value keeping its value
    b = xcfg.override(FILE, inst3 + K("readoutDepth"))
    assert val(b, inst3 + K("readoutDepth")) == ("256", 0)
    # new: a value, an object, a string that reads as a number (typed)
    c = xcfg.new(FILE, inst3, "nbEvent", "", "int", "100")
    assert val(c, inst3 + K("nbEvent")) == ("100", 0)
    c = xcfg.new(c, K("Node:CoBo", "Instance:*"), "AsAd", "2", "object")
    assert val(c, K("Node:CoBo", "Instance:*", "AsAd:2", "Gain"))[0] == "120fC"   # a new instance inherits
    c = xcfg.new(c, inst3, "label", "", "string", "42")
    assert b'type="string"' in c and val(c, inst3 + K("label")) == ("42", 0)
    assert "already" in refused(xcfg.new, c, inst3, "nbEvent", "", "int", "1")
    assert "not a valid int" in refused(xcfg.new, FILE, inst3, "x", "", "int", "abc")
    assert "override it first" in refused(xcfg.new, FILE, K("Node:CoBo", "Instance:3", "AsAd:0"), "x", "", "int", "1")
    # delete: a value, an object
    d = xcfg.delete(c, inst3 + K("nbEvent"))
    assert val(d, inst3 + K("nbEvent")) is None
    d = xcfg.delete(d, K("Node:CoBo", "Instance:*", "AsAd:2"))
    assert xcfg.exact(xcfg.parse(d), K("Node:CoBo", "Instance:*", "AsAd:2")) is None
    assert "root" in refused(xcfg.delete, FILE, [])
    # rename: name and index; one-line and multi-line elements
    e = xcfg.rename(FILE, K("Node:CoBo", "Instance:3"), "Instance", "4")
    assert xcfg.exact(xcfg.parse(e), K("Node:CoBo", "Instance:4", "isActive")).value == "true"
    e = xcfg.rename(e, K("Node:CoBo", "Instance:*", "AsAd:*"), "Asad", "*")
    assert b"</Asad>" in e and b"</AsAd>" not in e.split(b"<Asad")[1].split(b"</Asad>")[0]
    e = xcfg.rename(FILE, K("Node:CoBo", "Instance:*", "readoutDepth"), "depth", "")
    assert val(e, K("Node:CoBo", "Instance:*", "depth")) == ("256", 0)
    assert "already" in refused(xcfg.rename, FILE, K("Node:CoBo", "Instance:3"), "Instance", "*")
    # copy / paste (renamed on the way)
    piece = xcfg.fragment(FILE, K("Node:CoBo", "Instance:*", "AsAd:*"))
    assert piece.startswith('<AsAd id="*">')
    f = xcfg.paste(FILE, inst3, piece, index="0")
    assert val(f, inst3 + K("AsAd:0", "Gain")) == ("120fC", 0)
    assert "already" in refused(xcfg.paste, FILE, K("Node:CoBo", "Instance:*"), piece)
    # include / import / export
    other = b'<?xml version="1.0"?>\n<Rev id="9">\n\t<x>1</x>\n\t<y>2</y>\n</Rev>\n'
    g = xcfg.include(FILE, inst3, "other.xcfg")
    root = xcfg.parse(g, lambda url: (other, None))
    assert val(g, inst3 + K("isActive")) is None                                   # its own contents gone
    assert xcfg.exact(root, inst3 + K("x")).value == "1" and xcfg.exact(root, inst3 + K("x")).origin == "other.xcfg"
    assert "not in the file" in refused(xcfg.delete, g, inst3 + K("x"))           # it lives in the other file
    h = xcfg.import_(FILE, inst3, other)
    assert val(h, inst3 + K("y")) == ("2", 0) and val(h, inst3 + K("isActive")) is None   # replaced, not merged
    out = xcfg.export(FILE, K("Node:CoBo", "Instance:*", "AsAd:*"))
    assert xcfg.parse(out).name == "AsAd" and out.startswith(b"<?xml")


def test_written_empty():
    """`<x/>` right before its parent's end tag: that `</…>` is the parent's, not its own."""
    w = b'<X><Level id="0" /></X>'
    assert xcfg.rename(w, [("Level", "0")], "Level", "1") == b'<X><Level id="1" /></X>'
    assert xcfg.parse(xcfg.new(b"<X><A/></X>", [("A", "")], "b", "", "int", "1")).children[0].children[0].value == "1"
    assert xcfg.parse(b'<X><s type="string"/></X>').children[0].span is None      # not written in place


if __name__ == "__main__":
    test_ops()
    test_written_empty()
    print("ok")
