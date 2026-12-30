#!/usr/bin/env python3
"""A whole pretend DAQ for a machine without one: fake_rcc.py's run control, plus
the files a real one leaves, so every tab of the page has something to show.

    python3 tools/dummy_daq.py <experiment folder> [port] [configurefiles folder]

Makes <experiment folder>/acquisition/{log,run} and <experiment>.rcc.xml, then
answers SOAP on 127.0.0.1:<port> (default 16914). Start writes what the run
control writes (rcc.txt, rclog.xml) and a data file that grows 1 MB/s; Stop
closes it. Point the page at it in Settings: experiment = that acquisition
folder, RCC = 127.0.0.1:<port>. Touches nothing outside its folder.
"""

from __future__ import annotations

import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_rcc  # noqa: E402

RATE = 1_000_000            # bytes a second into the open data file
CAP = 200_000_000           # ...until it is this big: a forgotten run must not fill the disk
real_answer = fake_rcc.answer
open_file: list[Path] = []  # the data file being written, if a run is going


def setup(exp: Path, configs: Path | None) -> None:
    acq = exp / "acquisition"
    (acq / "log").mkdir(parents=True, exist_ok=True)
    (acq / "run").mkdir(exist_ok=True)
    (acq / "log" / "rcc_gui.txt").touch()   # the page reads run boundaries from it; a run started over SOAP leaves it empty
    pick = lambda kind: next((p.stem[len(kind) + 1:] for p in sorted(configs.glob(f"{kind}-*.xcfg"))), kind) if configs else kind
    ids = {k: pick(k) for k in ("describe", "prepare", "configure")}
    fake_rcc.STATE["ecc_ids"] = ids
    sub = "".join(f'[SubConfigId type="{k}"]{v}[/SubConfigId]' for k, v in ids.items())
    (exp / f"{exp.name}.rcc.xml").write_text(
        f'<configuration xmlns="file:///{exp.name}.rcc.xml"><format version="1"/>\n'
        f"<eccore name=\"ECC\" hostname=\"127.0.0.1\" configid='[ConfigId]{sub}[/ConfigId]'>"
        '<parameter name="bytes_in" value="0"/></eccore>\n'
        '<narval name="NARVAL"><actor name="CoBo[0]" hostname="127.0.0.1"><parameter name="port" value="46005"/></actor>'
        '<storage name="Storage[0]"/><storage name="Storage[1]"/></narval>\n'
        '<link name="link_0" source="ECC" destination="CoBo[0]"/><link name="link_1" source="CoBo[0]" destination="Storage[0]"/>'
        "</configuration>\n", encoding="utf-8")


def say(acq: Path, who: str, text: str) -> None:
    """One line in rcc.txt (or rcc_gui.txt) and one event in rclog.xml, on the DAQ's clock (UTC)."""
    now = datetime.now(timezone.utc)
    name = "rcc_gui.txt" if who == "rcc_gui" else "rcc.txt"
    with (acq / "log" / name).open("a", encoding="utf-8") as f:
        f.write(f"({now:%H:%M:%S - %d/%m/%y}) INFO - {who} - {text}\n")
    with (acq / "log" / "rclog.xml").open("a", encoding="utf-8") as f:
        f.write(f'<log4j:event logger="{who}" timestamp="{int(now.timestamp() * 1000)}" level="INFO" thread="main">\n'
                f"<log4j:message><![CDATA[{text}]]></log4j:message>\n</log4j:event>\n")


def grow() -> None:
    while True:
        time.sleep(1)
        for path in list(open_file):
            if path.stat().st_size >= CAP:
                continue
            with path.open("ab") as f:
                f.write(b"\0" * RATE)


def answer(acq: Path, exp: str, op: str, args: dict[str, str]) -> tuple[str, str]:
    ok = "<ns:Error>0</ns:Error><ns:ErrorMessage></ns:ErrorMessage>"
    state = fake_rcc.STATE
    if op == "rccGetExperimentName":
        return "rccResponseString", f"{ok}<ns:value>{exp}</ns:value>"
    if op == "rccGetExperimentCfgFile":
        return "rccResponseString", f"{ok}<ns:value>/dummy/{exp}/{exp}.rcc.xml</ns:value>"
    if op in ("rccGetECCoreConfigID", "rccECCoreGetConfigIDs"):
        one = "<ConfigId>" + "".join(f'<SubConfigId type="{k}">{v}</SubConfigId>' for k, v in state["ecc_ids"].items()) + "</ConfigId>"
        text = one if op == "rccGetECCoreConfigID" else f"<ConfigIdSet>{one}</ConfigIdSet>"
        return "rccResponseString", f"{ok}<ns:value>{escape(text)}</ns:value>"
    before = state["sm"]
    out = real_answer(op, args)
    if "<ns:Error>0" not in out[1]:
        return out
    storing = any(state["storage"].values())
    if op == "rccStart":
        say(acq, "rcc", "received START")
        if storing:
            say(acq, "rcc", f"starting storage of run #{state['run']}")
            path = Path(state["actor_path"].get("Storage[0]") or state["path"]["Storage[0]"]) / f"run_{state['run']:04d}.dat.{datetime.now(timezone.utc):%d-%m-%y_%Hh%Mm%Ss}"
            path.touch()
            open_file.append(path)
    elif op == "rccStop" and before in (3, 4):
        say(acq, "rcc", "received STOP")
        if open_file:
            path = open_file.pop()
            say(acq, "rcc", f"stopped storage actor whose storage mode was on, run #{int(path.name[4:8])}, file name {path.name}")
        else:
            say(acq, "rcc", "stopped storage actor whose storage mode was off")
    elif op in ("rccInit", "rccExit", "rccStorageOn", "rccStorageOff"):
        say(acq, "rcc", f"received {op[3:].upper()} {args.get('name', '')}".strip())
    return out


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    exp = Path(sys.argv[1]).expanduser().resolve()
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 16914
    configs = Path(sys.argv[3]).expanduser().resolve() if len(sys.argv) > 3 else None
    setup(exp, configs)
    acq = exp / "acquisition"
    # The run counter goes on from the files already there.
    runs = [int(p.name[4:8]) for p in (acq / "run").rglob("run_[0-9][0-9][0-9][0-9].dat.*")]
    fake_rcc.STATE["run"] = max(runs, default=0) + 1
    for name, folder in (("Storage[0]", "cobo0"), ("Storage[1]", "mutant")):
        (acq / "run" / folder).mkdir(exist_ok=True)
        fake_rcc.STATE["path"][name] = str(acq / "run" / folder)
    fake_rcc.answer = lambda op, args: answer(acq, exp.name, op, args)
    threading.Thread(target=grow, daemon=True).start()
    # The eleven components the page looks for by command line: sleepers that carry the names,
    # gone when this is (they watch its pid).
    import os
    import subprocess
    names = ("RunControlServer IHMRC.jar RCLOG getEccSoapServer sub_system_coordinator gnarval_cobo_catcher "
             "gnarval_mfm_storer narval_naming_service po_cos_naming central_log aws_shell").split()
    for n in names:
        subprocess.Popen([sys.executable, "-c", f"import os,time\nwhile os.getppid()=={os.getpid()}: time.sleep(2)", f"dummy-{n}"])
    say(acq, "rcc", f"dummy DAQ up, next run #{fake_rcc.STATE['run']}")
    print(f"dummy DAQ: {acq} · RCC on 127.0.0.1:{port}")
    fake_rcc.serve(port).serve_forever()
