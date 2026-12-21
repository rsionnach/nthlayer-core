#!/usr/bin/env bash
# Smoke-test the nthlayer-core container image [opensrm-415r].
#
# Builds the image from this checkout, runs it on a throwaway named volume,
# and checks what the Dockerfile promises:
#   1. GET /health answers {"status": "ok"};
#   2. the server runs as the non-root uid 10001;
#   3. the store opens at NTHLAYER_STORE_PATH on the /data volume, and a
#      verdict written through the API survives a container restart;
#   4. the image (bound to 0.0.0.0) refuses to start with no tokens file, and
#      with one it refuses a request without a token, admits one with, and
#      stamps the principal as recorded_by [opensrm-xgm4].
# Cleans up its container, volume and image tag on exit. Needs docker and curl.
# Publishes on 127.0.0.1:18000; set SMOKE_PORT to use another port.
set -euo pipefail

cd "$(dirname "$0")/.."
TAG="nthlayer-core:smoke-$$"
NAME="nthlayer-core-smoke-$$"
VOLUME="nthlayer-core-smoke-$$"
PORT="${SMOKE_PORT:-18000}"
BASE="http://127.0.0.1:${PORT}"

TOKENS_DIR=$(mktemp -d)
TOKEN="smoke-token-$$-$RANDOM"

cleanup() {
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    docker rm -f "$NAME-noauth" >/dev/null 2>&1 || true
    rm -rf "$TOKENS_DIR"
    docker volume rm "$VOLUME" >/dev/null 2>&1 || true
    docker image rm "$TAG" >/dev/null 2>&1 || true
}
trap cleanup EXIT

fail() { echo "FAIL: $*" >&2; docker logs "$NAME" >&2 2>&1 || true; exit 1; }

# The container's uid 10001 must read the mounted file.
chmod 755 "$TOKENS_DIR"
printf '{"tokens": [{"sha256": "%s", "principal": "smoke", "roles": ["writer"]}]}\n' \
    "$(printf %s "$TOKEN" | sha256sum | cut -d' ' -f1)" > "$TOKENS_DIR/tokens.json"
chmod 644 "$TOKENS_DIR/tokens.json"
AUTH=(-H "Authorization: Bearer $TOKEN")

start() {
    docker run -d --name "$NAME" -p "127.0.0.1:${PORT}:8000" \
        -v "$VOLUME:/data" -v "$TOKENS_DIR/tokens.json:/etc/nthlayer/tokens.json:ro" \
        -e NTHLAYER_CORE_TOKENS_FILE=/etc/nthlayer/tokens.json "$TAG" >/dev/null
    for _ in $(seq 1 60); do
        if body=$(curl -fsS "$BASE/health" 2>/dev/null); then
            [ "$body" = '{"status":"ok"}' ] || fail "GET /health answered $body"
            return 0
        fi
        sleep 0.5
    done
    fail "GET /health did not answer within 30s"
}

docker build -q -t "$TAG" . >/dev/null

docker run --name "$NAME-noauth" "$TAG" >/dev/null 2>&1 && code=0 || code=$?
[ "$code" = "2" ] || fail "with no tokens file the image exited $code, not 2"
echo "ok: refuses to bind 0.0.0.0 without a tokens file"

start
echo "ok: GET /health"

uid=$(docker exec "$NAME" id -u)
[ "$uid" = "10001" ] || fail "server runs as uid $uid, not 10001"
echo "ok: runs as uid 10001"

# A raw (non-envelope) verdict with the fields POST /verdicts requires
# (id, type, created_at), as tests/test_api.py's _verdict writes one.
verdict='{"id": "vrd-docker-smoke-1", "type": "action_request",
  "service": "docker-smoke", "created_at": "2026-12-11T00:00:00+00:00",
  "pipeline_latency_ms": 0, "chain_depth": 0, "parent_ids": []}'
status=$(curl -sS -o /dev/null -w '%{http_code}' -X POST "$BASE/verdicts" \
    -H 'Content-Type: application/json' -d "$verdict")
[ "$status" = "401" ] || fail "POST /verdicts without a token answered $status, not 401"
echo "ok: a request without a token is 401"
status=$(curl -sS -o /dev/null -w '%{http_code}' -X POST "$BASE/verdicts" "${AUTH[@]}" \
    -H 'Content-Type: application/json' -d "$verdict")
[ "$status" = "201" ] || fail "POST /verdicts answered $status"
docker exec "$NAME" test -s /data/nthlayer.db || fail "no store at /data/nthlayer.db"
echo "ok: store written at /data/nthlayer.db"

docker rm -f "$NAME" >/dev/null
start
body=$(curl -fsS "${AUTH[@]}" "$BASE/verdicts/vrd-docker-smoke-1") \
    || fail "verdict lost across restart"
recorded_by=$(printf %s "$body" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("recorded_by"))')
[ "$recorded_by" = "smoke" ] || fail "recorded_by is $recorded_by, not smoke"
echo "ok: verdict survives a restart on the same volume"
