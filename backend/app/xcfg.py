"""GET .xcfg files resolved the way CompoundConfig (and so cconfiged) resolves them.

An .xcfg is a tree of objects, each with a name and an index (`<Instance
id="3">`; no id is the empty index). `*` marks a default object: its contents
apply to the real instances beside it. Which value a real path gets is decided
by `Search` in CompoundConfig (src/CCfg/View/Search.hpp, GET 20210208); this is
that algorithm, line for line:

* at each level the exact index is tried, then `*`;
* the higher levels weigh more: CoBo[3].AsAd[1].x looks in CoBo[3].AsAd[1],
  then CoBo[*].AsAd[1], then CoBo[*].AsAd[*] -- it backtracks from the deepest
  instance upward, replacing one index with `*` at a time;
* a default only applies to an instance that exists: AsAd[*] does not stand
  for an AsAd[7] nobody declared (the `iInstance` rule).

The tests (tests/test_xcfg.py) are CompoundConfig's own: the fixtures of
test/CCfg/View/Configs.cpp and the answers of test/CCfg/CConfigTest.cpp.
"""

from __future__ import annotations

import itertools
from xml.etree import ElementTree

STAR = "*"


class Node:
    __slots__ = ("name", "index", "value", "attrs", "children", "parent", "include",
                 "span", "pre_comment", "post_comment", "elem", "close", "open_end", "origin")

    def __init__(self, name: str, index: str, value: str | None, attrs: dict, parent: "Node | None"):
        self.name, self.index, self.value, self.attrs = name, index, value, attrs
        self.children: list[Node] = []
        self.parent = parent
        self.include = attrs.get("include")
        #: Byte range of a scalar's text in the file, for writing a value back
        #: in place -- everything else in the file stays byte for byte.
        self.span: tuple[int, int] | None = None
        self.pre_comment = ""
        self.post_comment = ""
        #: The whole element's bytes (start tag to end tag), where its end tag
        #: starts (None: written empty, `<x/>`), and where its start tag ends --
        #: for adding to an object and taking a value out (override / unset).
        #: The included file this node was read from (None: this file) -- such a
        #: node is shown, not written (its bytes are in the other file).
        self.origin: str | None = None
        self.elem: tuple[int, int] | None = None
        self.close: int | None = None
        self.open_end: int | None = None

    def find(self, name: str, index: str) -> "Node | None":
        return next((c for c in self.children if c.name == name and c.index == index), None)

    @property
    def is_object(self) -> bool:
        return self.value is None

    def path(self) -> list[tuple[str, str]]:
        out, node = [], self
        while node.parent is not None:
            out.append((node.name, node.index))
            node = node.parent
        return out[::-1]


