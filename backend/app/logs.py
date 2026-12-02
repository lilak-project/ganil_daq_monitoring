"""The DAQ's own logs, one tab each on the Run page.

What the DAQ's windows print, as far as it reaches a file:

* `status` -- rclog.xml, the log collector (RCLOG) every part sends to; the
  run-control GUI's log table is this. log4j XML: one event, its message
  (may be many lines), its throwable, its properties.
* `rcc` -- rcc.txt, the RunControlServer window.
* `gui` -- rcc_gui.txt, the RCC_GUI window (the operator's run notes are here).
* `ecc` -- getEccSoapServer.log, the tmux pane running the ECC server (tee'd
  into DAQHOME, two folders above the experiment: …/get/).
* `narval` -- NARVAL's naming / central / PolyORB logs (start_ACQ writes them).

The NARVAL aws_shell window and the start_ACQ pane print to their terminal
only; nothing of theirs is on disk to show.

Text logs are cut into entries the same way: a line with a `(HH:MM:SS - date)`
stamp opens one, lines without go under it (a note, a stack trace). Only the
tail of each file is read -- the ECC log is near 100 MB.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from pathlib import Path

from . import config

TAIL = 768 * 1024


def _ecc_log() -> Path:
    env = os.environ.get("GANIL_ECC_LOG")
    if env:
        return Path(env)
    # …/<disk>/ganacq_manip/<experiment>/acquisition → …/<disk>/get/getEccSoapServer.log
    return config.ACQ_ROOT.parents[2] / "get" / "getEccSoapServer.log"


def sources() -> dict[str, dict]:
    log = config.LOG_DIR
    return {
        "status": {"label": "Status log", "files": [log / "rclog.xml"], "xml": True},
        "rcc": {"label": "RC server", "files": [log / "rcc.txt"]},
        "gui": {"label": "RC GUI", "files": [log / "rcc_gui.txt"]},
        "ecc": {"label": "ECC server", "files": [_ecc_log()]},
        "narval": {"label": "NARVAL", "files": [log / f"n_{n}.{e}" for n in ("naming", "central", "polyorb") for e in ("log", "err")]},
    }


def _tail(path: Path, size: int = TAIL) -> tuple[str, bool]:
    """The last `size` bytes, and whether the file was cut."""
    with path.open("rb") as handle:
        handle.seek(0, 2)
        end = handle.tell()
        handle.seek(max(0, end - size))
        data = handle.read()
    return data.decode("utf-8", "replace"), end > size


#: `(HH:MM:SS - DD/MM/YY[YY]) LEVEL - logger - message`; the ECC server writes no logger.
STAMP = re.compile(r"^\((\d\d:\d\d:\d\d) - (\d\d)/(\d\d)/(\d{2,4})\) (\w+) - (?:([\w.\[\]]+) - )?(.*)$")


def parse_text(text: str, cut: bool) -> list[dict]:
    entries: list[dict] = []
    lines = text.splitlines()
    if cut and lines:
        lines = lines[1:]                     # the first line is probably half a line
    for line in lines:
        m = STAMP.match(line)
        if m:
            hms, d, mo, y, level, who, msg = m.groups()
            year = int(y) + (2000 if len(y) == 2 else 0)
            # The DAQ stamps in UTC (rcclog.py reads them the same way).
            at = datetime.strptime(f"{year}-{mo}-{d} {hms}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
            entries.append({"at": at, "level": level, "who": who or "", "text": msg, "more": ""})
        elif entries and entries[-1]["at"] is not None:
            e = entries[-1]
            if line.strip() or e["more"]:
                e["more"] = f"{e['more']}\n{line}" if e["more"] else line
        elif line.strip():
            entries.append({"at": None, "level": "", "who": "", "text": line, "more": ""})
    for e in entries:
        e["more"] = e["more"].rstrip()
        if not e["text"].strip() and e["more"]:   # "rcc_gui - " then the message on the next line
            first, _, rest = e["more"].partition("\n")
            e["text"], e["more"] = first, rest
    return entries


EVENT = re.compile(r"<log4j:event\b(.*?)>(.*?)</log4j:event>", re.S)
ATTR = re.compile(r'(\w+)="([^"]*)"')
CDATA = r"<log4j:{0}><!\[CDATA\[(.*?)\]\]></log4j:{0}>"
DATA = re.compile(r'<log4j:data name="([^"]*)" value="([^"]*)"/>')


def parse_xml(text: str) -> list[dict]:
    entries = []
    for head, body in EVENT.findall(text):
        attrs = dict(ATTR.findall(head))
        msg = re.search(CDATA.format("message"), body, re.S)
        thrown = re.search(CDATA.format("throwable"), body, re.S)
        message = (msg.group(1) if msg else "").strip("\n")
        first, _, rest = message.partition("\n")
        try:
            at = int(attrs.get("timestamp", "")) / 1000
        except ValueError:
            at = None
        entries.append({
            "at": at, "level": attrs.get("level", ""), "who": attrs.get("logger", ""),
            "text": first, "more": rest.rstrip(),
            "thrown": (thrown.group(1).strip() if thrown else ""),
            "props": dict(DATA.findall(body)),
            "thread": attrs.get("thread", ""),
        })
    return entries


def read(key: str, limit: int = 500) -> dict:
    """The newest `limit` entries of one tab, newest first, and each file's state."""
    source = sources().get(key)
    if source is None:
        raise KeyError(key)
    files, entries = [], []
    for path in source["files"]:
        try:
            st = path.stat()
        except OSError:
            files.append({"path": str(path), "exists": False})
            continue
        files.append({"path": str(path), "exists": True, "size": st.st_size, "modified": st.st_mtime})
        text, cut = _tail(path)
        found = parse_xml(text) if source.get("xml") else parse_text(text, cut)
        for e in found:
            e["file"] = path.name
        entries += found
    entries.reverse()                         # newest first; same-second lines keep their order backwards too
    entries.sort(key=lambda e: e["at"] or 0, reverse=True)
    return {"key": key, "label": source["label"], "files": files, "entries": entries[:limit]}


def tabs() -> list[dict]:
    return [{"key": k, "label": v["label"], "files": [str(p) for p in v["files"]]} for k, v in sources().items()]
