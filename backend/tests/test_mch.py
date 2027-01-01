"""CoBo reboot through the MCH (app/mch.py), against a fake MCH.

    python tests/test_mch.py

The fake answers /get_params.cgi with pages in the real MCH's format (list_sdr
and get_fru_state as read from the VadaTech MCH at atomx) and keeps each FRU's
M-state: deactivate takes it to M1, activate to M4. Nothing real is reached.
"""

import os
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

os.environ.update(GANIL_DATA_DIR=tempfile.mkdtemp(), GANIL_MCH_STEP="0.05", GANIL_MCH_NAMES="4=CoBo[0]")

SDR = """<html><body><H1>List SDRs Results</H1><div id="container1"><pre>
<hr>
Record  Owner Address   Entity ID/      Type              Name
0\t(0x20, LUN 00)\t(0xf0,0x01)     MCDL\t    UTCA SHELF
7\t(0x82, LUN 00)\t(0xc2,0x61)     FRUDL\t    UTCA MCH
8\t(0x82, LUN 00)\t(0xc1,0x64)     FRUDL\t    CM044
9\t(0x82, LUN 00)\t(0xc1,0x67)     FRUDL\t    CM044
12\t(0x82, LUN 00)\t(0xc1,0x7f)     FRUDL\t    MUTANT 1G
18\t(0x82, LUN 00)\t(0xc1,0x62)     FRUDL\t    CM044
41\t(0x82, LUN 00)\t(0xc1,0x64)     CS\t    AMC04 HS
</pre></div></body></html>"""

WORDS = {"M1": "Inactive", "M4": "Active"}
STATES = {6: "M1", 8: "M4", 11: "M4"}
SENT: list[dict] = []
STICK = set()          # FRUs that ignore deactivate
FAIL = set()           # FRUs whose state the MCH stops answering once they are off
LOSE = {"every": 0, "n": 0}   # every: the MCH has no session for this many of each every+1 requests
CUT = set()            # what the MCH answers cut short (http.client.IncompleteRead): "sdr", or a FRU once off


class Daq:
    """Stands in for rcc.watch: its state is read afresh, under its command lock."""

    def __init__(self, why):
        self.why, self.lock, self.asked = why, threading.Lock(), 0

    def not_broken_up(self):
        assert self.lock.locked(), "the state must be read under the command lock"
        self.asked += 1
        return self.why


RUN, IDLE = Daq("the DAQ is RUNNING"), Daq(None)


class Mch(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _cut(self):
        """An answer that promises more than it sends: urllib raises IncompleteRead, not an OSError."""
        self.send_response(200)
        self.send_header("Content-Length", "5000")
        self.end_headers()
        self.wfile.write(b"<html><pre>half")

    def do_GET(self):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
        cmd = q.get("command")
        LOSE["n"] += 1
        if LOSE["every"] and LOSE["n"] % (LOSE["every"] + 1):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<html><pre>Unable to connect to server: RMCP+ session undefined error</pre></html>")
            return
        if cmd == "list_sdr":
            body = SDR
            if "sdr" in CUT:
                return self._cut()
        else:
            fru = int(q["param_f"])
            if cmd in ("deactivate", "activate"):
                SENT.append({"cmd": cmd, "fru": fru, "addr": q["param_a"]})
                if not (cmd == "deactivate" and fru in STICK):
                    STATES[fru] = "M1" if cmd == "deactivate" else "M4"
            st = STATES.get(fru, "M0")
            if fru in CUT and st == "M1" and cmd == "get_fru_state":
                return self._cut()
            if fru in FAIL and st == "M1":
                self.send_response(500)
                self.end_headers()
                return
            body = (f"<html><pre><hr>\n({q['param_a']}, FRU# {fru:02d})\n\tDevice Name      : \"CM044\"\n"
                    f"\tDevice Entity ID/Instance (0xc1, 0x{0x60 + fru - 4:02x})\n"
                    f"\tFRU State        : {st} ({WORDS.get(st, 'x')}) Previously at M3 (Activation in Progress)\n</pre></html>")
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body.encode("latin-1"))


server = HTTPServer(("127.0.0.1", 0), Mch)
threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ["GANIL_MCH_URL"] = f"http://127.0.0.1:{server.server_address[1]}"

from app import mch, rcc  # noqa: E402  (after the environment above)


def refused(fn, *a, why):
    before = len(SENT)
    try:
        fn(*a)
    except mch.MchError as err:
        assert why in str(err), err
    else:
        raise AssertionError("not refused")
    assert len(SENT) == before, "a refused reboot reached the MCH"


