"""What changed in the ECC configuration since the previous run, in a line for its run log.

At every run start the .xcfg files that run used are kept (each distinct file once, by its
sha) in DATA_DIR/run-configs/, with one line per run in runs.jsonl. `since_last_run()` compares
the last run's with the files selected now:

    CoBo[5] multiplicityLevel 4 -> 2; CoBo[5] isAllChannelRead false -> true

A file saved here while the ECC is up is not what the run uses until the next Init
(rcc.in_use_changed): such a run is kept with the copy the ECC runs with.
"""

# ponytail: a file edited outside this page (cconfiged) with the ECC up is taken as in use, and a
# change inside an `include`d file is not seen; keep the files at ECC init, includes too, if either is used.

from __future__ import annotations

import functools
import hashlib
import itertools
import json
import logging
from xml.parsers.expat import ExpatError

from . import config, rcc, xcfg

log = logging.getLogger("ganil.changes")

STEPS = ("describe", "prepare", "configure")
MAX_ITEMS = 12


def _folder():
    return config.DATA_DIR / "run-configs"


def _files(ids: dict, in_use: bool) -> dict[str, dict]:
    """{step: {name, path, data}} for the selected set; `in_use`: as the initialized ECC read them."""
    backups = ((rcc.in_use_changed() or {}).get("files") or {}) if in_use else {}
    out = {}
    for step in STEPS:
        if not ids.get(step):
            continue
        try:
            found = rcc.ecc_file(step, ids[step])
        except (rcc.RCCError, ValueError) as err:
            if not in_use:
                raise                                # comparing: never "nothing changed" for a file not read
            log.warning("run configuration: %s %s not kept: %s", step, ids[step], err)
            continue
        path = found["path"]
        if path in backups:
            with open(backups[path]["backup"], "rb") as handle:
                data = handle.read()
        else:
            data = found["text"].encode()
        out[step] = {"name": ids[step], "path": path, "data": data}
    return out


