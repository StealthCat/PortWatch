FROM python:3.13-alpine
WORKDIR /app
RUN apk add --no-cache ca-certificates openssl && addgroup -g 10001 watch && adduser -D -H -u 10001 -G watch watch && mkdir /state /managed && chown watch:watch /state /managed && touch /managed/.initialized
COPY inventory.py console.css accounts.html login.html accounts.py integrations.py settings.html management.py tls_settings.py tls.html database_checks.py watch.py dashboard.py dashboard.html VERSION ./
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "/app/watch.py"]
