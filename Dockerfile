# syntax=docker/dockerfile:1
FROM python:3.15-alpine

LABEL org.opencontainers.image.title="PortWatch" \
      org.opencontainers.image.description="PoE watchdog for UniFi switch ports" \
      org.opencontainers.image.source="https://github.com/StealthCat/PortWatch"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Rarely changing system setup comes first so code edits reuse these layers.
RUN apk add --no-cache ca-certificates openssl \
    && addgroup -g 10001 watch \
    && adduser -D -H -u 10001 -G watch watch \
    && mkdir /state /managed \
    && chown watch:watch /state /managed \
    && touch /managed/.initialized

WORKDIR /app
# The application stays root-owned and read-only to the unprivileged service user.
COPY VERSION ./
COPY app/ ./

USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/login', timeout=4)"]
ENTRYPOINT ["python", "/app/watch.py"]