def parse(text: str | bytes, loader=None) -> Node:
    """The tree, as XmlToConfigVisitor builds it, with each scalar's place in the file.

    `loader(url) -> (bytes, loader)` reads an object's `include`d file (relative
    to the including one, as Document::parseInclude does); the object then holds
    that file's root's contents, marked with their origin. Without a loader an
    include stays empty (the library's NoOpIncludeHandler)."""
    from xml.parsers import expat

    raw = text.encode("utf-8") if isinstance(text, str) else text
    parser = expat.ParserCreate("utf-8")
    stack: list[dict] = []
    root: list[Node] = []
    pending = {"comment": ""}

    def start(name, attrs):
        here = parser.CurrentByteIndex
        stack.append({"name": name, "attrs": dict(attrs), "kids": [], "text": [], "start": here,
                      "open_end": _tag_end(raw, here), "comment": pending["comment"]})
        pending["comment"] = ""

    def end(name):
        here = parser.CurrentByteIndex
        frame = stack.pop()
        attrs = frame["attrs"]
        index = attrs.pop("id", "")
        # TinyXml's condensed whitespace: runs become one space, ends trimmed.
        text = " ".join("".join(frame["text"]).split())
        # XmlToConfigVisitor::isObject: a `type` attribute or a lone text makes
        # a scalar; no text at all -- an empty <Aget id="0"/> too -- an object.
        scalar = "type" in attrs or (text and not frame["kids"])
        node = Node(name, index, text if scalar else None, attrs, None)
        node.pre_comment = frame["comment"]
        # Written empty (`<x/>`): no end tag of its own -- whatever `</…>` follows is its parent's.
        empty = frame["open_end"] is not None and raw[frame["open_end"] - 2:frame["open_end"]] == b"/>"
        if scalar and not empty and frame["open_end"] is not None and raw[here:here + 2] == b"</":
            node.span = (frame["open_end"], here)
        elif not scalar:
            node.post_comment = pending["comment"]      # comments left inside, before </x>
            pending["comment"] = ""
        node.open_end = frame["open_end"]
        if not empty and raw[here:here + 2] == b"</":
            node.close = here
            node.elem = (frame["start"], here + len(name.encode()) + 3)
        else:
            node.elem = (frame["start"], frame["open_end"])
        node.children = frame["kids"]
        if not scalar and node.include and loader is not None:
            try:
                data, sub_loader = loader(node.include)
                node.children = parse(data, sub_loader).children   # Object::import: clear, then merge
                stack_ = list(node.children)
                while stack_:
                    n = stack_.pop()
                    n.origin = n.origin or node.include
                    stack_.extend(n.children)
            except (OSError, ValueError, LookupError):
                node.children = []
        for kid in node.children:
            kid.parent = node
        if stack:
            stack[-1]["kids"].append(node)
        else:
            root.append(node)

    def chars(data):
        if stack:
            stack[-1]["text"].append(data)

    def comment(data):
        pending["comment"] += data

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = chars
    parser.CommentHandler = comment
    parser.Parse(raw, True)
    return root[0]


def _tag_end(raw: bytes, start: int) -> int | None:
    """Where a start tag that begins at `start` ends (just after its `>`)."""
    quote = None
    for i in range(start, len(raw)):
        c = raw[i:i + 1]
        if quote:
            if c == quote:
                quote = None
        elif c in (b'"', b"'"):
            quote = c
        elif c == b">":
            return i + 1
    return None


class _Search:
    """CompoundConfig's View::Search<Node>, line for line (Search.hpp)."""

    def __init__(self, path: list[tuple[str, str]]):
        self.path = path
        self.i_instance = 0
        self.level = 0          # currentBacktrackLevel
        self.max_level = 0      # maxBacktrackLevel: what a Result reports

    # Search::search(fullSearchPath, start, startIndexInPath=0)
    def search(self, root: Node) -> Node | None:
        if len(self.path) == 1:
            return root
        return self.search_or_backtrack(1, root, None, False)

    # Search::searchNext(fullSearchPath, currentSibling)
    def search_next(self, sibling: Node) -> Node | None:
        self.i_instance = len(self.path) - 1
        return self.backtrack(len(self.path), sibling, None)

    # Search::search(iPath, current, backtrackLimit, btStart)
    def find(self, i: int, current: Node, limit: Node | None, bt_start: bool) -> Node | None:
        name, wanted = self.path[i]
        # Beginning a backtrack branch: look for the default object, not the
        # node itself, because that is where we came from.
        index = STAR if bt_start else wanted
        child = current.find(name, index)
        if child is None:
            # The default object only stands for an instance already met at this depth.
            if self.i_instance >= i and index != STAR:
                child = current.find(name, STAR)
                if child is None:
                    return None
            else:
                return None
        if self.i_instance < i:
            self.i_instance = i
        if i + 1 == len(self.path):
            return child
        return self.search_or_backtrack(i + 1, child, limit, False)

    # Search::backtrack(iPath, current, backtrackLimit)
    def backtrack(self, i: int, current: Node, limit: Node | None) -> Node | None:
        self.level += 1
        self.max_level = max(self.max_level, self.level)
        parent = current.parent
        if parent is not limit:
            if current.index == STAR:
                # Every possibility at this level is spent: go up again.
                result = self.backtrack(i - 1, parent, limit)
            else:
                result = self.search_or_backtrack(i - 1, parent, limit, True)
        else:
            result = None
        self.level -= 1
        return result

    # Search::searchOrBacktrack(iPath, current, backtrackLimit, btStart)
    def search_or_backtrack(self, i: int, current: Node, limit: Node | None, bt_start: bool) -> Node | None:
        # Nested backtracks cannot go past the current object.
        found = self.find(i, current, current.parent, bt_start)
        return found if found is not None else self.backtrack(i, current, limit)


