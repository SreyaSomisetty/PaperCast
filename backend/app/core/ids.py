"""Slugs for stable ids. Lives in `core` so the schemas can derive section ids."""
from __future__ import annotations

import re

_NON_SLUG = re.compile(r"[^a-z0-9]+")


def section_slug(title: str) -> str:
    """'3.2 Attention' -> '3-2-attention'. Empty titles become 'section'."""
    slug = _NON_SLUG.sub("-", title.lower()).strip("-")
    return slug or "section"
