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
Off and Reboot only when run control answers and the ECC is broken up, with the whole DAQ or alone (rcc.cobo_blocked). Every reboot is one line in the audit (rcc.record).

Set GANIL_MCH_URL (e.g. http://192.168.40.250:8080) to switch this on;
GANIL_MCH_NAMES ("2=CoBo[0],4=CoBo[1]") names slots as the DAQ calls them.
"""

from __future__ import annotations

import html
import http.client
import os
import re
import threading
import time
import urllib.parse
import urllib.request

MCH_URL = os.environ.get("GANIL_MCH_URL", "").rstrip("/")
BOARD_NAME = os.environ.get("GANIL_MCH_COBO_NAME", "CM044")
TIMEOUT = float(os.environ.get("GANIL_MCH_TIMEOUT", "10"))
#: How long a board may take to reach M1 after deactivate, and M4 after activate.
OFF_WAIT = float(os.environ.get("GANIL_MCH_OFF_WAIT", "30"))
ON_WAIT = float(os.environ.get("GANIL_MCH_ON_WAIT", "90"))
STEP = float(os.environ.get("GANIL_MCH_STEP", "2"))
#: How often the states are read again while the CoBo tab is open, and how long the MCH is left
#: alone after a reading that failed. Rare on purpose: read every 5 s, atomx's MCH stopped
#: answering one afternoon (2026-12-29; whether the reading did it is not known).
REFRESH = float(os.environ.get("GANIL_MCH_REFRESH", "30"))
REST = float(os.environ.get("GANIL_MCH_REST", "60"))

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


def busy() -> bool:
    """A CoBo command is going (rcc.gates then refuses Init, Start, ...)."""
    return _lock.locked()


def _names_file():
    from .config import DATA_DIR
    return DATA_DIR / "cobo_names.json"


def _saved_names() -> dict:
    """cobo_names.json; missing, broken or not an object: empty."""
    import json
    try:
        saved = json.loads(_names_file().read_text())
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def _names() -> dict[int, str]:
    """Each slot's name: GANIL_MCH_NAMES, then what was typed on the CoBo tab (cobo_names.json)."""
    out = {}
    for part in os.environ.get("GANIL_MCH_NAMES", "").split(","):
        slot, _, name = part.partition("=")
        if slot.strip().isdigit() and name.strip():
            out[int(slot)] = name.strip()
    out.update({int(k): v for k, v in _saved_names().items() if k.isdecimal() and v and isinstance(v, str)})
    return out


#: What the MCH's web page says when it could not open its own session (now and then, more
#: when asked twice at once): the command was not carried out, so it is asked again.
NO_SESSION = "Unable to connect to server"
TRIES = 6
_line = threading.Lock()                     # one question to the MCH at a time


class MchNoSession(MchError):
    pass


def _get(*, tries: int = TRIES, **params: str) -> str:
    """One GET of the MCH's cgi; the answer as text (tags out). Asked again when the MCH had no session."""
    for n in range(tries):
        if n:
            time.sleep(min(STEP, 1))
        with _line:
            text = _get_once(**params)
        if NO_SESSION not in text:
            return text
    if tries == 1:
        raise MchNoSession(f"MCH session unavailable ({NO_SESSION}). Next check in {REST:g} s.")
    raise MchNoSession(f"the MCH at {MCH_URL} could not open its session in {tries} tries ({NO_SESSION})")


def _get_once(**params: str) -> str:
    """One GET of the MCH's cgi; the answer as text (tags out)."""
    url = f"{MCH_URL}/get_params.cgi?{urllib.parse.urlencode({'page_ID': '1', 'page_heading': 'x', **params})}"
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as answer:
            body = answer.read().decode("latin-1")
    except (OSError, http.client.HTTPException) as err:     # a cut-off answer is not an OSError
        raise MchError(f"the MCH at {MCH_URL} did not answer: {err!r}") from None
    return html.unescape(re.sub(r"<[^>]*>", "", body))


def _state(addr: str, fru: int, *, tries: int = TRIES) -> tuple[str, str, str | None]:
    try:
        text = _get(tries=tries, command="get_fru_state", param_a=addr, param_f=str(fru))
    except MchNoSession:
        return "?", NO_SESSION, None        # unknown, not a failure: a wait asks again
    m, e = STATE.search(text), ENTITY.search(text)
    return (m.group(1), m.group(2), e.group(1).lower() if e else None) if m else ("?", text.strip()[-120:], None)


def boards(fresh: bool = False, *, tries: int = TRIES) -> list[dict]:
    """The CoBo boards the MCH lists: slot, IPMB address, FRU, name."""
    global _found
    if not fresh and _found[1] and time.time() - _found[0] < 300:
        return _found[1]
    found = []
    for line in _get(tries=tries, command="list_sdr").splitlines():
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
        found = boards(tries=1)
        if not found:
            raise MchError(f"MCH lists no {BOARD_NAME} boards. Next check in {REST:g} s.")
        states = []
        for b in found:                             # one at a time (_line), a second a board
            states.append(_state(b["addr"], b["fru"], tries=1))
            if states[-1][1] == NO_SESSION:         # it has none for the others either: leave it alone
                raise MchError(f"the MCH at {MCH_URL} answers, but not about its boards ({NO_SESSION}); asked again in {REST:.0f} s")
        out = [{**b, "state": code, "state_text": word, "checked": instance == b["instance"]}
               for b, (code, word, instance) in zip(found, states)]
        return {"enabled": True, "url": MCH_URL, "boards": out, "error": None, "at": time.time()}
    except MchError as err:
        return {"enabled": True, "url": MCH_URL, "boards": [], "error": str(err), "at": time.time()}


_last: dict | None = None
_asked = 0.0
_reader: threading.Thread | None = None
_view_lock = threading.Lock()


def _keep_reading() -> None:
    """Re-read the MCH while someone is looking (asked in the last minute), then stop."""
    global _last, _reader
    while True:
        with _view_lock:
            if time.time() - _asked >= 60:
                _reader = None
                return
            last = _last
            if last and not busy() and time.time() - last["at"] >= (REST if last["error"] else REFRESH):
                _last = _read()
        time.sleep(min(1, REFRESH))


def _forget() -> None:
    """After a command the last reading is stale: the next view reads the MCH again."""
    global _last
    with _view_lock:
        _last = None


def view() -> dict:
    # Concurrent tabs share a single initial read and background worker.
    with _view_lock:
        return _view()


def _view() -> dict:
    """Every CoBo with its state, as the page draws it. The MCH takes seconds to
    answer, so this is the last reading (kept fresh in the background while the
    tab is open); only the first call of a while waits for one."""
    global _asked, _reader, _last
    if not enabled():
        return {"enabled": False, "boards": []}
    _asked = time.time()
    if (_last is None or time.time() - _last["at"] > 120) and not busy():
        _last = _read()
    if _last is None:
        return {"enabled": True, "url": MCH_URL, "boards": [], "error": "a CoBo command is going; the states follow it"}
    if _reader is None:
        _reader = threading.Thread(target=_keep_reading, name="mch-read", daemon=True)
        _reader.start()
    names = _names()
    return {**_last, "boards": [{**b, "name": names.get(b["slot"], f"AMC{b['slot']:02d}"), "busy": _busy.get(b["slot"])}
                                for b in _last["boards"]]}


def rename(slot: int, name: str, who: str) -> dict:
    """Name a slot's board as the DAQ calls it (CoBo[0], ...); empty: back to AMCnn. Nothing reaches the MCH."""
    import json
    from .rcc import record
    name = " ".join(name.split())[:40]
    path = _names_file()
    saved = _saved_names()
    if name:
        saved[str(slot)] = name
    else:
        saved.pop(str(slot), None)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(saved, indent=2) + "\n")
    tmp.replace(path)
    record(who, f"cobo-name slot {slot}", True, name or "(default)")
    return view()


