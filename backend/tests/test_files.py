"""Configuration paths checked as lilak_daq.files checks them: links followed,
compared by path component -- no file of the folder leads outside it.

    python tests/test_files.py
"""

import os
import tempfile

os.environ["GANIL_DATA_DIR"] = tempfile.mkdtemp()
from app import rcc  # noqa: E402


def test_paths():
    top = tempfile.mkdtemp()
    folder = os.path.join(top, "cfg")
    os.makedirs(folder)
    open(os.path.join(folder, "configure-A.xcfg"), "wb").write(b"<Setup/>")
    outside = os.path.join(top, "cfg2")                   # a sibling whose name starts the same
    os.makedirs(outside)
    open(os.path.join(outside, "secret.xcfg"), "wb").write(b"<S/>")
    os.symlink(os.path.join(outside, "secret.xcfg"), os.path.join(folder, "link-out.xcfg"))
    before = rcc.config.CONFIG_DIR
    rcc.config.CONFIG_DIR = folder
    try:
        assert rcc._get(os.path.join(folder, "configure-A.xcfg"))[0] == b"<Setup/>"
        for bad in (os.path.join(folder, "link-out.xcfg"),):
            try:
                rcc._get(bad)
            except rcc.RCCError as err:
                assert "link out" in str(err)
            else:
                raise AssertionError("read through a link out")
        try:
            rcc._put(os.path.join(folder, "link-out.xcfg"), b"x", None)
        except rcc.RCCError:
            pass
        else:
            raise AssertionError("wrote through a link out")
        assert open(os.path.join(outside, "secret.xcfg"), "rb").read() == b"<S/>"
        for rel in ("../cfg2/secret.xcfg", "", "link-out.xcfg"):
            try:
                rcc._config_path(folder, rel)
            except (ValueError, rcc.RCCError):
                pass
            else:
                raise AssertionError(f"{rel!r} taken as a file of the folder")
        assert rcc._config_path(folder, "configure-A.xcfg").endswith("configure-A.xcfg")
        # /…/cfg2 is not inside /…/cfg (component, not string prefix): the container's, not ours
        assert rcc._host_real(os.path.join(outside, "secret.xcfg")) is None
    finally:
        rcc.config.CONFIG_DIR = before


def test_router():
    """The file window answers (run on its own: one local user), shows only its roots."""
    import warnings
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient
    from app import main
    top = tempfile.mkdtemp()
    main._file_roots = lambda: [top]
    os.makedirs(os.path.join(top, "configurefiles"))
    from lilak_daq.files import make_router
    from fastapi import FastAPI
    app = FastAPI()
    app.include_router(make_router(roots=main._file_roots, patterns=[], store=os.path.join(top, ".marks")))
    c = TestClient(app)
    got = c.get("/api/files").json()
    assert [e["name"] for e in got["entries"] if e["isDirectory"]] == ["configurefiles"]
    assert c.get("/api/files", params={"path": "/etc"}).status_code == 403
    # and GANIL mounts it
    assert TestClient(main.app).get("/api/files/patterns").status_code == 200


def test_wide_folders():
    """Settings' configuration folder: never /, a home, a system folder, or one with no .xcfg."""
    from app import settings
    for wide in ("/", "/Users", "/home", os.path.expanduser("~"), "/etc", "/usr/local"):
        assert settings.too_broad(wide), wide
    good = tempfile.mkdtemp()
    os.makedirs(os.path.join(good, "configure"))
    assert settings.too_broad(good) is None and not settings.holds_xcfg(good)
    open(os.path.join(good, "configure", "configure-A.xcfg"), "w").write("<Setup/>")
    assert settings.holds_xcfg(good)
    base = {**settings.current(), "config_dir": ""}
    for bad in ("/", os.path.expanduser("~"), tempfile.mkdtemp()):
        try:
            settings.validate({**base, "config_dir": bad})
        except ValueError:
            pass
        else:
            raise AssertionError(f"{bad} taken as the configuration folder")
    assert settings.validate({**base, "config_dir": good})["config_dir"] == os.path.realpath(good)
    before = rcc.config.CONFIG_DIR
    rcc.config.CONFIG_DIR = "/"
    try:
        assert rcc._host_folder() is None                        # set wide anyway (the environment): not read
    finally:
        rcc.config.CONFIG_DIR = before


def test_who_may_read():
    """File contents (configuration, logs) need a signed-in person; the file window, control."""
    import warnings
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient
    from app import access, main
    c = TestClient(main.app)
    saved = (access.UNDER_PORTAL, access._identity, access.who)
    try:
        access.UNDER_PORTAL = True
        access._identity = lambda request, auth: {"authenticated": False}
        for url in ("/api/logs/status", "/api/rcc/config-files", "/api/rcc/config-file?name=x",
                    "/api/rcc/ecc-file?step=configure&name=x", "/api/logs", "/api/audit"):
            assert c.get(url).status_code == 401, url
        access._identity = lambda request, auth: {"authenticated": True, "name": "viewer", "email": "v@x"}
        assert c.get("/api/logs").status_code == 200                # signed in: reads
        access.who = lambda request: {"control": False}
        assert c.get("/api/files").status_code == 403                # but not the host's folders
        # This service's admin (control, not a portal manager) gets in: files.py asks GANIL's
        # own check (allow=), not "manager only". Each root still needs the portal's approval.
        import lilak_daq.files as files
        import lilak_portal_auth
        access.who = lambda request: {"control": True}
        asked = []
        saved_reach = getattr(lilak_portal_auth, "reach", None)
        lilak_portal_auth.reach = lambda root, why: asked.append(why) or True
        saved_auth = (getattr(lilak_portal_auth, "identity", None), getattr(lilak_portal_auth, "is_manager", None))
        lilak_portal_auth.identity = lambda request, auth: {"authenticated": True, "email": "admin@x"}
        lilak_portal_auth.is_manager = lambda me: False
        saved_under = files._under_portal
        files._under_portal = lambda: True
        cfg = tempfile.mkdtemp()                                       # a root to show: a configuration folder
        open(os.path.join(cfg, "configure-A.xcfg"), "w").write("<Setup/>")
        saved_cfg, rcc.config.CONFIG_DIR = rcc.config.CONFIG_DIR, cfg
        try:
            r = c.get("/api/files")
            assert r.status_code == 200, (r.status_code, r.text)
            assert asked and asked[0] == main.FILES_WHY                # the reason sent with each root
        finally:
            rcc.config.CONFIG_DIR = saved_cfg
            files._under_portal = saved_under
            lilak_portal_auth.identity, lilak_portal_auth.is_manager = saved_auth
            if saved_reach is not None:
                lilak_portal_auth.reach = saved_reach
    finally:
        access.UNDER_PORTAL, access._identity, access.who = saved


if __name__ == "__main__":
    test_paths()
    test_router()
    test_wide_folders()
    test_who_may_read()
    print("ok")
