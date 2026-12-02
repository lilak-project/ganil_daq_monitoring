"""No POST under /api/rcc/ but the run-control command itself: POST /api/rcc/{verb}
comes first and takes any such path as a command ("not a command: ecc-edit").

    python tests/test_routes.py
"""

from app.main import app


def test_no_post_shadowed():
    posts = [r.path for r in app.routes if "POST" in getattr(r, "methods", set())]
    shadowed = [p for p in posts if p.startswith("/api/rcc/") and p != "/api/rcc/{verb}"]
    assert not shadowed, shadowed


if __name__ == "__main__":
    test_no_post_shadowed()
    print("ok")
