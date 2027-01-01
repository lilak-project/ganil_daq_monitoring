"""The GANIL run control (RCC), spoken to directly over SOAP.

The RCC server listens on the host (the DAQ container shares the host's
network), so this service asks it over HTTP -- the same SOAP the run-control
GUI and the `ganildaq-*` scripts in the container send. Nothing is executed
inside the container: a `docker exec` there leaves zombies the container's
PID 1 never reaps (see config.py), a SOAP request leaves nothing.

Operation names and arguments are from the RCC's own `rcc.wsdl`
(/opt/ganildaq/20160112/RCC/Linux-x86_64 in the container). Two things that
are easy to get wrong:

* the experiment's state is `rccStateMachine`; `ExperimentStateMachine` is the
  name of the command-line client, not of the SOAP operation;
* an argument must carry the `urn:rcc` namespace (`<rcc:name>`), or the server
  reads it as an empty string and answers "equipment "" does not exist".

Commands are gated on the state the way the container's scripts gate them:
Start from READY, Stop from RUNNING or PAUSED, Init from OFFLINE / IDLE /
READY, storage on/off from READY. Every one is written to `audit.jsonl`.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from http.client import HTTPConnection, HTTPException
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from . import config, nas

log = logging.getLogger("ganil.rcc")

SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
NS = "urn:rcc"

#: The run-control GUI's SMState enum.
STATES = ("OFFLINE", "IDLE", "READY", "RUNNING", "PAUSED", "ERROR", "NOMONITORING", "WARNING")
OFFLINE, IDLE, READY, RUNNING, PAUSED = range(5)

ERROR, NOMONITORING, WARNING = 5, 6, 7

#: Which state each command may be sent from: the experiment's state, or for
#: the ECC-only commands the ECC's own (the experiment must not be taking data).
ALLOWED = {
    "init": {OFFLINE, IDLE, READY},
    "start": {READY},
    "stop": {RUNNING, PAUSED},
    "storage-on": {READY},
    "storage-off": {READY},
    # Breakup (Exit) is the way out of an error, so it is allowed in one.
    "breakup": {IDLE, READY, ERROR, NOMONITORING, WARNING},
    "ecc-init": {OFFLINE, IDLE},
    "ecc-breakup": {IDLE, READY, ERROR, WARNING},
    "narval-init": {OFFLINE, IDLE},
    "narval-breakup": {IDLE, READY, ERROR, WARNING},
}
ALLOWED["ecc-reboot"] = ALLOWED["ecc-breakup"]
#: The commands that act on the ECC alone (`ganildaq-init` / `-breakup --equipment ECC`).
ECC_ONLY = {"ecc-init", "ecc-breakup"}
ECC_REBOOT_SECONDS = 10
#: The commands that may be sent while the experiment carries an error.
IN_ERROR_OK = {"breakup", "ecc-breakup", "narval-breakup"}
#: The commands that act on NARVAL alone (the GUI's EquipmentInit / Exit of it).
NARVAL_ONLY = {"narval-init", "narval-breakup"}


class RCCError(RuntimeError):
    pass


def gates(now: dict) -> dict:
    """`_plain_gates`, and nothing but Stop while a CoBo command goes at the MCH (mch.busy)."""
    from . import mch
    if mch.busy():
        busy = "a CoBo is being switched at the MCH: wait for it"
        return {v: (_plain_gates(now).get(v) if v == "stop" else busy) for v in ALLOWED}
    return _plain_gates(now)


def _plain_gates(now: dict) -> dict:
    """For every command, why it cannot be sent now (None: it can).

    The interlock asked for after an accident (2026-12-02), judged on what the
    RCC reports, and used both by the page (keys off, the reason shown) and by
    `Watch.command` (refused, 409), so a stale page cannot get round it:

    * broken up (OFFLINE / IDLE): Init only -- no Breakup, no ECC keys, no
      Start or Stop;
    * the ECC alone broken up: ECC init only;
    * NARVAL alone broken up (2026-12-22): NARVAL init, or Breakup (and Init when the RCC says IDLE);
    * an Init that left the ECC behind (the RCC IDLE, NARVAL initialized, the ECC
      IDLE -- 2026-12-14, a CoBo's AsAd failing at Init): Init again, ECC init, or Breakup;
    * initialized: Breakup, ECC breakup and Start -- not Init or ECC init;
      Start only when READY;
    * storage on / off: whatever the setup (broken up or not), the one that
      would change something -- on while a storage is off, off while one is on
      -- and never while a run goes or the RCC is in a transition (Init,
      Breakup, Stop not finished);
    * a run going (RUNNING / PAUSED): Stop only;
    * in a transition: nothing; an error: the Breakups only.
    """
    verbs = list(ALLOWED)
    if not now.get("reachable"):
        return {v: now.get("error") or "the run control does not answer" for v in verbs}
    st = now["state"]
    code = st["code"]
    if st["transition"]:
        return {v: "the run control is in a transition" for v in verbs}
    if code in (RUNNING, PAUSED):
        return {v: None if v == "stop" else f"run {now.get('run_number')} is going: Stop it first" for v in verbs}
    ecc_code = _gate_state("ecc-init", now) if now.get("equipment") else -1
    broken_up = code in (OFFLINE, IDLE)
    ecc_broken_up = not broken_up and ecc_code in (OFFLINE, IDLE)
    narval = _narval(now)
    narval_code = ((narval or {}).get("state") or {}).get("code")
    narval_up = narval_code not in (OFFLINE, IDLE, None)
    narval_down = narval_code in (OFFLINE, IDLE) and ecc_code not in (OFFLINE, IDLE, -1)
    ecc_left_behind = broken_up and narval_up and ecc_code in (OFFLINE, IDLE)
    erring = bool(st["error"]) or code == ERROR

    storages = [e for e in now.get("equipment") or [] if e.get("type") == "storage"]

    def why(verb: str) -> str | None:
        # Reboot starts with the same operation. Init is gated separately after the wait.
        if verb == "ecc-reboot":
            verb = "ecc-breakup"
        if verb == "stop":
            return "no run is going"
        if verb in ("storage-on", "storage-off"):
            if not storages:
                return "no storage actor answers"
            want = verb == "storage-on"
            if all(bool(e.get("storage_on")) == want for e in storages):
                return f"storage is already {'on' if want else 'off'}"
            return None
        if verb in NARVAL_ONLY and not narval:
            return "no NARVAL answers"
        if narval_down:
            ok = ("narval-init", "breakup", "init") if broken_up else ("narval-init", "breakup")
            return None if verb in ok else "NARVAL is broken up: NARVAL init first (or Breakup)"
        if ecc_left_behind:
            return None if verb in ("init", "ecc-init", "breakup") else "the Init left the ECC behind: ECC init (or Init, or Breakup)"
        if broken_up:
            return None if verb == "init" else "broken up: Init first"
        if ecc_broken_up:
            return None if verb == "ecc-init" else "the ECC is broken up: ECC init first"
        if verb == "init":
            return "initialized: Breakup first"
        if verb == "ecc-init":
            return "the ECC is initialized"
        if verb == "narval-init":
            return "NARVAL is initialized"
        if erring and verb not in IN_ERROR_OK:
            return "the run control reports an error: Breakup"
        if verb == "start" and code != READY:
            return f"not READY ({st['name']})"
        if verb == "start" and now.get("storage") != "off":
            if now.get("storage_place") == "mixed":
                return "the storages write to different places: pick the disk or the NAS"
            if now.get("storage_place") == "nas" and not (now.get("nas") or {}).get("ok"):
                return f"{(now.get('nas') or {}).get('error')}: write to the local disk instead"
        return None

    return {v: why(v) for v in verbs}


def place_blocked(now: dict) -> dict | None:
    """Why the storages cannot be moved to the local disk / the NAS now (None: they can). None: no NAS is set.
    Only while NARVAL is broken up."""
    from . import mch
    if not now.get("nas"):
        return None
    st = now.get("state") or {}
    if not now.get("reachable"):
        why = now.get("error") or "the run control does not answer"
    elif mch.busy():
        why = "a CoBo is being switched at the MCH: wait for it"
    elif st["transition"]:
        why = "the run control is in a transition"
    elif st["code"] in (RUNNING, PAUSED):
        why = f"run {now.get('run_number')} is going: Stop it first"
    elif st["error"] or st["code"] not in (OFFLINE, IDLE, READY):
        why = "the run control reports an error: Breakup"
    elif now.get("storage_place") is None:
        why = "the run control does not say where the storages write"
    elif any(e["type"] == "storage" and e["state"]["code"] not in (OFFLINE, IDLE) for e in now.get("equipment") or []):
        # A storage actor takes its path once, at NARVAL's Init ("path1"). Told a new one later it
        # answers with it and goes on writing to the old folder (run 512, 2026-12-29).
        why = "the storages keep the folder NARVAL was initialized with: NARVAL breakup first, then NARVAL init"
    else:
        why = None
    out = {to: why or ("the storages write there already" if now.get("storage_place") == to else None) for to in ("local", "nas")}
    if not out["nas"] and not now["nas"]["ok"]:
        out["nas"] = now["nas"]["error"]           # the way back to the disk never waits for the NAS
    return out


def call(op: str, timeout: float | None = None, **args: object) -> dict[str, str]:
    """One SOAP operation. Returns the reply's fields; raises on a refusal."""
    body = "".join(f"<rcc:{k}>{escape(str(v))}</rcc:{k}>" for k, v in args.items())
    envelope = (f'<soap:Envelope xmlns:soap="{SOAP}" xmlns:rcc="{NS}"><soap:Body>'
                f"<rcc:{op}>{body}</rcc:{op}></soap:Body></soap:Envelope>")
    try:
        connection = HTTPConnection(config.RCC_HOST, config.RCC_PORT, timeout=timeout or config.RCC_TIMEOUT)
        try:
            connection.request("POST", "/", envelope.encode(),
                               {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": '""'})
            raw = connection.getresponse().read()
        finally:
            connection.close()
        root = ElementTree.fromstring(raw)
    except (OSError, HTTPException, ElementTree.ParseError) as err:
        raise RCCError(f"run control at {config.RCC_HOST}:{config.RCC_PORT} did not answer: {err}") from err
    reply = root.find(f"{{{SOAP}}}Body/*")
    if reply is None:
        raise RCCError(f"{op}: empty reply")
    if reply.tag == f"{{{SOAP}}}Fault":
        raise RCCError(f"{op}: {(reply.findtext('faultstring') or 'SOAP fault').strip()}")
    fields = {child.tag.rsplit("}", 1)[-1]: (child.text or "") for child in reply}
    if fields.get("Error", "0") != "0":
        raise RCCError(f"{op}: {fields.get('ErrorMessage') or 'refused'}")
    return fields


def _state(fields: dict[str, str]) -> dict:
    code = int(fields.get("SMState", -1))
    return {"code": code, "name": STATES[code] if 0 <= code < len(STATES) else f"UNKNOWN({code})",
            "transition": int(fields.get("SMTransition", 0)), "error": int(fields.get("SMError", 0))}


class Watch:
    """Asks the RCC every few seconds and keeps the last answer."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._command_lock = threading.Lock()
        self._reboot: str | float | None = None
        self._last: dict = {"reachable": False, "error": "not asked yet", "at": None}
        #: Name and type of every equipment. Only changes when a configuration
        #: is loaded, so it is re-read once a minute rather than every poll.
        self._equipment: list[tuple[str, str]] = []
        self._equipment_at = 0.0
        self._ecc_choices: list[dict] = []
        self._ecc_choices_at = 0.0
        self._lost_at: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def forget_equipment(self) -> None:
        """Another run control: its equipment list is asked afresh."""
        self._equipment = []
        self._ecc_choices_at = 0.0

    def _ecc_config(self) -> dict:
        ecc = next((n for n, k in self._equipment if k in ("eccore", "ecc")), None)
        if not ecc:
            return {}
        found = _config_ids(call("rccGetECCoreConfigID", name=ecc)["value"])
        return found[0] if found else {}

    def last(self) -> dict:
        with self._lock:
            phase = self._reboot
            if phase is None:
                return self._last
            if isinstance(phase, float):
                phase = f"Init in {max(0, int(phase - time.monotonic() + 0.999))}s"
            why = "ECC Reboot: " + phase
            return {**self._last, "ecc_reboot": phase, "blocked": dict.fromkeys(ALLOWED, why),
                    "cobo_blocked": why}

    def read(self) -> dict:
        """Everything the page shows, asked now."""
        try:
            if not self._equipment or time.time() - self._equipment_at > 60:
                count = int(call("rccGetEquipmentCount")["value"])
                self._equipment = [(e["name"], e.get("typestr", "")) for e in
                                   (call("rccGetEquipmentByIndex", index=i) for i in range(count))]
                self._equipment_at = time.time()
            if not self._ecc_choices_at or time.time() - self._ecc_choices_at > 60:
                ecc = next((n for n, k in self._equipment if k in ("eccore", "ecc")), None)
                self._ecc_choices = _config_ids(call("rccECCoreGetConfigIDs", name=ecc)["value"]) if ecc else []
                self._ecc_choices_at = time.time()
            equipment = []
            storages = []
            for name, kind in self._equipment:
                item = {"name": name, "type": kind, "state": _state(call("rccEquipmentStateMachine", name=name))}
                if kind == "storage":
                    # The GUI writes the file name X for a storage that is off.
                    item["storage_on"] = call("rccReadStorageFileName", name=name)["value"] != "X"
                    if config.NAS_DIR:
                        item["path"] = call("rccGetStoragePath", name=name)["value"]
                    storages.append(item)
                equipment.append(item)
            run = None
            if storages:
                run = int(call("rccGetStorageRunNumber", name=storages[0]["name"])["value"])
            ons = {s["storage_on"] for s in storages}
            snap = {
                "reachable": True, "error": None, "at": time.time(),
                "experiment": call("rccGetExperimentName")["value"],
                # The configuration loaded, as a path inside the DAQ container.
                "config_file": call("rccGetExperimentCfgFile")["value"],
                # The ECC configuration the run control has selected (describe /
                # prepare / configure), and the sets the ECC offers.
                "ecc_config": self._ecc_config(),
                "ecc_choices": self._ecc_choices,
                "state": _state(call("rccStateMachine")),
                "monitoring": call("rccGetMonitoringState")["value"] == "true",
                "run_number": run,
                "storage": None if not storages else ("on" if ons == {True} else "off" if ons == {False} else "mixed"),
                "equipment": equipment,
                "storage_place": nas.place([s.get("path") for s in storages]) if config.NAS_DIR else None,
            }
        except (RCCError, KeyError, ValueError) as err:
            snap = {"reachable": False, "error": str(err), "at": time.time()}
        snap["nas"] = nas.view()
        snap["blocked"] = gates(snap)
        snap["place_blocked"] = place_blocked(snap)
        snap["cobo_blocked"] = cobo_blocked(snap)
        with self._lock:
            before = self._last
            self._last = snap
            self._log_reach(before, snap)
        # An Init seen (by whoever): the ECC now runs with the files as they are.
        if before and before.get("reachable") and snap.get("reachable") and not _ecc_initialized(before) \
                and _ecc_initialized(snap) and in_use_changed():
            _set_in_use_changed(None)
        return snap

    def _log_reach(self, before: dict, snap: dict) -> None:
        """One line in the service log when the run control is lost, and one when it is back."""
        if before["at"] and before["reachable"] == snap["reachable"]:
            return
        if snap["reachable"]:
            away = f" after {snap['at'] - self._lost_at:.0f} s" if self._lost_at else ""
            log.info("run control answers%s: %s, next run %s", away, snap["state"].get("name"), snap["run_number"])
            self._lost_at = None
        else:
            self._lost_at = snap["at"]
            log.warning("run control lost: %s (last seen %s)", snap["error"],
                        (before.get("state") or {}).get("name") or "not since this service started")

    def _reboot_ecc(self, before: dict, who: str) -> str:
        """The caller holds the RCC command lock through both operations."""
        def check_down(*, initializing: bool) -> dict:
            now = self.read()
            reason = gates(now)["ecc-init"] or writes_blocked(now)
            if reason:
                raise RCCError(f"ECC Init cancelled: {reason}")
            if ((initializing and (now["state"]["error"] or now["state"]["code"] != READY))
                    or _gate_state("ecc-init", now) not in (OFFLINE, IDLE)
                    or _ecc(now) != _ecc(before)
                    or any(now.get(k) != before.get(k) for k in ("config_file", "ecc_config", "run_number"))):
                raise RCCError("ECC Init cancelled: unexpected DAQ state or configuration change")
            return now

        self._send("ecc-breakup", before)
        check_down(initializing=False)
        record(who, "ecc-breakup", True, "ECC Reboot: breakup confirmed")
        self._reboot = time.monotonic() + ECC_REBOOT_SECONDS
        if self._stop.wait(ECC_REBOOT_SECONDS):
            raise RCCError("ECC Init cancelled: service stopping")
        self._reboot = "Checking"
        now = check_down(initializing=True)
        self._reboot = "Init"
        self._send("ecc-init", now)
        after = self.read()
        if not after.get("reachable") or _gate_state("ecc-init", after) != READY or writes_blocked(after):
            raise RCCError("ECC Init sent, but ECC READY was not confirmed")
        return f"ECC breakup, {ECC_REBOOT_SECONDS} s wait and ECC init complete"

    def command(self, verb: str, who: str, note: str = "") -> dict:
        """Send one command if the state allows it; the answer and what came of it.

        A Start may carry a note. The run-control GUI writes its note to
        rcc_gui.txt; a run started here never reaches that file, so the note is
        kept in notes.jsonl and given to the run that starts at that moment.
        """
        if verb not in ALLOWED:
            raise ValueError(f"not a command: {verb}")
        note = note.strip()[:2000] if verb == "start" else ""
        reboot = verb == "ecc-reboot"
        if self._reboot is not None or not self._command_lock.acquire(blocking=not reboot):
            reason = "ECC Reboot in progress" if self._reboot is not None else "Another DAQ command is running"
            record(who, verb, False, "refused: " + reason)
            return {"ok": False, "blocked": True, "reply": reason, "rcc": self.last()}
        try:
            if reboot:
                self._reboot = "Breakup"
            now = self.read()
            ok, reply = False, ""
            blocked = gates(now).get(verb)
            if blocked:
                reply = blocked
            else:
                try:
                    if note:
                        # Kept as the next run's note (with any note already waiting), so it
                        # reaches this run however its start shows in the logs. Dated a
                        # moment back: the logs time a start to the second.
                        waiting = next_note()
                        set_next_note(f"{waiting['note']}\n{note}" if waiting else note, who, at=time.time() - 2)
                    reply = self._reboot_ecc(now, who) if reboot else self._send(verb, now)
                    ok = True
                except RCCError as err:
                    reply = str(err)
            record(who, verb, ok, ("refused: " if blocked else "") + reply + (f" · note: {note}" if note else ""))
            result = {"ok": ok, "blocked": bool(blocked), "reply": reply, "rcc": self.read()}
        finally:
            self._reboot = None
            self._command_lock.release()
        if verb == "stop" and ok and who != "timer":
            # Outside the command lock: timed.tick holds its own lock while it sends.
            from . import timed
            timed.stopped_by_hand()
        return result

    def move(self, to: str, who: str) -> dict:
        """Every storage actor writes to the local disk or to the NAS from NARVAL's next Init on: all of them, or
        none (one that refuses puts the others back). In the run control's memory only: a configuration
        loaded again brings its own paths back."""
        if to not in ("local", "nas"):
            raise ValueError(f"not a place: {to}")
        with self._command_lock:
            now = self.read()
            blocked = "no NAS folder is set" if not now["place_blocked"] else now["place_blocked"][to]
            ok, reply = False, blocked or ""
            if not blocked:
                try:
                    reply, ok = self._move(to, now), True
                except (RCCError, nas.NasError, OSError) as err:
                    reply = str(err)
            record(who, f"write-to-{to}", ok, ("refused: " if blocked else "") + reply)
            return {"ok": ok, "blocked": bool(blocked), "reply": reply, "rcc": self.read()}

    @staticmethod
    def _move(to: str, now: dict) -> str:
        storages = {e["name"]: e for e in now["equipment"] if e["type"] == "storage"}
        was = {n: e["path"] for n, e in storages.items()}
        if to == "nas":
            nas.remember({n: p for n, p in was.items() if not nas.on_nas(p)})
            want = {n: p if nas.on_nas(p) else nas.there(p) for n, p in was.items()}
            if len(set(want.values())) != len(want):
                raise nas.NasError("two storages would write to one NAS folder")
            nas.try_write(sorted(want.values()))
        else:
            own = nas.remembered()
            want = {n: own.get(n, "") if nas.on_nas(p) else p for n, p in was.items()}
            lost = [n for n, p in want.items() if not p]
            if lost:
                raise nas.NasError(f"the local folder of {', '.join(lost)} is not known: load the configuration again")

        def put(name: str, path: str) -> None:
            # The run control's own copy, given to the actor at NARVAL's Init.
            call("rccSetStoragePath", timeout=config.RCC_COMMAND_TIMEOUT, name=name, val=path)
            said = call("rccGetStoragePath", name=name)["value"]
            if nas.norm(said) != nas.norm(path):
                raise RCCError(f"{name} still says {said}")

        tried: list[str] = []
        try:
            for name, path in want.items():
                if path != was[name]:
                    tried.append(name)
                    put(name, path)
        except RCCError as err:
            left = []
            for name in tried:
                try:
                    put(name, was[name])
                except RCCError:
                    left.append(name)
            raise RCCError(f"{err}; " + (f"NOT put back: {', '.join(left)}" if left else "every storage put back as it was")) from err
        return f"after NARVAL init, runs are written to {config.NAS_DIR if to == 'nas' else 'the local disk'}"

    @staticmethod
    def _send(verb: str, now: dict) -> str:
        if verb in ECC_ONLY | NARVAL_ONLY:
            op = "rccEquipmentInit" if verb.endswith("-init") else "rccEquipmentExit"
            name = _ecc(now) if verb in ECC_ONLY else _narval(now)["name"]
            return call(op, timeout=config.RCC_COMMAND_TIMEOUT, name=name).get("value", "") or f"{verb} sent"
        if verb == "breakup":
            return call("rccExit", timeout=config.RCC_COMMAND_TIMEOUT).get("value", "") or "breakup sent"
        if verb in ("init", "start", "stop"):
            # A command answers when it is done: Stop took 9 s on grgroup, Init longer.
            return call({"init": "rccInit", "start": "rccStart", "stop": "rccStop"}[verb],
                        timeout=config.RCC_COMMAND_TIMEOUT).get("value", "") or f"{verb} sent"
        want = verb == "storage-on"
        names = [e["name"] for e in now["equipment"] if e["type"] == "storage" and e["storage_on"] != want]
        for name in names:
            call("rccStorageOn" if want else "rccStorageOff", timeout=config.RCC_COMMAND_TIMEOUT, name=name)
        return f"storage {'on' if want else 'off'}: {', '.join(names) or 'already'}"

    @property
    def lock(self) -> threading.Lock:
        """Held while a command is sent; mch takes it to read the state afresh before a CoBo command."""
        return self._command_lock

    def not_broken_up(self) -> str | None:
        """Read now (not the last reading): why a CoBo may not be switched off, or None if it may."""
        return cobo_blocked(self.read())

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="rcc-watch", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            if not self._command_lock.locked():
                snap = self.read()
                try:
                    from . import timed
                    timed.tick(snap)
                except Exception:  # noqa: BLE001 -- the watch must keep reading
                    log.exception("timed run tick")
            self._stop.wait(config.RCC_POLL)


def record(who: str, verb: str, ok: bool, reply: str) -> None:
    line = {"at": time.time(), "who": who, "command": verb, "ok": ok, "reply": reply}
    log.info("command %s by %s: %s", verb, who, reply)
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with (config.DATA_DIR / "audit.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        log.exception("could not write the audit line")


def _config_ids(text: str) -> list[dict]:
    """`<ConfigId><SubConfigId type="describe">x</SubConfigId>…</ConfigId>`, one
    dict per ConfigId: {describe: x, prepare: y, configure: z}."""
    import re

    return [dict(re.findall(r'<SubConfigId type="([^"]+)">([^<]*)</SubConfigId>', block))
            for block in re.findall(r"<ConfigId>(.*?)</ConfigId>", text, re.S)]


def _docker_read(path: str, limit: int = 4_000_000) -> str:
    """One file out of the DAQ container with `docker cp`: the daemon copies
    it out, nothing runs inside the container (config.py)."""
    import io
    import subprocess
    import tarfile

    try:
        out = subprocess.run(["docker", "cp", f"{config.CONTAINER_NAME}:{path}", "-"],
                             capture_output=True, timeout=20, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(out)) as archive:
            member = archive.next()
            if member is None or not member.isfile():
                raise RCCError(f"{path} is not a file")
            if member.size > limit:
                raise RCCError(f"{path} is {member.size} bytes, too large to show")
            return archive.extractfile(member).read().decode("utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError, tarfile.TarError) as err:
        detail = getattr(err, "stderr", b"") or b""
        raise RCCError(f"could not read {path} from {config.CONTAINER_NAME}: "
                       f"{detail.decode(errors='replace').strip() or err}") from err


def _docker_get(path: str, limit: int = 4_000_000) -> tuple[bytes, "object"]:
    """One file out of the DAQ container (`docker cp`), with its tar header --
    owner, group and mode, so a save can put them back as they were."""
    import io
    import subprocess
    import tarfile

    try:
        out = subprocess.run(["docker", "cp", f"{config.CONTAINER_NAME}:{path}", "-"],
                             capture_output=True, timeout=20, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(out)) as archive:
            member = archive.next()
            if member is None or not member.isfile():
                raise RCCError(f"{path} is not a file")
            if member.size > limit:
                raise RCCError(f"{path} is {member.size} bytes, too large")
            return archive.extractfile(member).read(), member
    except (OSError, subprocess.SubprocessError, tarfile.TarError) as err:
        detail = getattr(err, "stderr", b"") or b""
        raise RCCError(f"could not read {path} from {config.CONTAINER_NAME}: "
                       f"{detail.decode(errors='replace').strip() or err}") from err


def _docker_put(path: str, data: bytes, like) -> None:
    """Write a file into the DAQ container with `docker cp -a`, owner, group and
    mode copied from `like` (the tar header it was read with). The daemon
    writes it; nothing runs inside the container."""
    import io
    import posixpath
    import subprocess
    import tarfile

    info = tarfile.TarInfo(posixpath.basename(path))
    info.size, info.mode, info.mtime = len(data), like.mode, time.time()
    info.uid, info.gid, info.uname, info.gname = like.uid, like.gid, like.uname, like.gname
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        archive.addfile(info, io.BytesIO(data))
    try:
        subprocess.run(["docker", "cp", "-a", "-", f"{config.CONTAINER_NAME}:{posixpath.dirname(path)}"],
                       input=buffer.getvalue(), capture_output=True, timeout=20, check=True)
    except (OSError, subprocess.SubprocessError) as err:
        detail = getattr(err, "stderr", b"") or b""
        raise RCCError(f"could not write {path} into {config.CONTAINER_NAME}: "
                       f"{detail.decode(errors='replace').strip() or err}") from err


def ecc_file(step: str, name: str) -> dict:
    """An ECC configuration file (`configure-AlphaTest-Nov12-2026.xcfg`).

    They sit in the experiment's `configurefiles/`, in a folder per step
    (`describe/`, `configure/`) or loose beside it. Prepare has no files of
    its own on these setups: it reads the configure file of the same name.
    """
    import posixpath
    import re

    import hashlib

    base = _config_base()
    if step == "file":
        # Any file of the experiment's configurefiles/, by its path in there.
        path = _config_path(base, name)
        data, _ = _get(path)
        return {"step": step, "name": name, "path": path, "text": data.decode("utf-8", errors="replace"),
                "sha": hashlib.sha256(data).hexdigest()}
    if step not in ("describe", "prepare", "configure") or not re.fullmatch(r"[\w.+-]+", name):
        raise ValueError("not an ECC configuration")
    tried = []
    for kind in ([step, "configure"] if step == "prepare" else [step]):
        for path in (f"{base}/{kind}/{kind}-{name}.xcfg", f"{base}/{kind}-{name}.xcfg"):
            tried.append(path)
            try:
                data, _ = _get(path)
            except RCCError:
                continue
            return {"step": step, "name": name, "path": path, "text": data.decode("utf-8", errors="replace"),
                    "sha": hashlib.sha256(data).hexdigest()}
    raise RCCError("not found: " + ", ".join(tried))


def _host_folder() -> str | None:
    """The configurefiles/ folder on this machine: the one Settings names, else
    DAQHOME/configurefiles beside the experiments (tmux_ganil's folder, mounted
    into the container) when it is there -- read directly, no `docker cp`."""
    import os

    from .logs import _daqhome

    from .settings import too_broad

    folder = config.CONFIG_DIR
    if folder:
        # A wide folder (/, a home) is never read from, however it was set (the environment too).
        return folder if os.path.isdir(folder) and not too_broad(folder) else None
    auto = str(_daqhome() / "configurefiles")
    return auto if os.path.isdir(auto) else None


def _host_real(path: str) -> str | None:
    """Where `path` really is when it lies in this machine's configuration folder
    (lilak_daq.files' check: links followed, compared by path component); None
    when it is not in that folder (then it is the container's). A path written
    inside the folder whose real place is outside it -- a link out -- is refused."""
    import os

    from fastapi import HTTPException
    from lilak_daq.files import Files, _within

    folder = _host_folder()
    if not folder or not _within(os.path.normpath(path), os.path.normpath(folder)):
        return None
    try:
        return Files([folder]).inside(path)
    except HTTPException:
        raise RCCError(f"{path} leads outside {folder} (a link out)") from None


def _get(path: str, limit: int = 4_000_000):
    """A configuration file: from this machine's folder when Settings names one,
    else out of the DAQ container."""
    import os
    import tarfile

    real = _host_real(path)
    if real is not None:
        path = real
        try:
            st = os.stat(path)
            if st.st_size > limit:
                raise RCCError(f"{path} is {st.st_size} bytes, too large")
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError as err:
            raise RCCError(f"could not read {path}: {err}") from err
        info = tarfile.TarInfo(os.path.basename(path))
        info.size, info.mode, info.mtime, info.uid, info.gid = len(data), st.st_mode & 0o7777, st.st_mtime, st.st_uid, st.st_gid
        return data, info
    return _docker_get(path, limit)


def _put(path: str, data: bytes, like) -> None:
    """Write a configuration file -- whole or not at all: on this machine into a
    temporary file beside it, then renamed over it (a reader never sees half a
    file), mode kept; else into the container."""
    import os

    real = _host_real(path)
    if real is not None:
        path = real
        tmp = f"{path}.ganil-tmp"
        try:
            with open(tmp, "wb") as handle:
                handle.write(data)
            try:
                os.chmod(tmp, os.stat(path).st_mode & 0o7777)
            except FileNotFoundError:
                pass                                 # a new file (Export)
            os.replace(tmp, path)
        except OSError as err:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise RCCError(f"could not write {path}: {err}") from err
        return
    _docker_put(path, data, like)


def writes_blocked(now: dict | None = None) -> str | None:
    """Why an ECC configuration file must not be written now: the run control (or
    the ECC) is in a transition -- an Init or ECC init reading these very files."""
    now = now or watch.last()
    if now.get("ecc_reboot"):
        return "ECC Reboot in progress"
    if not now.get("reachable"):
        return None
    if (now.get("state") or {}).get("transition"):
        return "the run control is in a transition (Init?): wait until it is done"
    for e in now.get("equipment") or []:
        if e.get("type") in ("eccore", "ecc") and (e.get("state") or {}).get("transition"):
            return "the ECC is in a transition (ECC init?): wait until it is done"
    return None


def _guard_write() -> None:
    why = writes_blocked()
    if why:
        raise RCCError(why)


def _config_base() -> str:
    """The experiment's configurefiles/ folder: the one Settings names on this
    machine, else the one in the container that holds the configuration the
    RCC has loaded (…/run0826a/configurefiles/tebat/x.rcc.xml)."""
    import posixpath

    folder = _host_folder()
    if folder:
        return folder.rstrip("/")
    if config.CONFIG_DIR:
        raise RCCError(f"{config.CONFIG_DIR} (Settings → Configuration folder) is not a folder on this machine")
    rcc_file = watch.last().get("config_file") or call("rccGetExperimentCfgFile")["value"]
    if not rcc_file:
        raise RCCError("the run control has no configuration loaded")
    cut = rcc_file.find("/configurefiles/")
    return rcc_file[:cut + len("/configurefiles")] if cut >= 0 else posixpath.dirname(rcc_file)


def _config_path(base: str, rel: str) -> str:
    """A path inside configurefiles/ -- never above it."""
    import posixpath

    from lilak_daq.files import _within

    rel = rel.strip().lstrip("/")
    path = posixpath.normpath(f"{base}/{rel}")
    if not rel or path == base or not _within(path, base):
        raise ValueError(f"not a file of {base}")
    _host_real(path)                                 # on this machine: no link out either
    return path


_listing: dict[str, tuple[float, list[dict]]] = {}


def config_files() -> dict:
    """Every file under the experiment's configurefiles/: path in there, size,
    last change. Read with `docker cp` of the folder (headers only kept);
    cached for a minute."""
    import subprocess
    import tarfile

    import os

    base = _config_base()
    if _host_folder():
        files = []
        for top, _, names in os.walk(base):
            for n in names:
                full = os.path.join(top, n)
                st = os.stat(full)
                files.append({"path": os.path.relpath(full, base), "size": st.st_size, "mtime": st.st_mtime})
        files.sort(key=lambda f: f["path"].lower())
        return {"base": base, "files": files, "where": "this machine"}
    cached = _listing.get(base)
    if cached and time.time() - cached[0] < 60:
        return {"base": base, "files": cached[1], "where": config.CONTAINER_NAME}
    files = []
    try:
        with subprocess.Popen(["docker", "cp", f"{config.CONTAINER_NAME}:{base}", "-"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            # The whole folder comes through the pipe: a big one (an experiment folder
            # with a core dump in it) must not hold a docker cp open for minutes.
            killer = threading.Timer(30, proc.kill)
            killer.start()
            with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
                for member in archive:
                    if member.isfile():
                        rel = member.name.split("/", 1)[1] if "/" in member.name else member.name
                        files.append({"path": rel, "size": member.size, "mtime": member.mtime})
            killer.cancel()
            proc.wait(timeout=60)
    except (OSError, subprocess.SubprocessError, tarfile.TarError) as err:
        raise RCCError(f"could not list {base} in {config.CONTAINER_NAME}: {err}") from err
    files.sort(key=lambda f: f["path"].lower())
    _listing[base] = (time.time(), files)
    return {"base": base, "files": files, "where": config.CONTAINER_NAME}


def config_read(rel: str, limit: int = 4_000_000) -> dict:
    """One file of configurefiles/, as text (a binary one is said so, not shown)."""
    import hashlib

    path = _config_path(_config_base(), rel)
    data, info = _get(path, limit)
    binary = b"\0" in data[:8192]
    return {"path": path, "name": rel, "size": len(data), "mtime": info.mtime, "binary": binary,
            "sha": hashlib.sha256(data).hexdigest(),
            "text": None if binary else data.decode("utf-8", errors="replace")}


_trees: dict[tuple[str, str], tuple[float, object]] = {}


def ecc_tree(step: str, name: str, keys: list[tuple[str, str]]) -> dict:
    """What one object of an ECC configuration holds once its defaults are
    applied -- what cconfiged shows (xcfg.py). Files are read again after a
    minute, so an edit shows without a restart."""
    from . import xcfg

    cached = _trees.get((step, name))
    if cached is None or time.time() - cached[0] > 60:
        found = ecc_file(step, name)
        cached = (time.time(), (found["path"], xcfg.parse(found["text"].encode(), _include_loader(found["path"])), found["sha"]))
        _trees[(step, name)] = cached
    path, root, sha = cached[1]
    return {"path": path, "sha": sha, "root": root.name + (f"[{root.index}]" if root.index else ""),
            "rows": xcfg.children(root, keys)}


def ecc_find(step: str, name: str, query: str, limit: int = 200) -> dict:
    """Every object or value in the file, as written, whose name, index or value
    holds `query` (cconfiged's Find): paths to open the tree at."""
    from . import xcfg

    ecc_tree(step, name, [])                     # load (and cache) the file
    _, (path, root, sha) = _trees[(step, name)]
    q = query.strip().lower()
    hits: list[dict] = []

    def walk(node, keys):
        for child in node.children:
            k = keys + [[child.name, child.index]]
            label = f"{child.name}[{child.index}]" if child.index else child.name
            if q and (q in label.lower() or (child.value is not None and q in child.value.lower())):
                hits.append({"keys": k, "label": ".".join(f"{n}[{i}]" if i else n for n, i in k),
                             "value": child.value})
                if len(hits) >= limit:
                    return True
            if walk(child, k):
                return True
        return False

    walk(root, [])
    return {"hits": hits, "truncated": len(hits) >= limit}


def ecc_save(step: str, name: str, sha: str, edits: list[dict], who: str) -> dict:
    """Write edited values into an ECC configuration, in place.

    Only the text of each edited value changes; the rest of the file stays as
    it was, byte for byte. Refused when the file changed since it was read
    (`sha`), when a value is not this object's own (inherited values are
    overridden first), or when a value is outside its range. The previous file
    is kept in DATA_DIR/xcfg-backups first; every save is audited.
    """
    _guard_write()
    import hashlib
    from xml.sax.saxutils import escape as xml_escape
    from . import xcfg

    found = ecc_file(step, name)
    path = found["path"]
    data, like = _get(path)
    if hashlib.sha256(data).hexdigest() != sha:
        raise RCCError("the file changed since it was opened (someone saved it); reopen it and edit again")
    root = xcfg.parse(data)
    splices = []
    later = []                                   # override / unset: applied one by one afterwards
    for edit in edits:
        keys = [tuple(k) for k in edit["keys"]]
        op = edit.get("op", "set")
        value = "" if op == "unset" else str(edit["value"]).strip()
        hit = xcfg._config(root, keys)
        label = ".".join(f"{n}[{i}]" if i else n for n, i in keys)
        if hit is None:
            raise ValueError(f"{label}: not in the file")
        # `<x></x>` is read as an object, not a value: it would vanish from the values.
        if op != "unset" and not value and "type" not in hit[0].attrs:
            raise ValueError(f"{label}: an empty value")
        if op in ("override", "unset"):
            node = hit[0]
            if op == "override" and not xcfg.in_range(value, xcfg.parse_range(node.attrs.get("range"))):
                raise ValueError(f"{label}: {value!r} is outside {node.attrs.get('range')}")
            later.append((op, keys, value, label, node.value))
            continue
        if op != "set":
            raise ValueError(f"{label}: no such edit {op!r}")
        node, level = hit
        if level != 0 or node.is_object or node.span is None:
            raise ValueError(f"{label}: not a value of its own (override it first)")
        if not xcfg.in_range(value, xcfg.parse_range(node.attrs.get("range"))):
            raise ValueError(f"{label}: {value!r} is outside {node.attrs.get('range')}")
        splices.append((node.span, xml_escape(value).encode(), label, node.value, value))
    if not splices and not later:
        raise ValueError("nothing to save")
    new = data
    for (start, end), text, *_ in sorted(splices, key=lambda x: x[0][0], reverse=True):
        new = new[:start] + text + new[end:]
    # Each added or taken-out value re-reads the file it changes, so several in one
    # object (or in objects still to be made) land where they belong.
    for op, keys, value, label, old in later:
        try:
            new = xcfg.override(new, keys, value) if op == "override" else xcfg.unset(new, keys)
        except ValueError as err:
            raise ValueError(f"{label}: {err}") from err
        splices.append((None, None, label, old, value if op == "override" else "(default)"))
    xcfg.parse(new)                              # still a file CompoundConfig can read
    backups = config.DATA_DIR / "xcfg-backups"
    backups.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = backups / f"{path.rsplit('/', 1)[-1]}.{stamp}"
    n = 1
    while backup.exists():                       # two saves in one second keep both copies
        backup = backups / f"{path.rsplit('/', 1)[-1]}.{stamp}-{n}"
        n += 1
    backup.write_bytes(data)
    _put(path, new, like)
    check, _ = _get(path)
    if check != new:
        raise RCCError(f"{path}: what was written does not read back the same; the previous file is {backup}")
    _trees.pop((step, name), None)
    changes = ", ".join(f"{label}: {old} -> {value}" for _, _, label, old, value in splices)
    record(who, "xcfg-save", True, f"{path}: {changes} (backup {backup.name})")
    in_use = _note_in_use_change(path, backup, who)
    _undo.setdefault(path, []).append((str(backup), hashlib.sha256(new).hexdigest()))
    _redo.pop(path, None)                        # a new change: what was undone stays undone
    return {"path": path, "sha": hashlib.sha256(new).hexdigest(), "backup": str(backup), "changed": len(splices),
            "in_use": in_use}


# --- the configuration in use, changed on disk ---------------------------------
# The ECC reads its .xcfg files at Init. A file of the set in use saved while the
# ECC is initialized is therefore not what it runs with until the next Init: kept
# in DATA_DIR/in_use_changed.json with the copy it runs with (the backup taken
# before the first such save), so the page can say "Init to apply" and put it back.

def _changed_file():
    return config.DATA_DIR / "in_use_changed.json"


def in_use_changed() -> dict | None:
    try:
        return json.loads(_changed_file().read_text(encoding="utf-8")) or None
    except (OSError, ValueError):
        return None


def _set_in_use_changed(value: dict | None) -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    if value:
        _changed_file().write_text(json.dumps(value), encoding="utf-8")
    else:
        _changed_file().unlink(missing_ok=True)


def _ecc_initialized(now: dict) -> bool:
    if not now.get("reachable") or not now.get("equipment"):
        return False
    return now["state"]["code"] not in (OFFLINE, IDLE) and _gate_state("ecc-init", now) not in (OFFLINE, IDLE, -1)


def _in_use_paths(now: dict) -> set[str]:
    """The files of the ECC set in use (describe, prepare -- or the configure file it reads -- configure)."""
    paths = set()
    for step, name in (now.get("ecc_config") or {}).items():
        try:
            paths.add(ecc_file(step, name)["path"])
        except (RCCError, ValueError):
            pass
    return paths


def _note_in_use_change(path: str, backup, who: str) -> bool:
    """After a save: True when it changed a file the initialized ECC runs with."""
    now = watch.last()
    if not _ecc_initialized(now) or path not in _in_use_paths(now):
        return False
    state = in_use_changed() or {"files": {}}
    state["files"].setdefault(path, {"backup": str(backup)})       # the first backup is the copy in use
    state.update(at=time.time(), who=who)
    _set_in_use_changed(state)
    return True


def revert_in_use(who: str) -> dict:
    """Put back the files the ECC runs with (the copies kept before the first save)."""
    _guard_write()
    from pathlib import Path

    state = in_use_changed()
    if not state:
        raise RCCError("nothing to put back: the configuration in use was not changed")
    done = []
    for path, item in state["files"].items():
        data = Path(item["backup"]).read_bytes()
        _, like = _get(path)
        _put(path, data, like)
        if _get(path)[0] != data:
            raise RCCError(f"{path}: what was written does not read back the same")
        done.append(path.rsplit("/", 1)[-1])
    _trees.clear()
    _set_in_use_changed(None)
    record(who, "xcfg-revert", True, "put back as in use: " + ", ".join(done))
    return {"reverted": done}


def _ecc(now: dict) -> str:
    """The ECC equipment's name (`ECC` on the GANIL setups)."""
    return next((e["name"] for e in now["equipment"] if e["type"] in ("eccore", "ecc")), "ECC")


def _narval(now: dict) -> dict | None:
    return next((e for e in now.get("equipment") or [] if e.get("type") == "narval"), None)


def cobo_blocked(now: dict) -> str | None:
    """Why a CoBo may not be switched off or rebooted. It may when the ECC, which drives
    the CoBos, is broken up -- with the whole DAQ or alone (an ECC init that failed is
    answered with a CoBo reboot, NARVAL staying up)."""
    if not now.get("reachable"):
        return "the run control does not answer"
    st = now["state"]
    if st["transition"]:
        return "the run control is in a transition"
    if st["code"] in (OFFLINE, IDLE):
        return None
    if st["code"] in (RUNNING, PAUSED):
        return f"the DAQ is {st['name']}"
    ecc = next((e["state"] for e in now.get("equipment") or [] if e["type"] in ("eccore", "ecc")), None)
    if ecc and ecc["code"] in (OFFLINE, IDLE):
        return "the ECC is in a transition" if ecc.get("transition") else None
    return f"the DAQ is {st['name']} and the ECC is not broken up"


def _gate_state(verb: str, now: dict) -> int:
    """The state a command is judged on: the ECC's for the ECC-only ones."""
    if verb in ECC_ONLY:
        ecc = _ecc(now)
        return next((e["state"]["code"] for e in now["equipment"] if e["name"] == ecc), -1)
    return now["state"]["code"]


def set_next_note(note: str, who: str, at: float | None = None) -> dict:
    """The note for the next run, however it is started (this page, the GUI, a
    script): kept until a run starts after it (monitor.py gives it to that run).
    An empty note withdraws it."""
    note = note.strip()[:2000]
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with (config.DATA_DIR / "notes.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"at": at or time.time(), "who": who, "note": note, "next": True}, ensure_ascii=False) + "\n")
    record(who, "note", True, note or "(withdrawn)")
    return next_note()


def next_note() -> dict | None:
    """The note waiting for the next run, or None (given to a run already, or withdrawn)."""
    waiting = [n for n in notes() if n.get("next")]
    if not waiting or not waiting[-1]["note"]:
        return None
    last = waiting[-1]
    from .monitor import monitor
    latest = next(iter(monitor.attempts(limit=1)), None)
    if latest is not None and latest.started.timestamp() >= last["at"]:
        return None                              # a run has started since: it took the note
    return last


def last_note() -> str:
    """The latest run's note, however it was written (GUI or this page) -- for
    "Previous note", which puts it back in the box."""
    from .monitor import monitor
    return next((a.note for a in monitor.attempts(limit=50) if a.note), "")


def notes() -> list[dict]:
    """Every note given with a Start from this page, oldest first."""
    try:
        lines = (config.DATA_DIR / "notes.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [json.loads(line) for line in lines if line.strip()]


def config_text() -> dict:
    """The configuration file the run control has loaded, read out of the container."""
    path = watch.last().get("config_file") or call("rccGetExperimentCfgFile")["value"]
    if not path:
        raise RCCError("the run control has no configuration loaded")
    # The experiment folder is mounted from this machine: read it here when it is
    # (…/<experiment>/x.rcc.xml in the container, ACQ_ROOT/../x.rcc.xml here).
    import posixpath

    host = config.ACQ_ROOT.parent / posixpath.basename(path)
    if posixpath.basename(posixpath.dirname(path)) == config.ACQ_ROOT.parent.name and host.is_file():
        text = host.read_text(encoding="utf-8", errors="replace")
    else:
        text = _docker_read(path)
    return {"path": path, "container": config.CONTAINER_NAME, "text": text, **parse_config(text)}


def parse_config(text: str) -> dict:
    """An RCC configuration (`*.rcc.xml`) laid out for the page.

    `equipment`: every element that is not a link, NARVAL's actors and
    storages under it, each with its attributes and parameters. The ECC's
    `configid` packs the three ECC configurations (describe / prepare /
    configure) into one attribute; they are split out, because which xcfg is
    loaded is what a shifter asks first. `links`: who feeds whom.
    """
    import re

    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as err:
        return {"parse_error": str(err), "equipment": [], "links": []}

    def tag(el) -> str:
        return el.tag.rsplit("}", 1)[-1]

    def item(el, parent: str = "") -> dict:
        attrs = dict(el.attrib)
        out = {"kind": tag(el), "name": attrs.pop("name", tag(el)), "parent": parent, "attrs": attrs,
               "parameters": [dict(p.attrib) for p in el if tag(p) == "parameter"]}
        if "configid" in attrs:
            out["ecc_configs"] = dict(re.findall(r'\[SubConfigId type="([^"]+)"\]([^\[]*)\[/SubConfigId\]', attrs["configid"]))
        return out

    equipment, links = [], []
    for el in root:
        kind = tag(el)
        if kind == "format":
            continue
        if kind == "link":
            links.append(dict(el.attrib))
            continue
        equipment.append(item(el))
        equipment += [item(child, equipment[-1]["name"]) for child in el if tag(child) != "parameter"]
    return {"equipment": equipment, "links": links}


def audit(limit: int = 50) -> list[dict]:
    try:
        lines = (config.DATA_DIR / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [json.loads(line) for line in reversed(lines[-limit:]) if line.strip()]


watch = Watch()


# --- the editor's favourites -------------------------------------------------------
# Values starred in the .xcfg editor, shared by everyone (DATA_DIR/xcfg_favorites.json),
# by step: {"configure": [[["Node", "CoBo"], ["Instance", "*"], ["readoutDepth", ""]], ...]}.
# A path, not a file: the same values are starred in every configure file.

def xcfg_favorites() -> dict:
    try:
        return json.loads((config.DATA_DIR / "xcfg_favorites.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def set_xcfg_favorite(step: str, keys, on: bool) -> dict:
    if step not in ("describe", "prepare", "configure", "file"):
        raise ValueError("not an ECC step")
    if not isinstance(keys, list) or not keys or not all(
            isinstance(k, list) and len(k) == 2 and all(isinstance(x, str) for x in k) for k in keys):
        raise ValueError("keys: a list of [name, index]")
    with _fav_lock:                               # two stars pressed at once both stay
        favs = xcfg_favorites()
        mine = [k for k in favs.get(step, []) if k != keys]
        if on:
            mine.append(keys)
        favs[step] = mine[-500:]
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = config.DATA_DIR / "xcfg_favorites.json.tmp"
        tmp.write_text(json.dumps(favs), encoding="utf-8")
        tmp.replace(config.DATA_DIR / "xcfg_favorites.json")
        return favs


_fav_lock = threading.Lock()


# --- edit step 2: structure (cconfiged's New / Override / Rename / Delete / Copy-Paste /
# Include / Import / Export), the inheritance menus, and Undo ------------------------

def _include_loader(path: str):
    """Reads an `include`d file relative to the including one (Document::parseInclude)."""
    import posixpath

    def load(url: str):
        target = posixpath.normpath(posixpath.join(posixpath.dirname(path), url))
        data, _ = _get(target)
        return data, _include_loader(target)
    return load


#: What Undo puts back, per file: (the copy before, the sha the change left), newest last;
#: and what Redo puts back: (the copy Undo replaced, the sha Undo left).
_undo: dict[str, list[tuple[str, str]]] = {}
_redo: dict[str, list[tuple[str, str]]] = {}


def _write_xcfg(path: str, data: bytes, like, new: bytes, who: str, what: str) -> dict:
    """One change to an .xcfg: still a file CompoundConfig reads, the previous one
    backed up, written, read back, noted for Undo and for "Init to apply", audited."""
    import hashlib
    from . import xcfg

    xcfg.parse(new)
    backups = config.DATA_DIR / "xcfg-backups"
    backups.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = backups / f"{path.rsplit('/', 1)[-1]}.{stamp}"
    n = 1
    while backup.exists():
        backup = backups / f"{path.rsplit('/', 1)[-1]}.{stamp}-{n}"
        n += 1
    backup.write_bytes(data)
    _put(path, new, like)
    if _get(path)[0] != new:
        raise RCCError(f"{path}: what was written does not read back the same; the previous file is {backup}")
    sha = hashlib.sha256(new).hexdigest()
    _undo.setdefault(path, []).append((str(backup), sha))
    _redo.pop(path, None)
    del _undo[path][:-50]
    _trees.clear()
    record(who, "xcfg-edit", True, f"{path}: {what} (backup {backup.name})")
    in_use = _note_in_use_change(path, backup, who)
    return {"path": path, "sha": sha, "backup": str(backup), "in_use": in_use}


def ecc_edit(step: str, name: str, sha: str, op: str, args: dict, who: str) -> dict:
    """One structural change, at once (not batched like values): `op` is override,
    new, delete, rename, paste, include or import; `args` its keys and fields."""
    _guard_write()
    import hashlib
    from . import xcfg

    found = ecc_file(step, name)
    path = found["path"]
    data, like = _get(path)
    if hashlib.sha256(data).hexdigest() != sha:
        raise RCCError("the file changed since it was opened (someone saved it); reopen it and try again")
    keys = [tuple(k) for k in args.get("keys") or []]
    label = ".".join(f"{n}[{i}]" if i else n for n, i in keys) or "(top)"
    if args.get("file"):
        # A file picked from configurefiles/ (relative to it), written relative to this
        # file, as an include is read (Document::toContextRelativeUrl).
        import posixpath
        target = _resolve_rel(_config_base() + "/x", str(args["file"]))
        args = {**args, "url": posixpath.relpath(target, posixpath.dirname(path))}
    if op == "override":
        new = xcfg.override(data, keys)
        what = f"override {label}"
    elif op == "new":
        new = xcfg.new(data, keys, str(args.get("name", "")), str(args.get("index", "")), str(args.get("kind", "")),
                       str(args.get("value", "")))
        what = f"new {label}.{args.get('name')}{'[' + str(args.get('index')) + ']' if args.get('index') else ''}"
    elif op == "delete":
        new = data
        for k in args.get("many") or [args.get("keys")]:
            new = xcfg.delete(new, [tuple(x) for x in k])
        what = f"delete {label}" + (f" (+{len(args['many']) - 1})" if args.get("many") and len(args["many"]) > 1 else "")
    elif op == "rename":
        new = xcfg.rename(data, keys, str(args.get("name", "")), str(args.get("index", "")))
        what = f"rename {label} -> {args.get('name')}[{args.get('index')}]"
    elif op == "paste":
        new = xcfg.paste(data, keys, str(args.get("text", "")), args.get("name") or None,
                         None if args.get("index") is None else str(args.get("index")))
        what = f"paste into {label}"
    elif op == "include":
        url = str(args.get("url", "")).strip()
        if url:
            _get(_resolve_rel(path, url))            # the file must be there
        new = xcfg.include(data, keys, url)
        what = f"include {url} at {label}"
    elif op == "import":
        other, _ = _get(_resolve_rel(path, str(args.get("url", ""))))
        new = xcfg.import_(data, keys, other)
        what = f"import {args.get('url')} into {label}"
    else:
        raise ValueError(f"no such edit {op!r}")
    return _write_xcfg(path, data, like, new, who, what)


def _resolve_rel(path: str, url: str) -> str:
    import posixpath

    if not url or "\x00" in url:
        raise ValueError("no file given")
    from lilak_daq.files import _within

    target = posixpath.normpath(posixpath.join(posixpath.dirname(path), url))
    base = _config_base()
    if target == base or not _within(target, base):
        raise ValueError(f"{url}: not a file of {base}")
    _host_real(target)                               # on this machine: no link out either
    return target


def ecc_copy(step: str, name: str, keys: list) -> dict:
    """Copy: the element as text, for Paste (kept in the page)."""
    from . import xcfg

    data, _ = _get(ecc_file(step, name)["path"])
    return {"text": xcfg.fragment(data, [tuple(k) for k in keys])}


def ecc_export(step: str, name: str, keys: list, file: str, who: str) -> dict:
    """Export: an object as a new file of configurefiles/ (never over another)."""
    _guard_write()
    import re
    from . import xcfg

    if not re.fullmatch(r"[\w.+-]+\.xcfg", file or ""):
        raise ValueError("a file name ending in .xcfg, no folders")
    path = ecc_file(step, name)["path"]
    data, like = _get(path)
    target = _resolve_rel(path, file)
    try:
        _get(target)
    except RCCError:
        pass
    else:
        raise ValueError(f"{file} is already there")
    out = xcfg.export(data, [tuple(k) for k in keys])
    _put(target, out, like)
    _listing.clear()
    record(who, "xcfg-export", True, f"{target} from {path}")
    return {"path": target}


def ecc_undo(step: str, name: str, sha: str, who: str) -> dict:
    """Undo: the file put back as it was before its last change from this page --
    only while nobody has changed it since."""
    _guard_write()
    import hashlib
    from pathlib import Path

    path = ecc_file(step, name)["path"]
    data, like = _get(path)
    stack = _undo.get(path) or []
    if not stack:
        raise RCCError("nothing to undo here")
    backup, after = stack[-1]
    if hashlib.sha256(data).hexdigest() != after or sha != after:
        raise RCCError("the file changed since that change; not undone")
    before = Path(backup).read_bytes()
    redo_copy = Path(backup).with_name(Path(backup).name + ".redo")
    redo_copy.write_bytes(data)                  # what Redo will put back
    _put(path, before, like)
    stack.pop()
    _redo.setdefault(path, []).append((str(redo_copy), hashlib.sha256(before).hexdigest()))
    _trees.clear()
    record(who, "xcfg-undo", True, f"{path}: back to {Path(backup).name}")
    # Back to the copy the ECC runs with: no longer "Init to apply" for this file.
    state = in_use_changed()
    if state and path in state["files"] and Path(state["files"][path]["backup"]).read_bytes() == before:
        del state["files"][path]
        _set_in_use_changed(state if state["files"] else None)
    return {"path": path, "sha": hashlib.sha256(before).hexdigest(), "left": len(stack), "redo": len(_redo.get(path, []))}


def ecc_redo(step: str, name: str, sha: str, who: str) -> dict:
    """Redo: the change Undo took back, put back -- only while the file is as Undo left it."""
    _guard_write()
    import hashlib
    from pathlib import Path

    path = ecc_file(step, name)["path"]
    data, like = _get(path)
    stack = _redo.get(path) or []
    if not stack:
        raise RCCError("nothing to redo here")
    copy, after_undo = stack[-1]
    if hashlib.sha256(data).hexdigest() != after_undo or sha != after_undo:
        raise RCCError("the file changed since the undo; not redone")
    again = Path(copy).read_bytes()
    _put(path, again, like)
    stack.pop()
    _undo.setdefault(path, []).append((str(Path(copy).with_name(Path(copy).name[:-5])), hashlib.sha256(again).hexdigest()))
    _trees.clear()
    record(who, "xcfg-redo", True, f"{path}: the change is back")
    return {"path": path, "sha": hashlib.sha256(again).hexdigest(), "left": len(_undo[path]), "redo": len(stack)}


def ecc_relations(step: str, name: str, keys: list) -> dict:
    """cconfiged's inheritance menus for one item: where it comes from (Inherits /
    Overrides), what takes it (Inherited by / Overridden by), and the file it is in."""
    from . import xcfg

    ecc_tree(step, name, [])
    _, (path, root, _) = _trees[(step, name)]
    out = xcfg.relations(root, [tuple(k) for k in keys])
    out["defined_in"] = path
    return out
