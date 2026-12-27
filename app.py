import asyncio
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, Field

from catalogue import mcp, view_cart
from commerce import (
    Profile,
    authenticate,
    cities,
    digest,
    find,
    known,
    order,
    profile,
    session,
    tx,
    uid,
    user,
)
from genie import respond

remote = mcp.streamable_http_app()


@asynccontextmanager
async def lifespan(app):
    async with mcp.session_manager.run():
        yield


app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"))


class Credentials(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=180)
    password: str = Field(min_length=8, max_length=128)


class Signup(Credentials):
    profile: Profile


class Message(BaseModel):
    review_ref: str | None = Field(None, max_length=64)
    text: str = Field(min_length=1, max_length=600)


class Auth:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            req = Request(scope)
            path = req.url.path
            if path.startswith("/mcp") or path.startswith("/api/"):
                origin = req.headers.get("origin")
                if origin and origin not in [
                    "https://" + req.headers.get("host", ""),
                    "http://" + req.headers.get("host", ""),
                    os.getenv("INSPECTOR_ORIGIN"),
                ]:
                    return await JSONResponse({"detail": "Origin denied"}, 403)(
                        scope, receive, send
                    )
                if path not in [
                    "/api/eval/token",
                    "/api/signup",
                    "/api/login",
                    "/api/options",
                ]:
                    auth = req.headers.get("authorization", "")
                    owner = (
                        authenticate(auth[7:])
                        if auth.lower().startswith("bearer ")
                        else None
                    )
                    if not owner:
                        return await JSONResponse(
                            {"detail": "Invalid bearer token"},
                            401,
                            headers={"WWW-Authenticate": "Bearer"},
                        )(scope, receive, send)
                    uid.set(owner)
        await self.app(scope, receive, send)


app.add_middleware(Auth)


@app.get("/")
def home():
    return FileResponse("static/index.html")


@app.get("/api/options")
def options():
    return dict(cities=cities, allergens=sorted(known))


@app.post("/api/eval/token")
def fresh(p: Profile):
    with tx() as con:
        return session(
            con,
            con.execute(
                "insert into users(profile) values(?)", (p.model_dump_json(),)
            ).lastrowid,
        )


def hashpw(password, salt):
    return hashlib.scrypt(
        password.encode(), salt=salt, n=2**15, r=8, p=2, maxmem=67108864
    )


@app.post("/api/signup")
def signup(body: Signup):
    salt = secrets.token_bytes(16)
    password = salt + hashpw(body.password, salt)
    try:
        with tx() as con:
            return session(
                con,
                con.execute(
                    "insert into users(email,password,profile) values(?,?,?)",
                    (body.email.lower(), password, body.profile.model_dump_json()),
                ).lastrowid,
            )
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Email already registered")


@app.post("/api/login")
def login(body: Credentials):
    with tx() as con:
        row = con.execute(
            "select * from users where email=?", (body.email.lower(),)
        ).fetchone()
    stored = row["password"] if row else bytes(80)
    if (
        not hmac.compare_digest(hashpw(body.password, stored[:16]), stored[16:])
        or not row
    ):
        raise HTTPException(401, "Invalid login")
    with tx() as con:
        return session(con, row["id"])


@app.post("/api/logout")
def logout(request: Request):
    with tx() as con:
        con.execute(
            "delete from sessions where token=?",
            (digest(request.headers["authorization"][7:]),),
        )
    return {"ok": True}


@app.get("/api/profile")
def me():
    return profile()


@app.put("/api/profile")
def update(p: Profile):
    with tx() as con:
        con.execute(
            "update users set profile=?,cart='{}',dialog='{}',ticket=null where id=?",
            (p.model_dump_json(), uid.get()),
        )
    return p


@app.get("/api/orders")
def history():
    with tx() as con:
        return [
            order(r)
            for r in con.execute(
                "select * from orders where owner=? order by created desc limit 20",
                (uid.get(),),
            )
        ]


@app.get("/api/events")
async def events():
    async def stream():
        last = None
        for _ in range(120):
            with tx() as con:
                row = find(con)
                data = json.dumps(
                    dict(
                        cart=view_cart_data(con),
                        order=order(row).model_dump() if row else None,
                    )
                )
            yield ("data: " + data if data != last else ": keepalive") + "\n\n"
            last = data
            await asyncio.sleep(2)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )


def view_cart_data(con):
    from commerce import cart, current

    return cart(*current(user(con))).model_dump()


@app.post("/api/tools/{name}")
async def commerce(name: str, body: dict):
    try:
        result = await mcp.call_tool(name, body)
        return result[1]
    except Exception as e:
        raise HTTPException(400, str(e))


locks = [asyncio.Lock() for _ in range(64)]


@app.post("/api/chat")
async def chat(body: Message, request: Request):
    async def generate():
        q = asyncio.Queue()

        async def run():
            try:
                async with locks[uid.get() % 64]:
                    with tx() as con:
                        state = json.loads(user(con)["dialog"])
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app),
                        headers={"Authorization": request.headers["authorization"]},
                        trust_env=False,
                    ) as client:
                        async with (
                            streamable_http_client(
                                "http://localhost/mcp", http_client=client
                            ) as (read, write, _),
                            ClientSession(read, write) as s,
                        ):
                            await s.initialize()

                            async def call(name, **args):
                                await q.put(
                                    dict(
                                        tool=name,
                                        arguments={
                                            k: v
                                            for k, v in args.items()
                                            if not k.endswith("confirmation_id")
                                        },
                                    )
                                )
                                res = await s.call_tool(name, args)
                                if res.isError:
                                    raise ValueError(
                                        res.content[0].text.split(": ", 1)[-1]
                                    )
                                return res.structuredContent

                            try:
                                reply = await respond(
                                    body.text.strip(), state, call, body.review_ref
                                )
                            except ValueError as e:
                                reply = {"kind": "blocked", "message": str(e)}
                            with tx() as con:
                                con.execute(
                                    "update users set dialog=? where id=?",
                                    (json.dumps(state), uid.get()),
                                )
                            await q.put(dict(**reply, cart=view_cart().model_dump()))
            except Exception:
                import logging

                logging.exception("Chat failed")
                await q.put(
                    dict(
                        kind="error",
                        message="I lost the connection. Check your cart and orders before retrying.",
                    )
                )
            finally:
                await q.put(None)

        task = asyncio.create_task(run())
        try:
            while (event := await q.get()) is not None:
                if "message" in event:
                    for word in event["message"].split(" "):
                        yield json.dumps({"delta": word + " "}) + "\n"
                        await asyncio.sleep(0.012)
                yield json.dumps(event) + "\n"
        finally:
            await task

    return StreamingResponse(
        generate(),
        media_type="application/x-ndjson",
        headers={"X-Accel-Buffering": "no"},
    )


@app.post("/api/reset")
def reset():
    with tx() as con:
        con.execute("update users set dialog='{}',ticket=null where id=?", (uid.get(),))
    return {"ok": True}


app.mount("/", remote)
