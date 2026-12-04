"""Prometheus text exposition for the control plane (no client library needed)."""

from __future__ import annotations

BUCKETS = (1, 2, 5, 10, 15, 20, 30, 45, 60, 120, 300)


def _esc(v) -> str:
    return str(v).replace("\\", "\\\\").replace('"', '\\"')


def prometheus(engine, uptime_s: float) -> str:
    L: list[str] = []

    def m(name, typ, help_, samples):
        L.append(f"# HELP {name} {help_}")
        L.append(f"# TYPE {name} {typ}")
        for labels, v in samples:
            lab = ",".join(f'{k}="{_esc(x)}"' for k, x in labels.items())
            L.append(f"{name}{{{lab}}} {v}" if lab else f"{name} {v}")

    snaps, anoms = engine.snaps, engine.anoms
    m(
        "resilix_service_up",
        "gauge",
        "1 if every instance of the service passes its health probe",
        [({"service": s}, int(x["probe_ok"])) for s, x in snaps.items()],
    )
    m(
        "resilix_service_instances",
        "gauge",
        "running instances (replicas) per service",
        [({"service": s}, x["instances"]) for s, x in snaps.items()],
    )
    m(
        "resilix_service_error_rate",
        "gauge",
        "5xx share of server spans in the window",
        [({"service": s}, x["error_rate"]) for s, x in snaps.items()],
    )
    m(
        "resilix_service_p95_ms",
        "gauge",
        "p95 server span latency in the window",
        [({"service": s}, x["p95_ms"] or 0) for s, x in snaps.items()],
    )
    m(
        "resilix_service_rss_mb",
        "gauge",
        "max resident memory of the service's instances",
        [({"service": s}, x["rss_mb"] or 0) for s, x in snaps.items()],
    )
    m(
        "resilix_service_anomalous_signals",
        "gauge",
        "number of anomalous signals right now",
        [({"service": s}, len(anoms.get(s, {}))) for s in snaps],
    )
    m(
        "resilix_incidents_total",
        "counter",
        "incidents by outcome",
        [
            ({"outcome": k.removeprefix("incidents_")}, v)
            for k, v in sorted(engine.counters.items())
            if k.startswith("incidents_")
        ],
    )
    m(
        "resilix_actions_total",
        "counter",
        "remediation actions by outcome",
        [({"action": a, "outcome": o}, v) for (a, o), v in sorted(engine.action_counts.items())],
    )
    m(
        "resilix_llm_diagnoses_total",
        "counter",
        "LLM diagnoses: ok or fell back to rules",
        [({"outcome": k.removeprefix("llm_")}, v) for k, v in sorted(engine.counters.items()) if k.startswith("llm_")],
    )
    m("resilix_active_incident", "gauge", "1 while an incident is open", [({}, int(engine.active is not None))])
    d = sorted(engine.durations)
    L.append("# HELP resilix_incident_duration_seconds detection-to-recovery time of resolved incidents")
    L.append("# TYPE resilix_incident_duration_seconds histogram")
    for b in BUCKETS:
        L.append(f'resilix_incident_duration_seconds_bucket{{le="{b}"}} {sum(1 for x in d if x <= b)}')
    L.append(f'resilix_incident_duration_seconds_bucket{{le="+Inf"}} {len(d)}')
    L.append(f"resilix_incident_duration_seconds_sum {round(sum(d), 3)}")
    L.append(f"resilix_incident_duration_seconds_count {len(d)}")
    m("resilix_uptime_seconds", "gauge", "control plane uptime", [({}, round(uptime_s, 1))])
    return "\n".join(L) + "\n"
