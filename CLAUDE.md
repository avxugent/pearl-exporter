# CLAUDE.md

Prometheus exporter for Epiphan Pearl Mini devices. Sanic app queries the Pearl
HTTP API and exposes metrics on `/probe`.

## Layout

- `pearl_exporter.py` — Sanic app. `/probe?target=<url>` builds a Prometheus
  registry and returns metrics. Resolves device credentials, then calls `prober`.
- `prober.py` — Pearl API client. `do_request` uses HTTP Basic Auth; `verify=False`
  for the device's self-signed cert.
- `bao.py` — OpenBao credential lookup.
- `access.py` — access control (RECORD-1543): `PEARL_*` env parsing, client allowlist,
  Basic auth, `target` parsing and target allowlist.

## Run

```bash
pip install -r requirements.txt
sanic pearl_exporter:app --port=8000 --host=0.0.0.0
# or: docker run -p 8000:8000 ghcr.io/avxugent/pearl-exporter:latest
```

Probe: `curl "http://localhost:8000/probe?target=http://pearl.local"`

## Tests

```bash
pip install -r requirements-dev.txt
ruff check . && pytest --cov && scripts/smoke-test.sh
```

- `tests/conftest.py` runs a stub Pearl device over real HTTP. Its payloads are shaped from
  what `prober.py`/`run_probe` parse, **not** captured from a real Pearl Mini: when touching
  an endpoint, check the real API response too.
- `tests/test_http.py` uses Sanic's test client (`sanic-testing`). That client logs request
  URLs itself, so log-leak assertions only look at the exporter's own loggers; the smoke
  test checks the real process log.
- CI (`.github/workflows/ci.yml`): ruff, pytest on 3.11–3.15, smoke test, pip-audit, Trivy
  image scan (fails on fixable HIGH/CRITICAL). Dependabot covers pip, Docker and Actions.

## Access control

Same design as the other exporters (lw3/extronsis/pjlink: Basic auth; gude/pjlink: allowlists),
but env-only because there is no config file. `access.load()` runs at import (`ACCESS` in
`pearl_exporter.py`), so a bad value stops startup. Note: the `sanic` CLI still exits 0 when
app loading fails.
- Order in the `check_access` request middleware: client allowlist (403) → Basic auth (401).
  `/healthz` is exempt. `request.ip` is the TCP peer; forwarded headers are not trusted.
- `/probe`: `access.parse_target()` reduces `target` to `scheme://host[:port]` (rejects
  userinfo/path/query/fragment, 400) and the prober connects to *that* URL, so the allowlist,
  the OpenBao key and the connection always use the same host. `target_allowed()` (403) runs
  *before* `bao.get_credentials`.
- The Dockerfile ships `PEARL_ALLOWED_HOSTS='rec(test)?\d+\.(private\.)?ugent\.be'`: every
  Pearl Mini hostname in SAM as of 2026-12. Keep `SHIPPED_HOSTS` in
  `tests/test_access_control.py` in sync. Auth and the client allowlist are off in the image.

## Credentials (OpenBao)

`/probe` looks up each device's `username`/`password` in OpenBao (Vault-compatible,
KV v2) keyed by the hostname parsed from `target`. URL `user`/`password` params are a
**fallback** when the OpenBao lookup returns nothing.

Secret layout — hostname is the final path segment under a common prefix:

```bash
bao kv put secret/pearl-mini/pearl.local username=admin password=secret
```

Read path: `<BAO_KV_MOUNT>/data/<BAO_PATH_PREFIX>/<hostname>`.

### Env config (`bao.py`)

`BAO_*` take precedence; `VAULT_*` accepted as fallbacks so Nomad's native
integration vars work directly.

| Variable | Default | Description |
|----------|---------|-------------|
| `BAO_ADDR` / `VAULT_ADDR` | — | OpenBao address |
| `BAO_TOKEN` / `VAULT_TOKEN` | — | Auth token (Nomad renders it into the task env) |
| `BAO_KV_MOUNT` | `secret` | KV v2 mount point |
| `BAO_PATH_PREFIX` | (empty) | Common path under the mount before the hostname |
| `BAO_CACERT` / `VAULT_CACERT` | — | Optional CA bundle for TLS verify |

`get_credentials(hostname)` returns `(username, password)` or `None` on any failure
(missing config/token, secret not found, network) — never logs secret values.

## Notes

- `requirements.txt` is fully pinned, transitive deps included (RECORD-1547). Change only the
  direct deps by hand and regenerate the rest as its header says; Dependabot bumps pins.
- Never log credentials. The probe handler logs only hostname + credential source
  (`openbao` / `url-param`).
- Deployed on Nomad; the `vault`/`template` stanza injects `VAULT_TOKEN`.
- Image: `ghcr.io/avxugent/pearl-exporter`, published by `.github/workflows/publish.yml`
  on push to `master` after CI passes (weekly rebuild too). `build-and-push.sh` is the manual
  fallback.
