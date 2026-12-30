"""Settings a controller changes from the page, kept in ``DATA_DIR/settings.json``.

Kept per experiment: each acquisition folder remembers its own run-control
address and polling, so picking an experiment brings its settings back. The
file is ``{"acq_root": <the one in use>, "experiments": {<acq_root>: {...}}}``.

The environment (the portal manifest's ``start.env``) gives the first values;
what is saved here wins over it, and is applied at once -- no restart. The one
that changes most is the experiment: its name is part of the acquisition path
(``…/experiments/run0826a/acquisition``), so a new experiment used to mean a
manifest edit. Now it is a pick from the folders that look like one.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path

from . import config

log = logging.getLogger("ganil.settings")

#: The first values, from the environment, before anything was saved.
DEFAULTS = {
    "acq_root": str(config.ACQ_ROOT),
    "rcc_host": config.RCC_HOST,
    "rcc_port": config.RCC_PORT,
    "rcc_poll": config.RCC_POLL,
    "config_dir": config.CONFIG_DIR,
    "nas_dir": config.NAS_DIR,
}

#: Where the experiments sit side by side: two levels above the acquisition
#: tree (…/experiments/<name>/acquisition), unless the environment says.
EXPERIMENTS_DIR = Path(os.environ.get("GANIL_EXPERIMENTS_DIR", config.ACQ_ROOT.parent.parent))


def _file() -> Path:
    return config.DATA_DIR / "settings.json"


def current() -> dict:
    return {
        "acq_root": str(config.ACQ_ROOT),
        "rcc_host": config.RCC_HOST,
        "rcc_port": config.RCC_PORT,
        "rcc_poll": config.RCC_POLL,
        "config_dir": config.CONFIG_DIR,
        "nas_dir": config.NAS_DIR,
    }


def experiments() -> list[dict]:
    """Every folder under EXPERIMENTS_DIR with an `acquisition/log` in it."""
    try:
        folders = sorted(p for p in EXPERIMENTS_DIR.iterdir() if (p / "acquisition" / "log").is_dir())
    except OSError:
        return []
    return [{"name": p.name, "acq_root": str((p / "acquisition").resolve())} for p in folders]


#: Folders too wide to read configuration files from, or to show in the file window.
#: (/var is not here: temporary and data folders live under it; /var itself is too near the top anyway.)
SYSTEM = ("/etc", "/usr", "/bin", "/sbin", "/lib", "/proc", "/sys", "/dev", "/boot", "/root",
          "/System", "/Library", "/Applications", "/private/etc")


def too_broad(folder: str) -> str | None:
    """Why a folder is too wide for this service to read from (None: it is not):
    the top of the disk or one step below it, a home folder or above, a system folder."""
    p = Path(folder).expanduser().resolve()
    home = Path.home().resolve()
    if len(p.parts) < 3:
        return f"{p} is too near the top of the disk"
    if p == home or p in home.parents:
        return f"{p} is a home folder (or above one)"
    if any(str(p) == s or str(p).startswith(s + "/") for s in SYSTEM):
        return f"{p} is a system folder"
    return None


def holds_xcfg(folder: str) -> bool:
    """A configurefiles/ folder: an .xcfg in it, or in its describe/ / configure/ / prepare/."""
    p = Path(folder)
    return any(any(d.glob("*.xcfg")) for d in (p, p / "describe", p / "configure", p / "prepare") if d.is_dir())


def validate(values: dict) -> dict:
    """The values cleaned, or ValueError naming what is wrong."""
    out = {**current(), **{k: v for k, v in values.items() if k in DEFAULTS}}
    root = Path(str(out["acq_root"])).expanduser().resolve()
    # Checked only when changed: a machine without the DAQ (a Mac) can still
    # save its other settings.
    if str(root) != str(config.ACQ_ROOT) and not (root / "log").is_dir():
        raise ValueError(f"{root} has no log/ folder: not an acquisition tree")
    out["acq_root"] = str(root)
    out["rcc_host"] = str(out["rcc_host"]).strip()
    if not out["rcc_host"]:
        raise ValueError("the run control's host is empty")
    port, poll = int(out["rcc_port"]), float(out["rcc_poll"])
    if not 1 <= port <= 65535:
        raise ValueError(f"port {port} is out of range")
    if not 1 <= poll <= 60:
        raise ValueError("ask the run control every 1 to 60 seconds")
    out["rcc_port"], out["rcc_poll"] = port, poll
    folder = str(out.get("config_dir") or "").strip()
    if folder:
        folder = str(Path(folder).expanduser().resolve())
        if not Path(folder).is_dir():
            raise ValueError(f"{folder} is not a folder on this machine")
        why = too_broad(folder)
        if why:
            raise ValueError(f"configuration folder: {why}; pick the configurefiles/ folder itself")
        if not holds_xcfg(folder):
            raise ValueError(f"configuration folder: {folder} holds no .xcfg file (nor its describe/, configure/)")
    out["config_dir"] = folder
    out["nas_dir"] = nas_folder(out.get("nas_dir"))
    return out


def nas_folder(value: object) -> str:
    """The NAS folder cleaned, judged by its name only: a NAS that is away would hang whoever looks at it."""
    text = str(value or "").strip()
    if not text:
        return ""
    folder = os.path.normpath(text)
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", folder) or folder.startswith("//"):
        raise ValueError(f"NAS folder: {text!r} is not an absolute path (letters, digits, _ . - /)")
    if len(Path(folder).parts) < 3 or any(folder == s or folder.startswith(s + "/") for s in SYSTEM):
        raise ValueError(f"NAS folder: {folder} is too near the top of the disk, or a system folder")
    return folder


#: The aws_shell wrapper (tools/aws_shell) that keeps the NARVAL_AWS_SHELL
#: window in acquisition/log/aws_shell.log (logs.py, tab "AWS shell").
AWS_WRAPPER = Path(__file__).resolve().parents[2] / "tools" / "aws_shell"
AWS_MARK = b"ganil_daq_monitoring: aws_shell wrapper"


def install_aws_wrapper(root: Path) -> str:
    """Put the wrapper in the experiment folder (the acquisition tree's parent),
    where acq_start.pl's xterm finds it first. Never over a file that is not
    ours; ours is brought up to date. Says what it did."""
    folder = root.parent
    target = folder / "aws_shell"
    try:
        if not (root / "log").is_dir():
            return f"{folder}: no acquisition/log here, not an experiment folder"
        new = AWS_WRAPPER.read_bytes()
        if target.exists():
            old = target.read_bytes()
            if old == new:
                return f"{target}: in place"
            if AWS_MARK not in old:
                return f"{target}: another file of that name is there; left alone"
        target.write_bytes(new)
        target.chmod(0o755)
        log.info("aws_shell wrapper put in %s", target)
        return f"{target}: put in (the AWS shell window is logged from the next DAQ start)"
    except OSError as err:
        log.warning("aws_shell wrapper not put in %s: %s", target, err)
        return f"{target}: {err}"


def apply(values: dict) -> None:
    root = Path(values["acq_root"])
    install_aws_wrapper(root)
    config.ACQ_ROOT = root
    config.LOG_DIR = root / "log"
    config.RUN_DIR = root / "run"
    config.MERGED_DIR = config.RUN_DIR / "merged"
    config.RCC_GUI_LOG = config.LOG_DIR / "rcc_gui.txt"
    config.RCC_LOG = config.LOG_DIR / "rcc.txt"
    config.RCC_HOST = values["rcc_host"]
    config.RCC_PORT = int(values["rcc_port"])
    config.RCC_POLL = float(values["rcc_poll"])
    config.CONFIG_DIR = values.get("config_dir", "") or ""
    config.NAS_DIR = values.get("nas_dir", "") or ""


#: What each experiment remembers (everything but the folder itself).
PER_EXPERIMENT = ("rcc_host", "rcc_port", "rcc_poll", "config_dir", "nas_dir")


def _read() -> dict:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"acq_root": None, "experiments": {}}
    if "experiments" not in data:            # the first, flat format: one experiment
        root = data.get("acq_root")
        data = {"acq_root": root, "experiments": {root: {k: data[k] for k in PER_EXPERIMENT if k in data}} if root else {}}
    return data


def saved() -> dict:
    """Every experiment's remembered settings, by acquisition folder."""
    return _read()["experiments"]


def load() -> None:
    """At start-up: the experiment in use, with its own settings, over the environment's values."""
    data = _read()
    if not data["acq_root"]:
        install_aws_wrapper(config.ACQ_ROOT)          # the environment's experiment
        return
    try:
        apply(validate({**DEFAULTS, **data["experiments"].get(data["acq_root"], {}), "acq_root": data["acq_root"]}))
        log.info("settings from %s: %s", _file(), current())
    except (ValueError, TypeError) as err:
        log.warning("ignoring %s: %s", _file(), err)


#: What a run depends on: not changed under a run going or a timer waiting.
RUN_BOUND = ("acq_root", "rcc_host", "rcc_port", "nas_dir")


def guard(values: dict, running: bool, timed: bool) -> None:
    """PermissionError when `values` would move the experiment or the run control
    while a run goes or a timer waits (the timer would then stop -- or keep
    watching -- the wrong one)."""
    if not (running or timed):
        return
    now = current()
    changing = []
    for k in RUN_BOUND:
        if k not in values:
            continue
        new, old = values[k], now[k]
        if k == "acq_root":
            new, old = str(Path(str(new)).expanduser().resolve()), str(Path(str(old)).resolve())
        elif k == "rcc_port":
            try:
                new = int(new)
            except (TypeError, ValueError):
                continue                             # validate() says what is wrong with it
        else:
            new = str(new).strip()
        if new != old:
            changing.append(k)
    if changing:
        why = "a run is going" if running else "a timed run is set"
        raise PermissionError(f"{', '.join(changing)}: not changed while {why} (Stop it, or cancel the timer, first)")


def save(values: dict) -> tuple[dict, list[str]]:
    """Validate, remember under its experiment, apply. Returns the values and the names that changed."""
    before = current()
    after = validate(values)
    data = _read()
    data["acq_root"] = after["acq_root"]
    data["experiments"][after["acq_root"]] = {k: after[k] for k in PER_EXPERIMENT}
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    _file().write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    apply(after)
    return after, [k for k in after if after[k] != before[k]]
