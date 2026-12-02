"""The aws_shell wrapper put in the experiment folder (settings.install_aws_wrapper).

    python tests/test_aws_wrapper.py
"""

import tempfile
from pathlib import Path

from app import settings


def test_install():
    exp = Path(tempfile.mkdtemp()) / "run0826a"
    root = exp / "acquisition"
    assert "not an experiment" in settings.install_aws_wrapper(root)       # no acquisition/log: nothing
    (root / "log").mkdir(parents=True)
    assert "put in" in settings.install_aws_wrapper(root)
    target = exp / "aws_shell"
    assert target.read_bytes() == settings.AWS_WRAPPER.read_bytes() and target.stat().st_mode & 0o111
    assert "in place" in settings.install_aws_wrapper(root)
    target.write_bytes(target.read_bytes() + b"# older\n")                    # ours, older: brought up to date
    assert "put in" in settings.install_aws_wrapper(root)
    target.write_text("#!/bin/sh\nsomeone else's\n")                         # not ours: left alone
    assert "left alone" in settings.install_aws_wrapper(root)
    assert "someone else" in target.read_text()


if __name__ == "__main__":
    test_install()
    print("ok")
