# CheerApp API image. Build context is the cheerApp/ folder (the API reads
# ../shared/play.schema.json), e.g.:  docker buildx build -f backend/Dockerfile .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv/backend

COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY shared /srv/shared
COPY backend/alembic.ini .
COPY backend/alembic ./alembic
COPY backend/app ./app
COPY backend/scripts ./scripts
# Web fan page + admin screen, served at /web/ (app/main.py).
COPY web /srv/web
ENV CHEERAPP_WEB_DIR=/srv/web
# Versioned module URLs: every build gets new ones, so no browser can run a stale mix of files.
RUN v=$(date +%s) && find /srv/web -name '*.html' -o -name '*.js' | xargs sed -i "s/?v=dev/?v=$v/g"
RUN mkdir -p assets_store

EXPOSE 5100
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:5100/time', timeout=3)"

# Apply migrations, then serve. CHEERAPP_WORKERS > 1 needs CHEERAPP_REDIS_URL (app/live.py).
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 5100 --workers ${CHEERAPP_WORKERS:-1} --proxy-headers --forwarded-allow-ips='*'"]
