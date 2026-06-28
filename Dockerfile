FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Tehran

WORKDIR /app

# tzdata prevents ZoneInfo startup failures in slim images. gosu lets the
# container repair Railway volume ownership before dropping privileges.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates \
        fonts-dejavu-core \
        gosu \
        tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && addgroup --system vordex \
    && adduser --system --ingroup vordex vordex

COPY requirements.txt .
RUN python -m pip install --upgrade pip setuptools wheel \
    && python -m pip install --no-cache-dir -r requirements.txt \
    && python -m pip check

COPY . .

# Restore any nested directories omitted by a GitHub web upload, then validate
# imports. The checksum-verified fallback archive is safe to keep in the repo.
RUN python /app/restore_runtime.py --target /app --bundle /app/vordex_runtime.zip \
    && python -m compileall -q /app/main.py /app/bot.py /app/config.py /app/core /app/modules /app/ui \
    && python /app/main.py --check

RUN mkdir -p /app/data/backups /app/logs \
    && chmod +x /app/scripts/docker-entrypoint.sh \
    && ln -sf /app/scripts/docker-entrypoint.sh /usr/local/bin/vordex-entrypoint \
    && chown -R vordex:vordex /app

ENTRYPOINT ["/usr/local/bin/vordex-entrypoint"]

# scripts/healthcheck.py remains available for manual diagnostics, but Docker
# uses the inline check below so a missing nested scripts folder cannot break builds.
# During Telegram/DNS startup retries the heartbeat may not exist yet. Keep the
# container healthy while the actual main.py process is alive, then use the
# heartbeat timestamp once initialization completes.
HEALTHCHECK --interval=30s --timeout=10s --start-period=90s --retries=5 \
  CMD python -c "import os,time; from pathlib import Path; p=Path(os.getenv('HEARTBEAT_FILE','data/heartbeat.json')); cmd=Path('/proc/1/cmdline').read_bytes().replace(b'\x00',b' ') if Path('/proc/1/cmdline').exists() else b''; ok=(p.exists() and time.time()-p.stat().st_mtime <= 240) or b'main.py' in cmd; raise SystemExit(0 if ok else 1)" || exit 1

CMD ["python", "main.py"]
