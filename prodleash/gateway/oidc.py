"""Sign-in through the company's own identity provider (OpenID Connect, code flow with PKCE).

The provider says who somebody is. Whether that person may approve is still decided by the access file.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

from prodleash.gateway.access import Access, Sessions

ALGORITHMS = ("RS256", "PS256", "ES256", "EdDSA")  # never "none", and never one that uses a shared secret
STATE_SECONDS = 600
CALLBACK = "/login/company/callback"


class SignInFailed(ValueError):
    """Said to the person in general terms. The detail goes to the log."""


@dataclass
class Provider:
    issuer: str
    client_id: str
    client_secret: str
    public_url: str  # where people open the approvals page
    http: httpx.Client = field(default_factory=lambda: httpx.Client(timeout=10))
    _about: dict[str, Any] = field(default_factory=dict)
    _keys: jwt.PyJWKSet | None = None
    _keys_read: float = 0.0

    def __post_init__(self) -> None:
        for url in (self.issuer, self.public_url):
            if not _secure(url):
                raise ValueError(f"{url} must start with https://")

    @classmethod
    def from_environment(cls) -> Provider | None:
        names = ("ISSUER", "CLIENT_ID", "CLIENT_SECRET", "PUBLIC_URL")
        values = [os.environ.get(f"PRODLEASH_OIDC_{name}", "") for name in names]
        if not any(values):
            return None
        if missing := [name for name, value in zip(names, values, strict=True) if not value]:
            raise ValueError(f"company sign-in also needs PRODLEASH_OIDC_{missing[0]}")
        issuer, client_id, client_secret, public_url = values
        return cls(issuer, client_id, client_secret, public_url.rstrip("/"))

    @property
    def redirect_uri(self) -> str:
        return self.public_url + CALLBACK

    def start(self, sessions: Sessions) -> tuple[str, str]:
        """Where to send the browser, and the cookie that ties the answer to this browser."""
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        question = {
            "response_type": "code", "client_id": self.client_id, "redirect_uri": self.redirect_uri,
            "scope": "openid email", "state": state, "nonce": nonce,
            "code_challenge": challenge, "code_challenge_method": "S256",
        }  # fmt: skip
        url = self._endpoint("authorization_endpoint")
        joined = f"{url}{'&' if urlsplit(url).query else '?'}{urlencode(question)}"
        return joined, sessions.seal([state, nonce, verifier], STATE_SECONDS)

    def finish(self, sessions: Sessions, cookie: str, state: str, code: str) -> dict[str, Any]:
        """The proven claims about the person, or SignInFailed."""
        started = sessions.unseal(cookie)
        if not started or not secrets.compare_digest(started[0].encode(), state.encode()):
            raise SignInFailed("the answer does not belong to a sign-in from this browser")
        _, nonce, verifier = started
        form = {
            "grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri,
            "client_id": self.client_id, "client_secret": self.client_secret, "code_verifier": verifier,
        }  # fmt: skip
        answer = self._json("POST", self._endpoint("token_endpoint"), data=form)
        claims = self._proven(str(answer.get("id_token", "")))
        if not secrets.compare_digest(str(claims.get("nonce", "")).encode(), nonce.encode()):
            raise SignInFailed("the token belongs to another sign-in")
        return claims

    def _proven(self, token: str) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(token)
            claims: dict[str, Any] = jwt.decode(
                token, self._key(str(header.get("kid", ""))), algorithms=list(ALGORITHMS),
                audience=self.client_id, issuer=self.issuer, leeway=30,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )  # fmt: skip
        except jwt.PyJWTError as error:
            raise SignInFailed(f"the token is not valid ({type(error).__name__})") from None
        several = isinstance(claims["aud"], list) and len(claims["aud"]) > 1
        if claims.get("azp", None if several else self.client_id) != self.client_id:
            raise SignInFailed("the token was made for another application")
        return claims

    def _key(self, kid: str) -> jwt.PyJWK:
        for _ in range(2):
            found = [k for k in (self._keys.keys if self._keys else []) if k.key_id == kid]
            if found:
                return found[0]
            # Providers change their keys. Look again, but not for every made-up key name.
            if self._keys and time.monotonic() - self._keys_read < 60:
                break
            self._keys = jwt.PyJWKSet.from_dict(self._json("GET", self._endpoint("jwks_uri")))
            self._keys_read = time.monotonic()
        raise SignInFailed("the token is signed with an unknown key")

    def _endpoint(self, name: str) -> str:
        if not self._about:
            about = self._json("GET", self.issuer.rstrip("/") + "/.well-known/openid-configuration")
            if about.get("issuer") != self.issuer:
                raise SignInFailed("the provider calls itself something other than PRODLEASH_OIDC_ISSUER")
            self._about = about
        url = str(self._about.get(name, ""))
        if not _secure(url):
            raise SignInFailed(f"the provider names no secure {name}")
        return url

    def _json(self, method: str, url: str, **options: Any) -> dict[str, Any]:
        try:
            response = self.http.request(method, url, **options)
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, json.JSONDecodeError) as error:
            raise SignInFailed(f"the provider did not answer properly ({type(error).__name__})") from None
        if not isinstance(body, dict):
            raise SignInFailed("the provider did not answer properly")
        return body


def _secure(url: str) -> bool:
    """HTTPS, or a test provider on this machine."""
    parts = urlsplit(url)
    return parts.scheme == "https" or (
        parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1")
    )


def person_for(access: Access, claims: dict[str, Any]) -> str | None:
    """Who in the access file this is. The address only counts if the provider has verified it."""
    email = str(claims.get("email", "")).lower() if claims.get("email_verified") is True else ""
    found = [
        name
        for name, person in access.people.items()
        if (person.subject and person.subject == claims.get("sub"))
        or (person.email and person.email.lower() == email)
    ]
    return found[0] if len(found) == 1 else None
