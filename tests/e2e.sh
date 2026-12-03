#!/usr/bin/env bash
# Drives a running stack end to end and stops at the first thing that's wrong.
#   docker compose up --build -d && ./tests/e2e.sh
set -euo pipefail
URL=${URL:-http://localhost:5000}
DC=${DC:-docker compose}
n=0
ok() { n=$((n + 1)); echo "ok $n  $1"; }
die() { echo "NOT OK  $1"; exit 1; }
json() { python3 -c "import sys, json; print(json.load(sys.stdin)$1)"; }
redis_() { $DC exec -T cache redis-cli "$@" | tr -d '\r'; }
recent_log() { $DC logs api --since "$1" 2>&1; }

for _ in $(seq 60); do curl -fs "$URL/healthz" >/dev/null && break; sleep 1; done
[ "$(curl -fs "$URL/healthz" | json '["ok"]')" = True ] && ok "healthz: postgres and redis up" || die "healthz"
redis_ FLUSHALL >/dev/null

made=$(curl -s -X POST "$URL/links" -H 'Content-Type: application/json' -d '{"target": "https://en.wikipedia.org/wiki/Base62"}')
echo "     made: $made"
code=$(echo "$made" | json '["code"]')
[ -n "$code" ] && ok "POST /links gave code $code" || die "make link"

t0=$(date +%s)
head_=$(curl -sI "$URL/$code")
echo "$head_" | grep -q '^HTTP/1.1 302' && echo "$head_" | grep -qi '^location: https://en.wikipedia.org/wiki/Base62' \
  && ok "GET /$code redirects (302) to the target" || die "redirect"
recent_log "$t0" | grep -q "cache hit $code" && ok "first follow came from the cache (warmed when made)" || die "cache hit"

redis_ DEL "link:$code" >/dev/null
t0=$(date +%s)
curl -sI "$URL/$code" | grep -q '^HTTP/1.1 302' && ok "still redirects with the cache emptied" || die "postgres fallback"
recent_log "$t0" | grep -q "cache miss $code" && ok "that follow was a cache miss answered by postgres" || die "cache miss"
[ "$(redis_ GET "link:$code")" = "https://en.wikipedia.org/wiki/Base62" ] && ok "the miss put the link back in the cache" || die "refill"

[ "$(curl -s "$URL/links/$code" | json '["clicks"]')" = 2 ] && ok "GET /links/$code counts 2 clicks" || die "clicks"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$URL/zzzzzzz")" = 404 ] && ok "unknown code is 404" || die "404"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$URL/not-a-code!")" = 404 ] && ok "malformed code is 404" || die "404 malformed"
[ "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$URL/links" -H 'Content-Type: application/json' -d '{"target": "ftp://x"}')" = 400 ] \
  && ok "non-http target is 400" || die "400"

redis_ FLUSHALL >/dev/null
cap=${LINKS_PER_WINDOW:-10}; refused=0
for i in $(seq $((cap + 3))); do
  s=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$URL/links" -H 'Content-Type: application/json' -d "{\"target\": \"https://example.org/$i\"}")
  [ "$s" = 429 ] && refused=$((refused + 1))
done
[ "$refused" = 3 ] && ok "sliding-window limit: $cap made, then 3 refused with 429" || die "rate limit ($refused refused)"
wait_=$(curl -s -D - -o /dev/null -X POST "$URL/links" -H 'Content-Type: application/json' -d '{"target": "https://example.org/x"}' | grep -i '^retry-after' | tr -dc 0-9)
[ -n "$wait_" ] && [ "$wait_" -ge 1 ] && ok "a refused request is told to retry after ${wait_}s" || die "retry-after"
echo "ALL $n CHECKS PASSED"
