"""Timed runs, and starting the next run on its own.

A timed run stops itself at a deadline. The remaining time can be set again
while it runs, longer or shorter (zero or less stops it now); cancelling the
timer leaves the run going. Stopping the run any other way -- Stop on this
page, the GUI, a script -- clears the timer and any automatic next run.

The automatic next run (backend only, no key on the page yet): after a timed
run stops itself, the next one starts `gap` seconds later (default 30) with
the same length, `count` more times (None: until cancelled). `next_in` in the
status says how long until it; DELETE /api/timed/next cancels it.

State is kept in DATA_DIR/timed.json so a restart of this service keeps it.
The watch thread (rcc.Watch._run) calls tick() after every read; every stop
and start goes through rcc.Watch.command, so through the interlock and the
audit, as who="timer".
"""

from __future__ import annotations

import json
import threading
import time

from . import config

GAP = 30.0
#: The longest timed run and gap taken (a week; a day): anything past is a typo, and inf / NaN
#: would make /api/status unanswerable (JSON has neither).
MAX_SECONDS = 7 * 24 * 3600.0
MAX_GAP = 24 * 3600.0
RUNNING, PAUSED = 3, 4
_lock = threading.RLock()


def _path():
    return config.DATA_DIR / "timed.json"


def load() -> dict:
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(state: dict) -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    if state:
        _path().write_text(json.dumps(state), encoding="utf-8")
    else:
        _path().unlink(missing_ok=True)


def view() -> dict | None:
    """What /api/status shows: seconds left, the deadline, the next start."""
    state = load()
    if not state:
        return None
    now = time.time()
    out = {"seconds": state["seconds"], "who": state.get("who"), "repeat": state.get("repeat")}
    if state.get("deadline"):
        out.update(deadline=state["deadline"], remaining=max(0.0, state["deadline"] - now))
    if state.get("next_start_at"):
        out.update(next_start_at=state["next_start_at"], next_in=max(0.0, state["next_start_at"] - now))
    return out


def _seconds(value, low: float, high: float, what: str) -> float:
    import math

    try:
        x = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{what}: not a number") from None
    if not math.isfinite(x) or not low <= x <= high:
        raise ValueError(f"{what}: {low:g} to {high:g} seconds")
    return x


def start(seconds: float, who: str, note: str = "", repeat: dict | None = None) -> dict:
    """Start a run that stops itself after `seconds` (or put a timer on the run going).
    `repeat`: {"gap": seconds (default 30), "count": more runs (None: until cancelled)}."""
    from .rcc import watch

    seconds = _seconds(seconds, 1.0, MAX_SECONDS, "length")
    if repeat is not None:
        if not isinstance(repeat, dict):
            raise ValueError("repeat: {gap, count}")
        count = repeat.get("count")
        if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 0):
            raise ValueError("repeat.count: a whole number, 0 or more (null: until cancelled)")
        repeat = {"gap": _seconds(repeat.get("gap", GAP), 0.0, MAX_GAP, "repeat.gap"), "count": count}
    with _lock:
        code = (watch.last().get("state") or {}).get("code")
        if code in (RUNNING, PAUSED):
            result = {"ok": True, "blocked": False, "reply": "timer set on the run going", "rcc": watch.last()}
            watch_record(who, f"timer {seconds:.0f} s on the run going")
        else:
            result = watch.command("start", who, note)
        if result["ok"]:
            # The run it times, by number: a timer never stops another run.
            run = (result.get("rcc") or watch.last()).get("run_number")
            _save({"seconds": seconds, "who": who, "since": time.time(), "deadline": time.time() + seconds,
                   "repeat": repeat, "run": run})
        return {**result, "timed": view()}


def set_remaining(seconds: float, who: str) -> dict | None:
    """Longer or shorter: the run now stops `seconds` from now (≤ 0: now)."""
    with _lock:
        state = load()
        if not state.get("deadline"):
            raise LookupError("no timed run going")
        seconds = _seconds(seconds, -MAX_SECONDS, MAX_SECONDS, "time left")
        state["deadline"] = time.time() + seconds
        _save(state)
        watch_record(who, f"timer: stops in {max(0.0, seconds):.0f} s")
    tick()
    return view()


def cancel(who: str) -> None:
    """Drop the timer (and any next start); the run keeps going."""
    with _lock:
        if load():
            _save({})
            watch_record(who, "timer cancelled")


def cancel_next(who: str) -> dict | None:
    """Stop the automatic next start (a timer on the run going stays, but starts nothing after)."""
    with _lock:
        state = load()
        if state.get("repeat") or state.get("next_start_at"):
            state.pop("next_start_at", None)
            state["repeat"] = None
            _save(state if state.get("deadline") else {})
            watch_record(who, "automatic next run cancelled")
    return view()


def stopped_by_hand() -> None:
    """A Stop not sent by the timer: the timer and the next start go."""
    with _lock:
        if load():
            _save({})


def tick(snap: dict | None = None) -> None:
    """Stop at the deadline; start the next run when its time comes."""
    from .rcc import watch

    with _lock:
        state = load()
        if not state:
            return
        snap = snap or watch.last()
        if not snap.get("reachable"):
            return                                   # wait: the run control will answer again
        code = (snap.get("state") or {}).get("code")
        now = time.time()
        if state.get("deadline"):
            if code not in (RUNNING, PAUSED) and now - state.get("since", 0) > 10:
                _save({})                            # stopped some other way: the timer goes with it
                return
            run = snap.get("run_number")
            if code in (RUNNING, PAUSED) and state.get("run") is not None and run is not None and run != state["run"]:
                _save({})                            # another run is going: never stop that one
                watch_record("timer", f"timer dropped: it was for run {state['run']}, run {run} is going")
                return
            if now < state["deadline"] or code not in (RUNNING, PAUSED):
                return
            result = watch.command("stop", "timer")
            if not result["ok"]:
                # Refused (a transition) or failed (the SOAP call): kept, tried again next tick.
                tries = state.get("tries", 0) + 1
                _save({**state, "tries": tries})
                if tries in (1, 10) or tries % 100 == 0:
                    watch_record("timer", f"stop not done (try {tries}), trying again: {result.get('reply')}")
                return
            repeat = state.get("repeat")
            if repeat and repeat.get("count") != 0:
                _save({**state, "deadline": None, "tries": 0, "next_start_at": now + repeat["gap"]})
            else:
                _save({})
            return
        if state.get("next_start_at") and now >= state["next_start_at"]:
            result = watch.command("start", "timer")
            repeat = dict(state["repeat"])
            if repeat.get("count") is not None:
                repeat["count"] -= 1
            if result["ok"]:
                _save({**state, "next_start_at": None, "since": time.time(), "deadline": time.time() + state["seconds"],
                       "repeat": repeat, "run": (result.get("rcc") or {}).get("run_number")})
            else:
                _save({})                            # refused or failed: nothing more starts on its own


def watch_record(who: str, text: str) -> None:
    from .rcc import record

    record(who, "timer", True, text)
