"""End-to-end tests against real HTTP servers on a loopback port."""
import functools
import json
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from deployguard.cli import EXIT_CHANGED, EXIT_LIVE_MISMATCH, EXIT_PROMOTE_FAILED, main
from deployguard.core import Settings, normalize, verify

PAGES = {"index.html": "<h1>Home</h1>", "pricing/index.html": "<p>Plan: 10</p>",
         "privacy/index.html": '<p nonce="abc123">Privacy</p>'}


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture()
def site(tmp_path):
    """Factory: serve a folder, return (base_url, folder)."""
    servers = []

    def make(name: str, pages: dict[str, str]):
        root = tmp_path / name
        for rel, text in pages.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(root)))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return f"http://127.0.0.1:{srv.server_address[1]}", root

    yield make
    for srv in servers:
        srv.shutdown()
        srv.server_close()


@pytest.fixture()
def guard(tmp_path):
    cfg = tmp_path / "guard.toml"
    cfg.write_text('pages = ["/", "/pricing/", "/privacy/"]\nignore = [\'nonce="[^"]*"\']\nretries = 0\n'
                   'timeout_s = 5\n')
    return cfg


def snap(cfg, url, out):
    assert main(["-c", str(cfg), "snapshot", url, "-o", str(out)]) == 0
    return json.loads(out.read_text())


def test_normalize_strips_ignored_and_whitespace():
    a = normalize(b'<p nonce="x1">Hi</p>\n\n', ['nonce="[^"]*"'])
    b = normalize(b'<p  nonce="y2">Hi</p>', ['nonce="[^"]*"'])
    assert a == b


def test_identical_preview_passes(site, guard, tmp_path):
    live, _ = site("live", PAGES)
    preview, _ = site("preview", {**PAGES, "privacy/index.html": '<p nonce="zzz999">Privacy</p>'})
    m = snap(guard, live, tmp_path / "m.json")
    assert set(m["pages"]) == {"/", "/pricing/", "/privacy/"}
    assert main(["-c", str(guard), "verify", preview, "-m", str(tmp_path / "m.json")]) == 0


def test_changed_and_missing_pages_fail(site, guard, tmp_path):
    live, _ = site("live", PAGES)
    changed = dict(PAGES)
    changed["pricing/index.html"] = "<p>Plan: 99</p>"
    del changed["privacy/index.html"]
    preview, _ = site("preview", changed)
    m = snap(guard, live, tmp_path / "m.json")
    rep = verify(preview, m, Settings(retries=0, timeout_s=5))
    assert rep.changed == ["/pricing/"] and "/privacy/" in rep.failed and not rep.passed


def test_allow_flag_accepts_intended_change(site, guard, tmp_path):
    live, _ = site("live", PAGES)
    preview, _ = site("preview", {**PAGES, "pricing/index.html": "<p>Plan: 12</p>"})
    snap(guard, live, tmp_path / "m.json")
    args = ["-c", str(guard), "verify", preview, "-m", str(tmp_path / "m.json")]
    assert main(args) == EXIT_CHANGED
    assert main(args + ["--allow", "/pricing/"]) == 0


def test_allow_unknown_path_warns(site, guard, tmp_path, capsys):
    live, _ = site("live", PAGES)
    preview, _ = site("preview", {**PAGES, "pricing/index.html": "<p>Plan: 12</p>"})
    snap(guard, live, tmp_path / "m.json")
    args = ["-c", str(guard), "verify", preview, "-m", str(tmp_path / "m.json"), "--allow", "/pricing"]
    assert main(args) == EXIT_CHANGED          # the slash-less path does not match, so the change is not allowed
    assert "--allow /pricing is not in the manifest" in capsys.readouterr().err


def test_snapshot_refuses_broken_source(site, guard, tmp_path):
    live, _ = site("live", {"index.html": "home"})
    assert main(["-c", str(guard), "snapshot", live, "-o", str(tmp_path / "m.json")]) == EXIT_CHANGED
    assert not (tmp_path / "m.json").exists()


def promote_cmd(marker: Path) -> list[str]:
    return ["--", sys.executable, "-c", f"open({str(marker)!r}, 'w').write('promoted')"]


def test_promote_runs_only_after_verification(site, guard, tmp_path):
    live, _ = site("live", PAGES)
    bad, _ = site("bad", {**PAGES, "index.html": "<h1>Oops</h1>"})
    good, _ = site("good", PAGES)
    snap(guard, live, tmp_path / "m.json")
    marker = tmp_path / "promoted.txt"
    base = ["-c", str(guard), "promote", "-m", str(tmp_path / "m.json")]
    assert main(base + [bad] + promote_cmd(marker)) == EXIT_CHANGED
    assert not marker.exists()
    assert main(base + [good, "--live", live] + promote_cmd(marker)) == 0
    assert marker.read_text() == "promoted"


def test_failed_promote_command(site, guard, tmp_path):
    live, _ = site("live", PAGES)
    snap(guard, live, tmp_path / "m.json")
    code = main(["-c", str(guard), "promote", "-m", str(tmp_path / "m.json"), live,
                 "--", sys.executable, "-c", "raise SystemExit(5)"])
    assert code == EXIT_PROMOTE_FAILED


def test_live_mismatch_triggers_rollback(site, guard, tmp_path):
    live, live_root = site("live", PAGES)
    preview, _ = site("preview", PAGES)
    snap(guard, live, tmp_path / "m.json")
    (live_root / "index.html").write_text("<h1>Broken by a bad promote</h1>")   # what promotion "did"
    rolled = tmp_path / "rolled.txt"
    code = main(["-c", str(guard), "promote", "-m", str(tmp_path / "m.json"), preview, "--live", live,
                 "--rollback", f'"{sys.executable}" -c "open(r\'{rolled}\', \'w\').write(\'1\')"']
                + promote_cmd(tmp_path / "p.txt"))
    assert code == EXIT_LIVE_MISMATCH and rolled.exists()


def test_update_manifest_after_allowed_change(site, guard, tmp_path):
    live, live_root = site("live", PAGES)
    snap(guard, live, tmp_path / "m.json")
    (live_root / "pricing/index.html").write_text("<p>Plan: 12</p>")   # promoted content now live
    before = json.loads((tmp_path / "m.json").read_text())["pages"]["/pricing/"]
    code = main(["-c", str(guard), "promote", "-m", str(tmp_path / "m.json"), live, "--allow", "/pricing/",
                 "--live", live, "--update-manifest"] + promote_cmd(tmp_path / "p.txt"))
    assert code == 0
    after = json.loads((tmp_path / "m.json").read_text())["pages"]["/pricing/"]
    assert after != before


def test_network_error_is_reported(guard, tmp_path):
    m = {"version": 1, "pages": {"/": "0" * 64}, "ignore": []}
    rep = verify("http://127.0.0.1:9", m, Settings(retries=0, timeout_s=2))
    assert "/" in rep.failed and rep.failed["/"].startswith("network")


def test_bad_manifest_and_config(tmp_path):
    (tmp_path / "m.json").write_text('{"version": 9}')
    assert main(["verify", "http://127.0.0.1:9", "-m", str(tmp_path / "m.json")]) == 2
    (tmp_path / "g.toml").write_text('ignore = ["(unclosed"]\n')
    assert main(["-c", str(tmp_path / "g.toml"), "verify", "x"]) == 2
