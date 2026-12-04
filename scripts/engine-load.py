#!/usr/bin/env python3
"""engine-load.py — read the serving engine's OWN request ring and report real load.

Replaces the Prometheus-based load gate source (added 2026-11-23). The repo's original
gate queried `vllm:e2e_request_latency_seconds_count`; Prometheus has held ZERO vllm:*
series since prod enabled api_key — its scrape of 192.0.2.41:30000/metrics is DOWN
with 401 Unauthorized — so the query returned no series, the wrapper computed N1H=-1 and
aborted before doing anything.

MUST be fed a FULL ring dump (`/metrics?requests=all`). serve/server.py truncates the
`requests` array to the newest 12 entries without it, while the ring itself keeps 500.
Reading the capped view can report at most 12, so a ">15 requests in the last hour"
condition could never fire: the gate was structurally unable to fail. Measured
2026-11-23 05:52Z on prod: capped view 12, full view 280.

No traffic is ever excluded from the count — every finished request in the window counts,
exactly as the "<15 real requests in the last hour" rule reads.

Usage: engine-load.py <ring.json> [--count]
"""
import json, sys
from collections import Counter

def main():
    path = sys.argv[1]
    count_only = "--count" in sys.argv[2:]
    d = json.load(open(path))
    now = d["time"]
    r = d.get("requests") or []
    kept = d.get("requests_kept")
    last1h = sum(1 for x in r if now - x.get("time", 0) <= 3600)

    if count_only:
        print(last1h)
        return

    if kept is not None and len(r) < kept and len(r) <= 12:
        print("  !! ring looks TRUNCATED (returned=%d, kept=%s): pass requests=all, or the"
              " count is an undercount and the gate cannot fail" % (len(r), kept))
    print("  ring returned=%d  requests_kept=%s  live=%s queued=%s" % (
        len(r), kept, (d.get("live") or {}).get("state"), (d.get("live") or {}).get("queued")))
    print("  last1h=%d  last15m=%d  last5m=%d" % (
        last1h,
        sum(1 for x in r if now - x.get("time", 0) <= 900),
        sum(1 for x in r if now - x.get("time", 0) <= 300)))
    print("  requests per hours-ago:", dict(sorted(
        Counter(int((now - x.get("time", 0)) // 3600) for x in r).items())))
    big = [x for x in r if now - x.get("time", 0) <= 3600 and (x.get("prompt_tokens") or 0) > 5000]
    print("  of last1h, >5k-token prompts: %d (the agent-family signature)" % len(big))
    e = d.get("engine") or {}
    if e:
        print("  engine=%s ctx=%s kv=%s kvres=%s spec=%s mtp=%s slots=%s cache_mib=%s"
              " arena_mib=%s vram_free=%s" % (
                  e.get("version"), e.get("context"), e.get("kv"), e.get("kv_resident"),
                  e.get("spec"), e.get("mtp_max"), e.get("expert_slots"),
                  e.get("expert_cache_mib"), e.get("arena_mib"), e.get("vram_free_mib")))

if __name__ == "__main__":
    main()
