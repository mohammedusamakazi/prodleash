"""A small Kubernetes API client: reads, and dry runs. It has no method that changes anything."""

from __future__ import annotations

from collections.abc import Generator, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx


class ApiError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"{status}: {message}")
        self.status = status


class TokenFile(httpx.Auth):
    """Reads the token for every request: inside a cluster, Kubernetes replaces the file before it expires."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        token = self._path.read_text(encoding="utf-8").strip()
        request.headers["Authorization"] = f"Bearer {token}"
        yield request


class KubeApi:
    def __init__(self, http: httpx.Client) -> None:
        self._http = http
        self._resources: dict[str, dict[str, tuple[str, bool]]] = {}

    @classmethod
    def connect(cls, url: str, ca_file: Path, token_file: Path) -> KubeApi:
        import ssl

        context = ssl.create_default_context(cafile=str(ca_file))
        return cls(httpx.Client(base_url=url, auth=TokenFile(token_file), verify=context, timeout=10))

    def _send(self, method: str, path: str, **options: Any) -> dict[str, Any]:
        try:
            response = self._http.request(method, path, **options)
        except (httpx.HTTPError, OSError) as error:  # OSError: the token file could not be read
            raise ApiError(0, f"cannot reach the cluster ({type(error).__name__})") from error
        if response.is_success:
            body: dict[str, Any] = response.json()
            return body
        try:
            message = str(response.json().get("message", ""))[:300]
        except ValueError:
            message = "no details"
        raise ApiError(response.status_code, message)

    def resource(self, api_version: str, kind: str) -> tuple[str, bool]:
        """(plural name, is it namespaced?), as the cluster itself describes the kind."""
        if api_version not in self._resources:
            listing = self._send("GET", _root(api_version))
            self._resources[api_version] = {
                r["kind"]: (r["name"], bool(r["namespaced"]))
                for r in listing.get("resources", [])
                if "/" not in r["name"]
            }
        try:
            return self._resources[api_version][kind]
        except KeyError:
            raise ApiError(404, f"the cluster has no kind {kind} in {api_version}") from None

    def path(self, api_version: str, kind: str, namespace: str | None, name: str | None = None) -> str:
        plural, namespaced = self.resource(api_version, kind)
        parts = [_root(api_version)]
        if namespaced and namespace:
            parts.append(f"namespaces/{quote(namespace, safe='')}")
        parts.append(plural)
        if name:
            parts.append(quote(name, safe=""))
        return "/".join(parts)

    def get(self, api_version: str, kind: str, namespace: str | None, name: str) -> dict[str, Any]:
        return self._send("GET", self.path(api_version, kind, namespace, name))

    def list(self, api_version: str, kind: str) -> Iterator[dict[str, Any]]:
        """Every object of a kind, in all namespaces."""
        path, page = self.path(api_version, kind, None), ""
        while True:
            body = self._send("GET", path, params={"limit": "500", **({"continue": page} if page else {})})
            yield from body.get("items") or []
            page = (body.get("metadata") or {}).get("continue") or ""
            if not page:
                return

    def dry_run_patch(
        self, api_version: str, kind: str, namespace: str | None, name: str, patch: dict[str, Any]
    ) -> dict[str, Any]:
        return self._send(
            "PATCH",
            self.path(api_version, kind, namespace, name),
            params={"dryRun": "All"},
            json=patch,
            headers={"Content-Type": "application/merge-patch+json"},
        )

    def dry_run_create(
        self, api_version: str, kind: str, namespace: str | None, manifest: dict[str, Any]
    ) -> dict[str, Any]:
        path = self.path(api_version, kind, namespace)
        return self._send("POST", path, params={"dryRun": "All"}, json=manifest)


def _root(api_version: str) -> str:
    return f"/apis/{api_version}" if "/" in api_version else f"/api/{api_version}"
