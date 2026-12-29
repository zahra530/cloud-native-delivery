"""A small service used to exercise the delivery pipeline.

Two endpoints are enough to show the parts that matter in Kubernetes: one that
reports health for the readiness and liveness probes, and one that reports the
build that is actually running, which is how you tell a rollout worked.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

from flask import Flask, jsonify

app = Flask(__name__)

STARTED_AT = datetime.now(timezone.utc)
VERSION = os.environ.get("APP_VERSION", "dev")
ENVIRONMENT = os.environ.get("ENVIRONMENT", "local")


@app.get("/healthz")
def healthz():
    """Liveness: is the process alive. Never checks dependencies."""
    return jsonify(status="ok"), 200


@app.get("/readyz")
def readyz():
    """Readiness: should this pod receive traffic."""
    return jsonify(status="ready", version=VERSION), 200


@app.get("/")
def index():
    uptime = (datetime.now(timezone.utc) - STARTED_AT).total_seconds()
    return jsonify(service="cloud-native-delivery", version=VERSION,
                   environment=ENVIRONMENT, uptime_seconds=round(uptime, 1))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
