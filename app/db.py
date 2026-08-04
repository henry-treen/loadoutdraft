"""SQLite access: schema, seeding, and the catalog/game queries the REST
routes and the room manager need. One file-backed database, opened fresh
per call (SQLite handles concurrent readers fine for our traffic level;
writes are short and infrequent)."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager

from .catalog import CATEGORIES, SUBCATEGORIES, ITEMS

DB_PATH = os.environ.get("LOADOUTDRAFT_DB", os.path.join(os.path.dirname(__file__), "..", "catalog.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS categories (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  slug TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  emoji TEXT NOT NULL,
  position INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS subcategories (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  category_id INTEGER NOT NULL REFERENCES categories(id),
  slug TEXT NOT NULL,
  name TEXT NOT NULL,
  description TEXT NOT NULL,
  emoji TEXT NOT NULL,
  image_url TEXT,
  position INTEGER NOT NULL DEFAULT 0,
  UNIQUE(category_id, slug)
);

CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  subcategory_id INTEGER NOT NULL REFERENCES subcategories(id),
  name TEXT NOT NULL,
  tier TEXT NOT NULL CHECK (tier IN ('common', 'uncommon', 'rare', 'epic', 'legendary')),
  emoji TEXT NOT NULL,
  blurb TEXT NOT NULL
);

-- subcategory_id is NULL for custom games, which carry their own pool in
-- custom_items (a JSON array of item names) instead.
CREATE TABLE IF NOT EXISTS games (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL UNIQUE,
  subcategory_id INTEGER REFERENCES subcategories(id),
  custom_title TEXT,
  custom_items TEXT,
  budget INTEGER NOT NULL,
  slots INTEGER NOT NULL,
  max_players INTEGER NOT NULL,
  round_seconds INTEGER NOT NULL DEFAULT 8,
  status TEXT NOT NULL DEFAULT 'lobby' CHECK (status IN ('lobby', 'active', 'finished')),
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  finished_at TEXT
);

CREATE TABLE IF NOT EXISTS game_players (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  game_id INTEGER NOT NULL REFERENCES games(id),
  player_key TEXT NOT NULL,
  name TEXT NOT NULL,
  is_host INTEGER NOT NULL DEFAULT 0,
  budget_remaining INTEGER NOT NULL,
  slots_remaining INTEGER NOT NULL,
  UNIQUE(game_id, player_key)
);

CREATE TABLE IF NOT EXISTS game_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  game_id INTEGER NOT NULL REFERENCES games(id),
  item_id INTEGER NOT NULL REFERENCES items(id),
  order_index INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sold', 'unsold')),
  winner_player_key TEXT,
  final_price INTEGER
);
"""


@contextmanager
def get_conn():
    # timeout: wait rather than raising "database is locked" when another
    # connection holds the write lock.
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # WAL lets readers proceed during a write, which matters once several
    # games are resolving items at the same time.
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 10000")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _migrate_games_table(conn):
    """Bring a pre-custom-pool `games` table up to the current schema.

    Custom games need subcategory_id to be nullable, and SQLite cannot drop a
    NOT NULL constraint in place, so the table is rebuilt (ids preserved, so
    game_players/game_items references stay valid). No-ops on a fresh DB.
    """
    cols = {row["name"]: row for row in conn.execute("PRAGMA table_info(games)").fetchall()}
    if not cols:
        return  # table was just created by SCHEMA with the right shape

    needs_rebuild = cols.get("subcategory_id", {})["notnull"] == 1 if "subcategory_id" in cols else False

    if not needs_rebuild:
        # Additive columns can be tacked on in place.
        for col in ("custom_title", "custom_items"):
            if col not in cols:
                conn.execute(f"ALTER TABLE games ADD COLUMN {col} TEXT")
        if "round_seconds" not in cols:
            conn.execute("ALTER TABLE games ADD COLUMN round_seconds INTEGER NOT NULL DEFAULT 8")
        return

    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("""
        CREATE TABLE games_new (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          code TEXT NOT NULL UNIQUE,
          subcategory_id INTEGER REFERENCES subcategories(id),
          custom_title TEXT,
          custom_items TEXT,
          budget INTEGER NOT NULL,
          slots INTEGER NOT NULL,
          max_players INTEGER NOT NULL,
          round_seconds INTEGER NOT NULL DEFAULT 8,
          status TEXT NOT NULL DEFAULT 'lobby' CHECK (status IN ('lobby', 'active', 'finished')),
          created_at TEXT NOT NULL DEFAULT (datetime('now')),
          finished_at TEXT
        )
    """)
    conn.execute("""
        INSERT INTO games_new
          (id, code, subcategory_id, budget, slots, max_players, status, created_at, finished_at)
        SELECT id, code, subcategory_id, budget, slots, max_players, status, created_at, finished_at
        FROM games
    """)
    conn.execute("DROP TABLE games")
    conn.execute("ALTER TABLE games_new RENAME TO games")
    conn.execute("PRAGMA foreign_keys = ON")


