# The frontend is plain files, so it is built once on the build machine's own architecture.
FROM --platform=$BUILDPLATFORM node:22-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
# unar reads RAR files, gosu drops root, tini reaps processes, util-linux provides ionice.
RUN apt-get update \
 && apt-get install -y --no-install-recommends gosu tini unar util-linux \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY docker/requirements.txt ./
# Wheels only: a missing one should fail the build, not start a compiler on a NAS.
RUN pip install --no-cache-dir --only-binary=:all: -r requirements.txt
COPY backend/ ./backend/
COPY --from=web /web/dist ./frontend/dist
RUN python -m compileall -q backend
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 755 /usr/local/bin/entrypoint.sh

ENV ROMDEDUPE_DATA_DIR=/data \
    ROMDEDUPE_CONFIG_DIR=/config \
    ROMDEDUPE_ROOTS=/roms \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PUID=1000 \
    PGID=1000
EXPOSE 8787
VOLUME ["/config", "/data"]
HEALTHCHECK --interval=60s --timeout=10s --start-period=30s --retries=3 \
  CMD ["python", "-S", "-c", "import os,urllib.request as u; u.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('ROMDEDUPE_PORT', '8787'), timeout=8)"]
ENTRYPOINT ["tini", "--", "entrypoint.sh"]
CMD ["python", "-m", "backend.main"]
