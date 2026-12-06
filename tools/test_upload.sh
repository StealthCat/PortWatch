#!/usr/bin/env bash
set -euo pipefail
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
url=http://127.0.0.1:8080
curl -fsS -c "$tmp/cookies" -H 'Content-Type: application/json' -d "$(jq -nc --arg p "$CI_PASS" '{name:"ci-admin",password:$p}')" "$url/api/login"
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=upload.example.test -addext subjectAltName=DNS:upload.example.test -out "$tmp/cert" -keyout "$tmp/key" 2>/dev/null
jq -n --rawfile cert "$tmp/cert" --rawfile key "$tmp/key" '{enabled:true,mode:"uploaded",hostname:"upload.example.test",certificate:$cert,private_key:$key,directory:"",root:""}' > "$tmp/upload"
curl -fsS -b "$tmp/cookies" -H 'Content-Type: application/json' --data-binary @"$tmp/upload" "$url/api/tls"
for i in {1..30}; do
  if curl --noproxy '*' --max-time 2 --cacert "$tmp/cert" --resolve upload.example.test:443:127.0.0.1 -fsS https://upload.example.test/login >/dev/null && test "$(curl -s -H 'Host: upload.example.test' -o /dev/null -w '%{http_code}' "$url/login")" = 307; then exit 0; fi
  sleep 1
done
docker compose logs caddy
exit 1