def _full(root: Node, keys) -> list[tuple[str, str]]:
    return [(root.name, root.index)] + [tuple(k) for k in keys]


def search(root: Node, keys: list[tuple[str, str]]) -> Node | None:
    """The node a real path resolves to, or None -- CConfig::search()."""
    return _Search(_full(root, keys)).search(root)


def _inherited(root: Node, keys, start: Node) -> list[tuple[Node, int]]:
    """View::InheritedIterator: the default objects after `start`, most specific
    first, each with the backtrack level it took to reach it."""
    out, current = [], start
    while True:
        s = _Search(_full(root, keys))
        nxt = s.search_next(current)
        if nxt is None:
            return out
        out.append((nxt, s.max_level))
        current = nxt


def _listing(root: Node, keys, base: Node, base_level: int):
    """CConfig::getAttributes() on a config whose resolution is `base`, reached
    at `base_level`: the names in order, and for each the nearest (node, level)."""
    defaults = [(base, base_level)] + _inherited(root, keys, base)
    order: list[tuple[str, str]] = []
    lookup: dict[tuple[str, str], tuple[Node, int]] = {}
    for node, level in reversed(defaults):
        for child in node.children:
            key = (child.name, child.index)
            if key not in lookup:
                order.append(key)
            lookup[key] = (child, level)
    return order, lookup


def _config(root: Node, keys) -> tuple[Node, int] | None:
    """The config cconfiged holds for a path: walked down from the root the way
    ConfigNode::populate builds it, each child keeping the node and backtrack
    level its parent's listing gave it (CConfig(res, path, backtrackLevel))."""
    node, level = root, 0
    for i, key in enumerate(keys):
        _, lookup = _listing(root, keys[:i], node, level)
        if tuple(key) not in lookup:
            return None
        node, level = lookup[tuple(key)]
    return node, level


def children(root: Node, keys: list[tuple[str, str]]) -> list[dict]:
    """CConfig::getAttributes(): what cconfiged lists under an object.

    The object and its default objects (InheritedIterator), every child of
    each, the least specific object first so the file's order is kept; a name
    met again is taken from the nearer object. Default (`*`) children are
    listed too, as cconfiged lists them. `bl` is the backtrack level (the BL
    column): 0 is the object's own, more is inherited -- blue in cconfiged.
    `override`: an own value that a default also sets -- dark red there.
    """
    keys = [tuple(k) for k in keys]
    found_base = _config(root, keys)
    if found_base is None:
        return []
    order, lookup = _listing(root, keys, *found_base)
    rows = []
    for key in order:
        found, level = lookup[key]
        child_keys = list(keys) + [key]
        # ConfigNode::resolve(): an attribute overrides when one of its default
        # objects has the same index.
        defaults = [d for d, _ in _inherited(root, child_keys, found)]
        override = any(d.index == found.index for d in defaults)
        # A value written without its range (CoBo[5]'s own defaults): the choices the nearest
        # default lists for it, to pick from. Not its range -- cconfiged gives it none.
        choices = None
        if not found.is_object and not found.attrs.get("range"):
            choices = next((r for r in (d.attrs.get("range") for d in defaults)
                            if (parse_range(r) or {}).get("kind") == "enum"), None)
        rows.append({
            "name": key[0],
            "index": key[1],
            "object": found.is_object,
            "value": None if found.is_object else found.value,
            "unit": found.attrs.get("unit"),
            "range": found.attrs.get("range"),
            "choices": choices,
            "bl": level,
            "override": override,
            "from": None if level == 0 else ".".join(f"{n}[{i}]" if i else n for n, i in found.path()),
            "include": found.include,
            # cconfiged: bold name; red background when the range does not hold it.
            "bold": level == 0 and has_scalar_instances(found),
            "valid": found.is_object or in_range(found.value, parse_range(found.attrs.get("range"))),
            "type": None if found.is_object else value_of(found.value)[0],
            "comment": "\n".join(c for c in (found.pre_comment.strip(), found.post_comment.strip()) if c),
            # Editable in place: a scalar of this very object (an inherited one is overridden first).
            "editable": level == 0 and not found.is_object and found.span is not None and found.origin is None,
            "own": level == 0 and found.origin is None,
            "origin": found.origin,
        })
    return rows


