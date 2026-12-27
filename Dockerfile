# ==========================================
# Stage 1: Build React Frontend
# ==========================================
FROM --platform=$BUILDPLATFORM node:24-alpine AS frontend-builder
WORKDIR /frontend

# Install dependencies
COPY frontend/package*.json ./
RUN npm ci

# Copy frontend source and compile SPA (outputs to ../backend/app/static)
COPY frontend/ ./
RUN npm run build

# ==========================================
# Stage 2: Python 3.14 Runtime
# ==========================================
FROM python:3.14-slim AS runtime

# Install system utilities: tini (init), procps. No curl: it and its libraries brought in nearly half
# of the vulnerabilities scanners reported, for the health check alone. No gosu: Debian builds it with
# an old Go version, and setpriv (util-linux, in the base image) drops privileges as well.
# The upgrade takes Debian fixes newer than the base image, which the scan before a release asks for.
# Perl goes last, because installing a package can need it: Debian marks it essential, but only admin
# scripts such as adduser and debconf run it, and scanners report Critical vulnerabilities in it that
# Debian has not fixed. dpkg refuses, and the build stops, if a package ever depends on it.
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    tini \
    procps \
    && dpkg --purge --force-remove-essential perl-base \
    && rm -rf /var/lib/apt/lists/*

# Set runtime environment variables. SQLITE_TMPDIR keeps SQLite's temporary files (the copy
# Compact makes, large sorts) on the data volume instead of the container's own filesystem;
# entrypoint.sh creates the folder, and moves it beside the database when DATA_DIR or DB_PATH do.
ARG LOGSHED_IMAGE_REPO=logshed/logshed
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/backend \
    PORT=8080 \
    PUID=1000 \
    PGID=1000 \
    SQLITE_TMPDIR=/data/.tmp \
    LOGSHED_IMAGE_REPO=${LOGSHED_IMAGE_REPO}

# Set application directory
WORKDIR /app/backend

# Install Python backend dependencies, then remove pip: nothing uses it after this, and scanners report
# the packages it carries inside itself
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt && \
    pip uninstall -y --root-user-action=ignore pip

# The terms LogShed is distributed under
COPY LICENSE NOTICE /app/

# Copy backend source code
COPY backend/ /app/backend/

# Copy compiled frontend assets from Stage 1 into FastAPI static directory
COPY --from=frontend-builder /backend/app/static /app/backend/app/static

# Setup default appuser and data mount point
RUN groupadd -g 1000 appuser && \
    useradd -u 1000 -g appuser -d /app -s /bin/sh appuser && \
    mkdir -p /data && \
    chown -R appuser:appuser /app /data

# OpenSSL configuration entrypoint.sh selects when TLS_HYBRID_ONLY is on
COPY openssl-hybrid-only.cnf /app/openssl-hybrid-only.cnf

# Copy and setup entrypoint script
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# Persistence volume mount point
VOLUME ["/data"]

# Expose Web UI (8080/tcp), Syslog ingestion (1514/tcp and 1514/udp) and Syslog over TLS (6514/tcp,
# listening only when SYSLOG_TLS_CERT_FILE and SYSLOG_TLS_KEY_FILE are set)
EXPOSE 8080/tcp 1514/tcp 1514/udp 6514/tcp

# Container healthcheck. http.client ignores proxy variables such as HTTP_PROXY, which urllib would follow.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python3 -I -c "import http.client, sys; c = http.client.HTTPConnection('localhost:${PORT:-8080}', timeout=4); c.request('GET', '/api/health'); r = c.getresponse(); print(r.read().decode()); sys.exit(r.status >= 400)" || exit 1

# Start container through privilege-dropping entrypoint
ENTRYPOINT ["/entrypoint.sh"]
