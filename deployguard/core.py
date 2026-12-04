"""Fetch protected pages, hash their normalized content, compare against a manifest."""
from __future__ import annotations

import hashlib
import json
import re
import time
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

USER_AGENT = "deployguard/0.1"
MANIFEST_VERSION = 1


@dataclass
class Settings:
    pages: list[str] = field(default_factory=lambda: ["/"])
    ignore: list[str] = field(default_factory=list)     # regexes removed before hashing (nonces, build ids)
    timeout_s: float = 20.0
    retries: int = 2
    retry_wait_s: float = 2.0
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class PageResult:
    path: str
    status: int
    sha256: str = ""
    error: str = ""


@dataclass
class Report:
    ok: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)    # path -> why (status, network)
    allowed: list[str] = field(default_factory=list)       # changed, but explicitly allowed

    @property
    def passed(self) -> bool:
        return not self.changed and not self.failed

    def lines(self) -> list[str]:
        out = [f"ok       {p}" for p in self.ok]
        out += [f"allowed  {p} (changed, allowed by flag)" for p in self.allowed]
        out += [f"CHANGED  {p}" for p in self.changed]
        out += [f"FAILED   {p}: {why}" for p, why in self.failed.items()]
        return out


def load_settings(path: str | Path | None) -> Settings:
    s = Settings()
    if path is None:
        return s
    raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    if "pages" in raw:
        s.pages = [p if p.startswith("/") else "/" + p for p in raw["pages"]]
    s.ignore = list(raw.get("ignore", []))
    for key in ("timeout_s", "retry_wait_s"):
        if key in raw:
            setattr(s, key, float(raw[key]))
    if "retries" in raw:
        s.retries = int(raw["retries"])
    s.headers = {str(k): str(v) for k, v in raw.get("headers", {}).items()}
    for pattern in s.ignore:
        re.compile(pattern)          # fail early on a bad regex
    if not s.pages:
        raise ValueError("pages must not be empty")
    return s


def normalize(body: bytes, ignore: list[str]) -> bytes:
    text = body.decode("utf-8", errors="replace")
    for pattern in ignore:
        text = re.sub(pattern, "", text)
    return re.sub(r"\s+", " ", text).strip().encode()


def join(base: str, path: str) -> str:
    return base.rstrip("/") + path


def fetch(url: str, s: Settings) -> tuple[int, bytes, str]:
    """(status, body, error). Network errors are retried; HTTP status codes are not."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Cache-Control": "no-cache", **s.headers})
    last = ""
    for attempt in range(s.retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=s.timeout_s) as resp:
                return resp.status, resp.read(), ""
        except urllib.error.HTTPError as err:
            return err.code, b"", f"HTTP {err.code}"
        except (urllib.error.URLError, TimeoutError, ConnectionError) as err:
            last = str(getattr(err, "reason", err))
            if attempt < s.retries:
                time.sleep(s.retry_wait_s)
    return 0, b"", f"network: {last}"


def hash_page(base: str, path: str, s: Settings) -> PageResult:
    status, body, err = fetch(join(base, path), s)
    if err or status != 200:
        return PageResult(path, status, error=err or f"HTTP {status}")
    return PageResult(path, status, sha256=hashlib.sha256(normalize(body, s.ignore)).hexdigest())


def snapshot(base: str, s: Settings) -> dict:
    pages, errors = {}, {}
    for path in s.pages:
        r = hash_page(base, path, s)
        if r.error:
            errors[path] = r.error
        else:
            pages[path] = r.sha256
    if errors:
        raise RuntimeError("cannot snapshot: " + "; ".join(f"{p}: {e}" for p, e in errors.items()))
    return {"version": MANIFEST_VERSION, "created": int(time.time()), "source": base, "ignore": s.ignore,
            "pages": pages}


def write_manifest(manifest: dict, path: str | Path) -> None:
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def read_manifest(path: str | Path) -> dict:
    m = json.loads(Path(path).read_text(encoding="utf-8"))
    if m.get("version") != MANIFEST_VERSION or not isinstance(m.get("pages"), dict):
        raise ValueError(f"not a deployguard manifest (version {MANIFEST_VERSION}): {path}")
    return m


def settings_for(manifest: dict, s: Settings) -> Settings:
    """Pages and ignore patterns come from the manifest, so hashes stay comparable; network settings from config."""
    return Settings(pages=list(manifest["pages"]), ignore=list(manifest.get("ignore", [])), timeout_s=s.timeout_s,
                    retries=s.retries, retry_wait_s=s.retry_wait_s, headers=s.headers)


def verify(base: str, manifest: dict, s: Settings, allow: tuple[str, ...] = ()) -> Report:
    """Compare every page in the manifest against ``base``."""
    s = settings_for(manifest, s)
    rep = Report()
    for path, expected in manifest["pages"].items():
        r = hash_page(base, path, s)
        if r.error:
            rep.failed[path] = r.error
        elif r.sha256 == expected:
            rep.ok.append(path)
        elif path in allow:
            rep.allowed.append(path)
        else:
            rep.changed.append(path)
    return rep
