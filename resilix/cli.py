"""Resilix command-line client for the control plane API.

    python -m resilix.cli status
    python -m resilix.cli incidents [--limit 10]      |  incident <id>
    python -m resilix.cli approve <id>  |  reject <id>
    python -m resilix.cli mode [auto|approval|dry_run|off]
    python -m resilix.cli inject <fault> <service>     |  clear
    python -m resilix.cli action <action> <service> [--dependency X] [--rps N]
    python -m resilix.cli audit [--limit 20] [--verify]
    python -m resilix.cli playbook

Env: RESILIX_URL (default http://127.0.0.1:7100), RESILIX_API_KEY.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

import httpx


def _client(a) -> httpx.Client:
    h = {"Authorization": f"Bearer {a.api_key}"} if a.api_key else {}
    return httpx.Client(base_url=a.url, headers=h, timeout=60)


def _out(r: httpx.Response):
    try:
        body = r.json()
    except ValueError:
        body = r.text
    print(json.dumps(body, indent=2) if not isinstance(body, str) else body)
    if r.status_code >= 400:
        raise SystemExit(1)


def _fmt_t(ts):
    return time.strftime("%H:%M:%S", time.localtime(ts)) if ts else "-"


def main(argv=None):
    ap = argparse.ArgumentParser(prog="resilix")
    ap.add_argument("--url", default=os.getenv("RESILIX_URL", "http://127.0.0.1:7100"))
    ap.add_argument("--api-key", default=os.getenv("RESILIX_API_KEY", ""))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p = sub.add_parser("incidents")
    p.add_argument("--limit", type=int, default=10)
    for name in ("incident", "approve", "reject"):
        sub.add_parser(name).add_argument("id")
    sub.add_parser("mode").add_argument("mode", nargs="?")
    p = sub.add_parser("inject")
    p.add_argument("fault")
    p.add_argument("service")
    sub.add_parser("clear")
    p = sub.add_parser("action")
    p.add_argument("action")
    p.add_argument("service")
    p.add_argument("--dependency")
    p.add_argument("--rps", type=float)
    p = sub.add_parser("audit")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--verify", action="store_true")
    sub.add_parser("playbook")
    a = ap.parse_args(argv)
    try:
        with _client(a) as c:
            run(a, c)
    except httpx.HTTPError as ex:
        print(f"cannot reach Resilix at {a.url}: {type(ex).__name__}", file=sys.stderr)
        raise SystemExit(2) from None


def run(a, c: httpx.Client):
    if a.cmd == "status":
        r = c.get("/api/status")
        if r.status_code >= 400:
            return _out(r)
        d = r.json()
        print(f"mode={d['mode']} diagnoser={d['diagnoser']} tick={d['tick']}")
        print(f"{'service':<10} {'up':<6} {'inst':>4} {'rps':>6} {'err':>6} {'p95 ms':>8} {'rss MB':>7}  anomalies")
        for s, x in d["services"].items():
            anoms = ", ".join(x["anomalies"]) or "-"
            print(
                f"{s:<10} {'yes' if x['probe_ok'] else 'NO':<6} {x['instances']:>4} {x['rps']:>6} "
                f"{x['error_rate']:>6.0%} {x['p95_ms'] or 0:>8.0f} {x['rss_mb'] or 0:>7.0f}  {anoms}"
            )
        inc = d["active_incident"]
        print(f"active incident: {inc['id']} ({inc['status']})" if inc else "active incident: none")
    elif a.cmd == "incidents":
        r = c.get("/api/incidents", params={"limit": a.limit})
        if r.status_code >= 400:
            return _out(r)
        for i in r.json()["incidents"]:
            d = i.get("diagnosis") or {}
            root = d.get("service") or (i.get("ranking") or [{}])[0].get("service", "-")
            acts = " > ".join(f"{x['action']}{'✓' if x.get('verified') else '✗'}" for x in i["actions"]) or "-"
            print(
                f"{i['id']}  {_fmt_t(i['opened_at'])}  {i['status']:<18} root={root:<10}"
                f" actions={acts}  duration={i['duration_s']}"
            )
    elif a.cmd == "incident":
        _out(c.get(f"/api/incidents/{a.id}"))
    elif a.cmd in ("approve", "reject"):
        _out(c.post(f"/api/incidents/{a.id}/{a.cmd}"))
    elif a.cmd == "mode":
        _out(c.put("/api/mode", json={"mode": a.mode}) if a.mode else c.get("/api/mode"))
    elif a.cmd == "inject":
        _out(c.post("/api/chaos/inject", json={"fault": a.fault, "service": a.service}))
    elif a.cmd == "clear":
        _out(c.post("/api/chaos/clear"))
    elif a.cmd == "action":
        params = {k: v for k, v in (("dependency", a.dependency), ("rps", a.rps)) if v is not None}
        _out(c.post("/api/actions", json={"action": a.action, "service": a.service, "params": params}))
    elif a.cmd == "audit":
        _out(c.get("/api/audit/verify") if a.verify else c.get("/api/audit", params={"limit": a.limit}))
    elif a.cmd == "playbook":
        _out(c.get("/api/playbook"))


if __name__ == "__main__":
    main()
