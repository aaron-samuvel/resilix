"""Runs the demo services as plain local processes (no Docker needed) and performs the process-level
remediation actions: restart and scale. Instances are published in registry.json so callers can
load-balance across replicas. The supervisor never restarts anything on its own: healing is
Resilix's job, so "no healing" baselines stay honest."""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import time

import httpx
import psutil

from .demo import topology as T

log = logging.getLogger("resilix.supervisor")
MAX_REPLICAS = 3


class Instance:
    def __init__(self, service: str, port: int, proc: subprocess.Popen):
        self.service, self.port, self.proc = service, port, proc
        self.started = time.time()
        self.restarts = 0

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None

    def info(self) -> dict:
        rss = None
        if self.alive:
            try:
                rss = round(psutil.Process(self.proc.pid).memory_info().rss / 2**20, 1)
            except psutil.Error:
                pass
        return {
            "port": self.port,
            "pid": self.proc.pid,
            "alive": self.alive,
            "exit_code": self.proc.poll(),
            "rss_mb": rss,
            "restarts": self.restarts,
            "uptime_s": round(time.time() - self.started, 1),
        }


class Supervisor:
    def __init__(self, token: str = "", loadgen_rps: float = 0.0):
        self.token = token
        self.loadgen_rps = loadgen_rps
        self.instances: dict[str, list[Instance]] = {s: [] for s in T.SERVICES}
        self.loadgen: subprocess.Popen | None = None

    # ---------------- process management ----------------
    def _spawn(self, service: str, port: int) -> subprocess.Popen:
        env = {
            **os.environ,
            "SERVICE_NAME": service,
            "PORT": str(port),
            "RESILIX_SERVICE_TOKEN": self.token,
            "PYTHONUNBUFFERED": "1",
        }
        out = open(T.log_path(service, port), "a")  # noqa: SIM115 - handed to the child
        return subprocess.Popen(
            [sys.executable, "-m", "resilix.demo.service"], env=env, stdout=out, stderr=subprocess.STDOUT
        )

    def _publish(self):
        T.write_registry({s: [i.port for i in v] or [T.primary_port(s)] for s, v in self.instances.items()})

    def wait_healthy(self, service: str, port: int, timeout: float = 15.0) -> bool:
        t = time.time()
        while time.time() - t < timeout:
            try:
                if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            time.sleep(0.15)
        return False

    def start_all(self):
        from . import configstore

        configstore.init_defaults()
        for s in T.SERVICES:
            if not self.instances[s]:
                p = T.primary_port(s)
                self.instances[s].append(Instance(s, p, self._spawn(s, p)))
        self._publish()
        for s in T.SERVICES:
            self.wait_healthy(s, T.primary_port(s))
        if self.loadgen_rps > 0 and not self.loadgen:
            env = {**os.environ, "LOADGEN_RPS": str(self.loadgen_rps), "PORT": str(T.base_port() + 9)}
            out = open(T.data_dir() / "logs" / "loadgen.log", "a")  # noqa: SIM115
            self.loadgen = subprocess.Popen(
                [sys.executable, "-m", "resilix.demo.loadgen"], env=env, stdout=out, stderr=out
            )

    def _stop_proc(self, p: subprocess.Popen, timeout: float = 5.0):
        if p.poll() is None:
            p.send_signal(signal.SIGTERM)
            try:
                p.wait(timeout)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(5)

    def stop_all(self):
        if self.loadgen:
            self._stop_proc(self.loadgen)
            self.loadgen = None
        for v in self.instances.values():
            for i in v:
                self._stop_proc(i.proc)
            v.clear()

    def restart(self, service: str, port: int | None = None) -> dict:
        """Restart one instance (or all instances of the service). Returns per-port outcome."""
        out = {}
        for i in self.instances[service]:
            if port is not None and i.port != port:
                continue
            self._stop_proc(i.proc, timeout=3)
            i.proc = self._spawn(service, i.port)
            i.started = time.time()
            i.restarts += 1
            out[i.port] = self.wait_healthy(service, i.port)
        return out

    def scale(self, service: str, delta: int) -> list[int]:
        v = self.instances[service]
        if delta > 0 and len(v) < MAX_REPLICAS:
            used = {i.port for vv in self.instances.values() for i in vv}
            port = next(p for p in range(T.base_port() + 11, T.base_port() + 60) if p not in used)
            inst = Instance(service, port, self._spawn(service, port))
            if self.wait_healthy(service, port):
                v.append(inst)
            else:
                self._stop_proc(inst.proc)
        elif delta < 0 and len(v) > 1:
            inst = v.pop()
            self._publish()
            self._stop_proc(inst.proc)
        self._publish()
        return [i.port for i in v]

    def ports(self, service: str) -> list[int]:
        return [i.port for i in self.instances[service]]

    def status(self) -> dict:
        return {s: [i.info() for i in v] for s, v in self.instances.items()}

    def admin(self, service: str, path: str, body: dict | None = None, method: str = "POST", port: int | None = None):
        """Call an admin endpoint on every instance (or one) of a service. Returns {port: json|error}."""
        res = {}
        for p in [port] if port else self.ports(service):
            try:
                r = httpx.request(
                    method, f"http://127.0.0.1:{p}{path}", json=body, headers={"x-resilix-token": self.token}, timeout=3
                )
                res[p] = r.json() if r.status_code < 400 else {"error": r.status_code, "body": r.text[:200]}
            except httpx.HTTPError as ex:
                res[p] = {"error": type(ex).__name__}
        return res