# ── values and ranges ─────────────────────────────────────────────────────────
# Grammar/ValueGrammar.hpp: strict real (a dot is required), "0x" hex, int,
# bool (any case), else string; a number followed by anything is a string.
# Grammar/IntervalGrammar.hpp + EnumGrammar.hpp for ranges; Interval::contains
# and Enum::contains for the check (bounds must have the value's type).

import re as _re

_REAL = _re.compile(r"[+-]?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?")
_HEX = _re.compile(r"0x([0-9a-fA-F]+)")
_INT = _re.compile(r"[+-]?\d+")
INT_MIN, INT_MAX, UINT_MAX = -2**31, 2**31 - 1, 2**32 - 1


def value_of(text: str) -> tuple[str, object]:
    """(type, value) as CompoundConfig reads an untyped scalar's text."""
    text = text.strip()
    if _REAL.fullmatch(text):
        return "real", float(text)
    m = _HEX.fullmatch(text)
    if m and int(m.group(1), 16) <= UINT_MAX:
        return "hex", int(m.group(1), 16)
    if _INT.fullmatch(text) and INT_MIN <= int(text) <= INT_MAX:
        return "int", int(text)
    if text.lower() in ("true", "false"):
        return "bool", text.lower() == "true"
    return "string", text


def parse_range(text: str | None) -> dict | None:
    """An interval {kind, lower, upper, lower_mode, upper_mode} or an enum
    {kind, values}; None when there is no range or it cannot be read."""
    if not text:
        return None
    t = text.strip()
    m = _re.fullmatch(r"([\[\]])\s*([^,\[\]]*?)\s*,\s*([^,\[\]]*?)\s*([\[\]])", t)
    if m:
        lo, hi = m.group(2), m.group(3)
        return {
            "kind": "interval",
            "lower_mode": "unbounded" if lo == "-inf" else ("include" if m.group(1) == "[" else "exclude"),
            "upper_mode": "unbounded" if hi == "+inf" else ("include" if m.group(4) == "]" else "exclude"),
            "lower": None if lo == "-inf" else value_of(_unquote(lo)),
            "upper": None if hi == "+inf" else value_of(_unquote(hi)),
        }
    m = _re.fullmatch(r"\{\s*(.*?)\s*\}", t)
    if m:
        items = [x for x in _re.split(r"\s*,\s*", m.group(1)) if x] if m.group(1) else []
        return {"kind": "enum", "values": [value_of(_unquote(x)) for x in items]}
    return None


def _unquote(text: str) -> str:
    return text[1:-1] if len(text) >= 2 and text[0] == text[-1] == '"' else text


def in_range(value_text: str, rng: dict | None) -> bool:
    """ConfigNode::hasValidValue for a scalar: no range, or the range holds it."""
    if rng is None:
        return True
    kind, value = value_of(value_text)
    if rng["kind"] == "enum":
        return any(k == kind and v == value for k, v in rng["values"])
    if rng["lower_mode"] != "unbounded":
        k, lo = rng["lower"]
        if k != kind or not (lo <= value if rng["lower_mode"] == "include" else lo < value):
            return False
    if rng["upper_mode"] != "unbounded":
        k, hi = rng["upper"]
        if k != kind or not (value <= hi if rng["upper_mode"] == "include" else value < hi):
            return False
    return True


