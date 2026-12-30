"""The run log in a Google document, against a small stand-in for the Docs API.

    python tests/test_gdoc.py
"""

import os
import stat
import sys
import tempfile

from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["GANIL_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config, gdoc  # noqa: E402
from app.runs import Attempt  # noqa: E402

ID = "a" * 30


class Doc:
    """Paragraphs [style, text]; indexes as Google counts them (from 1, UTF-16)."""

    def __init__(self, *rows):
        self.text = "".join(t + "\n" for _, t in rows)
        self.style = [s for s, _ in rows]
        self.names, self.posts, self.down = {}, 0, None

    def get(self):
        out, at = [{"endIndex": 1, "sectionBreak": {}}], 1
        for style, t in zip(self.style, self.text.split("\n")):
            n = gdoc._len(t) + 1
            out.append({"startIndex": at, "endIndex": at + n, "paragraph": {
                "paragraphStyle": {"namedStyleType": style}, "elements": [{"textRun": {"content": t + "\n"}}]}})
            at += n
        return {"title": "log", "revisionId": "r", "body": {"content": out},
                "namedRanges": {k: {"namedRanges": [{"ranges": [{"startIndex": a, "endIndex": b}]}]} for k, (a, b) in self.names.items()}}

    def call(self, method, url, **kw):
        if self.down:
            raise gdoc.DocError(self.down)
        assert ID in url
        if method == "GET":
            return self.get()
        self.posts += 1
        for req in kw["json"]["requests"]:
            (op, a), = req.items()
            if op == "insertText":
                i = a["location"]["index"]
                raw = self.text.encode("utf-16-le")
                cut = (i - 1) * 2
                para = raw[:cut].decode("utf-16-le").count("\n")
                self.text = (raw[:cut] + a["text"].encode("utf-16-le") + raw[cut:]).decode("utf-16-le")
                self.style[para:para] = [self.style[para]] * a["text"].count("\n")
                n = gdoc._len(a["text"])
                self.names = {k: (s + n if s >= i else s, e + n if e > i else e) for k, (s, e) in self.names.items()}
            elif op == "updateParagraphStyle":
                at = 1
                for k, t in enumerate(self.text.split("\n")[:-1]):
                    end = at + gdoc._len(t) + 1
                    if at < a["range"]["endIndex"] and end > a["range"]["startIndex"]:
                        self.style[k] = a["paragraphStyle"]["namedStyleType"]
                    at = end
            elif op == "createNamedRange":
                self.names[a["name"]] = (a["range"]["startIndex"], a["range"]["endIndex"])
            elif op == "deleteNamedRange":
                del self.names[a["name"]]
        return {}


class Mon:
    def __init__(self):
        self.runs = []

    def attempts(self):
        return self.runs


T = datetime(2026, 12, 29, 13, 32, 19).astimezone()


def go(doc, *more):
    gdoc._call, gdoc._monitor = doc.call, Mon()
    a = Attempt(run=513, started=T.astimezone(timezone.utc), note="beam on 😀 · CoBo[5] x 1 -> 2")
    gdoc._monitor.runs = [a]
    gdoc.run_started(a)
    gdoc.step()
    return a


def test_all():
    key = {"type": "service_account", "client_email": "x@y.iam.gserviceaccount.com", "private_key": "-----BEGIN PRIVATE KEY-----"}
    for bad in ({"on": True}, {"key": {"type": "authorized_user"}}, {"doc": "https://example.com/d/1"}, {"on": "yes"}):
        try:
            gdoc.save(bad)
        except ValueError:
            continue
        raise AssertionError(bad)
    said = gdoc.save({"key": key, "doc": f"https://docs.google.com/document/d/{ID}/edit?tab=t.0", "on": True})
    assert "PRIVATE" not in said and "private_key" not in str(gdoc.view()) and gdoc.view()["email"] == key["client_email"]
    assert stat.S_IMODE((config.DATA_DIR / "google_doc_key.json").stat().st_mode) == 0o600

    # Above the empty "Recent", a new day dated, emoji counted, the heading below stays a heading.
    doc = Doc(("NORMAL_TEXT", "2026.12.28"), ("NORMAL_TEXT", "가 😀 Run 512"), ("HEADING_1", "Recent"), ("NORMAL_TEXT", ""))
    a = go(doc)
    want = "2026.12.28\n가 😀 Run 512\n2026.12.29\nRun 513:  13:32\nbeam on 😀\nCoBo[5] x 1 -> 2\n\nRecent\n\n"
    assert doc.text == want, doc.text
    assert doc.style == ["NORMAL_TEXT"] * 7 + ["HEADING_1", "NORMAL_TEXT"], doc.style
    gdoc.step()
    assert doc.posts == 1                            # going: nothing more

    # People write above and below meanwhile; the end lands in the heading.
    doc.call("POST", ID, json={"requests": [{"insertText": {"location": {"index": 1}, "text": "note\n"}}]})
    a.stopped = a.started + timedelta(seconds=79)
    gdoc.step()
    assert "Run 513:  13:32 – 13:33 (1m 19s), 0 B\nbeam on" in doc.text and doc.text.startswith("note\n2026.12.28"), doc.text
    assert not doc.names and gdoc._load()["waiting"] == []

    # Same day again: no second date. No "Recent": at the end.
    doc = Doc(("NORMAL_TEXT", "2026.12.29"), ("NORMAL_TEXT", "last words"))
    go(doc)
    assert doc.text == "2026.12.29\nlast words\nRun 513:  13:32\nbeam on 😀\nCoBo[5] x 1 -> 2\n\n", repr(doc.text)

    # The answer lost after it was written: not twice. The heading taken out by hand: nothing added.
    now = gdoc._load()
    now["waiting"][0]["wrote"] = False
    gdoc._write(gdoc._book(), now)
    gdoc.step()
    assert doc.text.count("Run 513") == 1
    doc.names.clear()
    gdoc._monitor.runs[0].stopped = T + timedelta(seconds=5)
    posts = doc.posts
    gdoc.step()
    assert doc.posts == posts and gdoc._load()["waiting"] == []

    # Google away: it waits, is said, and is written later.
    doc = Doc(("NORMAL_TEXT", ""))
    doc.down = "Google does not answer"
    go(doc)
    assert gdoc.view()["waiting"] == 1 and "does not answer" in gdoc.view()["error"]
    gdoc.save({"doc": "b" * 30})                     # the link put right: what waits goes there
    assert gdoc._load()["waiting"][0]["doc"] == "b" * 30
    gdoc.save({"doc": ID})
    doc.down = None
    gdoc.step()
    assert gdoc.view()["waiting"] == 0 and gdoc.view()["error"] is None and "Run 513" in doc.text

    # Storage off, or switched off: not written.
    gdoc._write(gdoc._book(), {**gdoc._load(), "waiting": []})
    gdoc.run_started(Attempt(run=514, started=T, storage_off=True))
    gdoc.save({"on": False})
    gdoc.run_started(Attempt(run=515, started=T))
    assert gdoc._load()["waiting"] == []


def test_ending():
    a = Attempt(run=1, started=T, stopped=T + timedelta(hours=2, minutes=5))
    assert gdoc.ending(a) == " – 15:37 (2h 5m), 0 B"


def test_the_key_signs():
    """A real key makes a claim the library accepts (no network)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jose import jwt
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    pub = k.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    assert jwt.decode(jwt.encode({"a": 1}, pem, algorithm="RS256"), pub, algorithms=["RS256"]) == {"a": 1}


def test_only_who_controls_sees_which_document():
    from starlette.testclient import TestClient
    from app import access, main, rcc
    gdoc.save({"doc": ID})
    rcc.record("boss", "google-doc", False, f"doc={ID}, key of x@y.iam.gserviceaccount.com")
    kept = access.UNDER_PORTAL, access._identity, access.who
    access.UNDER_PORTAL, access._identity = True, lambda *_: {"authenticated": True, "name": "eve"}
    c = TestClient(main.app)          # no lifespan: nothing is watched
    try:
        access.who = lambda _: {"name": "eve", "control": False}
        assert c.get("/api/google-doc").status_code == 403
        seen = c.get("/api/audit").text
        assert "google-doc" in seen and ID not in seen and "gserviceaccount" not in seen, seen
        access.who = lambda _: {"name": "boss", "control": True}
        assert c.get("/api/google-doc").json()["doc"] == ID and ID in c.get("/api/audit").text
    finally:
        access.UNDER_PORTAL, access._identity, access.who = kept


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("gdoc: ok")
