from __future__ import annotations

import logging
import os
from typing import List, Optional

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from . import db
from .ratelimit import RateLimiter, client_ip
from .rooms import (
    DEFAULT_ROUND_SECONDS,
    MAX_ROUND_SECONDS,
    MIN_ROUND_SECONDS,
    generate_code,
    manager,
)

# Generous for real play (a host makes a handful of games an evening), tight
# enough that a script cannot fill the database or memory.
create_game_limiter = RateLimiter(limit=12, window_seconds=60)
create_game_hourly = RateLimiter(limit=80, window_seconds=3600)
# Connection attempts, to blunt socket-churn abuse.
socket_limiter = RateLimiter(limit=60, window_seconds=60)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("loadoutdraft")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = FastAPI(title="LoadoutDraft")
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))
app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")


def absolute_url(request: Request, path: str) -> str:
    """Absolute URL that survives a TLS-terminating proxy.

    Social scrapers need https:// for og:image — an http:// image on an https://
    page is dropped as mixed content, which silently kills the link preview.
    The platform proxy forwards over plain http, so the original scheme only
    survives in X-Forwarded-Proto.
    """
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    proto = proto.split(",")[0].strip() or "https"
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    host = host.split(",")[0].strip()
    return f"{proto}://{host}{path}"


templates.env.globals["absolute_url"] = absolute_url


@app.on_event("startup")
async def on_startup():
    db.init_db()
    # Evicts idle rooms so memory does not grow for the life of the process.
    manager.start_sweeper()


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    categories = db.get_catalog()
    subcategory_count = sum(len(c["subcategories"]) for c in categories)
    item_count = sum(s["itemCount"] for c in categories for s in c["subcategories"])
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "categories": categories,
            "subcategory_count": subcategory_count,
            "item_count": item_count,
        },
    )


@app.get("/create", response_class=HTMLResponse)
def create_page(request: Request):
    return templates.TemplateResponse("create.html", {"request": request, "categories": db.get_catalog()})


@app.get("/join", response_class=HTMLResponse)
def join_page(request: Request):
    return templates.TemplateResponse("join.html", {"request": request})


@app.get("/room/{code}", response_class=HTMLResponse)
def room_page(request: Request, code: str):
    return templates.TemplateResponse("room.html", {"request": request, "code": code.upper()})


@app.get("/api/catalog")
def api_catalog():
    return db.get_catalog()


MIN_CUSTOM_ITEMS = 4
MAX_CUSTOM_ITEMS = 60
MAX_ITEM_NAME_LEN = 60


class CreateGameBody(BaseModel):
    budget: int = Field(ge=5, le=999)
    slots: int = Field(ge=1, le=10)
    maxPlayers: int = Field(ge=2, le=4)
    roundSeconds: int = Field(default=DEFAULT_ROUND_SECONDS, ge=MIN_ROUND_SECONDS, le=MAX_ROUND_SECONDS)
    # Preset game: subcategoryId. Custom game: customItems (+ optional title).
    # Pydantic resolves these annotations at runtime, so they use typing
    # constructs rather than 3.10+ `X | None` syntax.
    subcategoryId: Optional[int] = None
    customTitle: Optional[str] = Field(default=None, max_length=40)
    customItems: Optional[List[str]] = None


def clean_custom_items(raw: List[str]) -> List[str]:
    """Trim, drop blanks, cap length, and de-duplicate case-insensitively
    while preserving the order the host typed."""
    seen = set()
    cleaned = []
    for entry in raw:
        name = " ".join(str(entry).split())[:MAX_ITEM_NAME_LEN]
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(name)
    return cleaned


