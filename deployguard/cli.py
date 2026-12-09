"""``deployguard snapshot | verify | promote``."""
from __future__ import annotations

import argparse
import re
import subprocess
import sys

from . import __version__
from .core import load_settings, read_manifest, settings_for, snapshot, verify, write_manifest

EXIT_CHANGED = 1
EXIT_USAGE = 2
EXIT_PROMOTE_FAILED = 3
EXIT_LIVE_MISMATCH = 4


def _run(cmd: list[str], what: str) -> int:
    print(f"deployguard: running {what}: {' '.join(cmd)}", flush=True)
    return subprocess.run(cmd).returncode


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="deployguard",
                                description="Promote a deploy only after protected pages match the approved content.")
    p.add_argument("--version", action="version", version=f"deployguard {__version__}")
    p.add_argument("-c", "--config", help="guard.toml with pages, ignore patterns, timeouts")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("snapshot", help="hash protected pages of an approved deployment")
    s.add_argument("url")
    s.add_argument("-o", "--out", default="guard-manifest.json")

    v = sub.add_parser("verify", help="compare a deployment against the manifest")
    v.add_argument("url")
    v.add_argument("-m", "--manifest", default="guard-manifest.json")
    v.add_argument("--allow", action="append", default=[], help="page path that is allowed to change (repeatable)")

    pr = sub.add_parser("promote", help="verify a preview, run the promote command, then verify live")
    pr.add_argument("preview_url")
    pr.add_argument("-m", "--manifest", default="guard-manifest.json")
    pr.add_argument("--allow", action="append", default=[])
    pr.add_argument("--live", help="production URL to verify after promotion")
    pr.add_argument("--rollback", help="command to run if the live check fails (run through the shell)")
    pr.add_argument("--update-manifest", action="store_true",
                    help="after a successful promotion, re-snapshot live so allowed changes become the new baseline")
    p.epilog = "promote: put the promote command after --, e.g. deployguard promote URL -- npx wrangler deploy"

    argv = list(sys.argv[1:] if argv is None else argv)
    promote_cmd: list[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, promote_cmd = argv[:cut], argv[cut + 1:]
    args = p.parse_args(argv)
    try:
        settings = load_settings(args.config)
    except (OSError, ValueError, re.error) as err:
        print(f"deployguard: {err}", file=sys.stderr)
        return EXIT_USAGE

    if args.cmd == "snapshot":
        try:
            m = snapshot(args.url, settings)
        except RuntimeError as err:
            print(f"deployguard: {err}", file=sys.stderr)
            return EXIT_CHANGED
        write_manifest(m, args.out)
        print(f"deployguard: {len(m['pages'])} page(s) recorded in {args.out}")
        return 0

    try:
        manifest = read_manifest(args.manifest)
    except (OSError, ValueError) as err:
        print(f"deployguard: {err}", file=sys.stderr)
        return EXIT_USAGE

    for path in args.allow:
        if path not in manifest["pages"]:
            print(f"deployguard: warning: --allow {path} is not in the manifest (paths must match exactly, "
                  f"e.g. /pricing/ not /pricing)", file=sys.stderr)

    if args.cmd == "verify":
        rep = verify(args.url, manifest, settings, tuple(args.allow))
        print("\n".join(rep.lines()))
        print("deployguard: " + ("PASS" if rep.passed else "FAIL"))
        return 0 if rep.passed else EXIT_CHANGED

    cmd = promote_cmd
    if not cmd:
        print("deployguard: promote needs a command after --", file=sys.stderr)
        return EXIT_USAGE
    rep = verify(args.preview_url, manifest, settings, tuple(args.allow))
    print("\n".join(rep.lines()))
    if not rep.passed:
        print("deployguard: preview FAILED verification, not promoting")
        return EXIT_CHANGED
    if _run(cmd, "promote") != 0:
        print("deployguard: promote command failed")
        return EXIT_PROMOTE_FAILED
    if args.live:
        live = verify(args.live, manifest, settings, tuple(args.allow))
        print("\n".join(live.lines()))
        if not live.passed:
            print("deployguard: LIVE site does not match after promotion")
            if args.rollback:
                code = subprocess.run(args.rollback, shell=True).returncode
                print(f"deployguard: rollback exited with {code}")
            return EXIT_LIVE_MISMATCH
        if args.update_manifest:
            write_manifest(snapshot(args.live, settings_for(manifest, settings)), args.manifest)
            print(f"deployguard: manifest updated from {args.live}")
    print("deployguard: promoted")
    return 0


if __name__ == "__main__":
    sys.exit(main())