def has_scalar_instances(node: Node) -> bool:
    """ConfigNode::hasScalarInstances: an object whose own subtree, as written,
    holds a scalar (its name is bold in cconfiged)."""
    return node.is_object and any(not c.is_object or has_scalar_instances(c) for c in node.children)


# --- adding and taking out values (cconfiged's Override and Delete) ----------------

def _line_indent(raw: bytes, pos: int) -> bytes:
    """The whitespace a line starts with, for the line holding `pos`."""
    start = raw.rfind(b"\n", 0, pos) + 1
    end = start
    while end < len(raw) and raw[end:end + 1] in (b" ", b"\t"):
        end += 1
    return raw[start:end]


def _attr(name: str, value: str) -> str:
    from xml.sax.saxutils import quoteattr
    return f" {name}={quoteattr(value)}"


def _insert_lines(raw: bytes, node: "Node", lines: list[tuple[int, str]]) -> bytes:
    """Add lines inside an object (before its end tag; an empty `<x/>` opened up),
    each at its depth below it (1 = a child), indented as the file is."""
    if node.close is not None:
        outer = _line_indent(raw, node.close)
        unit = (_line_indent(raw, node.children[0].elem[0])[len(outer):] if node.children and node.children[0].origin is None else b"") or b"\t"
    else:
        outer = _line_indent(raw, node.elem[0])
        unit = b"\t"
    body = b"".join(outer + unit * depth + text.encode() + b"\n" for depth, text in lines)
    if node.close is not None:
        at = raw.rfind(b"\n", 0, node.close) + 1
        if raw[at:node.close].strip():                  # `</x>` shares its line: break it
            return raw[:node.close] + b"\n" + body + outer + raw[node.close:]
        return raw[:at] + body + raw[at:]
    end = node.open_end
    return raw[:end - 2].rstrip() + b">\n" + body + outer + f"</{node.name}>".encode() + raw[end:]


def _tag(name: str, index: str, attrs: dict | None = None, close: bool = False) -> str:
    extra = "".join(_attr(k, v) for k, v in (attrs or {}).items() if k not in ("id",))
    return f"<{name}{_attr('id', index) if index else ''}{extra}{'/' if close else ''}>"


def exact(root: "Node", keys) -> "Node | None":
    """The node written at exactly this path in this file (no default looked up)."""
    node = root
    for name, index in keys:
        node = node.find(name, index) if node is not None else None
    return node


def _own(root: "Node", keys, what: str = "") -> "Node":
    node = exact(root, keys)
    if node is None:
        raise ValueError("not written here (inherited): override it first" if _config(root, keys) else "not in the file")
    if node.origin is not None:
        raise ValueError(f"comes from the included {node.origin}: change it there")
    if keys == [] and what in ("delete", "rename"):
        raise ValueError("not the root")
    return node


def override(raw: bytes, keys: list[tuple[str, str]], value: str | None = None) -> bytes:
    """cconfiged's Override: give the object at keys[:-1] its own copy of what it
    inherits at keys[-1] -- a value (its value, or `value`), or an object (empty:
    a shallow copy) -- added inside the deepest object of that path the file has,
    with the objects missing below it, carrying the inherited attributes (unit,
    range, type). Nothing else in the file moves."""
    from xml.sax.saxutils import escape

    root = parse(raw)
    hit = _config(root, keys)
    if hit is None:
        raise ValueError("not in the file")
    source, level = hit
    if level == 0:
        raise ValueError("already a value of its own" if not source.is_object else "already an object of its own")
    if value is not None and source.is_object:
        raise ValueError("an object, not a value")
    node, depth = root, 0
    for name, index in keys[:-1]:
        child = node.find(name, index)
        if child is None or not child.is_object:
            break
        node, depth = child, depth + 1
    if node.origin is not None:
        raise ValueError(f"inside the included {node.origin}")
    attrs = {k: v for k, v in source.attrs.items() if k not in ("id", "include")}
    leaf_name, leaf_index = keys[-1]
    rest = keys[depth:-1]
    lines = [(d + 1, _tag(n, i)) for d, (n, i) in enumerate(rest)]
    if source.is_object:
        lines.append((len(rest) + 1, _tag(leaf_name, leaf_index, attrs, close=True)))
    else:
        text = source.value if value is None else value
        lines.append((len(rest) + 1, f"{_tag(leaf_name, leaf_index, attrs)}{escape(text)}</{leaf_name}>"))
    lines += [(d + 1, f"</{n}>") for d, (n, _) in reversed(list(enumerate(rest)))]
    return _insert_lines(raw, node, lines)


