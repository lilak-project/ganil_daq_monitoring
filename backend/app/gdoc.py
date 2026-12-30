"""The run log written into a Google document, as people write it there by hand:

    Run 513:  13:32 – 13:33 (1m 19s), 7.0 GB
    CoBo[5] isAllChannelRead true -> false

The heading and the note go in when a run starts, so that pictures and remarks can be put under
it while it goes; the end and the size are added to the heading after it stops. A run with the
storage off is not written. Text people wrote is never changed: it is inserted above a last,
empty "Recent" heading, or at the end.

A Google service account (its key is uploaded in Settings) does the writing; it reaches only the
documents shared with its e-mail. Everything happens in one thread of its own, and what could not
be written waits in DATA_DIR/google_doc.json: Google away never holds the watch or a run.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import datetime

from . import config, rcc
from .elog import _size

log = logging.getLogger("ganil.gdoc")

API = "https://docs.googleapis.com/v1/documents"
TOKEN = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/documents"
#: The files go on growing a few seconds after the stop: the size is read after this.
SETTLE_S = 20
RETRY_S = 60
KEEP_S = 7 * 86400

_lock = threading.RLock()
_wake = threading.Event()
_stop = threading.Event()
_token: tuple[str, float] = ("", 0.0)
_monitor = None
_last: dict = {"error": None, "wrote": None}


class DocError(RuntimeError):
    pass


# ── what is kept ─────────────────────────────────────────────────────────────

def _book():
    return config.DATA_DIR / "google_doc.json"


def _key_file():
    return config.DATA_DIR / "google_doc_key.json"


def _load() -> dict:
    try:
        return {"doc": "", "on": False, "waiting": [], **json.loads(_book().read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        return {"doc": "", "on": False, "waiting": []}


def _write(path, data: dict) -> None:
    """Readable by this account only, from the first byte."""
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    tmp.replace(path)


def _key() -> dict | None:
    try:
        return json.loads(_key_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def doc_id(text: str) -> str:
    """The id in a document's link, or an id itself."""
    text = (text or "").strip()
    if not text:
        return ""
    found = re.search(r"docs\.google\.com/document/(?:u/\d+/)?d/([\w-]{20,})", text) or re.fullmatch(r"([\w-]{20,})", text)
    if not found:
        raise ValueError("not a Google document's link (https://docs.google.com/document/d/…)")
    return found[1]


def view() -> dict:
    """For Settings. Of the key, only whose it is."""
    with _lock:
        now = _load()
    return {"doc": now["doc"], "on": now["on"], "email": (_key() or {}).get("client_email"),
            "waiting": len([w for w in now["waiting"] if not w["wrote"]]), **_last}


def save(body: dict) -> str:
    """{doc?, on?, key?}. Returns what changed, for the audit (never the key)."""
    global _token
    said = []
    key = body.get("key")
    if key is not None:
        if not (isinstance(key, dict) and key.get("type") == "service_account"
                and isinstance(key.get("client_email"), str) and "PRIVATE KEY" in str(key.get("private_key"))):
            raise ValueError("not a service account's key file (the JSON downloaded from Google Cloud)")
    with _lock:
        now = _load()
        if "doc" in body:
            now["doc"] = doc_id(str(body["doc"] or ""))
            for w in now["waiting"]:                 # a wrong link put right: what waited goes to the new one
                if now["doc"] and not w["wrote"]:
                    w["doc"] = now["doc"]
            said.append(f"doc={now['doc'] or 'none'}")
        if key is not None:
            _write(_key_file(), {k: key.get(k) for k in ("type", "client_email", "private_key", "private_key_id")})
            _token = ("", 0.0)
            said.append(f"key of {key['client_email']}")
        if "on" in body:
            if not isinstance(body["on"], bool):
                raise ValueError("on: true or false")
            now["on"] = body["on"]
            said.append("on" if now["on"] else "off")
        if now["on"] and not (now["doc"] and _key()):
            raise ValueError("the document's link and the key file come first")
        _write(_book(), now)
    _last["error"] = None
    _wake.set()
    return ", ".join(said) or "nothing changed"


# ── Google ───────────────────────────────────────────────────────────────────

