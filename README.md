# Pearl Exporter

[![CI](https://github.com/avxugent/pearl-exporter/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/avxugent/pearl-exporter/actions/workflows/ci.yml)
[![Docker build](https://github.com/avxugent/pearl-exporter/actions/workflows/publish.yml/badge.svg)](https://github.com/avxugent/pearl-exporter/actions/workflows/publish.yml)
[![Container image](https://img.shields.io/badge/ghcr.io-avxugent%2Fpearl--exporter-2496ed?logo=docker&logoColor=white)](https://github.com/avxugent/pearl-exporter/pkgs/container/pearl-exporter)
[![Dependabot](https://img.shields.io/badge/dependabot-enabled-025e8c?logo=dependabot)](https://github.com/avxugent/pearl-exporter/security/dependabot)
[![Trivy](https://img.shields.io/badge/image%20scan-trivy-1904da?logo=aqua&logoColor=white)](https://github.com/avxugent/pearl-exporter/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue?logo=python&logoColor=white)
![Code style: ruff](https://img.shields.io/badge/lint-ruff-261230?logo=ruff)
[![License: MIT](https://img.shields.io/github/license/avxugent/pearl-exporter)](LICENSE)

A Prometheus exporter for Epiphan Pearl devices, written in Python.

This exporter queries the Epiphan Pearl API for various status information (firmware, system, storage, recorders, channels, SDI, HDMI, audio) and exposes them as Prometheus metrics.

## Usage

### Docker

Images are published to the GitHub Container Registry as
[`ghcr.io/avxugent/pearl-exporter`](https://github.com/avxugent/pearl-exporter/pkgs/container/pearl-exporter)
(`linux/amd64` and `linux/arm64`; tags `latest`, `master` and the short commit SHA) by
`.github/workflows/publish.yml` on every push to `master`, after CI passes.

```bash
docker run -p 8000:8000 ghcr.io/avxugent/pearl-exporter:latest
```

#### Build locally

```bash
docker build -t pearl-exporter .
docker run -p 8000:8000 pearl-exporter
```

`./build-and-push.sh [tag]` builds and pushes the multi-arch image by hand (needs
`docker login ghcr.io` with a PAT that has `write:packages`).

### Manual

1.  Install dependencies:
    ```bash
    pip install -r requirements.txt
    ```

2.  Run the exporter:
    ```bash
    sanic pearl_exporter:app --host=0.0.0.0 --port=8000
    ```

## Credentials (OpenBao)

The exporter looks up each device's credentials in [OpenBao](https://openbao.org/)
(Vault-compatible) keyed by the device hostname, so credentials no longer have to be
passed in the scrape URL.

### Secret layout

All devices live under one common KV **v2** path, with the device hostname as the final
path segment. Each secret has `username` and `password` keys:

```bash
bao kv put secret/pearl-mini/pearl.local username=admin password=secret
```

Here the mount is `secret`, the prefix is `pearl-mini`, and `pearl.local` is the device
hostname (derived from the `target` URL).

### Configuration

Configure the exporter via environment variables (`BAO_*` take precedence, `VAULT_*` are
accepted as fallbacks so Nomad's native integration vars work directly):

| Variable | Default | Description |
|----------|---------|-------------|
| `BAO_ADDR` / `VAULT_ADDR` | — | OpenBao server address |
| `BAO_TOKEN` / `VAULT_TOKEN` | — | Token used to authenticate to OpenBao |
| `BAO_KV_MOUNT` | `secret` | KV v2 mount point |
| `BAO_PATH_PREFIX` | (empty) | Common path under the mount before the hostname |
| `BAO_CACERT` / `VAULT_CACERT` | — | Optional CA bundle for TLS verification |

### Nomad

Let Nomad render the token into the task environment; the exporter reads it from
`VAULT_TOKEN`:

```hcl
vault {}

template {
  data        = "VAULT_TOKEN={{ env \"VAULT_TOKEN\" }}"
  destination = "secrets/bao.env"
  env         = true
}
```

(With Nomad Workload Identity / native integration, the token is provided automatically;
the exporter stays agnostic to how it was obtained.)

## Access control

All settings are environment variables, all optional; each defaults to off (open, with a
startup warning) except `PEARL_ALLOWED_HOSTS`, which the Docker image sets. `/healthz` is never
restricted, so container/orchestrator health checks keep working.

| Variable | Default | Effect |
|----------|---------|--------|
| `PEARL_AUTH_USERNAME` / `PEARL_AUTH_PASSWORD` | — | HTTP Basic auth for `/`, `/probe` and `/metrics`; wrong or missing credentials get `401`. Set both or neither (one alone stops the exporter at startup). |
| `PEARL_ALLOWED_CLIENTS` | — | Comma-separated IPs/CIDRs that may call `/`, `/probe` and `/metrics`; others get `403` (checked before auth). |
| `PEARL_ALLOWED_HOSTS` | image: `rec(test)?\d+\.(private\.)?ugent\.be` | Comma-separated regexes the `target` hostname must fully match (literal string, no DNS); others get `403` and **no OpenBao lookup happens**. Empty = any host. |
| `PEARL_ALLOWED_PORTS` | `80,443` | Ports a `target` may use (only enforced when `PEARL_ALLOWED_HOSTS` is set). |

Why the target allowlist matters: without it, anyone who can reach the exporter can point
`target` at a host of their choice and receive the OpenBao credentials stored for that hostname
as a Basic auth header. The image default matches every Pearl Mini hostname in SAM
(`rec<digits>` and the lab's `rectest<digits>` under `.ugent.be` / `.private.ugent.be`).

`target` must be `http(s)://host[:port]` (a bare `host[:port]` gets `http://`); anything with a
path, query, fragment or `user@` gets `400`.

The client allowlist checks the TCP peer address and does not trust `X-Forwarded-For`: behind a
reverse proxy or load balancer the exporter only sees the proxy, so enforce the ACL there. The
exporter speaks plain HTTP, so only rely on Basic auth behind a TLS-terminating proxy.

On the Prometheus side, add `basic_auth` to the scrape job when auth is set:

```yaml
scrape_configs:
  - job_name: pearl
    metrics_path: /probe
    basic_auth:
      username: prometheus
      password_file: /etc/prometheus/pearl.pass
```

## Metrics

The exporter exposes metrics on the `/probe` endpoint. You only need to provide the
`target` query parameter; credentials are fetched from OpenBao.

Example:

```bash
curl "http://localhost:8000/probe?target=http://pearl.local"
```

`user` and `password` query parameters are still accepted as a **fallback** when the
OpenBao lookup yields nothing:

```bash
curl "http://localhost:8000/probe?target=http://pearl.local&user=admin&password=password"
```

### Exposed Metrics

-   `probe_success`: Displays whether or not the probe was a success.
-   `probe_duration_seconds`: Returns how long the probe took to complete in seconds.
-   `pearl_system_info`: Returns system info for the probed device (labels: `firmware_version`, `uptime`).
-   `pearl_storage`: Returns the current status for the storage devices attached (labels: `type`).
-   `pearl_cpu_info`: Returns information regarding the system's CPU load (labels: `type`).
-   `pearl_cpu_temp`: Current temperature for the CPU.
-   `pearl_recorder_info`: Returns information regarding the configured recorders (labels: `id`).
-   `pearl_channels_info`: Returns information regarding the configured channels (labels: `id`, `status`, `type`).
-   `pearl_sdi_status`: Returns information regarding the SDI channel (labels: `resolution`).
-   `pearl_hdmi_status`: Returns information regarding the HDMI channel (labels: `resolution`).
-   `pearl_rca_audio_status`: Returns the current audio levels for the RCA/line-in audio input (labels: `channel`, `type`).
-   `pearl_xlr_audio_status`: Returns the current audio levels for the XLR audio input (labels: `channel`, `type`).

## Development

```bash
pip install -r requirements-dev.txt
ruff check .                      # lint, includes bandit (S) security rules
pytest --cov                      # unit + stub-device tests (no real Pearl needed)
scripts/smoke-test.sh             # starts the real exporter against a stub Pearl device
pip-audit -r requirements.txt     # known-vulnerable dependencies
```

The tests run a stub Pearl device over real HTTP on loopback, so they exercise the real
`requests` calls, Basic Auth and the Sanic routes. Its responses are shaped from what the
exporter parses, **not** captured from a physical Pearl Mini — see `CLAUDE.md`.

### CI and security scanning

| Check | Where | What it covers |
|---|---|---|
| Ruff | `ci.yml` | lint + static security rules (flake8-bandit) |
| pytest | `ci.yml` | Python 3.11–3.15 matrix, with coverage |
| Smoke test | `ci.yml` | real `sanic` process, endpoints, no credentials in the log, graceful SIGTERM |
| pip-audit | `ci.yml` (weekly too) | known CVEs in `requirements.txt` |
| Trivy | `ci.yml` (weekly too) | fixable HIGH/CRITICAL CVEs in the Docker image; SARIF goes to the Security tab |
| Dependency review | `dependency-review.yml` | blocks PRs that add dependencies with high-severity CVEs |
| Dependabot | `dependabot.yml` | weekly PRs for pip, Docker base image and GitHub Actions |
| CodeQL | GitHub default setup | static analysis of the Python code (enable under Settings → Code security) |

`publish.yml` only publishes an image after the whole CI workflow has passed, and rebuilds weekly to
pick up base-image fixes.
