"""The gateway's web server: a small API for agents and the approvals page for people."""

from __future__ import annotations

import logging
import os
import time
from collections import defaultdict
from pathlib import Path
from typing import Annotated, Any

import psycopg
from fastapi import Body, Depends, FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from prodleash.autonomy import VERIFIED_NEEDED, Level
from prodleash.gateway.access import SESSION_SECONDS, Sessions
from prodleash.gateway.oidc import CALLBACK, STATE_SECONDS, Provider, SignInFailed, person_for
from prodleash.gateway.service import NEEDED, Gateway, NotAllowed
from prodleash.gateway.store import Row, expire
from prodleash.gateway.trust import Key, overview, set_stopped, stopped_by
from prodleash.impact import MEANING, Impact, Outcome
from prodleash.live.api import ApiError
from prodleash.live.plan import Refused

COOKIE = "prodleash_session"
STARTED = "prodleash_sign_in"  # lives from leaving for the provider until coming back
log = logging.getLogger("prodleash")
MAX_BODY = 64 * 1024  # an approver has to be able to read it
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self';"
    " frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def create_app(
    gateway: Gateway, sessions: Sessions, secure_cookie: bool = True, provider: Provider | None = None
) -> FastAPI:
    app = FastAPI(title="ProdLeash", docs_url=None, redoc_url=None, openapi_url=None)
    pages = Jinja2Templates(directory=Path(__file__).parent / "templates")
    failures: dict[str, list[float]] = defaultdict(list)

    @app.middleware("http")
    async def limits(request: Request, call_next: Any) -> Response:
        size = request.headers.get("content-length", "0")
        if "transfer-encoding" in request.headers or not size.isdigit() or int(size) > MAX_BODY:
            return JSONResponse({"error": "request too large"}, 413)
        response: Response = await call_next(request)
        response.headers.update(HEADERS)
        return response

    @app.exception_handler(psycopg.OperationalError)
    async def no_database(request: Request, error: Exception) -> Response:
        return JSONResponse({"error": "the database is not available, so nothing was changed"}, 503)

    def agent(authorization: Annotated[str, Header()] = "") -> str:
        scheme, _, token = authorization.partition(" ")
        name = gateway.access.agent_for(token) if scheme.lower() == "bearer" else None
        if name is None:
            raise HTTPException(401, "unknown agent")
        return name

    known_agent = Depends(agent)

    @app.get("/health")
    def health() -> dict[str, bool]:
        with gateway.store.transaction() as db:
            db.execute("select 1")
        return {"ok": True}

    @app.post("/api/changes")
    def propose(body: Annotated[dict[str, Any], Body()], name: str = known_agent) -> Response:
        try:
            return JSONResponse(_for_agent(gateway.propose(name, body)), 201)
        except ValidationError as error:
            problems = [{"where": e["loc"], "problem": e["msg"]} for e in error.errors()]
            return JSONResponse({"error": "not a valid proposal", "problems": problems}, 422)
        except Refused as error:
            return JSONResponse({"error": str(error)}, 409)
        except ApiError as error:
            return JSONResponse({"error": f"the cluster could not be read: {error}"}, 503)

    @app.get("/api/changes/{change_id}")
    def status(change_id: int, name: str = known_agent) -> dict[str, Any]:
        row = _one(change_id)
        if row is None or row["agent"] != name:
            raise HTTPException(404, "no such change")
        return _for_agent(row)

    def _one(change_id: int) -> Row | None:
        with gateway.store.transaction() as db:
            expire(db)
            return db.execute("select * from changes where id = %s", (change_id,)).fetchone()

    def person(request: Request) -> str | None:
        name = sessions.person(request.cookies.get(COOKIE, ""))
        return name if name in gateway.access.people else None

    def page(request: Request, name: str, status_code: int = 200, **values: Any) -> HTMLResponse:
        form = sessions.form_token(request.cookies.get(COOKIE, ""))
        ways = {
            "company": provider is not None,
            "passwords": any(p.password for p in gateway.access.people.values()),
        }
        context = {"person": person(request), "form_token": form, **ways, **values}
        return pages.TemplateResponse(request, name, context, status_code=status_code)

    @app.get("/")
    def home(request: Request) -> Response:
        if person(request) is None:
            return page(request, "login.html")
        with gateway.store.transaction() as db:
            expire(db)
            rows = db.execute(
                "select * from changes order by (status = 'waiting') desc, id desc limit 50"
            ).fetchall()
            stopped = stopped_by(db)
        return page(request, "list.html", rows=rows, stopped=stopped)

    @app.post("/login")
    def login(request: Request, name: Annotated[str, Form()], password: Annotated[str, Form()]) -> Response:
        recent = [t for t in failures[name] if t > time.monotonic() - 300]
        if len(recent) >= 5:
            return page(request, "login.html", 429, problem="Too many attempts. Try again in five minutes.")
        if not gateway.access.password_ok(name, password):
            if name in gateway.access.people:
                failures[name] = [*recent, time.monotonic()]
            return page(request, "login.html", 401, problem="Wrong name or password.")
        return signed_in(RedirectResponse("/", 303), name)

    def signed_in(response: Response, name: str) -> Response:
        response.set_cookie(
            COOKIE, sessions.start(name), max_age=SESSION_SECONDS,
            httponly=True, secure=secure_cookie, samesite="strict",
        )  # fmt: skip
        return response

    def not_signed_in(request: Request, error: SignInFailed) -> Response:
        log.warning("company sign-in failed: %s", error)
        return page(request, "login.html", 400, problem="The company sign-in did not work. Please try again.")

    @app.get("/login/company")
    def leave_for_provider(request: Request) -> Response:
        if provider is None:
            raise HTTPException(404, "company sign-in is not set up")
        try:
            url, started = provider.start(sessions)
        except SignInFailed as error:
            return not_signed_in(request, error)
        response = RedirectResponse(url, 303)
        response.set_cookie(  # "lax", because the browser comes back from another site
            STARTED, started, max_age=STATE_SECONDS, path=CALLBACK,
            httponly=True, secure=secure_cookie, samesite="lax",
        )  # fmt: skip
        return response

    @app.get(CALLBACK)
    def back_from_provider(request: Request, state: str = "", code: str = "", error: str = "") -> Response:
        if provider is None:
            raise HTTPException(404, "company sign-in is not set up")
        try:
            if error or not code:
                raise SignInFailed("the provider refused")
            claims = provider.finish(sessions, request.cookies.get(STARTED, ""), state, code)
        except SignInFailed as problem:
            return not_signed_in(request, problem)
        name = person_for(gateway.access, claims)
        if name is None:
            log.warning("signed in at the provider, but not listed: sub=%r", claims["sub"])
            return page(request, "login.html", 403, problem="Your account is not listed as an approver here.")
        # A page, not a redirect: when a redirect began at another site, browsers hold back a strict cookie.
        response = signed_in(page(request, "welcome.html", who=name), name)
        response.delete_cookie(STARTED, path=CALLBACK)
        return response

    @app.get("/changes/{change_id}")
    def show(request: Request, change_id: int, problem: str = "") -> Response:
        name = person(request)
        if name is None:
            return page(request, "login.html")
        row = _one(change_id)
        if row is None:
            raise HTTPException(404, "no such change")
        with gateway.store.transaction() as db:
            given = db.execute(
                "select person from approvals where change_id = %s order by at", (change_id,)
            ).fetchall()
        approvers = [g["person"] for g in given]
        return page(
            request, "change.html", 409 if problem else 200, c=row, approvers=approvers, problem=problem,
            meaning=MEANING[Impact[row["impact"]]],
            needed=NEEDED.get(Outcome[row["outcome"]], 0),
            owner=gateway.owner(row["agent"]),
            may_approve=gateway.owner(row["agent"]) != name and name not in approvers,
        )  # fmt: skip

    @app.post("/changes/{change_id}")
    def answer(
        request: Request, change_id: int, seal: Annotated[str, Form()], form_token: Annotated[str, Form()],
        decision: Annotated[str, Form(pattern="^(approve|reject)$")],
    ) -> Response:  # fmt: skip
        name = signed(request, form_token)
        try:
            gateway.answer(change_id, name, seal, decision == "approve")
        except NotAllowed as error:
            return show(request, change_id, f"Not recorded: {error}.")
        return RedirectResponse(f"/changes/{change_id}", 303)

    def signed(request: Request, form_token: str) -> str:
        name = person(request)
        if name is None or form_token != sessions.form_token(request.cookies.get(COOKIE, "")):
            raise HTTPException(403, "please sign in again")
        return name

    @app.post("/changes/{change_id}/wrong")
    def wrong(request: Request, change_id: int, form_token: Annotated[str, Form()]) -> Response:
        name = signed(request, form_token)
        try:
            gateway.mark_wrong(change_id, name)
        except NotAllowed as error:
            return show(request, change_id, f"Not recorded: {error}.")
        return RedirectResponse(f"/changes/{change_id}", 303)

    @app.get("/trust")
    def trust(request: Request, problem: str = "") -> Response:
        if person(request) is None:
            return page(request, "login.html")
        with gateway.store.transaction() as db:
            rows = [{**r, "owner": gateway.owner(r["key"].agent)} for r in overview(db)]
        code = 409 if problem else 200
        return page(request, "trust.html", code, rows=rows, needed=VERIFIED_NEEDED, problem=problem)

    @app.post("/trust")
    def raise_trust(
        request: Request, agent: Annotated[str, Form()], version: Annotated[str, Form()],
        action: Annotated[str, Form()], environment: Annotated[str, Form()],
        seen: Annotated[int, Form(ge=0, le=2)], form_token: Annotated[str, Form()],
    ) -> Response:  # fmt: skip
        name = signed(request, form_token)
        try:
            gateway.raise_trust(Key(agent, version, action, environment), name, Level(seen))
        except NotAllowed as error:
            return trust(request, f"Not changed: {error}.")
        return RedirectResponse("/trust", 303)

    @app.post("/stop")
    def stop(
        request: Request,
        form_token: Annotated[str, Form()],
        to: Annotated[str, Form(pattern="^(stop|resume)$")],
    ) -> Response:
        name = signed(request, form_token)
        with gateway.store.transaction() as db:
            set_stopped(db, name, to == "stop")
        return RedirectResponse("/", 303)

    return app


def _for_agent(row: Row) -> dict[str, Any]:
    """What an agent may know: the decision and why. Not who approves, so it has nobody to talk to."""
    keys = ("id", "status", "target", "environment", "impact", "outcome", "result")
    return {
        **{k: row[k] for k in keys},
        "reasons": row["shown"]["reasons"],
        "expires_at": str(row["expires_at"]),
        **({"commit": row["shown"]["commit"]} if row["shown"].get("commit") else {}),
    }


def session_secret() -> str:
    try:
        return os.environ["PRODLEASH_SESSION_SECRET"]
    except KeyError:
        raise ValueError("PRODLEASH_SESSION_SECRET is not set") from None
