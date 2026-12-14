"""The CoBo boards in the MicroTCA crate, through its VadaTech MCH's web page.

The MCH (shelf manager) answers a GET on /get_params.cgi for everything its web
page does; this module sends only three of those:

* `list_sdr` -- the crate's records. A CoBo is an AMC whose FRU device locator
  carries the board's name (`CM044`); its entity instance is 0x60 + its slot, its
  FRU number 4 + its slot (MicroTCA), behind the carrier's IPMB address (0x82).
* `get_fru_state` -- M4 (Active), M1 (Inactive), ... per board.
* `deactivate` then `activate` -- the reboot, as the page's FRU Hotswap does it:
  the board is switched off, waited for at M1, switched on, waited for at M4.

Boards are found again from `list_sdr` (cached five minutes; a reboot reads it again), so a board moved to
another slot is found where it is; a reboot is only sent to a slot found there.
Never while a run is going. Every reboot is one line in the audit (rcc.record).

Set GANIL_MCH_URL (e.g. http://192.168.40.250:8080) to switch this on;
GANIL_MCH_NAMES ("2=CoBo[0],4=CoBo[1]") names slots as the DAQ calls them.
"""

from __future__ import annotations

import html
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

MCH_URL = os.environ.get("GANIL_MCH_URL", "").rstrip("/")
BOARD_NAME = os.environ.get("GANIL_MCH_COBO_NAME", "CM044")
TIMEOUT = float(os.environ.get("GANIL_MCH_TIMEOUT", "10"))
#: How long a board may take to reach M1 after deactivate, and M4 after activate.
OFF_WAIT = float(os.environ.get("GANIL_MCH_OFF_WAIT", "30"))
ON_WAIT = float(os.environ.get("GANIL_MCH_ON_WAIT", "90"))
STEP = float(os.environ.get("GANIL_MCH_STEP", "2"))
#: How often the states are read again while the CoBo tab is open.
REFRESH = float(os.environ.get("GANIL_MCH_REFRESH", "5"))

_lock = threading.Lock()                     # one reboot at a time
_found: tuple[float, list[dict]] = (0.0, [])
_busy: dict[int, str] = {}                   # slot -> what is happening to it

LOCATOR = re.compile(r"^\s*\d+\s+\((0x[0-9a-fA-F]+), LUN \d+\)\s+\(0xc1,\s*(0x[0-9a-fA-F]+)\)\s+FRUDL\s+(.+?)\s*$")
STATE = re.compile(r"FRU State\s*:\s*(M\d)\s*\(([^)]*)\)")
ENTITY = re.compile(r"Entity ID/Instance \(0xc1,\s*(0x[0-9a-fA-F]+)\)")


class MchError(RuntimeError):
    pass


def enabled() -> bool:
    return bool(MCH_URL)


def _names() -> dict[int, str]:
    out = {}
    for part in os.environ.get("GANIL_MCH_NAMES", "").split(","):
        slot, _, name = part.partition("=")
        if slot.strip().isdigit() and name.strip():
            out[int(slot)] = name.strip()
    return out


def _get(**params: str) -> str:
    """One GET of the MCH's cgi; the answer as text (tags out)."""
    url = f"{MCH_URL}/get_params.cgi?{urllib.parse.urlencode({'page_ID': '1', 'page_heading': 'x', **params})}"
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as answer:
            body = answer.read().decode("latin-1")
    except OSError as err:
        raise MchError(f"the MCH at {MCH_URL} did not answer: {err}") from None
    return html.unescape(re.sub(r"<[^>]*>", "", body))


def _state(addr: str, fru: int) -> tuple[str, str, str | None]:
    text = _get(command="get_fru_state", param_a=addr, param_f=str(fru))
    m, e = STATE.search(text), ENTITY.search(text)
    return (m.group(1), m.group(2), e.group(1).lower() if e else None) if m else ("?", text.strip()[-120:], None)


def boards(fresh: bool = False) -> list[dict]:
    """The CoBo boards the MCH lists: slot, IPMB address, FRU, name."""
    global _found
    if not fresh and time.time() - _found[0] < 300:
        return _found[1]
    found = []
    for line in _get(command="list_sdr").splitlines():
        m = LOCATOR.match(line)
        if not m or m.group(3).strip() != BOARD_NAME:
            continue
        slot = int(m.group(2), 16) - 0x60
        if 1 <= slot <= 12:
            found.append({"slot": slot, "addr": m.group(1).lower(), "fru": slot + 4, "instance": m.group(2).lower()})
    names = _names()
    for b in found:
        b["name"] = names.get(b["slot"], f"AMC{b['slot']:02d}")
    found.sort(key=lambda b: b["slot"])
    _found = (time.time(), found)
    return found


