"""Catalog package: each module exports CATEGORY and SUBCATEGORIES (with
items nested inside each subcategory).

Several modules may share the same CATEGORY slug — a category that grew too
big for one file is split across `<name>.py` and `more_<name>.py`. Categories
are de-duplicated by slug here, and their subcategories concatenated in module
order.

This flattens everything into the three structures db.py seeds from:
CATEGORIES, SUBCATEGORIES, and ITEMS (keyed by subcategory slug).
"""

from . import (
    animals,
    entertainment,
    food,
    games,
    holidays,
    life,
    more_animals,
    more_entertainment,
    more_food,
    more_games,
    more_life,
    more_sports,
    nostalgia,
    school,
    science,
    sports,
    tech,
    travel,
)

# Order here is the display order of categories in the UI. Modules sharing a
# category slug must be adjacent so that category's subcategories stay grouped.
MODULES = [
    food,
    more_food,
    games,
    more_games,
    sports,
    more_sports,
    entertainment,
    more_entertainment,
    animals,
    more_animals,
    nostalgia,
    science,
    holidays,
    school,
    travel,
    life,
    more_life,
    tech,
]

CATEGORIES = []
SUBCATEGORIES = []
ITEMS = {}

_seen_categories = set()

for module in MODULES:
    slug = module.CATEGORY["slug"]
    if slug not in _seen_categories:
        _seen_categories.add(slug)
        CATEGORIES.append(module.CATEGORY)
    for sub in module.SUBCATEGORIES:
        SUBCATEGORIES.append(
            {
                "category_slug": slug,
                "slug": sub["slug"],
                "name": sub["name"],
                "description": sub["description"],
                "emoji": sub["emoji"],
                "image_url": sub.get("image_url"),
            }
        )
        if sub["slug"] in ITEMS:
            raise ValueError(f"Duplicate subcategory slug: {sub['slug']}")
        ITEMS[sub["slug"]] = sub["items"]