#: CompoundConfig's value types (Io::XmlFormat::TYPE_VALUES).
TYPES = ("int", "hex", "real", "bool", "string")


def new(raw: bytes, parent: list[tuple[str, str]], name: str, index: str, kind: str, value: str = "") -> bytes:
    """cconfiged's New (the attribute builder): an object or a typed value, added
    to an object of this file. A value whose text would read as another type,
    or an empty string, is written with its `type` (as the library writes it)."""
    import re
    from xml.sax.saxutils import escape

    if not re.fullmatch(r"[A-Za-z_][\w.-]*", name or ""):
        raise ValueError(f"{name!r} is not a name")
    if index and not re.fullmatch(r"[\w*.+-]+", index):
        raise ValueError(f"{index!r} is not an index")
    root = parse(raw)
    node = _own(root, parent)
    if not node.is_object:
        raise ValueError("a value holds nothing: pick an object")
    if node.find(name, index) is not None:
        raise ValueError(f"{name}[{index}] is already there" if index else f"{name} is already there")
    if kind == "object":
        return _insert_lines(raw, node, [(1, _tag(name, index, close=True))])
    if kind not in TYPES:
        raise ValueError(f"no such type {kind!r}")
    value = value.strip()
    read = value_of(value)[0] if value else "string"
    if kind != "string" and read != kind and not (kind == "real" and read == "int"):
        raise ValueError(f"{value!r} is not a valid {kind}")
    attrs = {"type": kind} if (kind == "string" and (not value or read != "string")) or (kind == "real" and read == "int") else {}
    return _insert_lines(raw, node, [(1, f"{_tag(name, index, attrs)}{escape(value)}</{name}>")])


def _cut(raw: bytes, node: "Node") -> bytes:
    """The element taken out, with its line when it had one to itself."""
    start, end = node.elem
    line_start = raw.rfind(b"\n", 0, start) + 1
    line_end = raw.find(b"\n", end)
    line_end = len(raw) if line_end < 0 else line_end + 1
    if not raw[line_start:start].strip() and not raw[end:line_end].strip():
        return raw[:line_start] + raw[line_end:]
    return raw[:start] + raw[end:]


def delete(raw: bytes, keys: list[tuple[str, str]]) -> bytes:
    """cconfiged's Delete: an own value or object (and all it holds) taken out."""
    return _cut(raw, _own(parse(raw), keys, "delete"))


