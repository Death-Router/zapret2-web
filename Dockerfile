# Базовый образ закреплён по digest: сборка воспроизводима.
# Обновление: docker pull python:3.12-slim && подставить новый digest.
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

ARG APP_VERSION=dev
LABEL org.opencontainers.image.title="zapret2-web" \
      org.opencontainers.image.description="Web UI for zapret2" \
      org.opencontainers.image.version=$APP_VERSION

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# util-linux даёт nsenter — через него управляем systemd хоста.
# bash/mawk нужны конвертеру виндовых пресетов.
RUN apt-get update \
 && apt-get install -y --no-install-recommends util-linux bash mawk \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY app ./app
COPY tools ./tools

# Конвертер пресетов обращается к /share/zapret/... как на хосте.
RUN ln -sfn /host/share /share

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=3)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