@app.post("/api/games")
def api_create_game(body: CreateGameBody, request: Request):
    ip = client_ip(request)
    for limiter in (create_game_limiter, create_game_hourly):
        if not limiter.allow(ip):
            raise HTTPException(
                status_code=429,
                detail="Slow down a moment before creating another game.",
                headers={"Retry-After": str(limiter.retry_after(ip))},
            )

    custom_items = None
    if body.subcategoryId is None:
        if not body.customItems:
            raise HTTPException(status_code=400, detail="Pick an arena or add your own items.")
        custom_items = clean_custom_items(body.customItems)
        if len(custom_items) < MIN_CUSTOM_ITEMS:
            raise HTTPException(
                status_code=400,
                detail=f"Add at least {MIN_CUSTOM_ITEMS} items (blank and duplicate lines are ignored).",
            )
        if len(custom_items) > MAX_CUSTOM_ITEMS:
            raise HTTPException(status_code=400, detail=f"That's over the {MAX_CUSTOM_ITEMS} item limit.")

    for _ in range(6):
        code = generate_code()
        try:
            db.create_game(
                budget=body.budget,
                slots=body.slots,
                max_players=body.maxPlayers,
                code=code,
                round_seconds=body.roundSeconds,
                subcategory_id=body.subcategoryId,
                custom_title=body.customTitle,
                custom_items=custom_items,
            )
            return {"code": code}
        except Exception as exc:  # unique collision or bad subcategory
            if "UNIQUE" in str(exc):
                continue
            raise HTTPException(status_code=400, detail=str(exc))
    raise HTTPException(status_code=500, detail="Could not allocate a room code, try again")


async def reject_socket(websocket: WebSocket, reason: str, message: str):
    """Turn a refusal into something the player can actually read.

    Closing before accept() only produces a failed handshake, which the browser
    reports without detail - so a full room looked identical to a missing one
    and the UI said "room does not exist". Accepting first lets us state the
    real reason before hanging up.
    """
    try:
        await websocket.accept()
        await websocket.send_json({"type": "rejected", "reason": reason, "message": message})
        await websocket.close(code=1000)
    except Exception:
        pass


@app.websocket("/ws/room/{code}")
async def ws_room(websocket: WebSocket, code: str):
    code = code.upper()
    name = websocket.query_params.get("name")
    token = websocket.query_params.get("token")

    if not socket_limiter.allow(client_ip(websocket)):
        await reject_socket(
            websocket, "rate_limited", "Too many connection attempts. Wait a moment and refresh."
        )
        return

    room = await manager.get_or_load(code)
    if not room:
        await reject_socket(
            websocket, "not_found", "That room code does not exist. Check it with your host."
        )
        return

    async with room.lock:
        room_is_full = room.status == "lobby" and not token and len(room.players) >= room.max_players
        if not room_is_full:
            player = room.resolve_player(token, name)

    if room_is_full:
        await reject_socket(
            websocket,
            "room_full",
            f"This room is full ({room.max_players} players). Ask the host to start a new one.",
        )
        return

    await websocket.accept()
    room.sockets[websocket] = player.id if player else None

    await room.send_to(websocket, {"type": "welcome", "playerId": player.id if player else None, "spectator": player is None})
    async with room.lock:
        await room.broadcast()

    try:
        while True:
            msg = await websocket.receive_json()
            player_id = room.sockets.get(websocket)
            if not player_id or player_id not in room.players:
                continue
            current = room.players[player_id]

            async with room.lock:
                if msg.get("type") == "start_game":
                    if current.is_host and room.status == "lobby":
                        if len(room.players) < 2:
                            await room.send_to(websocket, {"type": "error", "message": "Need at least 2 players to start."})
                        else:
                            await room.start_game()
                elif msg.get("type") == "place_bid":
                    amount = msg.get("amount")
                    await room.place_bid(websocket, current, amount)
                else:
                    continue
                await room.broadcast()
    except WebSocketDisconnect:
        pass
    except RuntimeError as exc:
        # Starlette raises RuntimeError (rather than WebSocketDisconnect) when a
        # client vanishes mid-handshake or drops abruptly. That is a normal
        # network event, not a fault, so it must not spam the error log.
        if "not connected" not in str(exc).lower() and "disconnect" not in str(exc).lower():
            logger.exception("room websocket error")
    except Exception:
        logger.exception("room websocket error")
    finally:
        room.sockets.pop(websocket, None)


@app.get("/healthz")
def healthz():
    return JSONResponse({"ok": True})


@app.get("/api/diag")
def api_diag(request: Request):
    """Operational visibility: how the app sees a request behind the proxy, and
    how many rooms are resident. Deliberately exposes nothing sensitive - the
    caller's own IP and room counts only."""
    return JSONResponse(
        {
            "resolvedClientKey": client_ip(request),
            "scheme": request.url.scheme,
            "forwardedProto": request.headers.get("x-forwarded-proto"),
            "forwardedFor": request.headers.get("x-forwarded-for"),
            "cfConnectingIp": request.headers.get("cf-connecting-ip"),
            "directPeer": request.client.host if request.client else None,
            "liveRooms": len(manager.rooms),
        }
    )
