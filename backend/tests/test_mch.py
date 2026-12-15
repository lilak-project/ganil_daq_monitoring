"""CoBo reboot through the MCH (app/mch.py), against a fake MCH.

    python tests/test_mch.py

The fake answers /get_params.cgi with pages in the real MCH's format (list_sdr
and get_fru_state as read from the VadaTech MCH at atomx) and keeps each FRU's
M-state: deactivate takes it to M1, activate to M4. Nothing real is reached.
"""

import os
import tempfile
import threading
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


class Mch(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
        cmd = q.get("command")
        if cmd == "list_sdr":
            body = SDR
        else:
            fru = int(q["param_f"])
            if cmd in ("deactivate", "activate"):
                SENT.append({"cmd": cmd, "fru": fru, "addr": q["param_a"]})
                if not (cmd == "deactivate" and fru in STICK):
                    STATES[fru] = "M1" if cmd == "deactivate" else "M4"
            st = STATES.get(fru, "M0")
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
    v = mch.view()
    assert [(b["slot"], b["fru"], b["name"], b["state"], b["checked"]) for b in v["boards"]] == [
        (2, 6, "AMC02", "M1", True), (4, 8, "CoBo[0]", "M4", True), (7, 11, "AMC07", "M4", True)], v
    refused(mch.reboot, 4, "t", True, why="not broken up")
    refused(mch.reboot, 5, "t", False, why="no CM044 in slot 5")
    refused(mch.reboot, 31, "t", False, why="no CM044")              # the MUTANT is not a CoBo
    r = mch.reboot(4, "t", False)
    assert r["ok"] and r["states"][4] == "M4", r
    assert SENT == [{"cmd": "deactivate", "fru": 8, "addr": "0x82"}, {"cmd": "activate", "fru": 8, "addr": "0x82"}]
    r = mch.reboot(2, "t", False)                                     # an inactive board: off (already), on
    assert r["ok"] and STATES[6] == "M4"
    mch.OFF_WAIT = 0.3
    STICK.add(11)
    SENT.clear()
    r = mch.reboot(7, "t", False)                                     # never reached M1: not switched on
    assert not r["ok"] and [s["cmd"] for s in SENT] == ["deactivate"], (r, SENT)
    STICK.clear()
    SENT.clear()
    refused(mch.reboot_all, "t", True, why="not broken up")
    r = mch.reboot_all("t", False)                                    # all off first, then all on
    assert r["ok"] and [s["cmd"] for s in SENT] == ["deactivate"] * 3 + ["activate"] * 3, SENT
    assert all(STATES[f] == "M4" for f in (6, 8, 11))
    SENT.clear()
    refused(mch.switch, 4, False, "t", True, why="not broken up")    # no Deactivate during a run
    r = mch.switch(4, False, "t", False)
    assert r["ok"] and STATES[8] == "M1" and SENT == [{"cmd": "deactivate", "fru": 8, "addr": "0x82"}], (r, SENT)
    r = mch.switch(None, True, "t", True)                             # Activate is allowed during a run
    assert r["ok"] and [x["cmd"] for x in SENT[1:]] == ["activate"] * 3 and STATES[8] == "M4"
    refused(mch.switch, 5, True, "t", False, why="slot 5")
    lines = [a for a in rcc.audit(50) if "cobo-reboot" in a.get("command", "")]
    assert len(lines) == 6 and [a["ok"] for a in lines].count(True) == 3, lines


if __name__ == "__main__":
    test_mch()
    print("ok")
