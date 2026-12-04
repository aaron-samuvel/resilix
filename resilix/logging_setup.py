from __future__ import annotations

import json
import logging
import sys
import time


class JsonFormatter(logging.Formatter):
    def format(self, r: logging.LogRecord) -> str:
        d = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(r.created)),
            "level": r.levelname,
            "logger": r.name,
            "msg": r.getMessage(),
        }
        d.update(getattr(r, "fields", {}))
        if r.exc_info:
            d["exc"] = self.formatException(r.exc_info)
        return json.dumps(d, default=str)


def setup_logging(fmt: str = "json", level: str = "INFO"):
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(
        JsonFormatter() if fmt == "json" else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    root = logging.getLogger()
    root.handlers[:] = [h]
    root.setLevel(level)
    for n in ("uvicorn", "uvicorn.error"):
        logging.getLogger(n).handlers[:] = []
        logging.getLogger(n).propagate = True
    logging.getLogger("httpx").setLevel(logging.WARNING)