def test_mch():
    global SDR
    full = SDR
    try:
        SDR = "UTCA SHELF"
        assert "lists no CM044" in mch._read()["error"]
    finally:
        SDR = full
    # An empty inventory during startup must not hide newly discovered boards for five minutes.
    v = mch.view()
    assert [(b["slot"], b["fru"], b["name"], b["state"], b["checked"]) for b in v["boards"]] == [
        (2, 6, "AMC02", "M1", True), (4, 8, "CoBo[0]", "M4", True), (7, 11, "AMC07", "M4", True)], v
    refused(mch.reboot, [4], "t", RUN, why="Stop and ECC breakup first")
    refused(mch.reboot, [5], "t", IDLE, why="no CM044 in slot 5")
    refused(mch.reboot, [31], "t", IDLE, why="no CM044")              # the MUTANT is not a CoBo
    r = mch.reboot([4], "t", IDLE)
    assert r["ok"] and r["states"][4] == "M4", r
    assert SENT == [{"cmd": "deactivate", "fru": 8, "addr": "0x82"}, {"cmd": "activate", "fru": 8, "addr": "0x82"}]
    r = mch.reboot([2], "t", IDLE)                                     # an inactive board: off (already), on
    assert r["ok"] and STATES[6] == "M4"
    mch.OFF_WAIT = 0.3
    STICK.add(11)
    SENT.clear()
    r = mch.reboot([7], "t", IDLE)                                     # never reached M1: not switched on
    assert not r["ok"] and [s["cmd"] for s in SENT] == ["deactivate"], (r, SENT)
    STICK.clear()
    SENT.clear()
    refused(mch.reboot_all, "t", RUN, why="Stop and ECC breakup first")
    r = mch.reboot_all("t", IDLE)                                    # all off first, then all on
    assert r["ok"] and [s["cmd"] for s in SENT] == ["deactivate"] * 3 + ["activate"] * 3, SENT
    assert all(STATES[f] == "M4" for f in (6, 8, 11))
    SENT.clear()
    refused(mch.reboot, [4, 5], "t", IDLE, why="in slot 5; nothing sent")    # one not listed: none is touched
    r = mch.reboot([7, 4, 4], "t", IDLE)                             # two picked: both off, both on, the third untouched
    assert r["ok"] and [(x["cmd"], x["fru"]) for x in SENT] == [
        ("deactivate", 8), ("deactivate", 11), ("activate", 8), ("activate", 11)], SENT
    SENT.clear()
    refused(mch.switch, 4, False, "t", RUN, why="Stop and ECC breakup first")    # no Deactivate during a run
    r = mch.switch(4, False, "t", IDLE)
    assert r["ok"] and STATES[8] == "M1" and SENT == [{"cmd": "deactivate", "fru": 8, "addr": "0x82"}], (r, SENT)
    r = mch.switch(None, True, "t", RUN)                             # Activate is allowed during a run
    assert r["ok"] and [x["cmd"] for x in SENT[1:]] == ["activate"] * 3 and STATES[8] == "M4"
    refused(mch.switch, 5, True, "t", IDLE, why="slot 5")
    assert RUN.asked == 3 and IDLE.asked > 0                         # read afresh each time (On asks nothing)

    # While a CoBo command goes, the run control takes nothing but Stop.
    mch._take("t", "x", IDLE, True)
    try:
        g = rcc.gates({"reachable": False, "error": "down"})
        assert "CoBo" in g["init"] and "CoBo" in g["start"] and g["stop"] == "down", g
        refused(mch.reboot, [4], "t", IDLE, why="Another CoBo command")
    finally:
        mch._release()
    assert "CoBo" not in rcc.gates({"reachable": False, "error": "down"})["init"]

    # The MCH has no session now and then (seen at atomx): asked again, no board left off or taken for another.
    LOSE.update(every=2, n=0)
    SENT.clear()
    r = mch.reboot([2, 4, 7], "lossy", IDLE)
    assert r["ok"] and [x["cmd"] for x in SENT] == ["deactivate"] * 3 + ["activate"] * 3, (r, SENT)
    LOSE.update(every=10**6, n=0)                                    # never a session: refused, and said so
    refused(mch.reboot, [4], "lossy", IDLE, why="could not open its session")
    assert mch._state("0x82", 8)[0] == "?" and not mch.busy()
    n = LOSE["n"]                                                    # a failed reading asks about one board, then rests
    mch.REFRESH, mch.REST = 0.1, 1.5
    mch._forget()
    assert "not about its boards" in mch.view()["error"] and LOSE["n"] - n == 1, LOSE["n"] - n
    time.sleep(1)
    assert mch.view()["error"] and LOSE["n"] - n == 1
    # A cold list_sdr failure is also one request, even with concurrent tabs.
    from concurrent.futures import ThreadPoolExecutor
    mch._found = (0.0, [])
    mch._forget()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: mch.view(), range(4)))
    assert all("session unavailable" in v["error"] for v in results)
    assert LOSE["n"] - n == 2
    LOSE.update(every=0)
    time.sleep(1.8)
    assert len(mch.view()["boards"]) == 3 and not mch.view()["error"]    # and comes back by itself
    mch.REFRESH, mch.REST = 30, 60
    LOSE.update(every=0)

    # The MCH fails half way: every board sent deactivate is sent activate again, and the audit names them.
    FAIL.add(8)
    SENT.clear()
    try:
        mch.reboot_all("t", IDLE)
    except mch.MchError as err:
        # CoBo[0]'s answer fails: AMC07 is not touched, the two sent deactivate are sent activate
        assert "deactivate was sent to AMC02, CoBo[0]; activate sent again to AMC02, CoBo[0]" in str(err), err
    else:
        raise AssertionError("no error")
    assert [(x["cmd"], x["fru"]) for x in SENT] == [("deactivate", 6), ("deactivate", 8), ("activate", 6), ("activate", 8)], SENT
    assert not mch.busy()
    FAIL.clear()

    # A cut-off answer (not an OSError): the lock is let go, and a board off is switched on and named.
    CUT.add("sdr")
    mch._found = (0.0, [])
    refused(mch.reboot, [4], "t", IDLE, why="did not answer")
    assert not mch.busy(), "the CoBo lock leaked: Init and Start would stay refused"
    CUT.clear()
    CUT.add(8)
    SENT.clear()
    try:
        mch.reboot([4], "t", IDLE)
    except mch.MchError as err:
        assert "IncompleteRead" in str(err) and "activate sent again to CoBo[0]" in str(err), err
    else:
        raise AssertionError("no error")
    assert [x["cmd"] for x in SENT] == ["deactivate", "activate"] and STATES[8] == "M4" and not mch.busy(), SENT
    CUT.clear()
    cut = [a for a in rcc.audit(50) if "IncompleteRead" in a["reply"] and "activate sent again" in a["reply"]]
    assert len(cut) == 1, cut
    lines = [a for a in rcc.audit(50) if "cobo-reboot" in a.get("command", "") and a["who"] != "lossy"]
    rescued = [a for a in lines if "activate sent again to AMC02, CoBo[0]" in a["reply"]]
    assert len(rescued) == 1 and not rescued[0]["ok"], lines
    lines = [a for a in lines if a not in rescued and a not in cut]
    assert len(lines) == 7 and [a["ok"] for a in lines].count(True) == 4, lines


