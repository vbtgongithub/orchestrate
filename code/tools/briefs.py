"""Load and parse campaign briefs from ``dataset/campaign_briefs/*.md``."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from .db import DATASET_DIR

BRIEF_DIR = DATASET_DIR / "campaign_briefs"

_FIELD_RE = re.compile(r"^- \*\*(.+?)\*\*\s*(.+)$", re.M)
_SECTION_RE = re.compile(r"^## (.+)$", re.M)
_CAMPAIGN_RE = re.compile(r"`(campaign_\d+)`")
_USD_RE = re.compile(r"USD\s*([\d,]+(?:\.\d+)?)")

_FIELD_KEYS = {
    "Campaign ID": "campaign_id",
    "Primary metric": "primary_metric",
    "Qualifying outcome": "qualifying_outcome",
    "Total budget": "total_budget",
    "Testing allowance": "testing_allowance",
    "Decision deadline": "decision_deadline",
}


def _usd(text: str | None) -> float | None:
    if not text:
        return None
    m = _USD_RE.search(text)
    return float(m.group(1).replace(",", "")) if m else None


def parse_brief(text: str, path: Path | None = None) -> dict:
    """Parse one brief markdown document into a structured dict."""
    lines = text.splitlines()
    title = lines[0].lstrip("# ").strip() if lines else ""
    brand, _, headline = title.partition("·")

    fields: dict[str, str] = {}
    for label, value in _FIELD_RE.findall(text):
        key = _FIELD_KEYS.get(label.strip(), label.strip().lower().replace(" ", "_"))
        fields[key] = value.strip()

    campaign_id = None
    m = _CAMPAIGN_RE.search(fields.get("campaign_id", "")) or _CAMPAIGN_RE.search(text)
    if m:
        campaign_id = m.group(1)

    about = ""
    sections = _SECTION_RE.split(text)
    # sections = [preamble, title1, body1, title2, body2, ...]
    for i in range(1, len(sections) - 1, 2):
        if sections[i].strip().lower().startswith("what the campaign is about"):
            about = " ".join(sections[i + 1].split())

    return {
        "source_id": campaign_id,
        "campaign_id": campaign_id,
        "brand": brand.strip(),
        "headline": headline.strip(),
        "about": about,
        "primary_metric": fields.get("primary_metric"),
        "qualifying_outcome": fields.get("qualifying_outcome"),
        "total_budget_usd": _usd(fields.get("total_budget")),
        "testing_allowance_usd": _usd(fields.get("testing_allowance")),
        "decision_deadline": fields.get("decision_deadline"),
        "file": f"campaign_briefs/{path.name}" if path else None,
        "raw_markdown": text.strip(),
    }


@lru_cache(maxsize=1)
def _all_briefs() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for path in sorted(BRIEF_DIR.glob("*.md")):
        brief = parse_brief(path.read_text(encoding="utf-8"), path)
        if brief["campaign_id"]:
            out[brief["campaign_id"]] = brief
    return out


def load_brief(campaign_id: str) -> dict:
    """Return the parsed brief for ``campaign_id``.

    Raises ``KeyError`` when no brief declares that campaign ID.
    """
    briefs = _all_briefs()
    if campaign_id not in briefs:
        raise KeyError(f"No campaign brief found for {campaign_id}")
    return dict(briefs[campaign_id])


def list_briefs() -> list[str]:
    """All campaign IDs that have a brief."""
    return sorted(_all_briefs())
