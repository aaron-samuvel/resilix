"""Telemetry collection: health probes, trace spans and logs from every service instance, reduced to
per-service signals over a sliding window."""

from __future__ import annotations

import asyncio
import collections
import json
import re
import time

import httpx

from .demo import topology as T

_NUM = re.compile(r"\b0x[0-9a-f]+\b|\b[0-9a-f]{8,}\b|\d+(\.\d+)?")


def template(msg: str) -> str:
    """Drain-style masking: numbers, ports and ids become <*> so repeated messages share one template."""
    return _NUM.sub("<*>", msg)[:160]


def pct(vals: list[float], q: float) -> float | None:
    if not vals:
        return None
    v = sorted(vals)
    return v[min(len(v) - 1, int(q * (len(v) - 1) + 0.5))]


class Collector:
    def __init__(self, window_s: float = 4.0, probe_timeout_s: float = 0.8):
        self.window = window_s
        self.probe_timeout = probe_timeout_s
        self.client = httpx.AsyncClient()
        self.since: dict[int, float] = {}
        self.spans: dict[str, collections.deque] = {s: collections.deque(maxlen=20000) for s in T.SERVICES}
        self.logs: dict[str, collections.deque] = {s: collections.deque(maxlen=5000) for s in T.SERVICES}
        self.offsets: dict[str, int] = {}
        self.seen_templates: dict[str, set] = {s: set() for s in T.SERVICES}
        self.edges: collections.Counter = collections.Counter()
        self.edge_errors: collections.Counter = collections.Counter()

    async def close(self):
        await self.client.aclose()

    async def _probe(self, port: int) -> dict | None:
        try:
            r = await self.client.get(f"http://127.0.0.1:{port}/health", timeout=self.probe_timeout)
            return r.json() if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None

    async def _spans(self, service: str, port: int):
        since = self.since.get(port, time.time() - self.window)
        try:
            r = await self.client.get(f"http://127.0.0.1:{port}/spans", params={"since": since}, timeout=1.5)
            sp = r.json()["spans"]
        except (httpx.HTTPError, ValueError, KeyError):
            return
        if sp:
            self.since[port] = max(s["end"] for s in sp)
        self.spans[service].extend(sp)
        for c in sp:
            if c["kind"] == "client":
                self.edges[(service, c["peer"])] += 1
                if c["error"]:
                    self.edge_errors[(service, c["peer"])] += 1

    def _read_logs(self):
        d = T.data_dir() / "logs"
        if not d.exists():
            return
        for f in d.glob("*-*.log"):
            svc = f.name.rsplit("-", 1)[0]
            if svc not in T.SERVICES:
                continue
            key = str(f)
            try:
                size = f.stat().st_size
                off = self.offsets.get(key)
                if off is None:  # first sight: start at the end, history is not news
                    self.offsets[key] = size
                    continue
                if size < off:
                    off = 0
                with f.open("rb") as fh:
                    fh.seek(off)
                    data = fh.read(size - off)
                cut = data.rfind(b"\n") + 1
                self.offsets[key] = off + cut
                for line in data[:cut].splitlines():
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    self.logs[svc].append((e.get("ts", time.time()), e.get("level", "INFO"), e.get("msg", "")))
            except OSError:
                continue

    async def tick(self) -> dict[str, dict]:
        reg = T.read_registry()
        now = time.time()
        jobs, keys = [], []
        for s in T.SERVICES:
            for p in reg.get(s, []):
                jobs.append(self._probe(p))
                keys.append((s, p))
                jobs.append(self._spans(s, p))
                keys.append(None)
        res = await asyncio.gather(*jobs)
        await asyncio.to_thread(self._read_logs)
        probes: dict[str, list] = collections.defaultdict(list)
        for k, r in zip(keys, res):
            if k:
                probes[k[0]].append((k[1], r))
        return {s: self._signals(s, probes.get(s, []), now) for s in T.SERVICES}

    def _signals(self, s: str, probes: list, now: float) -> dict:
        lo = now - self.window
        dq = self.spans[s]
        while dq and dq[0]["end"] < now - 60:
            dq.popleft()
        win = [x for x in dq if x["end"] >= lo]
        server = [x for x in win if x["kind"] == "server"]
        client = [x for x in win if x["kind"] == "client"]
        kids = collections.defaultdict(list)
        for c in client:
            kids[c["parent"]].append(c)
        errs = [x for x in server if x["status"] >= 500]
        self_errs = [x for x in errs if not any(c["error"] for c in kids.get(x["span"], []))]
        excl = [max(0.0, x["dur_ms"] - sum(c["dur_ms"] for c in kids.get(x["span"], []))) for x in server]
        peer_calls, peer_conn_err, peer_err = collections.Counter(), collections.Counter(), collections.Counter()
        for c in client:
            peer_calls[c["peer"]] += 1
            if c["error"]:
                peer_err[c["peer"]] += 1
                if c["status"] == 599:  # transport error: connection refused / timeout
                    peer_conn_err[c["peer"]] += 1
        logs = [x for x in self.logs[s] if x[0] >= lo]
        err_logs = [x for x in logs if x[1] in ("ERROR", "CRITICAL")]
        tmpls = collections.Counter(template(x[2]) for x in err_logs)
        new = [t for t in tmpls if t not in self.seen_templates[s]]
        up = [p for p, r in probes if r]
        n = len(server)
        return {
            "instances": len(probes),
            "instances_up": len(up),
            "probe_ok": bool(probes) and len(up) == len(probes),
            "rss_mb": max((r["rss_mb"] for _, r in probes if r), default=None),
            "config_version": max((r["config_version"] for _, r in probes if r), default=None),
            "requests": n,
            "rps": round(n / self.window, 2),
            "error_rate": round(len(errs) / n, 4) if n else 0.0,
            "self_error_rate": round(len(self_errs) / n, 4) if n else 0.0,
            "p95_ms": pct([x["dur_ms"] for x in server], 0.95),
            "excl_p95_ms": pct(excl, 0.95),
            "peer_calls": dict(peer_calls),
            "peer_errors": dict(peer_err),
            "peer_conn_errors": dict(peer_conn_err),
            "log_error_rate": round(len(err_logs) / self.window, 2),
            "error_templates": dict(tmpls.most_common(5)),
            "new_error_templates": new,
        }

    def learn_templates(self, s: str, snap: dict):
        """Called while the service is healthy: its current error templates become 'known'."""
        self.seen_templates[s].update(snap.get("error_templates", {}))

    def graph(self) -> list[dict]:
        return [
            {"from": a, "to": b, "calls": n, "errors": self.edge_errors[(a, b)]}
            for (a, b), n in sorted(self.edges.items())
        ]
