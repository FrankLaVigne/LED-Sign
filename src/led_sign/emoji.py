"""The list of emoji this machine can draw, for the web page's picker."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from . import render

DATA = Path(__file__).with_name("emoji_data.json")


def all_emoji() -> dict:
    """Every emoji Unicode lists, in its keyboard groups."""
    return json.loads(DATA.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def available() -> dict:
    """The emoji the sign can show: those the system emoji font can draw."""
    data = all_emoji()
    groups = []
    for group in data["groups"]:
        kept = []
        for entry in group["emoji"]:
            if not render.emoji_is_drawable(entry[0]):
                continue
            variants = [v for v in (entry[2] if len(entry) > 2 else []) if render.emoji_is_drawable(v[0])]
            kept.append([entry[0], entry[1], variants] if variants else [entry[0], entry[1]])
        if kept:
            groups.append({"name": group["name"], "emoji": kept})
    return {"source": data["source"], "license": data["license"], "groups": groups}


def count(data: dict) -> int:
    return sum(1 + (len(e[2]) if len(e) > 2 else 0) for g in data["groups"] for e in g["emoji"])
