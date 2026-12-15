# Runs the song-presentation worker and the WhatsApp listener together, 24/7.
FROM python:3.13-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    PUPPETEER_SKIP_DOWNLOAD=1 \
    PUPPETEER_EXECUTABLE_PATH=/usr/bin/chromium \
    SONG_DATA_DIR=/data

# Node 22 (whatsapp-web.js) + system Chromium (puppeteer) + fonts for rendering.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gnupg tini chromium fonts-liberation fonts-noto-color-emoji \
 && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
 && apt-get install -y --no-install-recommends nodejs \
 && apt-get purge -y gnupg && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt package.json package-lock.json ./
# npm 11 (as used to write package-lock.json); npm 10 misreads the nested overrides.
RUN pip install --no-cache-dir -r requirements.txt \
 && npm install -g npm@11.12.1 \
 && npm ci --omit=dev && npm cache clean --force

COPY . .
RUN chmod +x deploy/entrypoint.sh && useradd --create-home --uid 1000 app && mkdir -p /data && chown app:app /data
USER app

VOLUME ["/data"]
HEALTHCHECK --interval=60s --timeout=10s --start-period=180s --retries=3 \
  CMD ["python", "/app/deploy/healthcheck.py"]
ENTRYPOINT ["/usr/bin/tini", "--", "/app/deploy/entrypoint.sh"]
CMD ["all"]
