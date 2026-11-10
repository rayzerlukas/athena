"""Minimal fake of the Telegram Bot API for end-to-end tests.

Implements what athena's bot uses (getMe, getUpdates long polling, sendMessage,
setMyCommands, deleteWebhook, ...) plus control endpoints for tests:

    POST   /_test/updates   {"chat_id": 42, "text": "/offen"}  queue a user message
    GET    /_test/messages                                     messages the bot sent
    GET    /_test/calls                                        all API method names called
    DELETE /_test                                              reset
    GET    /health

Run: python fake_telegram.py  (listens on 0.0.0.0:8081)
"""

import asyncio
import contextlib
import json
import time

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

BOT = {"id": 1000, "is_bot": True, "first_name": "athena", "username": "athena_test_bot"}

state: dict = {"updates": [], "messages": [], "calls": [], "next_update": 1, "next_message": 1}
new_update = asyncio.Event()


def ok(result) -> JSONResponse:
    return JSONResponse({"ok": True, "result": result})


async def params(request: Request) -> dict:
    """Bot API parameters come as JSON, form data or query string; values may be JSON."""
    data: dict = dict(request.query_params)
    body = await request.body()
    if body:
        if request.headers.get("content-type", "").startswith("application/json"):
            data.update(json.loads(body))
        else:
            data.update(dict(await request.form()))
    for key, value in list(data.items()):
        if isinstance(value, str):
            with contextlib.suppress(ValueError):
                data[key] = json.loads(value)
    return data


async def bot_method(request: Request) -> JSONResponse:
    method = request.path_params["method"]
    p = await params(request)
    state["calls"].append(method)

    if method == "getMe":
        return ok(BOT)
    if method == "getUpdates":
        offset = int(p.get("offset", 0) or 0)
        timeout = min(float(p.get("timeout", 0) or 0), 2.0)
        deadline = time.monotonic() + timeout
        while True:
            pending = [u for u in state["updates"] if u["update_id"] >= offset]
            if pending or time.monotonic() >= deadline:
                return ok(pending)
            new_update.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(new_update.wait(), deadline - time.monotonic())
    if method == "sendMessage":
        message = {
            "message_id": state["next_message"],
            "date": int(time.time()),
            "chat": {"id": int(p["chat_id"]), "type": "private"},
            "from": BOT,
            "text": p.get("text", ""),
        }
        state["next_message"] += 1
        state["messages"].append(
            {
                "chat_id": int(p["chat_id"]),
                "text": p.get("text", ""),
                "parse_mode": p.get("parse_mode"),
            }
        )
        return ok(message)
    # deleteWebhook, setMyCommands, close, logOut, ...: accept
    return ok(True)


async def queue_update(request: Request) -> JSONResponse:
    body = await request.json()
    chat_id, text = int(body["chat_id"]), body["text"]
    message = {
        "message_id": state["next_message"],
        "date": int(time.time()),
        "chat": {"id": chat_id, "type": "private", "first_name": "Test"},
        "from": {"id": chat_id, "is_bot": False, "first_name": "Test"},
        "text": text,
    }
    if text.startswith("/"):
        command = text.split()[0]
        message["entities"] = [{"type": "bot_command", "offset": 0, "length": len(command)}]
    state["next_message"] += 1
    update = {"update_id": state["next_update"], "message": message}
    state["next_update"] += 1
    state["updates"].append(update)
    new_update.set()
    return JSONResponse(update)


async def messages(_: Request) -> JSONResponse:
    return JSONResponse(state["messages"])


async def calls(_: Request) -> JSONResponse:
    return JSONResponse(state["calls"])


async def reset(_: Request) -> JSONResponse:
    state["messages"].clear()
    state["calls"].clear()
    return JSONResponse({"ok": True})


async def health(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


app = Starlette(
    routes=[
        Route("/bot{token}/{method}", bot_method, methods=["GET", "POST"]),
        Route("/_test/updates", queue_update, methods=["POST"]),
        Route("/_test/messages", messages),
        Route("/_test/calls", calls),
        Route("/_test", reset, methods=["DELETE"]),
        Route("/health", health),
    ]
)

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8081, log_level="warning")
