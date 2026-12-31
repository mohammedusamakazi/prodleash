"""Current request rate of a Service, from Prometheus."""

from __future__ import annotations

import math

import httpx

DEFAULT_QUERY = 'sum(rate(http_requests_total{namespace="NAMESPACE",service="SERVICE"}[1m]))'


class Traffic:
    def __init__(self, http: httpx.Client | None, query: str = DEFAULT_QUERY) -> None:
        self._http = http
        self._query = query

    def of(self, namespace: str, service: str) -> float | None:
        """Requests per second, or None when it is not known. A missing series is not the same as zero."""
        if self._http is None:
            return None
        query = self._query.replace("NAMESPACE", namespace).replace("SERVICE", service)
        try:
            response = self._http.get("/api/v1/query", params={"query": query})
            response.raise_for_status()
            result = response.json()["data"]["result"]
            value = float(result[0]["value"][1])
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
            return None
        return value if math.isfinite(value) and value >= 0 else None
