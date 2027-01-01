"""Company sign-in, against a made-up provider and, in CI, against a real one (Dex)."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from pydantic import ValidationError

from prodleash.gateway.access import Access, Sessions, hash_password
from prodleash.gateway.oidc import CALLBACK, Provider, person_for
from prodleash.gateway.service import Gateway
from prodleash.gateway.web import COOKIE, create_app

ISSUER = "https://login.example.com"
GOOD = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEOPLE = Access.model_validate(
    {
        "people": {
            "asha": {"email": "Asha@example.com"},
            "ben": {"subject": "id-of-ben"},
            "chen": {"password": hash_password("chen-pw")},
        }
    }
)


class FakeProvider:
    """Answers like an identity provider. `claims` and `key` let a test make it lie."""

    def __init__(self) -> None:
        self.claims: dict[str, Any] = {}
        self.key, self.kid, self.algorithm = GOOD, "k1", "RS256"
        self.about: dict[str, Any] = {}
        self.nonce = self.challenge = ""
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request.url.path)
        if request.url.path == "/.well-known/openid-configuration":
            names = {"authorization_endpoint": "auth", "token_endpoint": "token", "jwks_uri": "keys"}
            about = {"issuer": ISSUER, **{k: f"{ISSUER}/{v}" for k, v in names.items()}, **self.about}
            return httpx.Response(200, json=about)
        if request.url.path == "/keys":
            public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(GOOD.public_key()))
            return httpx.Response(200, json={"keys": [{**public, "kid": "k1", "alg": "RS256"}]})
        form = parse_qs(request.content.decode())
        assert form["client_secret"] == ["client-secret"] and len(form["code_verifier"][0]) >= 43
        now = int(time.time())
        claims = {
            "iss": ISSUER, "aud": "prodleash", "sub": "id-of-asha", "iat": now, "exp": now + 300,
            "nonce": self.nonce, "email": "asha@example.com", "email_verified": True, **self.claims,
        }  # fmt: skip
        claims = {k: v for k, v in claims.items() if v is not None}
        key: Any = self.key if self.algorithm == "RS256" else "x" * 32 if self.algorithm == "HS256" else None
        token = jwt.encode(claims, key, algorithm=self.algorithm, headers={"kid": self.kid})
        return httpx.Response(200, json={"id_token": token})


@pytest.fixture
def fake() -> FakeProvider:
    return FakeProvider()


def browser(provider: Provider | None, access: Access = PEOPLE) -> TestClient:
    gateway = Gateway(None, access, {}, None, None)  # type: ignore[arg-type]  # only sign-in is used
    app = create_app(gateway, Sessions("s" * 32), secure_cookie=False, provider=provider)
    return TestClient(app, base_url="http://localhost:8080", follow_redirects=False)


def provider_for(fake: FakeProvider) -> Provider:
    http = httpx.Client(transport=httpx.MockTransport(fake))
    return Provider(ISSUER, "prodleash", "client-secret", "http://localhost:8080", http)


def leave(client: TestClient, fake: FakeProvider) -> dict[str, str]:
    response = client.get("/login/company")
    assert response.status_code == 303
    sent = {k: v[0] for k, v in parse_qs(urlsplit(response.headers["location"]).query).items()}
    fake.nonce = sent["nonce"]
    return sent


def come_back(client: TestClient, state: str, code: str = "code") -> httpx.Response:
    return client.get(CALLBACK, params={"state": state, "code": code})


def signed_in_as(client: TestClient) -> str | None:
    return Sessions("s" * 32).person(client.cookies.get(COOKIE, "").strip(chr(34)))


def test_a_listed_person_is_signed_in(fake: FakeProvider) -> None:
    client = browser(provider_for(fake))
    sent = leave(client, fake)
    assert sent["code_challenge_method"] == "S256" and sent["redirect_uri"].endswith(CALLBACK)
    response = come_back(client, sent["state"])
    assert response.status_code == 200 and "Signed in as asha" in response.text
    assert signed_in_as(client) == "asha"
    assert "samesite=strict" in response.headers["set-cookie"].lower()


@pytest.mark.parametrize(
    "lie",
    [
        {"iss": "https://elsewhere.example.com"},
        {"aud": "another-app"},
        {"aud": ["prodleash", "another-app"]},
        {"aud": ["prodleash", "another-app"], "azp": "another-app"},
        {"exp": int(time.time()) - 3600},
        {"exp": None},
        {"sub": None},
        {"nonce": "of another sign-in"},
        {"nonce": None},
    ],
    ids=str,
)
def test_a_token_that_is_not_for_this_sign_in_is_refused(fake: FakeProvider, lie: dict[str, Any]) -> None:
    client = browser(provider_for(fake))
    sent = leave(client, fake)
    fake.claims = lie
    assert come_back(client, sent["state"]).status_code == 400
    assert signed_in_as(client) is None


@pytest.mark.parametrize(
    "forged", [{"key": OTHER}, {"kid": "k2"}, {"algorithm": "none"}, {"algorithm": "HS256"}], ids=str
)
def test_a_token_without_the_provider_s_signature_is_refused(
    fake: FakeProvider, forged: dict[str, Any]
) -> None:
    client = browser(provider_for(fake))
    sent = leave(client, fake)
    for name, value in forged.items():
        setattr(fake, name, value)
    assert come_back(client, sent["state"]).status_code == 400
    assert signed_in_as(client) is None


def test_an_answer_only_counts_in_the_browser_that_asked(fake: FakeProvider) -> None:
    provider = provider_for(fake)
    attacker, victim = browser(provider), browser(provider)
    sent = leave(attacker, fake)
    assert come_back(victim, sent["state"]).status_code == 400
    leave(victim, fake)
    assert come_back(victim, sent["state"]).status_code == 400
    assert signed_in_as(victim) is None
    assert "/token" not in fake.asked


@pytest.mark.parametrize(
    "claims",
    [
        {"email": "mallory@example.com"},
        {"email_verified": False},
        {"email_verified": None},
        {"email_verified": "true"},
        {"email": None},
    ],
    ids=str,
)
def test_who_is_not_listed_or_not_verified_gets_nothing(fake: FakeProvider, claims: dict[str, Any]) -> None:
    client = browser(provider_for(fake))
    sent = leave(client, fake)
    fake.claims = claims
    response = come_back(client, sent["state"])
    assert response.status_code == 403 and "not listed" in response.text
    assert signed_in_as(client) is None


def test_a_person_can_be_listed_by_the_provider_s_own_id() -> None:
    assert person_for(PEOPLE, {"sub": "id-of-ben"}) == "ben"
    assert person_for(PEOPLE, {"sub": "id-of-chen", "email": "", "email_verified": True}) is None


def test_a_person_with_a_company_account_has_no_password(fake: FakeProvider) -> None:
    client = browser(provider_for(fake))
    for password in ("", "None", "asha-pw"):
        answer = client.post("/login", data={"name": "asha", "password": password})
        assert answer.status_code in (401, 422)
    assert client.post("/login", data={"name": "chen", "password": "chen-pw"}).status_code == 303


def test_the_sign_in_page_shows_only_what_works(fake: FakeProvider) -> None:
    only_company = Access.model_validate({"people": {"asha": {"email": "asha@example.com"}}})
    page = browser(provider_for(fake), only_company).get("/").text
    assert "company account" in page and "password" not in page
    page = browser(None).get("/").text
    assert "company account" not in page and "password" in page
    assert browser(None).get("/login/company").status_code == 404


@pytest.mark.parametrize(
    "people",
    [
        {"asha": {}},
        {"asha": {"email": "a@example.com", "subject": "x"}},
        {"asha": {"email": "a@example.com"}, "ben": {"email": "A@example.com"}},
        {"asha": {"subject": "x"}, "ben": {"subject": "x"}},
    ],
    ids=str,
)
def test_one_account_is_one_person(people: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Access.model_validate({"people": people})


def test_a_provider_that_is_not_the_configured_one_is_refused(fake: FakeProvider) -> None:
    for about in ({"issuer": "https://elsewhere.example.com"}, {"authorization_endpoint": "http://x.com/a"}):
        fake.about = about
        assert browser(provider_for(fake)).get("/login/company").status_code == 400


def test_settings_must_be_complete_and_secure(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("ISSUER", "CLIENT_ID", "CLIENT_SECRET", "PUBLIC_URL"):
        monkeypatch.delenv(f"PRODLEASH_OIDC_{name}", raising=False)
    assert Provider.from_environment() is None
    monkeypatch.setenv("PRODLEASH_OIDC_ISSUER", ISSUER)
    with pytest.raises(ValueError, match="CLIENT_ID"):
        Provider.from_environment()
    with pytest.raises(ValueError, match="https"):
        Provider("http://login.example.com", "a", "b", "https://prodleash.example.com")


def test_a_made_up_key_name_does_not_make_us_ask_again_and_again(fake: FakeProvider) -> None:
    provider = provider_for(fake)
    fake.kid = "made-up"
    for _ in range(4):
        client = browser(provider)
        assert come_back(client, leave(client, fake)["state"]).status_code == 400
    assert fake.asked.count("/keys") == 1


@pytest.mark.skipif("PRODLEASH_TEST_DEX" not in os.environ, reason="needs Dex")
def test_signing_in_at_a_real_provider() -> None:
    provider = Provider(
        os.environ["PRODLEASH_TEST_DEX"], "prodleash", "ci-only-client", "http://localhost:8080"
    )
    client = browser(provider)
    with httpx.Client(follow_redirects=True) as elsewhere:
        form = elsewhere.get(client.get("/login/company").headers["location"])
        action = re.search(r'<form[^>]*action="([^"]+)"', form.text)
        target = form.url.join(action[1].replace("&amp;", "&")) if action else form.url
        login = {"login": "asha@example.com", "password": "ci-only-password"}
        answer = elsewhere.post(target, data=login, follow_redirects=False)
        while "localhost:8080" not in answer.headers["location"]:
            answer = elsewhere.get(answer.url.join(answer.headers["location"]), follow_redirects=False)
    back = client.get(answer.headers["location"])
    assert "Signed in as asha" in back.text and signed_in_as(client) == "asha"
    assert client.get(answer.headers["location"]).status_code == 400  # a code works once
