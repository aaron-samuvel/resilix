"""Root-cause localisation: rank services by evidence that the fault *originates* there.

Signals are attributed along the call graph learned from trace spans:
  * a service that is down is blamed through its callers' transport errors (connection refused),
  * errors are split into self-originated (no failing child call) and propagated (a child call failed),
  * latency uses exclusive time (span time minus time spent in child calls), so slow leaves are not
    hidden behind the callers that wait for them.
In the spirit of MicroRCA / CloudRanger (graph + anomaly propagation), but deterministic and cheap.
"""

from __future__ import annotations


def rank(snaps: dict[str, dict], anomalies: dict[str, dict], baselines: dict[str, dict]) -> list[dict]:
    scores: dict[str, float] = {s: 0.0 for s in snaps}
    why: dict[str, list[str]] = {s: [] for s in snaps}
    for s, x in snaps.items():
        a = anomalies.get(s, {})
        if "probe_down" in a or not x["probe_ok"]:
            scores[s] += 4.0
            why[s].append(f"health probe failing ({x['instances_up']}/{x['instances']} up)")
        if x["self_error_rate"] >= 0.05:
            scores[s] += 3.0 * x["self_error_rate"] + 0.5
            why[s].append(f"self-originated error rate {x['self_error_rate']:.0%}")
        prop = x["error_rate"] - x["self_error_rate"]
        if prop >= 0.05:
            why[s].append(f"propagated errors {prop:.0%} (a downstream call failed)")
        for peer, n in x.get("peer_conn_errors", {}).items():
            calls = max(1, x["peer_calls"].get(peer, n))
            if peer in scores and n / calls >= 0.2:
                scores[peer] += 3.0 * n / calls
                why[peer].append(f"{s} cannot connect to it ({n}/{calls} calls failed)")
        base = (baselines.get(s) or {}).get("p95_ms")
        if x.get("excl_p95_ms") is not None and base:
            ratio = x["excl_p95_ms"] / max(base, 5.0)
            if ratio > 2.0:
                scores[s] += min(3.0, ratio - 1.0)
                why[s].append(f"exclusive p95 {x['excl_p95_ms']:.0f} ms vs ~{base:.0f} ms baseline")
        if "rss_growth" in a or "rss_mb" in a:
            scores[s] += 2.5
            why[s].append(f"memory growing (rss {x.get('rss_mb')} MB)")
        if x.get("log_error_rate", 0) >= 0.5 and x["self_error_rate"] >= 0.05:
            scores[s] += 0.5
            why[s].append(f"{x['log_error_rate']}/s error logs")
        if a and not why[s]:
            scores[s] += 0.25
            why[s].append("anomalous: " + ", ".join(a))
    out = [{"service": s, "score": round(v, 3), "evidence": why[s]} for s, v in scores.items()]
    out.sort(key=lambda r: -r["score"])
    return out
