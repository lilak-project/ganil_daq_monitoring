"""No POST under /api/rcc/ but the run-control command itself: POST /api/rcc/{verb}
comes first and takes any such path as a command ("not a command: ecc-edit").

    python tests/test_routes.py
"""

import os

os.environ["GANIL_SCOPE_URL"] = "http://scope.test:81/"

from app import config  # noqa: E402
from app.main import app  # noqa: E402


def test_no_post_shadowed():
    posts = [r.path for r in app.routes if "POST" in getattr(r, "methods", set())]
    shadowed = [p for p in posts if p.startswith("/api/rcc/") and p != "/api/rcc/{verb}"]
    assert not shadowed, shadowed


def test_scope_url():
    """The page hears where the oscilloscope is from /api/me; none set or not a web address: no tab."""
    import importlib
    from starlette.testclient import TestClient
    assert TestClient(app).get("/api/me").json()["scope_url"] == "http://scope.test:81/"
    for bad in ("", "javascript:alert(1)"):
        os.environ["GANIL_SCOPE_URL"] = bad
        importlib.reload(config)
        assert config.SCOPE_URL == "", bad


if __name__ == "__main__":
    test_no_post_shadowed()
    test_scope_url()
    print("ok")
