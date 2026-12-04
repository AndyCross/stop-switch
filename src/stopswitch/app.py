"""The HTTP service: cases in, recommendations out, and a Stop button.

On Azure, Container Apps authentication (Easy Auth) sits in front: every
request carries a validated Entra identity in X-MS-CLIENT-PRINCIPAL-NAME, and
Easy Auth strips that header from anything a client sends. Locally, the
operator is whoever X-Operator says, which is only safe on your own machine.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from importlib import resources

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from .config import Settings
from .gate import Gate
from .models import Case

logging.basicConfig(level=logging.INFO, format="%(message)s")


class CaseIn(BaseModel):
    id: str = Field(min_length=1, max_length=200)
    cv: str = Field(min_length=1, max_length=50_000)
    criteria: list[str] = Field(min_length=1)


class Reason(BaseModel):
    reason: str = ""


class NoticeSent(BaseModel):
    reference: str = Field(min_length=1)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    store = settings.store()
    policy = settings.policy()
    screener, observer = settings.models(policy)
    gate = Gate(store, screener, observer, policy)
    tasks: set[asyncio.Task] = set()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await asyncio.to_thread(store.init)
        gate.queue.start()
        yield
        await gate.queue.stop()

    app = FastAPI(title="stop-switch", lifespan=lifespan)
    app.state.gate = gate

    def who(request: Request) -> str | None:
        if settings.auth == "easyauth":
            return request.headers.get("x-ms-client-principal-name")
        return request.headers.get("x-operator")

    def operator(request: Request) -> str:
        name = who(request)
        if not name:
            raise HTTPException(401, "sign in first")
        if name.lower() not in settings.operators:
            raise HTTPException(403, f"{name} is not a named operator for this system")
        return name

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/", response_class=HTMLResponse)
    def console():
        return resources.files("stopswitch").joinpath("static/index.html").read_text()

    @app.get("/api/status")
    def status(request: Request):
        s = store.status()
        name = who(request)
        return {**s.__dict__, "you": name, "operator": bool(name and name.lower() in settings.operators)}

    @app.post("/api/cases", status_code=202)
    async def submit(case: CaseIn):
        c = Case(case.id, case.cv, case.criteria)
        t = asyncio.create_task(gate.screen(c))
        tasks.add(t)
        t.add_done_callback(tasks.discard)
        await asyncio.sleep(0)  # let admission run, so a duplicate id fails here
        if t.done() and t.exception():
            raise HTTPException(409, "case already received")
        return {"id": case.id, "accepted": True}

    @app.get("/api/recommendations")
    def recommendations():
        return store.recommendations()

    @app.get("/api/manual")
    def manual():
        return store.manual()

    @app.get("/api/events")
    def events():
        return store.events()

    @app.get("/api/incidents")
    def incidents():
        return store.incidents()

    @app.get("/api/acceptance")
    def acceptance():
        return store.acceptance()

    @app.post("/api/stop")
    def stop(body: Reason, request: Request):
        name = operator(request)
        stopped = gate.stop(name, body.reason.strip() or "operator stop")
        return {"stopped": stopped, **store.status().__dict__}

    @app.post("/api/resume")
    def resume(body: Reason, request: Request):
        name = operator(request)
        if not body.reason.strip():
            raise HTTPException(400, "a restart needs a recorded reason")
        return gate.resume(name, body.reason.strip()).__dict__

    @app.post("/api/incidents/{incident_id}/notices/{to}")
    def notice_sent(incident_id: int, to: str, body: NoticeSent, request: Request):
        name = operator(request)
        try:
            return store.mark_notice_sent(incident_id, to, name, body.reference)
        except KeyError:
            raise HTTPException(404, "no such incident or notice")

    return app