def _wait(b: dict, want: str, seconds: float) -> str:
    end = time.monotonic() + seconds
    code = "?"
    while time.monotonic() < end:
        code = _state(b["addr"], b["fru"])[0]
        if code == want:
            return code
        time.sleep(STEP)
    return code


def _checked(board: dict) -> str:
    code, _, instance = _state(board["addr"], board["fru"])
    if code == "?" and instance is None:
        raise MchError(f"The MCH did not tell the state of {board['name']} (slot {board['slot']}); nothing sent. Try again.")
    if instance != board["instance"]:
        raise MchError(f"FRU {board['fru']} at {board['addr']} is not the board in slot {board['slot']}; nothing sent.")
    return code


def _release() -> None:
    _busy.clear()
    _lock.release()
    _forget()


def _cycle(found: list[dict], who: str, label: str) -> dict:
    """Switch every board off, wait for M1, switch those on again, wait for M4.
    A board that does not reach M1 is not switched on (it says so). If the MCH fails
    half way, every board that was sent deactivate is sent activate again, so none is
    left off by an error; the audit names them. The CoBo lock is held (_take)."""
    from .rcc import record

    sent: list[dict] = []
    try:
        was = {b["slot"]: _checked(b) for b in found}
        for b in found:
            _busy[b["slot"]] = "switching off"
            sent.append(b)
            _get(command="deactivate", param_a=b["addr"], param_f=str(b["fru"]))
        off = {b["slot"]: _wait(b, "M1", OFF_WAIT) for b in found}
        back = [b for b in found if off[b["slot"]] == "M1"]
        for b in back:
            _busy[b["slot"]] = "switching on"
            _get(command="activate", param_a=b["addr"], param_f=str(b["fru"]))
        sent = []                                   # every activate went out
        on = {b["slot"]: _wait(b, "M4", ON_WAIT) for b in back}
        parts = []
        for b in found:
            s = b["slot"]
            if off[s] != "M1":
                parts.append(f"{b['name']} did not switch off (now {off[s]}), left as it is")
            elif on[s] != "M4":
                parts.append(f"{b['name']} switched on but is at {on[s]}, not M4")
            else:
                parts.append(f"{b['name']}: off, then on")
        ok = all(on.get(b["slot"]) == "M4" for b in found)
        reply = "; ".join(parts)
        record(who, label, ok, reply + " -- was " + ", ".join(f"{b['name']} {was[b['slot']]}" for b in found))
        return {"ok": ok, "boards": found, "states": on, "reply": reply}
    except Exception as err:        # not only MchError: no board is left off unsaid
        note = str(err) if isinstance(err, MchError) else f"{type(err).__name__}: {err}"
        if sent:
            again, lost = [], []
            for b in sent:
                try:
                    _get(command="activate", param_a=b["addr"], param_f=str(b["fru"]))
                    again.append(b["name"])
                except MchError:
                    lost.append(b["name"])
            note += f" -- deactivate was sent to {', '.join(b['name'] for b in sent)}; activate sent again to " \
                    f"{', '.join(again) or 'none'}" + (f"; COULD NOT switch on {', '.join(lost)}" if lost else "")
        record(who, label, False, note)
        raise MchError(note) from None
    finally:
        _release()


