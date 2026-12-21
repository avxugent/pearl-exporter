# syntax=docker/dockerfile:1

# ── Build / dependency stage ──────────────────────────────────────────────────
FROM python:3.15-slim AS builder

WORKDIR /app

# Install dependencies into a separate prefix so we can copy them cleanly
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

# ── Runtime stage ─────────────────────────────────────────────────────────────
FROM python:3.15-slim

LABEL org.opencontainers.image.title="pearl-exporter" \
      org.opencontainers.image.description="Prometheus exporter for Epiphan Pearl Mini devices" \
      org.opencontainers.image.source="https://github.com/avxugent/pearl-exporter"

WORKDIR /app

# Pick up Debian security fixes newer than the base image, and drop pip: the
# runtime never installs anything, and pip's vendored libraries would otherwise
# show up as separate, unfixable-by-us findings in image scans.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && rm -rf /usr/local/lib/python3*/site-packages/pip \
              /usr/local/lib/python3*/site-packages/pip-*.dist-info \
              /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.*

# Copy installed packages (and the sanic CLI) from the builder stage
COPY --from=builder /install /usr/local

# Copy the application source
COPY pearl_exporter.py prober.py bao.py access.py ./

# Only probe Pearl Minis: rec<digits> / rectest<digits> under .ugent.be or
# .private.ugent.be on 80/443 (every Pearl Mini hostname in SAM, 2026-12).
# Override at runtime; set to an empty string to allow any target.
ENV PEARL_ALLOWED_HOSTS='rec(test)?\d+\.(private\.)?ugent\.be'

EXPOSE 8000

# Run as a non-root user for security
RUN useradd --no-create-home --shell /bin/false exporter
USER exporter

ENTRYPOINT ["sanic", "pearl_exporter:app", "--port=8000", "--host=0.0.0.0", "--workers=4"]