def test_names_file_not_an_object():
    """cobo_names.json that is broken or not an object is read as empty; a name typed then is kept."""
    path = mch._names_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    for text in ("[1]", "5", "null", "{bad", '{"x": "a", "7": 5, "2": ["a"]}'):
        path.write_text(text)
        assert mch._names() == {4: "CoBo[0]"}, text
        assert mch.view()["boards"], text
    path.write_text("[1]")
    mch.rename(7, "CoBo[5]", "t")
    assert mch._names() == {4: "CoBo[0]", 7: "CoBo[5]"}
    path.unlink()


def test_bad_input():
    """A body the page would never send is refused before the MCH: no "on" is not Off, "false" is not On."""
    import warnings
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient
    from app import main
    c = TestClient(main.app)
    before = len(SENT)
    for body in ({"slot": 4}, {"slot": 4, "on": "false"}, {"slot": 4, "on": 0}, {"slot": True, "on": True},
                 {"slot": "4", "on": False}, {"on": False}, {"on": False, "all": "yes"}):
        r = c.post("api/mch/switch", json=body)
        assert r.status_code == 400, (body, r.status_code, r.text)
    for body in ({}, {"slot": True}, {"slot": "4"}, {"slots": []}, {"slots": [4, "7"]}, {"slots": 4}):
        assert c.post("api/mch/reboot", json=body).status_code == 400, body
    assert len(SENT) == before
    assert c.post("api/mch/switch", json={"slot": 4, "on": True}).status_code == 200   # the page's own body still goes
    # a name typed on the tab: shown, kept, and empty goes back to the default; nothing reaches the MCH
    before = len(SENT)
    got = c.post("api/mch/name", json={"slot": 7, "name": "  CoBo[5] "}).json()
    assert [b["name"] for b in got["boards"] if b["slot"] == 7] == ["CoBo[5]"], got
    assert next(b["name"] for b in mch.boards(fresh=True) if b["slot"] == 7) == "CoBo[5]"
    got = c.post("api/mch/name", json={"slot": 7, "name": ""}).json()
    assert [b["name"] for b in got["boards"] if b["slot"] == 7] == ["AMC07"], got
    assert c.post("api/mch/name", json={"slot": "7", "name": "x"}).status_code == 400
    assert len(SENT) == before


if __name__ == "__main__":
    test_mch()
    test_names_file_not_an_object()
    test_bad_input()
    print("ok")