def _bearer() -> str:
    global _token
    if _token[1] > time.time() + 60:
        return _token[0]
    import httpx
    from jose import jwt
    key = _key()
    if not key:
        raise DocError("no key file yet")
    t = int(time.time())
    try:
        claim = jwt.encode({"iss": key["client_email"], "scope": SCOPE, "aud": TOKEN, "iat": t, "exp": t + 3600},
                           key["private_key"], algorithm="RS256")
    except Exception as err:  # noqa: BLE001 -- a damaged key; its text must not reach the log
        raise DocError(f"the key file cannot be used ({type(err).__name__})") from None
    answer = httpx.post(TOKEN, timeout=20, data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": claim})
    if answer.status_code != 200:
        raise DocError(f"Google refused the key ({answer.status_code}): deleted, or this machine's clock is off")
    got = answer.json()
    _token = (got["access_token"], t + int(got.get("expires_in", 3600)))
    return _token[0]


def _call(method: str, url: str, **kw) -> dict:
    import httpx
    try:
        answer = httpx.request(method, url, timeout=20, headers={"Authorization": f"Bearer {_bearer()}"}, **kw)
    except httpx.HTTPError as err:
        raise DocError(f"Google does not answer ({type(err).__name__})") from err
    if answer.status_code == 200:
        return answer.json()
    try:
        why = answer.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        why = answer.reason_phrase
    if answer.status_code == 403 and "has not been used" not in why and "disabled" not in why:
        why = f"the document is not shared with {(_key() or {}).get('client_email')} as Editor"
    elif answer.status_code == 404:
        why = "no such document"
    raise DocError(f"{why} ({answer.status_code})")


def check() -> dict:
    """The document's title, and that it may be written to (Google names a revision only to an editor)."""
    now = _load()
    if not now["doc"]:
        raise DocError("no document's link yet")
    got = _call("GET", f"{API}/{now['doc']}", params={"fields": "title,revisionId"})
    if not got.get("revisionId"):
        raise DocError(f"“{got.get('title')}” can be read but not written: share it with {_key()['client_email']} as Editor")
    return {"title": got.get("title")}


# ── the text ─────────────────────────────────────────────────────────────────

def _len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2       # Google counts UTF-16 units


def _clock(t: datetime) -> str:
    return f"{t.astimezone():%H:%M}"


def heading(run: int, started: datetime) -> str:
    return f"Run {run}:  {_clock(started)}"


def ending(attempt) -> str:
    s = round(attempt.duration_s or 0)
    took = f"{s // 3600}h {s % 3600 // 60}m" if s >= 3600 else f"{s // 60}m {s % 60}s" if s >= 60 else f"{s}s"
    return f" – {_clock(attempt.stopped)} ({took}), {_size(attempt.size)}"


def _paragraphs(doc: dict) -> list[tuple[int, int, str, str]]:
    """(start, end, style, text) of the body's paragraphs; anything else (a table) has style "other"."""
    out = []
    for el in doc["body"]["content"]:
        p = el.get("paragraph")
        text = "".join((e.get("textRun") or {}).get("content", "" if "textRun" in e else "\ufffc") for e in (p or {}).get("elements", []))
        out.append((el.get("startIndex", 0), el["endIndex"], ((p or {}).get("paragraphStyle") or {}).get("namedStyleType", "") if p else "other", text if p else "x"))
    return out


def _requests_start(doc: dict, name: str, run: int, started: datetime, note: str) -> list[dict]:
    rows = [r for r in _paragraphs(doc) if r[1] > 1]
    # Above a last "Recent" heading with nothing under it, else at the end.
    last = next((r for r in reversed(rows) if r[3].strip()), None)
    above = last is not None and last[2].startswith("HEADING") and last[3].strip() == "Recent"
    at = last[0] if above else rows[-1][1] - 1
    day = f"{started.astimezone():%Y.%m.%d}"
    days = [r[3].strip() for r in rows if r[0] < at and re.fullmatch(r"\d{4}\.\d{2}\.\d{2}", r[3].strip())]
    dated = "" if days and days[-1] == day else day + "\n"
    head = heading(run, started)
    lines = "".join(f"{line.strip()}\n" for line in note.replace(" · ", "\n").splitlines() if line.strip())
    lead = "" if above else "\n"
    text = f"{lead}{dated}{head}\n{lines}" + ("\n" if above else "")
    first = at + _len(lead)
    title = first + _len(dated)
    span = {"startIndex": at + _len(lead), "endIndex": at + _len(text)}
    out = [
        {"insertText": {"location": {"index": at}, "text": text}},
        {"updateParagraphStyle": {"range": span, "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "fields": "namedStyleType"}},
        {"updateTextStyle": {"range": span, "textStyle": {}, "fields": "*"}},
        {"createNamedRange": {"name": name, "range": {"startIndex": title, "endIndex": title + _len(head)}}},
    ]
    if dated:
        out.append({"updateTextStyle": {"range": {"startIndex": first, "endIndex": first + len(day)}, "textStyle": {"bold": True}, "fields": "bold"}})
    return out


def _named(doc: dict, name: str) -> int | None:
    """Where the heading this service wrote ends now (None: somebody took it out)."""
    got = ((doc.get("namedRanges") or {}).get(name) or {}).get("namedRanges") or []
    ends = [r["endIndex"] for n in got for r in n.get("ranges", [])]
    return max(ends) if ends else None


def _batch(doc_id_: str, doc: dict, requests: list[dict]) -> None:
    # targetRevisionId: what others type meanwhile is merged, not written over.
    _call("POST", f"{API}/{doc_id_}:batchUpdate",
          json={"requests": requests, "writeControl": {"targetRevisionId": doc["revisionId"]}})


def _get(doc: str) -> dict:
    got = _call("GET", f"{API}/{doc}")
    if not got.get("revisionId"):
        raise DocError(f"the document is not shared with {(_key() or {}).get('client_email')} as Editor")
    return got


# ── the thread ───────────────────────────────────────────────────────────────

def run_started(attempt) -> None:
    """monitor.on_run_started: put it in the queue, nothing more."""
    if attempt.storage_off or rcc.watch.last().get("storage") == "off":
        return
    with _lock:
        now = _load()
        if not now["on"]:
            return
        now["waiting"].append({"run": attempt.run, "started": attempt.started.isoformat(), "note": attempt.note,
                               "doc": now["doc"], "wrote": False, "at": time.time()})
        _write(_book(), now)
    _wake.set()


def _attempt(item: dict):
    return next((a for a in _monitor.attempts() if a.run == item["run"] and a.started.isoformat() == item["started"]), None)


def _one(item: dict) -> bool:
    """One step for one run. True: nothing is left to do for it."""
    name = f"ganil-run-{item['run']}@{item['started']}"
    attempt = _attempt(item)
    if not item["wrote"]:
        doc = _get(item["doc"])
        if _named(doc, name) is None:               # else: written, only the answer was lost
            note = attempt.note if attempt else item["note"]
            _batch(item["doc"], doc, _requests_start(doc, name, item["run"], datetime.fromisoformat(item["started"]), note))
        item["wrote"] = True
        _last["wrote"] = item["run"]
    if attempt and attempt.stopped and time.time() - attempt.stopped.timestamp() > SETTLE_S:
        doc = _get(item["doc"])
        end = _named(doc, name)
        if end is not None:
            ranges = [{"deleteNamedRange": {"name": name}}]     # gone: this run is finished with
            _batch(item["doc"], doc, [{"insertText": {"location": {"index": end}, "text": ending(attempt)}}, *ranges])
        return True
    return time.time() - item["at"] > KEEP_S


def step() -> None:
    """Everything that can be written now. A run that fails does not hold the others."""
    with _lock:
        items = _load()["waiting"]
    error = None
    for item in items:
        before = item["wrote"]
        try:
            done = _one(item)
        except Exception as err:  # noqa: BLE001 -- it waits and is tried again
            done, error = False, str(err) if isinstance(err, DocError) else f"{type(err).__name__}"
            log.warning("run %s not written: %s", item["run"], error)
        if done or item["wrote"] != before:
            with _lock:
                now = _load()
                same = lambda w: (w["run"], w["started"]) == (item["run"], item["started"])  # noqa: E731
                now["waiting"] = [w if not same(w) else item for w in now["waiting"] if not (done and same(w))]
                _write(_book(), now)
    if items:
        _last["error"] = error


def _run() -> None:
    while not _stop.is_set():
        try:
            step()
        except Exception:  # noqa: BLE001 -- the writing must go on
            log.exception("google document")
        with _lock:
            waiting = _load()["waiting"]
        _wake.wait(RETRY_S if _last["error"] else 5 if waiting else 3600)
        _wake.clear()


def install(monitor) -> None:
    global _monitor
    _monitor = monitor
    monitor.on_run_started.append(run_started)
    _stop.clear()
    threading.Thread(target=_run, name="google-doc", daemon=True).start()


def stop() -> None:
    _stop.set()
    _wake.set()
