"""configurefiles/ paths: always inside the folder.

    python tests/test_config_files.py
"""

import os
import tempfile

os.environ["GANIL_DATA_DIR"] = tempfile.mkdtemp()
from app import rcc  # noqa: E402


def test_paths():
    rcc.watch.last = lambda: {"config_file": "/home/c/ganacq_manip/run0826a/configurefiles/tebat/x.rcc.xml"}
    base = rcc._config_base()
    assert base == "/home/c/ganacq_manip/run0826a/configurefiles"
    assert rcc._config_path(base, "configure/configure-A.xcfg") == base + "/configure/configure-A.xcfg"
    assert rcc._config_path(base, "/tebat/x.rcc.xml") == base + "/tebat/x.rcc.xml"   # a leading / stays inside
    for bad in ("../x", "configure/../../x", "", "."):
        try:
            rcc._config_path(base, bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad!r}")


if __name__ == "__main__":
    test_paths()
    print("ok")
