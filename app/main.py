import logging
import os

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from . import db
from .rooms import manager, generate_code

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


class CreateGameBody(BaseModel):
    subcategoryId: int
    budget: int = Field(ge=5, le=999)
    slots: int = Field(ge=1, le=10)
    maxPlayers: int = Field(ge=2, le=4)


@app.post("/api/games")
def api_create_game(body: CreateGameBody):
    for _ in range(6):
        code = generate_code()
        try:
            db.create_game(body.subcategoryId, body.budget, body.slots, body.maxPlayers, code)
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
