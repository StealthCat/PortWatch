#!/usr/bin/env bash
# The local throwaway CA and its test hostname exist only on this Docker network.
set -euo pipefail
tmp=$(mktemp -d)
docker network create portwatch-acme-test
cleanup() {
  docker rm -fv portwatch-test-issuer >/dev/null 2>&1 || true
  docker network disconnect portwatch-acme-test "$(docker compose ps -q caddy)" || true
  docker network rm portwatch-acme-test >/dev/null || true
  rm -rf "$tmp"
}
trap cleanup EXIT
docker network connect --alias watch.example.test portwatch-acme-test "$(docker compose ps -q caddy)"
cat > "$tmp/Caddyfile" <<'EOF'
https://issuer.example.test:9000 {
    tls internal
    acme_server
}
EOF
docker run -d --name portwatch-test-issuer --network portwatch-acme-test --network-alias issuer.example.test \
  -v "$tmp/Caddyfile:/etc/caddy/Caddyfile:ro" caddy:2-alpine
for attempt in {1..30}; do
  if docker cp portwatch-test-issuer:/data/caddy/pki/authorities/local/root.crt "$tmp/root.pem" 2>/dev/null; then break; fi
  sleep 1
done
jq -n --rawfile root "$tmp/root.pem" '{enabled:true,hostname:"watch.example.test",directory:"https://issuer.example.test:9000/acme/local/directory",root:$root}' > "$tmp/settings.json"
url=http://127.0.0.1:8080/api/tls
test "$(curl -s -o /dev/null -w '%{http_code}' "$url")" = 401
curl -fsS -c "$tmp/cookies" -H 'Content-Type: application/json' -d "$(jq -nc --arg p "$CI_PASS" '{name:"ci-admin",password:$p}')" http://127.0.0.1:8080/api/login
curl -fsS -b "$tmp/cookies" -H 'Content-Type: application/json' --data-binary @"$tmp/settings.json" "$url"
for attempt in {1..60}; do
  if curl --max-time 3 --noproxy '*' --cacert "$tmp/root.pem" --resolve watch.example.test:443:127.0.0.1 \
    -fsS https://watch.example.test/login | grep -q 'Sign in'; then exit 0; fi
  sleep 2
done
docker compose logs caddy
docker logs portwatch-test-issuer
exit 1
