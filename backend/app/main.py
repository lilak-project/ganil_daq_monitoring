"""GANIL DAQ control service.

Serves a JSON API plus a WebSocket status stream, and (once the frontend is
built) the single-page UI from the same origin and port.

Two halves. Monitoring reads the run-control logs and the run directory, and
asks the run control (RCC) for its state over SOAP. Control sends the RCC Init,
Start, Stop and storage on/off, over the same SOAP -- only for a portal manager
or an admin of this service (access.py), each command gated on the state and
written to the audit log (rcc.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.types import Scope

from . import access, changes, elog, gdoc, logs, mch, nas, rcc, runlink, settings, timed
from .config import BROADCAST_INTERVAL, DEFAULT_RUN_LIMIT, SCOPE_URL, STATIC_DIR
from .monitor import monitor

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("ganil")


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings.load()
    elog.install(monitor)
    monitor.on_run_started.append(changes.record)   # the configuration each run used
    gdoc.install(monitor)           # the run log in a Google document
    runlink.install(monitor)        # other services attach to this run (lilak_daq)
    monitor.start()
    rcc.watch.start()
    nas.start(lambda: rcc.watch.last().get("storage_place") in ("nas", "mixed"))
    if not elog.registered():
        log.info("not registered with elog yet; run boundaries will be watched but "
                 "not pushed. Register portal://ganil_daq_monitoring/api/elog.")
    try:
        yield
    finally:
        rcc.watch.stop()
        nas.stop()
        gdoc.stop()
        monitor.stop()


app = FastAPI(
    title="GANIL DAQ Control",
    description=(
        "Run status for the GANIL acquisition: which run is going, the note it "
        "was started with, what it is writing and how fast, and every run "
        "already taken; and, for a controller, the run control's Init, Start, "
        "Stop and storage on/off."
    ),
    version="1.0.0",
    lifespan=lifespan,
)


async def _signed_in(request: Request) -> None:
    await run_in_threadpool(access.require_signed_in, request)


async def _controller(request: Request) -> None:
    await run_in_threadpool(access.require_control, request)


#: Routes that hand out file contents: a signed-in person (access.require_signed_in).
READ = [Depends(_signed_in)]

# The Vite dev server runs on another port; in production the UI is same-origin
# and these headers are simply unused.
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=(
        r"http://(localhost|127\.0\.0\.1"
        r"|10\.\d+\.\d+\.\d+"
        r"|192\.168\.\d+\.\d+"
        r"|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+)(:\d+)?"
    ),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def control_gate(request: Request, call_next):
    """Monitoring callers may read everything and command nothing (access.py)."""
    if access.needs_control(request):
        caller = await run_in_threadpool(access.who, request)
        if not caller["control"]:
            return JSONResponse(status_code=403, content={
                "detail": "Monitoring only: commanding the run control needs a portal manager or an admin of this service."})
    return await call_next(request)


def status_payload() -> dict:
    return {**monitor.snapshot(), "rcc": {**rcc.watch.last(), "next_note": rcc.next_note(),
                                          "last_note": rcc.last_note(), "timed": timed.view(),
                                          "in_use_changed": rcc.in_use_changed()}}


# The run signal others attach to: GET /api/run, /api/run/link, subscribe, event.
if runlink.link is not None:
    app.include_router(runlink.link.router())

# The LILAK elog handshake, and the credentials it posts back; see app/elog.py.
app.include_router(elog.router)


#: Why GANIL asks the portal to reach its folders (lilak_portal_auth.reach): shown to the manager who approves.
FILES_WHY = ("GANIL DAQ Control: pick the experiment's acquisition folder and the ECC configuration "
             "folder (configurefiles/) in Settings; folders only, for who controls the DAQ")


def _file_roots() -> list[str]:
    """What the file window (lilak_daq.files, neon_ui FileDialog) may show: the
    experiments, DAQHOME (configurefiles/ is in it), and the configuration folder
    Settings names -- read again on every call, as Settings changes them."""
    import os

    from . import config
    from .logs import _daqhome
    out = [str(settings.EXPERIMENTS_DIR), str(_daqhome()), config.CONFIG_DIR]
    # A wide one (/data1 when the experiments sit right under it, a home folder) is left out.
    return list(dict.fromkeys(p for p in out if p and os.path.isdir(p) and not settings.too_broad(p)))


try:
    from lilak_daq.files import make_router as _files_router
    from . import config as _config

    # The host's folders: only who may control this DAQ (a manager or this service's admin) --
    # files.py asks `allow`, and the mount checks the same again. Each root this machine shows
    # must be approved in the portal as an outside path, asked for with FILES_WHY.
    app.include_router(_files_router(roots=_file_roots, patterns=[], store=_config.DATA_DIR / "files",
                                     allow=lambda request: bool(access.who(request).get("control")),
                                     why=FILES_WHY),
                       dependencies=[Depends(_controller)])
except ImportError:                                  # lilak_daq too old: no file window, paths typed
    log.warning("lilak_daq.files not found: no file window")


@app.get("/api/health", tags=["meta"])
async def health() -> dict:
    snapshot = monitor.snapshot()
    return {
        "ok": snapshot["log_error"] is None,
        "daq_up": snapshot["daq_up"],
        "live_run": (snapshot["live"] or {}).get("run"),
        "attempts": snapshot["attempts"],
        "elog_registered": elog.registered(),
        "error": snapshot["log_error"],
    }


@app.get("/api/live", tags=["meta"], summary="Compact numbers for the portal's live mode")
async def live() -> dict:
    """The run going (or the last one), and the write rate with its recent
    history behind the number -- the same samples rate_bytes_per_s averages,
    turned into a rate per step so the shape is the rate's, not the file's."""
    snap = monitor.snapshot()
    live_run = snap.get("live")
    if live_run:
        items = [{"label": "run", "value": str(live_run.get("run")), "unit": "", "state": "running",
                  "sub": f"{int(live_run.get('elapsed_s') or 0) // 60} min"}]
        rate = snap.get("rate_bytes_per_s")
        if rate:
            items.append({"label": "rate", "value": f"{float(rate) / 1e6:.2f}", "unit": "MB/s", "state": "running",
                          "spark": monitor.rate_history(), "spark_window": "run"})
    else:
        last = next(iter(monitor.attempts(limit=1)), None)
        items = [{"label": "last run", "value": str(getattr(last, "run", None) or "—"), "unit": "",
                  "state": "idle" if snap.get("daq_up") else "down", "sub": "DAQ up" if snap.get("daq_up") else "DAQ down"}]
    return {"ok": True, "items": items}


@app.get("/api/status", tags=["run"], summary="The run going now, the DAQ's components, the run control's state")
async def status() -> dict:
    return status_payload()


@app.get("/api/me", tags=["meta"])
async def me(request: Request) -> dict:
    """Who is looking, whether they may control (the page's mode switch), and the oscilloscope's page if one is set."""
    return {**await run_in_threadpool(access.who, request), "scope_url": SCOPE_URL}


@app.post("/api/rcc/{verb}", tags=["control"], summary="init | start | stop | storage-on | storage-off")
async def command(verb: str, request: Request) -> dict:
    """Send one command to the run control, if its state allows it. Refused
    commands come back ok=false with the reason, and are audited too.
    A start may carry {"note": "..."}: the run's note, as the GUI would ask."""
    if verb not in rcc.ALLOWED:
        raise HTTPException(status_code=404, detail=f"not a command: {verb}")
    try:
        body = await request.json()
    except ValueError:
        body = {}
    note = str(body.get("note", "")) if isinstance(body, dict) else ""
    caller = await run_in_threadpool(access.who, request)
    result = await run_in_threadpool(rcc.watch.command, verb, caller.get("name") or "standalone", note)
    if result.get("blocked"):
        # The interlock (rcc.gates): the same reason the page shows beside the keys.
        raise HTTPException(status_code=409, detail=result["reply"])
    if verb == "init" and result.get("ok") and runlink.link is not None:
        # Start and stop reach followers when the logs show them (runlink.py); an
        # Init has no line there, so it is announced as it is sent.
        runlink.link.announce("init", (result.get("rcc") or {}).get("run_number"))
    return result


@app.post("/api/storage-place", tags=["control"], summary="Write the next runs to the local disk or the NAS: {to: local | nas}")
async def storage_place(body: dict, request: Request) -> dict:
    """Between runs only, every storage together. A failure leaves them where they were."""
    to = body.get("to")
    if to not in ("local", "nas"):
        raise HTTPException(status_code=400, detail="{to: local | nas}")
    caller = await run_in_threadpool(access.who, request)
    result = await run_in_threadpool(rcc.watch.move, to, caller.get("name") or "standalone")
    if not result["ok"]:
        raise HTTPException(status_code=409, detail=result["reply"])
    return result


@app.get("/api/mch", tags=["control"], summary="The CoBo boards in the crate and their state (MCH)", dependencies=READ)
async def mch_view() -> dict:
    return await run_in_threadpool(mch.view)


@app.post("/api/mch/reboot", tags=["control"], summary="Reboot one CoBo or several together: deactivate, then activate, at the MCH")
async def mch_reboot(body: dict, request: Request) -> dict:
    """{slot} or {slots: [...]}. Never while a run goes; only slots the MCH lists as a CoBo."""
    caller = await run_in_threadpool(access.who, request)
    try:
        slots = body["slots"] if "slots" in body else [body.get("slot")]
        if not isinstance(slots, list) or not slots or any(type(s) is not int for s in slots):
            raise HTTPException(status_code=400, detail="slot: a number, or slots: a list of numbers")
        return await run_in_threadpool(mch.reboot, slots, caller.get("name") or "standalone", rcc.watch)
    except mch.MchError as err:
        raise HTTPException(status_code=409, detail=str(err)) from None


@app.post("/api/mch/reboot-all", tags=["control"], summary="Reboot every CoBo: all deactivated, then all activated")
async def mch_reboot_all(request: Request) -> dict:
    caller = await run_in_threadpool(access.who, request)
    try:
        return await run_in_threadpool(mch.reboot_all, caller.get("name") or "standalone", rcc.watch)
    except mch.MchError as err:
        raise HTTPException(status_code=409, detail=str(err)) from None


@app.post("/api/mch/name", tags=["control"], summary="Name a CoBo's slot (shown on the CoBo tab); empty: back to AMCnn")
async def mch_name(body: dict, request: Request) -> dict:
    caller = await run_in_threadpool(access.who, request)
    slot, name = body.get("slot"), body.get("name", "")
    if not isinstance(slot, int) or isinstance(slot, bool) or not 1 <= slot <= 12 or not isinstance(name, str):
        raise HTTPException(status_code=400, detail="{slot: 1-12, name: text}")
    return await run_in_threadpool(mch.rename, slot, name, caller.get("name") or "standalone")


@app.post("/api/mch/switch", tags=["control"], summary="Activate or Deactivate one CoBo ({slot}) or every one ({all: true})")
async def mch_switch(body: dict, request: Request) -> dict:
    """{on: true|false, slot: n} or {on, all: true}. Deactivate is refused while a run goes."""
    caller = await run_in_threadpool(access.who, request)
    # Strict: a missing or misspelt "on" must not switch a board off, nor "false" (a string) on.
    on, slot = body.get("on"), body.get("slot")
    if not isinstance(on, bool) or not (body.get("all") is True or (isinstance(slot, int) and not isinstance(slot, bool))):
        raise HTTPException(status_code=400, detail="{on: true|false, slot: n} or {on: true|false, all: true}")
    try:
        return await run_in_threadpool(mch.switch, None if body.get("all") is True else slot, on,
                                       caller.get("name") or "standalone", rcc.watch)
    except mch.MchError as err:
        raise HTTPException(status_code=409, detail=str(err)) from None


@app.post("/api/timed", tags=["control"], summary="Start a run that stops itself (or time the run going)")
async def timed_start(body: dict, request: Request) -> dict:
    """{seconds, note?, repeat?: {gap (s, default 30), count (more runs; null = until cancelled)}}.
    `repeat` starts the next run on its own after each timed one; the page does not offer it yet."""
    caller = await run_in_threadpool(access.who, request)
    try:
        result = await run_in_threadpool(timed.start, body.get("seconds", 0), caller.get("name") or "standalone",
                                         str(body.get("note", "")), body.get("repeat"))
    except (TypeError, ValueError) as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    if result.get("blocked"):
        raise HTTPException(status_code=409, detail=result["reply"])
    return result


@app.put("/api/timed", tags=["control"], summary="Set the time left, longer or shorter (≤ 0 stops now)")
async def timed_set(body: dict, request: Request) -> dict:
    caller = await run_in_threadpool(access.who, request)
    try:
        return {"timed": await run_in_threadpool(timed.set_remaining, float(body.get("seconds", 0)), caller.get("name") or "standalone")}
    except LookupError as err:
        raise HTTPException(status_code=409, detail=str(err)) from err
    except (TypeError, ValueError) as err:
        raise HTTPException(status_code=400, detail=str(err)) from err


@app.delete("/api/timed", tags=["control"], summary="Cancel the timer; the run keeps going")
async def timed_cancel(request: Request) -> dict:
    caller = await run_in_threadpool(access.who, request)
    await run_in_threadpool(timed.cancel, caller.get("name") or "standalone")
    return {"timed": None}


@app.get("/api/timed", tags=["run"], summary="The timer: seconds left, and seconds to the next automatic start")
async def timed_view() -> dict:
    return {"timed": timed.view()}


@app.delete("/api/timed/next", tags=["control"], summary="Cancel the automatic next run")
async def timed_cancel_next(request: Request) -> dict:
    caller = await run_in_threadpool(access.who, request)
    return {"timed": await run_in_threadpool(timed.cancel_next, caller.get("name") or "standalone")}


@app.get("/api/settings", tags=["control"], summary="The settings, the experiments to pick from, the first values")
async def read_settings() -> dict:
    return {"values": settings.current(), "defaults": settings.DEFAULTS, "saved": settings.saved(),
            "experiments": settings.experiments(), "experiments_dir": str(settings.EXPERIMENTS_DIR)}


@app.put("/api/settings", tags=["control"], summary="Save and apply at once")
async def write_settings(body: dict, request: Request) -> dict:
    code = ((rcc.watch.last().get("state") or {}).get("code"))
    try:
        settings.guard(body, code in (rcc.RUNNING, rcc.PAUSED), bool(timed.load()))
    except PermissionError as err:
        raise HTTPException(status_code=409, detail=str(err)) from err
    last = rcc.watch.last()
    if last.get("storage_place") in ("nas", "mixed"):
        now = settings.current()
        if any(k in body and str(body[k]).rstrip("/") != str(now[k]) for k in ("nas_dir", "acq_root")):
            raise HTTPException(status_code=409, detail="the storages write to the NAS: put them back on the local disk first")
    try:
        values, changed = await run_in_threadpool(settings.save, body)
    except (ValueError, TypeError) as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    if "acq_root" in changed:
        await run_in_threadpool(monitor.reset)
    if {"rcc_host", "rcc_port"} & set(changed):
        rcc.watch.forget_equipment()
    caller = await run_in_threadpool(access.who, request)
    rcc.record(caller.get("name") or "standalone", "settings", True,
               ", ".join(f"{k}={values[k]}" for k in changed) or "nothing changed")
    return {"values": values, "changed": changed}


@app.get("/api/google-doc", dependencies=[Depends(_controller)], tags=["control"], summary="The run log in a Google document: which, on or off, what waits (who controls this DAQ only)")
async def google_doc() -> dict:
    return await run_in_threadpool(gdoc.view)


@app.put("/api/google-doc", tags=["control"], summary="{doc?: link, on?: bool, key?: a service account's key file}")
async def google_doc_save(body: dict, request: Request) -> dict:
    try:
        said = await run_in_threadpool(gdoc.save, body)
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    caller = await run_in_threadpool(access.who, request)
    rcc.record(caller.get("name") or "standalone", "google-doc", True, said)
    return await run_in_threadpool(gdoc.view)


@app.post("/api/google-doc/check", tags=["control"], summary="Can the document be written to? Writes nothing")
async def google_doc_check() -> dict:
    try:
        return await run_in_threadpool(gdoc.check)
    except gdoc.DocError as err:
        raise HTTPException(status_code=502, detail=str(err)) from err


@app.get("/api/rcc/config", dependencies=READ, tags=["run"], summary="The configuration file the run control has loaded")
async def rcc_config() -> dict:
    try:
        return await run_in_threadpool(rcc.config_text)
    except rcc.RCCError as err:
        raise HTTPException(status_code=502, detail=str(err)) from err


@app.get("/api/rcc/ecc-file", dependencies=READ, tags=["run"], summary="An ECC configuration file (.xcfg), by step and name")
async def rcc_ecc_file(step: str, name: str) -> dict:
    try:
        return await run_in_threadpool(rcc.ecc_file, step, name)
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except rcc.RCCError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err


@app.get("/api/rcc/ecc-tree", dependencies=READ, tags=["run"], summary="One object of an ECC configuration, defaults applied (as cconfiged)")
async def rcc_ecc_tree(step: str, name: str, path: str = "[]") -> dict:
    """`path` is a JSON list of [name, index] pairs below the root, [] for the root."""
    import json as _json
    try:
        keys = [(str(n), str(i)) for n, i in _json.loads(path)]
        return await run_in_threadpool(rcc.ecc_tree, step, name, keys)
    except (ValueError, TypeError) as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except rcc.RCCError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err


@app.get("/api/rcc/config-files", dependencies=READ, tags=["run"], summary="Every file of the experiment's configurefiles/")
async def rcc_config_files() -> dict:
    try:
        return await run_in_threadpool(rcc.config_files)
    except rcc.RCCError as err:
        raise HTTPException(status_code=502, detail=str(err)) from err


@app.get("/api/rcc/config-file", dependencies=READ, tags=["run"], summary="One file of configurefiles/, as text")
async def rcc_config_file(name: str) -> dict:
    try:
        return await run_in_threadpool(rcc.config_read, name)
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except rcc.RCCError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err


@app.get("/api/rcc/ecc-find", dependencies=READ, tags=["run"], summary="Find objects and values in an ECC configuration")
async def rcc_ecc_find(step: str, name: str, q: str) -> dict:
    try:
        return await run_in_threadpool(rcc.ecc_find, step, name, q)
    except (ValueError, rcc.RCCError) as err:
        raise HTTPException(status_code=404, detail=str(err)) from err


@app.put("/api/rcc/ecc-file", tags=["control"], summary="Save edited values into an ECC configuration (backed up first)")
async def rcc_ecc_save(body: dict, request: Request) -> dict:
    """{step, name, sha (of the file as opened), edits: [{keys, value}]}"""
    caller = await run_in_threadpool(access.who, request)
    who = caller.get("name") or "standalone"
    try:
        return await run_in_threadpool(rcc.ecc_save, str(body.get("step")), str(body.get("name")),
                                       str(body.get("sha")), list(body.get("edits") or []), who)
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except rcc.RCCError as err:
        rcc.record(who, "xcfg-save", False, str(err))
        raise HTTPException(status_code=409, detail=str(err)) from err


@app.post("/api/xcfg/revert", tags=["control"], summary="Put back the ECC files in use (before the edits since the last Init)")
async def rcc_ecc_revert(request: Request) -> dict:
    caller = await run_in_threadpool(access.who, request)
    try:
        return await run_in_threadpool(rcc.revert_in_use, caller.get("name") or "standalone")
    except rcc.RCCError as err:
        raise HTTPException(status_code=409, detail=str(err)) from err


def _who(caller: dict) -> str:
    return caller.get("name") or "standalone"


@app.post("/api/xcfg/edit", tags=["control"], summary="One structural change to an .xcfg (new, override, rename, delete, paste, include, import)")
async def rcc_ecc_edit(body: dict, request: Request) -> dict:
    """{step, name (the file), sha (as opened), op, args: {keys, ...}} -- what each op takes is in rcc.ecc_edit."""
    caller = await run_in_threadpool(access.who, request)
    try:
        return await run_in_threadpool(rcc.ecc_edit, str(body.get("step")), str(body.get("name")), str(body.get("sha")),
                                       str(body.get("op")), body.get("args") or {}, _who(caller))
    except (TypeError, ValueError) as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except rcc.RCCError as err:
        raise HTTPException(status_code=409, detail=str(err)) from err


@app.get("/api/rcc/ecc-copy", dependencies=READ, tags=["run"], summary="An element of an .xcfg as text (Copy)")
async def rcc_ecc_copy(step: str, name: str, path: str) -> dict:
    import json as _json
    try:
        return await run_in_threadpool(rcc.ecc_copy, step, name, _json.loads(path))
    except (ValueError, rcc.RCCError) as err:
        raise HTTPException(status_code=404, detail=str(err)) from err


@app.get("/api/rcc/ecc-relations", dependencies=READ, tags=["run"], summary="Where an item comes from, and what takes it (cconfiged's inheritance menus)")
async def rcc_ecc_relations(step: str, name: str, path: str) -> dict:
    import json as _json
    try:
        return await run_in_threadpool(rcc.ecc_relations, step, name, _json.loads(path))
    except (ValueError, rcc.RCCError) as err:
        raise HTTPException(status_code=404, detail=str(err)) from err


@app.post("/api/xcfg/export", tags=["control"], summary="An object of an .xcfg written as a new file of configurefiles/")
async def rcc_ecc_export(body: dict, request: Request) -> dict:
    caller = await run_in_threadpool(access.who, request)
    try:
        return await run_in_threadpool(rcc.ecc_export, str(body.get("step")), str(body.get("name")), body.get("keys") or [],
                                       str(body.get("file", "")), _who(caller))
    except (TypeError, ValueError) as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except rcc.RCCError as err:
        raise HTTPException(status_code=409, detail=str(err)) from err


@app.post("/api/xcfg/redo", tags=["control"], summary="Put back the change Undo took back")
async def rcc_ecc_redo(body: dict, request: Request) -> dict:
    caller = await run_in_threadpool(access.who, request)
    try:
        return await run_in_threadpool(rcc.ecc_redo, str(body.get("step")), str(body.get("name")), str(body.get("sha")), _who(caller))
    except rcc.RCCError as err:
        raise HTTPException(status_code=409, detail=str(err)) from err


@app.post("/api/xcfg/undo", tags=["control"], summary="Put an .xcfg back as it was before its last change from this page")
async def rcc_ecc_undo(body: dict, request: Request) -> dict:
    caller = await run_in_threadpool(access.who, request)
    try:
        return await run_in_threadpool(rcc.ecc_undo, str(body.get("step")), str(body.get("name")), str(body.get("sha")), _who(caller))
    except rcc.RCCError as err:
        raise HTTPException(status_code=409, detail=str(err)) from err


@app.get("/api/xcfg-favorites", dependencies=READ, tags=["run"], summary="The .xcfg values starred in the editor, by step")
async def xcfg_favorites() -> dict:
    return {"favorites": rcc.xcfg_favorites()}


@app.put("/api/xcfg-favorites", tags=["control"], summary="Star or unstar an .xcfg value: {step, keys, on}")
async def xcfg_favorite(body: dict, request: Request) -> dict:
    try:
        return {"favorites": await run_in_threadpool(rcc.set_xcfg_favorite, str(body.get("step")), body.get("keys"), bool(body.get("on")))}
    except (TypeError, ValueError) as err:
        raise HTTPException(status_code=400, detail=str(err)) from err


@app.get("/api/rcc/config-changes", dependencies=READ, tags=["run"],
         summary="ECC values changed since the last run, as a line for the run log")
async def config_changes() -> dict:
    try:
        return await run_in_threadpool(changes.since_last_run)
    except (OSError, ValueError, rcc.RCCError) as err:
        raise HTTPException(status_code=502, detail=str(err)) from err


@app.get("/api/config-history", dependencies=READ, tags=["run"], summary="For each run, the ECC values changed since the run before it")
async def config_history() -> dict:
    return {"runs": await run_in_threadpool(changes.by_run)}


@app.get("/api/rcc/next-note", tags=["run"], summary="The note waiting for the next run")
async def get_next_note() -> dict:
    return {"note": await run_in_threadpool(rcc.next_note)}


@app.put("/api/rcc/next-note", tags=["control"], summary="Write the next run's note (empty withdraws it)")
async def put_next_note(body: dict, request: Request) -> dict:
    caller = await run_in_threadpool(access.who, request)
    return {"note": await run_in_threadpool(rcc.set_next_note, str(body.get("note", "")), caller.get("name") or "standalone")}


@app.get("/api/logs", dependencies=READ, tags=["run"], summary="The DAQ's own logs, one tab each")
async def log_tabs() -> dict:
    return {"tabs": logs.tabs()}


@app.get("/api/logs/{key}", dependencies=READ, tags=["run"], summary="One DAQ log, newest entries first")
async def log_read(key: str, limit: int = 500) -> dict:
    try:
        return await run_in_threadpool(logs.read, key, max(1, min(limit, 5000)))
    except KeyError as err:
        raise HTTPException(status_code=404, detail=f"no log {key}") from err


@app.get("/api/audit", dependencies=READ, tags=["control"], summary="Commands sent, newest first")
async def audit(request: Request, limit: int = 50) -> dict:
    entries = rcc.audit(max(1, min(limit, 500)))
    if not (await run_in_threadpool(access.who, request)).get("control"):
        # Which document and whose key: for who controls this DAQ, as /api/google-doc is.
        entries = [{**e, "reply": "changed"} if e.get("command") == "google-doc" else e for e in entries]
    return {"entries": entries}


@app.get("/api/runs", tags=["run"], summary="Every run attempt, newest first")
async def runs(limit: int = DEFAULT_RUN_LIMIT) -> dict:
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    attempts = monitor.attempts(limit=max(1, min(limit, 5000)))
    linked = runlink.links()
    from . import config
    return {
        "run_dir": str(config.RUN_DIR),
        # Each attempt with the runs that followers attached to it made (runlink.py).
        "attempts": [{**a.as_dict(now), "followers": linked.get(f"{a.run}@{a.started.isoformat()}", [])}
                     for a in attempts],
        "orphan_files": [f.as_dict() for f in monitor.orphans()],
    }


@app.get("/api/errors", tags=["run"], summary="Recent run-control errors, newest first")
async def errors(limit: int = 50) -> dict:
    return {"errors": [{"time": t.isoformat(), "message": m}
                       for t, m in monitor.errors(max(1, min(limit, 500)))]}


@app.websocket("/ws/status")
async def status_socket(socket: WebSocket) -> None:
    """Push the live view. Commands go over POST, never this socket."""
    await socket.accept()
    try:
        while True:
            payload = status_payload()
            await socket.send_json(payload)
            # Keep the ECC countdown visible between normal two-second updates.
            await asyncio.sleep(min(BROADCAST_INTERVAL, 0.5) if payload["rcc"].get("ecc_reboot") else BROADCAST_INTERVAL)
    except (WebSocketDisconnect, RuntimeError):
        return
    except Exception:
        log.exception("status socket failed")
        with contextlib.suppress(Exception):
            await socket.close()


class UiFiles(StaticFiles):
    """Serve the built UI, revalidating the entry point on every load.

    Vite fingerprints the asset filenames, so those can be cached hard. The HTML
    that points at them must not be, or a browser keeps running the previous
    build after a redeploy and calls endpoints that no longer exist.
    """

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if path.endswith(".html") or path in ("", "."):
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
        elif response.status_code == 200 and "/assets/" in scope.get("path", ""):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


if STATIC_DIR.is_dir():
    # Mounted last so it never shadows /api or /ws.
    app.mount("/", UiFiles(directory=STATIC_DIR, html=True), name="ui")
else:
    log.warning("Frontend build not found at %s - run `npm run build` in frontend/", STATIC_DIR)

    @app.get("/", tags=["meta"])
    async def missing_ui() -> dict:
        return {
            "ok": False,
            "error": "Frontend is not built.",
            "hint": "cd frontend && npm install && npm run build",
            "api_docs": "/docs",
        }
