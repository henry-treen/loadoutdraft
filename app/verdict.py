"""Deterministic 'matchup verdict' generator for the results screen.

Not a real LLM call (no API key wired up) - a scoring model over each
player's final loadout plus a bank of varied phrasing, seeded per game so
the commentary is stable across reconnects/refreshes but varies game to
game. Framed to the user as lightweight "AI-style" analysis.
"""

from __future__ import annotations

import random

TIER_VALUE = {"common": 1, "uncommon": 2, "rare": 3, "epic": 5, "legendary": 8}

WINNER_OPENERS = [
    "{name} takes it.",
    "{name} walks away with the win.",
    "The verdict is in: {name} built the strongest loadout.",
    "{name} clearly drafted with a plan.",
]

CLOSE_CALL_OPENERS = [
    "This one's close, but {name} edges it out.",
    "{name} wins it by a hair.",
    "Razor-thin margin, but {name} takes the top spot.",
]

STEAL_LINES = [
    "grabbed the {emoji} {name} for just ${price}, way under value",
    "stole the {emoji} {name} at ${price}",
    "picked up the {emoji} {name} for a bargain ${price}",
]

SPLURGE_LINES = [
    "spent big on the {emoji} {name} at ${price}",
    "went all in on the {emoji} {name}, paying ${price}",
    "committed serious budget to the {emoji} {name} (${price})",
]

EMPTY_LINES = [
    "walked away empty-handed",
    "never landed a single item",
    "spent the whole draft watching everyone else win items",
]

THIN_LINES = [
    "only filled {filled} of {total} slots.",
    "left {open} slot{plural} empty.",
]

SUBCATEGORY_FLAVOR = {
    "fortnite": "loadout is built for the late game",
    "meats": "spread would win any cookout",
    "baseball": "roster has real bragging rights",
    "movies": "watchlist is genuinely stacked",
}


def _score(player: dict, budget: int) -> float:
    won = player["wonItems"]
    power = sum(TIER_VALUE.get(item["tier"], 1) for item in won)
    spent = max(1, budget - player["budgetRemaining"])
    efficiency = power / spent
    return power * 10 + efficiency * 8


def _highlight_line(rng: random.Random, player: dict) -> str | None:
    won = player["wonItems"]
    if not won:
        return rng.choice(EMPTY_LINES)

    best = max(won, key=lambda i: TIER_VALUE.get(i["tier"], 1))
    tier_value = TIER_VALUE.get(best["tier"], 1)
    # "steal" if price is low relative to how rare the item is; "splurge" otherwise.
    if best["price"] <= tier_value:
        template = rng.choice(STEAL_LINES)
    else:
        template = rng.choice(SPLURGE_LINES)
    return template.format(emoji=best["emoji"], name=best["name"], price=best["price"])


def generate_verdict(room: dict) -> dict | None:
    """room is the PublicRoomState-shaped dict (status must be 'finished')."""
    players = room.get("players") or []
    if len(players) < 2:
        return None

    seed = f"{room.get('code')}:{room.get('itemsResolved')}"
    rng = random.Random(seed)

    budget = room["budget"]
    slots = room["slots"]
    scored = sorted(players, key=lambda p: _score(p, budget), reverse=True)
    winner, runner_up = scored[0], scored[1]

    gap = _score(winner, budget) - _score(runner_up, budget)
    opener_bank = CLOSE_CALL_OPENERS if gap < 8 else WINNER_OPENERS
    headline = rng.choice(opener_bank).format(name=winner["name"])

    subcategory_slug = room.get("subcategorySlug")
    flavor = SUBCATEGORY_FLAVOR.get(subcategory_slug)
    if flavor and winner["wonItems"]:
        headline += f" Their {flavor}."

    lines = {}
    for player in players:
        parts = []
        highlight = _highlight_line(rng, player)
        if highlight:
            parts.append(f"{player['name']} {highlight.rstrip('.')}.")
        filled = slots - player["slotsRemaining"]
        if player["wonItems"] and filled < slots:
            open_slots = slots - filled
            template = rng.choice(THIN_LINES)
            sentence = template.format(filled=filled, total=slots, open=open_slots, plural="" if open_slots == 1 else "s").rstrip(".")
            parts.append(sentence[0].upper() + sentence[1:] + ".")
        lines[player["id"]] = " ".join(parts)

    return {
        "winnerId": winner["id"],
        "headline": headline,
        "lines": lines,
    }
