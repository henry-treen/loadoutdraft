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
from .rooms import (
    DEFAULT_ROUND_SECONDS,
    MAX_ROUND_SECONDS,
    MIN_ROUND_SECONDS,
    generate_code,
    manager,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("loadoutdraft")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = FastAPI(title="LoadoutDraft")
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))
app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")


@app.on_event("startup")
def on_startup():
    db.init_db()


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
def api_create_game(body: CreateGameBody):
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


@app.websocket("/ws/room/{code}")
async def ws_room(websocket: WebSocket, code: str):
    code = code.upper()
    name = websocket.query_params.get("name")
    token = websocket.query_params.get("token")

    room = await manager.get_or_load(code)
    if not room:
        await websocket.close(code=4404)
        return

    async with room.lock:
        if room.status == "lobby" and not token and len(room.players) >= room.max_players:
            await websocket.close(code=4409)
            return
        player = room.resolve_player(token, name)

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
    except Exception:
        logger.exception("room websocket error")
    finally:
        room.sockets.pop(websocket, None)


@app.get("/healthz")
def healthz():
    return JSONResponse({"ok": True})
