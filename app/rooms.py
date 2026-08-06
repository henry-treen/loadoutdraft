"""In-process room manager: the Python equivalent of the old Cloudflare
Durable Object. One Room per join code, held in memory for the life of the
server process; SQLite only records the resolved outcome of each item and
the final roster, same as before."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import secrets
import string
import time
from dataclasses import dataclass, field

from . import db
from .verdict import generate_verdict

logger = logging.getLogger("loadoutdraft.rooms")

DEFAULT_ROUND_SECONDS = 8
MIN_ROUND_SECONDS = 5
MAX_ROUND_SECONDS = 30

# Rooms live in memory for the life of the process, so idle ones must be
# evicted or the dict grows without bound. A room is only ever evicted when
# nobody is connected to it.
FINISHED_ROOM_TTL = 10 * 60  # results stay reachable this long after the game ends
IDLE_ROOM_TTL = 45 * 60  # abandoned lobbies / stalled games
SWEEP_INTERVAL = 120
# Backstop against memory exhaustion if something goes very wrong.
MAX_LIVE_ROOMS = 5000

TIER_LABEL = {
    "common": "Common",
    "uncommon": "Uncommon",
    "rare": "Rare",
    "epic": "Epic",
    "legendary": "Legendary",
}


def generate_code(length=5) -> str:
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O/1/I/L
    return "".join(secrets.choice(alphabet) for _ in range(length))


def new_player_id() -> str:
    return secrets.token_hex(12)


@dataclass
class Player:
    id: str
    name: str
    is_host: bool
    budget_remaining: int
    slots_remaining: int
    won_items: list = field(default_factory=list)

    def public(self):
        return {
            "id": self.id,
            "name": self.name,
            "isHost": self.is_host,
            "budgetRemaining": self.budget_remaining,
            "slotsRemaining": self.slots_remaining,
            "wonItems": self.won_items,
        }


class Room:
    def __init__(
        self,
        code,
        game_id,
        subcategory_name,
        subcategory_emoji,
        subcategory_slug,
        budget,
        slots,
        max_players,
        items,
        round_seconds=DEFAULT_ROUND_SECONDS,
    ):
        self.code = code
        self.game_id = game_id
        self.subcategory_name = subcategory_name
        self.subcategory_emoji = subcategory_emoji
        self.subcategory_slug = subcategory_slug
        self.budget = budget
        self.slots = slots
        self.max_players = max_players
        self.round_seconds = max(MIN_ROUND_SECONDS, min(MAX_ROUND_SECONDS, int(round_seconds or DEFAULT_ROUND_SECONDS)))
        self.status = "lobby"  # lobby | active | finished
        self.players: dict[str, Player] = {}
        self.items = items  # list of dicts: id, name, tier, emoji, blurb, status, winner_id, price
        self.current_index = -1
        self.current_bid = 0
        self.current_bidder_id = None
        self.round_ends_at: float | None = None
        # Most recently resolved item, so clients can show what just happened
        # instead of the item silently disappearing.
        self.last_sold: dict | None = None
        self.sockets: dict[object, str | None] = {}  # ws -> player_id (None = spectator)
        self.lock = asyncio.Lock()
        self.round_task: asyncio.Task | None = None
        self.last_activity = time.time()

    def touch(self):
        """Mark the room as recently used so the sweeper leaves it alone."""
        self.last_activity = time.time()

    def is_evictable(self, now: float) -> bool:
        """Only ever true when nobody is connected."""
        if self.sockets:
            return False
        ttl = FINISHED_ROOM_TTL if self.status == "finished" else IDLE_ROOM_TTL
        return (now - self.last_activity) > ttl

    def shutdown(self):
        """Stop the round timer so an evicted room leaves nothing running."""
        self._cancel_round_task()

    # ---- player membership -------------------------------------------------

    def resolve_player(self, token: str | None, name: str | None) -> Player | None:
        if token and token in self.players:
            return self.players[token]
        if self.status != "lobby":
            return None
        if len(self.players) >= self.max_players:
            return None
        if not name:
            return None
        player = Player(
            id=new_player_id(),
            name=name[:24],
            is_host=len(self.players) == 0,
            budget_remaining=self.budget,
            slots_remaining=self.slots,
        )
        self.players[player.id] = player
        return player

    # ---- state broadcast -----------------------------------------------------

    def public_state(self):
        current = None
        if self.status == "active" and 0 <= self.current_index < len(self.items):
            item = self.items[self.current_index]
            if item["status"] == "pending":
                current = {
                    "id": item["id"],
                    "name": item["name"],
                    "tier": item["tier"],
                    "emoji": item["emoji"],
                    "blurb": item["blurb"],
                }
        state = {
            "code": self.code,
            "status": self.status,
            "subcategoryName": self.subcategory_name,
            "subcategoryEmoji": self.subcategory_emoji,
            "subcategorySlug": self.subcategory_slug,
            "budget": self.budget,
            "slots": self.slots,
            "maxPlayers": self.max_players,
            "roundSeconds": self.round_seconds,
            "players": [p.public() for p in self.players.values()],
            "currentItem": current,
            "currentBid": self.current_bid,
            "currentBidderId": self.current_bidder_id,
            "roundEndsAt": int(self.round_ends_at * 1000) if self.round_ends_at else None,
            "itemsTotal": len(self.items),
            "itemsResolved": sum(1 for i in self.items if i["status"] != "pending"),
            "lastSold": self.last_sold,
            "verdict": None,
        }
        if self.status == "finished":
            try:
                state["verdict"] = generate_verdict(state)
            except Exception:
                state["verdict"] = None
        return state

    async def broadcast(self):
        self.touch()
        payload = {"type": "state", "room": self.public_state()}
        dead = []
        for ws in list(self.sockets.keys()):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.sockets.pop(ws, None)

    async def send_to(self, ws, message):
        try:
            await ws.send_json(message)
        except Exception:
            pass

    # ---- game flow -----------------------------------------------------------

    async def start_game(self):
        if self.status != "lobby" or len(self.players) < 2:
            return
        self.status = "active"
        await self._advance_to_next_item()

    async def _advance_to_next_item(self):
        eligible = any(p.slots_remaining > 0 and p.budget_remaining > 0 for p in self.players.values())
        next_index = self.current_index + 1

        if not eligible or next_index >= len(self.items):
            self.status = "finished"
            self.current_bid = 0
            self.current_bidder_id = None
            self.round_ends_at = None
            self._cancel_round_task()
            await self._persist_finish()
            return

        self.current_index = next_index
        self.current_bid = 0
        self.current_bidder_id = None
        self.round_ends_at = time.time() + self.round_seconds
        self._schedule_round_timer(self.round_seconds)

    def _cancel_round_task(self):
        if self.round_task and not self.round_task.done():
            self.round_task.cancel()
        self.round_task = None

    def _schedule_round_timer(self, delay: float):
        self._cancel_round_task()
        self.round_task = asyncio.create_task(self._round_timer(delay))

    async def _round_timer(self, delay: float):
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        async with self.lock:
            await self._resolve_current_item()
            await self.broadcast()

    async def _resolve_current_item(self):
        item = self.items[self.current_index] if 0 <= self.current_index < len(self.items) else None
        if item and item["status"] == "pending":
            if self.current_bidder_id and self.current_bidder_id in self.players:
                winner = self.players[self.current_bidder_id]
                winner.budget_remaining -= self.current_bid
                winner.slots_remaining -= 1
                winner.won_items.append(
                    {"itemId": item["id"], "name": item["name"], "tier": item["tier"], "emoji": item["emoji"], "price": self.current_bid}
                )
                item["status"] = "sold"
                item["winner_id"] = winner.id
                item["price"] = self.current_bid
                self.last_sold = {
                    "name": item["name"],
                    "emoji": item["emoji"],
                    "tier": item["tier"],
                    "price": self.current_bid,
                    "winnerId": winner.id,
                    "winnerName": winner.name,
                }
            else:
                item["status"] = "unsold"
                self.last_sold = {
                    "name": item["name"],
                    "emoji": item["emoji"],
                    "tier": item["tier"],
                    "price": 0,
                    "winnerId": None,
                    "winnerName": None,
                }
            # game_items is a write-only history log keyed to catalog items.
            # Custom-pool items use synthetic negative ids that no catalog row
            # backs, so they are skipped rather than tripping the foreign key.
            if item["id"] > 0:
                try:
                    # sqlite3 is a blocking driver; run it off the event loop so
                    # one game's write cannot stall every other game's timers.
                    await asyncio.to_thread(
                        db.record_item_result,
                        self.game_id,
                        item["id"],
                        self.current_index,
                        item["status"],
                        item.get("winner_id"),
                        item.get("price"),
                    )
                except Exception:
                    logger.exception("record_item_result failed")
        await self._advance_to_next_item()

    async def _persist_finish(self):
        try:
            await asyncio.to_thread(
                db.finish_game,
                self.game_id,
                [
                    {
                        "id": p.id,
                        "name": p.name,
                        "is_host": p.is_host,
                        "budget_remaining": p.budget_remaining,
                        "slots_remaining": p.slots_remaining,
                    }
                    for p in self.players.values()
                ],
            )
        except Exception:
            logger.exception("finish_game failed")

    async def place_bid(self, ws, player: Player, amount):
        if self.status != "active":
            return
        item = self.items[self.current_index] if 0 <= self.current_index < len(self.items) else None
        if not item or item["status"] != "pending":
            return
        if not self.round_ends_at or time.time() > self.round_ends_at:
            return

        if not isinstance(amount, int) or amount <= 0:
            await self.send_to(ws, {"type": "error", "message": "Enter a whole-dollar bid."})
            return
        # No bidding against yourself — the UI hides the controls while you
        # lead, and this enforces it for anything talking to the socket directly.
        if self.current_bidder_id == player.id:
            await self.send_to(ws, {"type": "error", "message": "You already have the top bid."})
            return
        if player.slots_remaining <= 0:
            await self.send_to(ws, {"type": "error", "message": "You are out of loadout slots."})
            return
        if amount > player.budget_remaining:
            await self.send_to(ws, {"type": "error", "message": "That is more than your remaining budget."})
            return
        if amount <= self.current_bid:
            await self.send_to(ws, {"type": "error", "message": "Bid higher than the current bid."})
            return

        self.current_bid = amount
        self.current_bidder_id = player.id

        # Every bid resets the full countdown, so a round only ends once
        # bidding actually goes quiet for the room's round length.
        self.round_ends_at = time.time() + self.round_seconds
        self._schedule_round_timer(self.round_seconds)


class RoomManager:
    def __init__(self):
        self.rooms: dict[str, Room] = {}
        self.lock = asyncio.Lock()
        self._sweeper: asyncio.Task | None = None

    def sweep(self) -> int:
        """Evict rooms nobody is connected to that have gone idle.

        A room that is later revisited simply reloads from the database, so
        eviction costs a rejoining player nothing but a fresh shuffle.
        """
        now = time.time()
        stale = [code for code, room in self.rooms.items() if room.is_evictable(now)]
        for code in stale:
            room = self.rooms.pop(code, None)
            if room:
                room.shutdown()
        if stale:
            logger.info("swept %d idle room(s); %d remain", len(stale), len(self.rooms))
        return len(stale)

    async def run_sweeper(self):
        """Background loop started at app startup."""
        while True:
            try:
                await asyncio.sleep(SWEEP_INTERVAL)
                self.sweep()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("room sweeper iteration failed")

    def start_sweeper(self):
        if self._sweeper is None or self._sweeper.done():
            self._sweeper = asyncio.create_task(self.run_sweeper())

    async def get_or_load(self, code: str) -> Room | None:
        code = code.upper()
        if code in self.rooms:
            self.rooms[code].touch()
            return self.rooms[code]
        async with self.lock:
            if code in self.rooms:
                return self.rooms[code]

            if len(self.rooms) >= MAX_LIVE_ROOMS:
                # Try to make space before refusing; only idle rooms go.
                self.sweep()
                if len(self.rooms) >= MAX_LIVE_ROOMS:
                    logger.warning("room capacity reached (%d); refusing %s", len(self.rooms), code)
                    return None

            game = await asyncio.to_thread(db.get_game_by_code, code)
            if not game:
                return None

            if game["subcategory_id"] is not None:
                items = await asyncio.to_thread(db.get_items_for_subcategory, game["subcategory_id"])
                pool_name = game["subcategory_name"]
                pool_emoji = game["subcategory_emoji"]
                pool_slug = game["subcategory_slug"]
            else:
                # Custom pool: names only, so every item shares a neutral
                # "custom" tier the UI renders without a rarity badge.
                names = json.loads(game["custom_items"] or "[]")
                items = [
                    {"id": -(i + 1), "name": name, "tier": "custom", "emoji": "🎯", "blurb": ""}
                    for i, name in enumerate(names)
                ]
                pool_name = game["custom_title"] or "Custom pool"
                pool_emoji = "🎯"
                pool_slug = None

            random.shuffle(items)
            for item in items:
                item["status"] = "pending"
                item["winner_id"] = None
                item["price"] = None
            room = Room(
                code=code,
                game_id=game["id"],
                subcategory_name=pool_name,
                subcategory_emoji=pool_emoji,
                subcategory_slug=pool_slug,
                budget=game["budget"],
                slots=game["slots"],
                max_players=game["max_players"],
                items=items,
                round_seconds=game["round_seconds"],
            )
            self.rooms[code] = room
            return room


manager = RoomManager()