def rename(raw: bytes, keys: list[tuple[str, str]], name: str, index: str) -> bytes:
    """cconfiged's Rename (name and index): the start tag and the end tag, nothing else."""
    import re
    from xml.sax.saxutils import quoteattr

    if not re.fullmatch(r"[A-Za-z_][\w.-]*", name or ""):
        raise ValueError(f"{name!r} is not a name")
    if index and not re.fullmatch(r"[\w*.+-]+", index):
        raise ValueError(f"{index!r} is not an index")
    root = parse(raw)
    node = _own(root, keys, "rename")
    if (name, index) != (node.name, node.index) and node.parent.find(name, index) is not None:
        raise ValueError(f"{name}[{index}] is already there" if index else f"{name} is already there")
    start = node.elem[0]
    tag = raw[start:node.open_end].decode("utf-8")
    m = re.match(r"<([^\s/>]+)", tag)
    tag = f"<{name}" + tag[m.end():]
    idm = re.search(r"""\sid\s*=\s*(".*?"|'.*?')""", tag)
    if idm and index:
        tag = tag[:idm.start()] + f" id={quoteattr(index)}" + tag[idm.end():]
    elif idm:
        tag = tag[:idm.start()] + tag[idm.end():]
    elif index:
        tag = f"<{name} id={quoteattr(index)}" + tag[len(name) + 1:]
    out = raw[:start] + tag.encode() + raw[node.open_end:]
    if node.close is not None:
        shift = len(tag.encode()) - (node.open_end - start)
        close = node.close + shift
        old_end = len(f"</{node.name}>".encode())
        out = out[:close] + f"</{name}>".encode() + out[close + old_end:]
    return out


def fragment(raw: bytes, keys: list[tuple[str, str]]) -> str:
    """What Copy takes: the element as written here (or, inherited, where it is
    found), its lines brought back to the left margin."""
    import textwrap

    root = parse(raw)
    node = exact(root, keys)
    if node is None or node.origin is not None:
        hit = _config(root, keys)
        if hit is None:
            raise ValueError("not in the file")
        node = hit[0]
        if node.origin is not None:
            raise ValueError(f"comes from the included {node.origin}")
    start, end = node.elem
    line_start = raw.rfind(b"\n", 0, start) + 1
    text = raw[line_start:end].decode("utf-8")
    first_indent = text[:start - line_start]
    if not first_indent.strip():
        return textwrap.dedent(text)
    return raw[start:end].decode("utf-8")


def paste(raw: bytes, parent: list[tuple[str, str]], text: str, name: str | None = None, index: str | None = None) -> bytes:
    """Paste: a copied element added to an object of this file (renamed on the way
    when `name`/`index` say so -- a copy of channel[3] pasted as channel[70])."""
    import textwrap

    text = textwrap.dedent(text.strip("\n")).strip()
    try:
        piece = parse(text.encode())
    except Exception as err:  # noqa: BLE001 -- expat's own errors
        raise ValueError(f"not an element: {err}") from err
    if name is not None or index is not None:
        # Renamed inside a throwaway wrapper, so rename() sees it as a child.
        wrapped = b"<X>" + text.encode() + b"</X>"
        text = rename(wrapped, [(piece.name, piece.index)], name or piece.name,
                      piece.index if index is None else index).decode()[3:-4]
        piece = parse(text.encode())
    root = parse(raw)
    node = _own(root, parent)
    if not node.is_object:
        raise ValueError("a value holds nothing: pick an object")
    if node.find(piece.name, piece.index) is not None:
        label = f"{piece.name}[{piece.index}]" if piece.index else piece.name
        raise ValueError(f"{label} is already there: paste it with another index")
    return _insert_lines(raw, node, [(1, line) for line in text.splitlines()])


def include(raw: bytes, keys: list[tuple[str, str]], url: str) -> bytes:
    """cconfiged's Include: the object's contents become a file's (by reference):
    written `<X id="…" include="url"/>`, as the library writes an include."""
    root = parse(raw)
    node = _own(root, keys)
    if not node.is_object:
        raise ValueError("only an object includes a file")
    attrs = {k: v for k, v in node.attrs.items() if k not in ("id", "include")}
    if url:
        attrs["include"] = url
    start, end = node.elem
    return raw[:start] + _tag(node.name, node.index, attrs, close=True).encode() + raw[end:]


