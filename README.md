# deploy-guard

Promote a deployment only after the pages that must not change by accident are verified, then verify production again after promotion. Works with any host that gives you a preview URL (Cloudflare Pages, Vercel, Netlify, your own staging): it only needs HTTP.

## The problem

Automated pipelines deploy often: an hourly rebuild, an agent that publishes articles, a dependency bump. Most changes are supposed to touch a few pages. Then one deploy silently changes the pricing page, empties the privacy policy, or ships a home page from a stale build. Tests on the build output do not catch it, because the build itself is "valid".

You want a short list of protected pages to have **exactly the content you approved** (after removing volatile fragments you list, such as nonces, and normalizing whitespace), unless you explicitly say a page is allowed to change in this deploy.

## How it works

```mermaid
flowchart LR
    S[snapshot approved live site] --> M[(manifest:<br/>path to sha256)]
    P[preview deployment] --> V{verify preview<br/>against manifest}
    M --> V
    V -- mismatch --> X[stop: nothing promoted]
    V -- match --> R[run your promote command]
    R --> L{verify live}
    L -- mismatch --> B[run rollback command]
    L -- match --> D[done, optionally<br/>refresh manifest]
```

1. `snapshot` fetches each protected page from an approved deployment, normalizes it (removes volatile fragments you list, such as nonces and build ids, and collapses whitespace) and stores SHA-256 hashes in a JSON manifest. Commit the manifest; it contains only paths and hashes.
2. `verify` fetches the same pages from any deployment and compares. Changed, missing (non-200) and unreachable pages fail.
3. `promote` verifies the preview, runs **your** promote command (whatever your host uses) only if verification passed, then verifies production and runs your rollback command if production does not match.
4. Intended changes are explicit: `--allow /pricing/` accepts that page for this run, and `--update-manifest` re-snapshots production after a successful promotion so the new version becomes the baseline.

No dependencies beyond Python 3.11.

## Quickstart (1 minute)

```bash
pip install git+https://github.com/iishnik/deploy-guard
curl -O https://raw.githubusercontent.com/iishnik/deploy-guard/main/examples/guard.toml   # then list your protected pages

deployguard -c guard.toml snapshot https://www.example.com -o guard-manifest.json
deployguard -c guard.toml verify https://preview-123.example.com -m guard-manifest.json
```

In a pipeline:

```bash
deployguard -c guard.toml promote https://preview-123.example.com \
  --live https://www.example.com \
  --rollback "./scripts/rollback.sh" \
  -- ./scripts/promote.sh preview-123
```

Exit codes: `0` promoted or verified, `1` pages changed or unreachable (nothing promoted), `2` bad config or manifest, `3` promote command failed, `4` production mismatch after promotion (rollback was run if given).

## Config

```toml
pages = ["/", "/pricing/", "/privacy/", "/terms/"]
ignore = ['nonce="[^"]*"', 'data-build-id="[^"]*"']
timeout_s = 20
retries = 2

[headers]
# e.g. a preview-protection bypass header; keep secret values in a git-ignored local config
```

Keep the list short: pages where an unintended change costs money or trust. For "did the whole site build correctly" use your build tests and a link checker; this tool answers a narrower question, reliably.

## Development

```bash
pip install -e ".[test]"
pytest -q        # end-to-end tests against real HTTP servers on a loopback port
```

## Background

Built from the deploy routine of a multilingual site whose articles are published by an automated pipeline: the pipeline may add pages at any hour, but a fixed set of pages must only change when a human says so.

## License

MIT