def init_db():
    with get_conn() as conn:
        conn.executescript(SCHEMA)
        _migrate_games_table(conn)

        for i, cat in enumerate(CATEGORIES):
            conn.execute(
                "INSERT OR IGNORE INTO categories (slug, name, emoji, position) VALUES (?, ?, ?, ?)",
                (cat["slug"], cat["name"], cat["emoji"], i),
            )
            # Keep display fields current when the catalog is edited; the row's
            # id (and any games referencing it) is preserved.
            conn.execute(
                "UPDATE categories SET name = ?, emoji = ?, position = ? WHERE slug = ?",
                (cat["name"], cat["emoji"], i, cat["slug"]),
            )

        for i, sub in enumerate(SUBCATEGORIES):
            category_id = conn.execute(
                "SELECT id FROM categories WHERE slug = ?", (sub["category_slug"],)
            ).fetchone()["id"]
            conn.execute(
                """INSERT OR IGNORE INTO subcategories
                   (category_id, slug, name, description, emoji, image_url, position)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (category_id, sub["slug"], sub["name"], sub["description"], sub["emoji"], sub.get("image_url"), i),
            )
            conn.execute(
                """UPDATE subcategories
                   SET category_id = ?, name = ?, description = ?, emoji = ?, image_url = ?, position = ?
                   WHERE slug = ?""",
                (category_id, sub["name"], sub["description"], sub["emoji"], sub.get("image_url"), i, sub["slug"]),
            )

        for sub_slug, items in ITEMS.items():
            subcategory_id = conn.execute(
                "SELECT id FROM subcategories WHERE slug = ?", (sub_slug,)
            ).fetchone()["id"]
            existing = conn.execute(
                "SELECT COUNT(*) AS n FROM items WHERE subcategory_id = ?", (subcategory_id,)
            ).fetchone()["n"]
            if existing:
                continue
            for name, tier, emoji, blurb in items:
                conn.execute(
                    "INSERT INTO items (subcategory_id, name, tier, emoji, blurb) VALUES (?, ?, ?, ?, ?)",
                    (subcategory_id, name, tier, emoji, blurb),
                )


def get_catalog():
    with get_conn() as conn:
        categories = conn.execute("SELECT id, slug, name, emoji FROM categories ORDER BY position").fetchall()
        subcategories = conn.execute(
            """SELECT s.id, s.category_id, s.slug, s.name, s.description, s.emoji, s.image_url,
                      (SELECT COUNT(*) FROM items i WHERE i.subcategory_id = s.id) AS item_count
               FROM subcategories s ORDER BY s.category_id, s.position"""
        ).fetchall()

        result = []
        for cat in categories:
            subs = [
                {
                    "id": s["id"],
                    "slug": s["slug"],
                    "name": s["name"],
                    "description": s["description"],
                    "emoji": s["emoji"],
                    "imageUrl": s["image_url"],
                    "itemCount": s["item_count"],
                }
                for s in subcategories
                if s["category_id"] == cat["id"]
            ]
            result.append({"id": cat["id"], "slug": cat["slug"], "name": cat["name"], "emoji": cat["emoji"], "subcategories": subs})
        return result


def create_game(
    budget: int,
    slots: int,
    max_players: int,
    code: str,
    round_seconds: int = 8,
    subcategory_id: int | None = None,
    custom_title: str | None = None,
    custom_items: list[str] | None = None,
):
    """Create either a preset game (subcategory_id) or a custom-pool game
    (custom_title + custom_items). Exactly one of the two is expected."""
    with get_conn() as conn:
        if subcategory_id is not None:
            subcategory = conn.execute("SELECT id FROM subcategories WHERE id = ?", (subcategory_id,)).fetchone()
            if not subcategory:
                raise ValueError("Unknown category")
            conn.execute(
                """INSERT INTO games (code, subcategory_id, budget, slots, max_players, round_seconds, status)
                   VALUES (?, ?, ?, ?, ?, ?, 'lobby')""",
                (code, subcategory_id, budget, slots, max_players, round_seconds),
            )
            return

        if not custom_items:
            raise ValueError("A custom game needs items")
        conn.execute(
            """INSERT INTO games (code, custom_title, custom_items, budget, slots, max_players, round_seconds, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'lobby')""",
            (
                code,
                custom_title or "Custom pool",
                json.dumps(custom_items),
                budget,
                slots,
                max_players,
                round_seconds,
            ),
        )


def get_game_by_code(code: str):
    with get_conn() as conn:
        row = conn.execute(
            """SELECT g.id, g.code, g.status, g.budget, g.slots, g.max_players, g.round_seconds,
                      g.custom_title, g.custom_items,
                      s.id AS subcategory_id, s.name AS subcategory_name, s.emoji AS subcategory_emoji,
                      s.slug AS subcategory_slug
               FROM games g LEFT JOIN subcategories s ON s.id = g.subcategory_id
               WHERE g.code = ?""",
            (code,),
        ).fetchone()
        return dict(row) if row else None


def get_items_for_subcategory(subcategory_id: int):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, name, tier, emoji, blurb FROM items WHERE subcategory_id = ?", (subcategory_id,)
        ).fetchall()
        return [dict(r) for r in rows]


def record_item_result(game_id: int, item_id: int, order_index: int, status: str, winner_key, price):
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO game_items (game_id, item_id, order_index, status, winner_player_key, final_price)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (game_id, item_id, order_index, status, winner_key, price),
        )


def finish_game(game_id: int, players: list[dict]):
    with get_conn() as conn:
        conn.execute("UPDATE games SET status = 'finished', finished_at = datetime('now') WHERE id = ?", (game_id,))
        for p in players:
            conn.execute(
                """INSERT OR REPLACE INTO game_players
                   (game_id, player_key, name, is_host, budget_remaining, slots_remaining)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (game_id, p["id"], p["name"], 1 if p["is_host"] else 0, p["budget_remaining"], p["slots_remaining"]),
            )