def import_(raw: bytes, keys: list[tuple[str, str]], other: bytes) -> bytes:
    """cconfiged's Import: the object's contents replaced by a copy of a file's
    (Object::import -- clear, then merge), kept in this file."""
    import textwrap

    root = parse(raw)
    node = _own(root, keys)
    if not node.is_object:
        raise ValueError("only an object imports a file")
    src = parse(other)
    lines = []
    for kid in src.children:
        start, end = kid.elem
        line_start = other.rfind(b"\n", 0, start) + 1
        block = other[line_start:end].decode("utf-8") if not other[line_start:start].strip() else other[start:end].decode("utf-8")
        lines += [(1, ln) for ln in textwrap.dedent(block).splitlines()]
    attrs = {k: v for k, v in node.attrs.items() if k not in ("id", "include")}
    start, end = node.elem
    head = _tag(node.name, node.index, attrs).encode()
    emptied = raw[:start] + head + b"</" + node.name.encode() + b">" + raw[end:]
    return _insert_lines(emptied, exact(parse(emptied), keys), lines) if lines else emptied


def export(raw: bytes, keys: list[tuple[str, str]]) -> bytes:
    """cconfiged's Export: an object written as a file of its own (its root)."""
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + fragment(raw, keys).rstrip().encode() + b"\n"


def unset(raw: bytes, keys: list[tuple[str, str]]) -> bytes:
    """Take out an object's own value, so it inherits again (its default's)."""
    root = parse(raw)
    node = root
    for name, index in keys:
        node = node.find(name, index) if node is not None else None
    if node is None or node.is_object:
        raise ValueError("not a value of its own")
    if not _inherited(root, keys, node):
        raise ValueError("no default to fall back to: it would be gone")
    start, end = node.elem
    line_start = raw.rfind(b"\n", 0, start) + 1
    line_end = raw.find(b"\n", end)
    line_end = len(raw) if line_end < 0 else line_end + 1
    if not raw[line_start:start].strip() and not raw[end:line_end].strip():
        return raw[:line_start] + raw[line_end:]          # the line was only this value
    return raw[:start] + raw[end:]


def relations(root: "Node", keys: list[tuple[str, str]], limit: int = 300, budget: int = 4000) -> dict:
    """cconfiged's inheritance menus for one item, as paths:

    * inherits -- (inherited) the default it is taken from, then the ones behind it;
    * overrides -- (its own) the defaults it stands in front of;
    * inherited_by -- the real items whose value is this one (a default's reach);
    * overridden_by -- the real items with their own in front of this one.
    The last two walk every instance the `*` in its path stands for (up to `budget`).
    """
    keys = [tuple(k) for k in keys]
    hit = _config(root, keys)
    out = {"inherits": [], "overrides": [], "inherited_by": [], "overridden_by": [], "truncated": False}
    if hit is None:
        return out
    found, level = hit
    label = lambda n: ".".join(f"{a}[{b}]" if b else a for a, b in n.path())  # noqa: E731
    chain = [n for n, _ in _inherited(root, keys, found)]
    if level > 0:
        out["inherits"] = [label(found)] + [label(n) for n in chain]
    else:
        out["overrides"] = [label(n) for n in chain]
    target = found
    cache: dict = {}

    def rows_at(prefix):
        k = tuple(prefix)
        if k not in cache:
            cache[k] = children(root, list(prefix))
        return cache[k]

    paths: list = []

    def expand(prefix, i):
        if len(paths) >= budget:
            out["truncated"] = True
            return
        if i == len(keys):
            paths.append(prefix)
            return
        name, index = keys[i]
        for r in rows_at(prefix):
            if r["name"] == name and (index == STAR or r["index"] == index) and (i == len(keys) - 1 or r["object"]):
                expand(prefix + [(name, r["index"])], i + 1)

    if any(i == STAR for _, i in keys):
        expand([], 0)
    for p in paths:
        if p == keys or STAR in (i for _, i in p):
            continue                                   # itself, or another default
        got = _config(root, p)
        if got is None:
            continue
        node, _ = got
        text = ".".join(f"{a}[{b}]" if b else a for a, b in p)
        if node is target:
            if len(out["inherited_by"]) < limit:
                out["inherited_by"].append(text)
        elif target in (n for n, _ in _inherited(root, p, node)):
            if len(out["overridden_by"]) < limit:
                out["overridden_by"].append(text)
    return out
