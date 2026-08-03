"""Catalog package: one module per category, each exporting CATEGORY and
SUBCATEGORIES (with items nested inside each subcategory).

This module flattens them into the three structures db.py seeds from:
CATEGORIES, SUBCATEGORIES, and ITEMS (keyed by subcategory slug).
"""

from . import animals, entertainment, food, games, life, sports, tech, travel

# Order here is the display order of categories in the UI.
MODULES = [food, games, sports, entertainment, animals, travel, life, tech]

CATEGORIES = []
SUBCATEGORIES = []
ITEMS = {}

for module in MODULES:
    CATEGORIES.append(module.CATEGORY)
    for sub in module.SUBCATEGORIES:
        SUBCATEGORIES.append(
            {
                "category_slug": module.CATEGORY["slug"],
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
