# Wake-on-LAN-Web-App – Laufzeit-Image
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    APP_PORT=8090

WORKDIR /srv

COPY requirements.txt ./
RUN pip install -r requirements.txt \
 && useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin wol

COPY app ./app
RUN chmod -R a+rX /srv/app

USER wol

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('APP_PORT', '8090'), timeout=3)"]

# 1 Worker, 4 Threads: Rate-Limits liegen im Arbeitsspeicher eines Prozesses.
# Bind nur auf 127.0.0.1 – von außen erreichbar ausschließlich über cloudflared.
# Den Control-Socket von gunicorn (ab Version 27) braucht die App nicht.
CMD ["sh", "-c", "exec gunicorn --workers 1 --threads 4 --bind 127.0.0.1:${APP_PORT:-8090} --no-control-socket --error-logfile - 'app:create_app()'"]
