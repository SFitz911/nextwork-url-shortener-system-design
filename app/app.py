"""shortlink: short codes for long links.

PostgreSQL holds every link, and Redis is a cache in front of it plus the store for a sliding-window rate limiter and click counts.
A code is the row id written in base 62, so codes never collide and stay short (a million links still fit in 4 characters).
"""
import logging
import os
import time
import uuid
from urllib.parse import urlsplit

import psycopg2
import redis
from flask import Flask, jsonify, redirect, request

DIGITS = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
BIGGEST_ID = 2**63 - 1                      # links.id is BIGINT
SETTINGS = {
    "public": os.getenv("PUBLIC_URL", "http://localhost:5000").rstrip("/"),
    "per_window": int(os.getenv("LINKS_PER_WINDOW", "10")),
    "window": int(os.getenv("WINDOW_SECONDS", "60")),
    "cache_ttl": int(os.getenv("CACHE_TTL_SECONDS", "86400")),
}

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger("shortlink")
app = Flask(__name__)
kv = redis.Redis(host=os.getenv("REDIS_HOST", "cache"), port=int(os.getenv("REDIS_PORT", "6379")), decode_responses=True)


def database():
    return psycopg2.connect(host=os.getenv("PG_HOST", "store"), dbname=os.getenv("PG_DB", "shortlink"),
                            user=os.getenv("PG_USER", "shortlink"), password=os.getenv("PG_PASSWORD", "local-only"))


def to_code(n: int) -> str:
    """Row id → base-62 text, most significant digit first."""
    if n < 0:
        raise ValueError("ids are never negative")
    text = ""
    while True:
        n, digit = divmod(n, 62)
        text = DIGITS[digit] + text
        if n == 0:
            return text


def from_code(code: str) -> int:
    n = 0
    for ch in code:
        n = n * 62 + DIGITS.index(ch)
    return n


def looks_like_code(code: str) -> bool:
    return 0 < len(code) <= 11 and set(code) <= set(DIGITS) and 0 < from_code(code) <= BIGGEST_ID


def acceptable_target(url) -> bool:
    if not isinstance(url, str) or len(url) > 2048:
        return False
    parts = urlsplit(url)
    return parts.scheme in {"http", "https"} and bool(parts.hostname)


def over_limit(who: str):
    """Sliding window: one sorted-set entry per accepted request, scored by time. Returns (blocked, left, wait_seconds)."""
    now, key = time.time(), f"made-by:{who}"
    with kv.pipeline() as p:
        p.zremrangebyscore(key, 0, now - SETTINGS["window"])
        p.zcard(key)
        p.zrange(key, 0, 0, withscores=True)
        _, used, oldest = p.execute()
    if used >= SETTINGS["per_window"]:
        wait = int(oldest[0][1] + SETTINGS["window"] - now) + 1 if oldest else SETTINGS["window"]
        return True, 0, wait
    with kv.pipeline() as p:
        p.zadd(key, {uuid.uuid4().hex: now})
        p.expire(key, SETTINGS["window"])
        p.execute()
    return False, SETTINGS["per_window"] - used - 1, 0


@app.post("/links")
def make_link():
    # The peer address, not X-Forwarded-For: a client could put anything in that header.
    blocked, left, wait = over_limit(request.remote_addr or "?")
    if blocked:
        return jsonify(problem="too many new links, slow down", wait_seconds=wait), 429, {"Retry-After": str(wait)}
    body = request.get_json(silent=True) or {}
    target = body.get("target")
    if not acceptable_target(target):
        return jsonify(problem="send {\"target\": \"https://...\"}, an http or https address"), 400
    with database() as conn, conn.cursor() as cur:   # the with-block commits
        cur.execute("INSERT INTO links (target) VALUES (%s) RETURNING id", (target,))
        code = to_code(cur.fetchone()[0])
    conn.close()
    kv.set(f"link:{code}", target, ex=SETTINGS["cache_ttl"])
    return jsonify(code=code, link=f"{SETTINGS['public']}/{code}", target=target), 201, {"X-Links-Left": str(left)}


def find_target(code: str):
    cached = kv.get(f"link:{code}")
    if cached:
        log.info("cache hit %s", code)
        return cached
    log.info("cache miss %s, asking postgres", code)
    conn = database()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT target FROM links WHERE id = %s", (from_code(code),))
            row = cur.fetchone()
    finally:
        conn.close()
    if row:
        kv.set(f"link:{code}", row[0], ex=SETTINGS["cache_ttl"])
        return row[0]
    return None


@app.get("/<code>")
def follow(code):
    target = find_target(code) if looks_like_code(code) else None
    if target is None:
        return jsonify(problem=f"no link called {code!r}"), 404
    kv.hincrby("clicks", code, 1)
    return redirect(target, 302)     # 302, not 301, so browsers come back and every click is counted


@app.get("/links/<code>")
def describe(code):
    target = find_target(code) if looks_like_code(code) else None
    if target is None:
        return jsonify(problem=f"no link called {code!r}"), 404
    return jsonify(code=code, target=target, clicks=int(kv.hget("clicks", code) or 0))


@app.get("/healthz")
def healthz():
    parts = {}
    try:
        parts["redis"] = "up" if kv.ping() else "down"
    except redis.RedisError:
        parts["redis"] = "down"
    try:
        database().close()
        parts["postgres"] = "up"
    except psycopg2.Error:
        parts["postgres"] = "down"
    fine = all(v == "up" for v in parts.values())
    return jsonify(ok=fine, **parts), 200 if fine else 503


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
