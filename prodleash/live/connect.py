"""Connection settings, from the environment. The token is read from a file and never logged."""

from __future__ import annotations

import os
from pathlib import Path

import httpx

from prodleash.live.api import KubeApi
from prodleash.live.traffic import DEFAULT_QUERY, Traffic


def connect() -> tuple[KubeApi, Traffic]:
    try:
        url, ca, token = (os.environ[f"PRODLEASH_KUBE_{x}"] for x in ("URL", "CA_FILE", "TOKEN_FILE"))
    except KeyError as missing:
        raise ValueError(f"{missing.args[0]} is not set") from None
    if not url.startswith("https://"):
        raise ValueError("PRODLEASH_KUBE_URL must use https")
    prometheus = os.environ.get("PRODLEASH_PROMETHEUS_URL")
    http = httpx.Client(base_url=prometheus, timeout=5) if prometheus else None
    query = os.environ.get("PRODLEASH_TRAFFIC_QUERY", DEFAULT_QUERY)
    return KubeApi.connect(url, Path(ca), Path(token)), Traffic(http, query)