def switch(slot: int | None, on: bool, who: str, daq) -> dict:
    """Only one half: Activate (on) or Deactivate (off), one board or every board
    (slot None), waiting for M4 or M1. Deactivate only with the ECC broken up."""
    from .rcc import record

    verb = "activate" if on else "deactivate"
    label = f"cobo-{verb} " + ("all" if slot is None else f"slot {slot}")
    _take(who, label, daq, not on)
    try:
        found = boards(fresh=True)
        if slot is not None:
            found = [b for b in found if b["slot"] == slot]
        if not found:
            raise MchError(f"The MCH lists no {BOARD_NAME}" + ("" if slot is None else f" in slot {slot}") + ".")
        want = "M4" if on else "M1"
        for b in found:
            _checked(b)
        for b in found:
            _busy[b["slot"]] = "switching on" if on else "switching off"
            _get(command=verb, param_a=b["addr"], param_f=str(b["fru"]))
        got = {b["slot"]: _wait(b, want, ON_WAIT if on else OFF_WAIT) for b in found}
        ok = all(v == want for v in got.values())
        reply = "; ".join(f"{b['name']}: {got[b['slot']]}" + ("" if got[b["slot"]] == want else f" (not {want})") for b in found)
        record(who, label, ok, reply)
        return {"ok": ok, "states": got, "reply": f"{verb}: {reply}"}
    except Exception as err:
        record(who, label, False, str(err) if isinstance(err, MchError) else f"{type(err).__name__}: {err}")
        raise
    finally:
        _release()


def _take(who: str, label: str, daq, need_broken_up: bool) -> None:
    """Take the one CoBo lock, or refuse. daq is the run control's watch (rcc.watch):
    under its command lock the state is read afresh -- not the last reading -- so no
    Init or Start can slip in between; once taken, rcc.gates refuses them (busy()).
    Off and Reboot need the ECC broken up; On does not."""
    from .rcc import record

    if not enabled():
        raise MchError("no MCH is set for this service (GANIL_MCH_URL)")
    with daq.lock:
        why = daq.not_broken_up() if need_broken_up else None
        if why:
            record(who, label, False, f"refused: {why}")
            raise MchError(f"Not now: {why}. Stop and ECC breakup first, then switch a CoBo off or reboot it.")
        if not _lock.acquire(blocking=False):
            raise MchError("Another CoBo command is going; wait for it.")


def reboot(slots: list[int], who: str, daq) -> dict:
    """The boards picked, together: deactivate, wait for M1, activate, wait for M4. Only with
    the ECC broken up. One slot the MCH does not list and nothing is sent to any."""
    _take(who, "cobo-reboot slot " + ", ".join(map(str, slots)), daq, True)
    try:
        listed = {b["slot"]: b for b in boards(fresh=True)}
        missing = [str(s) for s in slots if s not in listed]
        if missing or not slots:
            raise MchError(f"The MCH lists no {BOARD_NAME} in slot {', '.join(missing) or '(none picked)'}; nothing sent.")
        found = [listed[s] for s in sorted(set(slots))]
    except BaseException:                  # whatever went wrong, the lock is not kept
        _release()
        raise
    return _cycle(found, who, "cobo-reboot " + ", ".join(f"{b['name']} (slot {b['slot']})" for b in found))


def reboot_all(who: str, daq) -> dict:
    """Every CoBo the MCH lists, together: all off, then all on."""
    _take(who, "cobo-reboot all", daq, True)
    try:
        found = boards(fresh=True)
        if not found:
            raise MchError(f"The MCH lists no {BOARD_NAME}.")
    except BaseException:                  # whatever went wrong, the lock is not kept
        _release()
        raise
    return _cycle(found, who, "cobo-reboot all (" + ", ".join(b["name"] for b in found) + ")")
