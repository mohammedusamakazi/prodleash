"""Who may propose and who may approve. Agents have tokens; people have a password or a company account."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

import yaml
from pydantic import Field, model_validator

from prodleash.change import Strict

SESSION_SECONDS = 8 * 3600


class Agent(Strict):
    token_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    version: str = Field(
        min_length=1, max_length=50
    )  # change it with the model, prompt or tools: trust starts again
    owner: str  # the person who runs the agent, and so may not approve what it proposes
    targets: tuple[str, ...]


class Person(Strict):
    """Signs in in exactly one way, so that nobody keeps a password after moving to the company account."""

    password: str | None = Field(default=None, pattern=r"^scrypt\$[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+$")
    email: str | None = Field(default=None, pattern=r"^[^@\s]+@[^@\s]+$")
    subject: str | None = Field(default=None, min_length=1)  # the provider's own id for this person (`sub`)

    @model_validator(mode="after")
    def one_way_in(self) -> Person:
        if sum(way is not None for way in (self.password, self.email, self.subject)) != 1:
            raise ValueError("a person has either a password, an email or a subject")
        return self


class Access(Strict):
    agents: dict[str, Agent] = {}
    people: dict[str, Person] = {}

    @model_validator(mode="after")
    def owners_are_known(self) -> Access:
        unknown = {a.owner for a in self.agents.values()} - set(self.people)
        if unknown:  # a misspelt owner would let the real one approve their own agent
            raise ValueError(f"agent owners who are not listed under people: {', '.join(sorted(unknown))}")
        # One account is one person. Otherwise a single person could give both approvals.
        accounts = [a for p in self.people.values() for a in (p.subject, p.email and p.email.lower()) if a]
        if len(accounts) != len(set(accounts)):
            raise ValueError("two people share one company account")
        return self

    def agent_for(self, token: str) -> str | None:
        digest = hashlib.sha256(token.encode()).hexdigest()
        found = [n for n, a in self.agents.items() if hmac.compare_digest(a.token_sha256, digest)]
        return found[0] if found else None

    def password_ok(self, name: str, password: str) -> bool:
        person = self.people.get(name)
        stored = (person and person.password) or _NOBODY  # takes the same time whether or not the name exists
        _, salt, _ = stored.split("$")
        return (
            hmac.compare_digest(hash_password(password, base64.b64decode(salt)), stored)
            and person is not None
            and person.password is not None
        )


def load_access(path: Path) -> Access:
    return Access.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(key).decode()}"


_NOBODY = hash_password(secrets.token_hex(16))


class Sessions:
    """Signed cookies. The form token is derived from the cookie, so another site cannot submit a form."""

    def __init__(self, secret: str) -> None:
        if len(secret) < 32:
            raise ValueError("PRODLEASH_SESSION_SECRET must have at least 32 characters")
        self._secret = secret.encode()

    def _sign(self, purpose: str, text: str) -> str:
        return hmac.new(self._secret, f"{purpose}:{text}".encode(), hashlib.sha256).hexdigest()

    def start(self, person: str, now: float | None = None) -> str:
        name = base64.urlsafe_b64encode(person.encode()).decode()
        body = f"{name}.{int((now or time.time()) + SESSION_SECONDS)}"
        return f"{body}.{self._sign('session', body)}"

    def person(self, cookie: str) -> str | None:
        body, _, signature = cookie.rpartition(".")
        if not body or not hmac.compare_digest(signature.encode(), self._sign("session", body).encode()):
            return None
        name, _, expires = body.partition(".")
        return base64.urlsafe_b64decode(name).decode() if int(expires) > time.time() else None

    def seal(self, values: list[str], seconds: int) -> str:
        """Values for a cookie that this browser can carry but not change. They are not secret from it."""
        text = json.dumps([int(time.time()) + seconds, *values])
        body = base64.urlsafe_b64encode(text.encode()).decode()
        return f"{body}.{self._sign('sealed', body)}"

    def unseal(self, cookie: str) -> list[str] | None:
        body, _, signature = cookie.rpartition(".")
        if not body or not hmac.compare_digest(signature.encode(), self._sign("sealed", body).encode()):
            return None
        expires, *values = json.loads(base64.urlsafe_b64decode(body))
        return values if expires > time.time() else None

    def form_token(self, cookie: str) -> str:
        return self._sign("form", cookie)
