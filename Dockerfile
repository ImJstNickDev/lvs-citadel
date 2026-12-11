# LVS Citadel container image (web + worker share it; the command selects the role).
FROM python:3.13-slim AS build
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY citadel ./citadel
RUN pip wheel --no-cache-dir --wheel-dir /wheels .

FROM python:3.13-slim
LABEL org.opencontainers.image.title="LVS Citadel" \
      org.opencontainers.image.description="Self-hosted control panel for LVS tablets" \
      org.opencontainers.image.source="https://github.com/ImJstNickDev/lvs-citadel" \
      org.opencontainers.image.licenses="AGPL-3.0-only"
# e2fsprogs: debugfs and e2fsck for the image builds (worker)
RUN apt-get update && apt-get install -y --no-install-recommends e2fsprogs \
 && rm -rf /var/lib/apt/lists/*
RUN --mount=type=bind,from=build,source=/wheels,target=/wheels \
    pip install --no-cache-dir /wheels/*.whl \
 && groupadd -g 10001 citadel \
 && useradd -u 10001 -g citadel -M -d /nonexistent -s /usr/sbin/nologin citadel
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
ENV CITADEL_DATA=/data CITADEL_PORT=8000 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('CITADEL_PORT', '8000'), timeout=4)"
ENTRYPOINT ["entrypoint.sh"]
CMD ["web"]