def _read() -> dict:
    try:
        found = boards()
        # The MCH answers one at a time (a second a board): a few asked at once at most.
        with ThreadPoolExecutor(max_workers=2) as pool:
            states = list(pool.map(lambda b: _state(b["addr"], b["fru"]), found))
        out = [{**b, "state": code, "state_text": word, "checked": instance == b["instance"]}
               for b, (code, word, instance) in zip(found, states)]
        return {"enabled": True, "url": MCH_URL, "boards": out, "error": None, "at": time.time()}
    except MchError as err:
        return {"enabled": True, "url": MCH_URL, "boards": [], "error": str(err), "at": time.time()}


_last: dict | None = None
_asked = 0.0
_reader: threading.Thread | None = None


def _keep_reading() -> None:
    """Re-read the MCH while someone is looking (asked in the last minute), then stop."""
    global _last, _reader
    while time.time() - _asked < 60:
        _last = _read()
        time.sleep(REFRESH)
    _reader = None


def view() -> dict:
    """Every CoBo with its state, as the page draws it. The MCH takes seconds to
    answer, so this is the last reading (kept fresh in the background while the
    tab is open); only the first call of a while waits for one."""
    global _asked, _reader, _last
    if not enabled():
        return {"enabled": False, "boards": []}
    _asked = time.time()
    if _last is None or time.time() - _last["at"] > 120:
        _last = _read()
    if _reader is None:
        _reader = threading.Thread(target=_keep_reading, name="mch-read", daemon=True)
        _reader.start()
    return {**_last, "boards": [{**b, "busy": _busy.get(b["slot"])} for b in _last["boards"]]}


def _wait(b: dict, want: str, seconds: float) -> str:
    end = time.monotonic() + seconds
    code = "?"
    while time.monotonic() < end:
        code = _state(b["addr"], b["fru"])[0]
        if code == want:
            return code
        time.sleep(STEP)
    return code


def reboot(slot: int, who: str, run_going: bool) -> dict:
    """Deactivate, wait for M1, activate, wait for M4. Refused while a run goes."""
    from .rcc import record

    if not enabled():
        raise MchError("no MCH is set for this service (GANIL_MCH_URL)")
    if run_going:
        record(who, f"cobo-reboot slot {slot}", False, "refused: a run is going")
        raise MchError("A run is going: stop it before rebooting a CoBo.")
    board = next((b for b in boards(fresh=True) if b["slot"] == slot), None)
    if board is None:
        raise MchError(f"The MCH lists no {BOARD_NAME} in slot {slot}.")
    code, _, instance = _state(board["addr"], board["fru"])
    if instance != board["instance"]:
        raise MchError(f"FRU {board['fru']} at {board['addr']} is not the board in slot {slot}; nothing sent.")
    if not _lock.acquire(blocking=False):
        raise MchError("Another CoBo is being rebooted; wait for it.")
    label = f"cobo-reboot {board['name']} (slot {slot})"
    try:
        _busy[slot] = "switching off"
        _get(command="deactivate", param_a=board["addr"], param_f=str(board["fru"]))
        off = _wait(board, "M1", OFF_WAIT)
        if off != "M1":
            record(who, label, False, f"did not switch off (state {off}); not switched on again")
            return {"ok": False, "board": board, "state": off, "reply": f"{board['name']} did not reach M1 (now {off})."}
        _busy[slot] = "switching on"
        _get(command="activate", param_a=board["addr"], param_f=str(board["fru"]))
        on = _wait(board, "M4", ON_WAIT)
        ok = on == "M4"
        reply = f"{board['name']}: off, then on ({on})" if ok else f"{board['name']} switched on but is at {on}, not M4"
        record(who, label, ok, reply + f" -- was {code}")
        return {"ok": ok, "board": board, "state": on, "reply": reply}
    except MchError as err:
        record(who, label, False, str(err))
        raise
    finally:
        _busy.pop(slot, None)
        _lock.release()