def record(attempt) -> None:
    """A run started (monitor.on_run_started): keep the configuration it runs with."""
    ids = rcc.watch.last().get("ecc_config") or {}
    if not ids:
        log.warning("run %s: the run control named no ECC configuration, none kept", attempt.run)
        return
    line = {"run": attempt.run, "started": attempt.started.isoformat(), "files": {}}
    _folder().mkdir(parents=True, exist_ok=True)
    for step, f in _files(ids, in_use=True).items():
        sha = hashlib.sha256(f["data"]).hexdigest()
        kept = _folder() / f"{sha}.xcfg"
        if not kept.exists():
            kept.write_bytes(f["data"])
        line["files"][step] = {"name": f["name"], "path": f["path"], "sha": sha}
    with (_folder() / "runs.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(line) + "\n")


def _kept() -> list[dict]:
    """The runs kept, oldest first."""
    try:
        lines = (_folder() / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for raw in lines:
        try:
            out.append(json.loads(raw))
        except ValueError:                           # a line cut short
            continue
    return out


def _leaves(node, keys=()) -> dict[tuple, str]:
    out: dict[tuple, str] = {}
    for child in node.children:
        path = (*keys, (child.name, child.index))
        if child.is_object:
            for k, v in _leaves(child, path).items():
                out.setdefault(k, v)
        else:
            out.setdefault(path, child.value)
    return out


def diff(old: bytes, new: bytes) -> list[tuple[tuple, str | None, str | None]]:
    """[(path, before, after)] of the values that differ. A value written on one side only is
    compared with what the other side's defaults (`*`) give that path -- also for an instance
    this file does not name there: the hardware it stands for is in the describe file."""
    la, lb = _leaves(xcfg.parse(old)), _leaves(xcfg.parse(new))

    def value(leaves, path):
        # Exact first, then `*` from the deepest level up (xcfg's order).
        options = [[(n, i)] if i in ("", xcfg.STAR) else [(n, i), (n, xcfg.STAR)] for n, i in path]
        return next((leaves[p] for p in itertools.product(*options) if p in leaves), None)

    out = []
    for path in dict.fromkeys([*la, *lb]):
        was, now = value(la, path), value(lb, path)
        if was != now:
            out.append((path, was, now))
    return out


def _ranges(items: list[str]) -> str:
    """0,1,2,5 as `0-2,5`; anything that is not a number as it is."""
    if not all(i.isdecimal() for i in items):
        return ",".join(items)
    out: list[list[int]] = []
    for n in sorted({int(i) for i in items}):
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in out)


def _label(path: tuple, full: bool) -> str:
    """Node[CoBo].Instance[5].AsAd[*].Aget[*].Global.Reg2.multiplicityLevel as
    `CoBo[5] multiplicityLevel`; `full` keeps every level but the Node/Instance wrapping."""
    parts, node = [], None
    for name, index in path[:-1]:
        if name == "Node" and index:
            node = index
            continue
        if name == "Instance" and node:
            name, node = node, None
        if full or index not in ("", xcfg.STAR):
            parts.append(f"{name}[{index}]" if index else name)
    name, index = path[-1]
    return " ".join([*parts, f"{name}[{index}]" if index else name])


def items(changes: list[tuple[tuple, str | None, str | None]]) -> list[str]:
    """`CoBo[5] multiplicityLevel 4 -> 2`, one per change; the same change over several
    instances of one level (channel 0..67) is one item."""
    groups: dict[tuple, tuple[tuple, list[str]]] = {}
    for path, was, now in changes:
        at = max((i for i, (_, index) in enumerate(path) if index not in ("", xcfg.STAR)
                  and path[i][0] != "Node"), default=None)
        blank = path if at is None else (*path[:at], (path[at][0], None), *path[at + 1:])
        groups.setdefault((blank, was, now), (path, []))[1].append("" if at is None else path[at][1])
    rows = []
    for (blank, was, now), (path, indexes) in groups.items():
        shown = tuple((n, _ranges(indexes) if i is None else i) for n, i in blank)
        rows.append((shown, f"{was if was is not None else '(none)'} -> {now if now is not None else '(none)'}"))
    short = [_label(p, False) for p, _ in rows]
    return [f"{s if short.count(s) == 1 else _label(p, True)} {change}" for (p, change), s in zip(rows, short)]


def _compare(old: dict[str, dict], new: dict[str, dict], values) -> list[str]:
    """What differs between two runs' files, both {step: {name, path, …}}; `values(step)` compares
    the contents of one. The prepare step mostly reads the configure file: it is said once."""
    found, seen = [], set()
    for step in STEPS:
        if step not in old or step not in new:
            continue
        a, b = old[step], new[step]
        if a["name"] != b["name"] and (a["name"], b["name"]) not in seen:
            found.append(f"config {a['name']} -> {b['name']}")
        seen.add((a["name"], b["name"]))
        if (a["path"], b["path"]) not in seen:
            seen.add((a["path"], b["path"]))
            found += values(step)
    return found


def _data(sha: str) -> bytes:
    return (_folder() / f"{sha}.xcfg").read_bytes()


@functools.lru_cache(maxsize=2000)
def _between(old_sha: str, new_sha: str) -> tuple[str, ...]:
    return () if old_sha == new_sha else tuple(items(diff(_data(old_sha), _data(new_sha))))


def by_run() -> dict[str, dict]:
    """{"<run>@<started>": {since, items}} for History: every run kept whose configuration
    differs from that of the run kept before it (`since`)."""
    out, kept = {}, _kept()
    for a, b in zip(kept, kept[1:]):
        try:
            found = _compare(a["files"], b["files"], lambda step: _between(a["files"][step]["sha"], b["files"][step]["sha"]))
        except (OSError, ValueError, ExpatError) as err:   # one lost file must not empty the whole list
            log.warning("run %s: its configuration cannot be compared: %s", b["run"], err)
            continue
        if found:
            out[f"{b['run']}@{b['started']}"] = {"since": a["run"], "items": found}
    return out


def since_last_run() -> dict:
    """{run, text, count, pending}: `text` for the run log ("" when nothing changed); run None:
    no run's configuration is kept yet; `pending`: a change saved but not read by the ECC yet."""
    kept = _kept()
    if not kept:
        return {"run": None, "text": "", "count": 0, "pending": False}
    last = kept[-1]
    ids = {k: v for k, v in (rcc.watch.last().get("ecc_config") or {}).items() if k in last["files"]}
    if not ids:
        raise rcc.RCCError("the run control does not say which ECC configuration is selected")
    files = _files(ids, in_use=False)
    found = _compare(last["files"], files, lambda step: items(diff(_data(last["files"][step]["sha"]), files[step]["data"])))
    text = "; ".join(found[:MAX_ITEMS])
    if len(found) > MAX_ITEMS:
        text += f"; and {len(found) - MAX_ITEMS} more"
    pending = bool(found) and rcc.in_use_changed() is not None and rcc._ecc_initialized(rcc.watch.last())
    return {"run": last["run"], "text": text,
            "count": len(found), "pending": pending}
