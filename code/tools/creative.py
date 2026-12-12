"""Creative inspection: ad copy/CTA, cached media description, and video
segment engagement. Reads the one-time VLM cache from Phase 1B
(``code/cache/media_descriptions.json``) and never calls a model itself."""

from __future__ import annotations

import json
import re
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Any

from .db import DATASET_DIR, id_num, index, is_on_or_before
from .performance import format_window, round2

CACHE_DIR = Path(__file__).resolve().parents[1] / "cache"
DESCRIPTIONS_PATH = CACHE_DIR / "media_descriptions.json"
MANIFEST_PATH = CACHE_DIR / "media_manifest.json"

_SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+")


@lru_cache(maxsize=1)
def _load_json(path_str: str) -> dict:
    path = Path(path_str)
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return {d["media_path"]: d for d in data if isinstance(d, dict) and d.get("media_path")}
    return data


def _descriptions() -> dict:
    return _load_json(str(DESCRIPTIONS_PATH))


def _manifest() -> dict:
    return _load_json(str(MANIFEST_PATH))


def media_type(media_path: str | None) -> str | None:
    if not media_path:
        return None
    ext = Path(media_path).suffix.lower()
    if ext in (".mp4", ".mov", ".webm"):
        return "video"
    if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        return "image"
    return "other"


def _segment_view(seg: dict) -> dict:
    start, end = seg["playbacks_at_start"], seg["playbacks_at_end"]
    view = {
        "segment_report_id": seg["segment_report_id"],
        "delivery_id": seg["delivery_id"],
        "segment_start_ms": seg["segment_start_ms"],
        "segment_end_ms": seg["segment_end_ms"],
        "timestamp": format_window(seg["segment_start_ms"], seg["segment_end_ms"]),
        "playbacks_at_start": start,
        "playbacks_at_end": end,
        "cta_clicks": seg["cta_clicks"],
        "reported_on": seg["reported_on"],
    }
    if start:
        view["retention_pct"] = round2(Fraction(end or 0, start) * 100) if end is not None else None
        view["drop_off_pct"] = round2(Fraction(start - (end or 0), start) * 100) if end is not None else None
        if seg["cta_clicks"] is not None:
            view["cta_clicks_per_100_starts"] = round2(Fraction(seg["cta_clicks"] * 100, start))
    return view


def inspect_creative(ad_id: str, case_id: str | None = None, as_of: str | None = None) -> dict:
    """Describe one ad's creative and its segment engagement.

    When ``case_id`` is given, segment metrics are limited to deliveries in
    that case's scopes; when ``as_of`` is given, only segments reported on or
    before the cutoff are returned.
    """
    idx = index()
    ad = idx.ad_by_id.get(ad_id)
    if ad is None:
        return {"ad_id": ad_id, "error": "unknown ad_id"}

    raw_path = ad.get("media_path") or None
    paths = [line.strip() for line in raw_path.splitlines() if line.strip()] if raw_path else []
    mtype = ("carousel" if len(paths) > 1 else media_type(paths[0])) if paths else None
    copy = ad.get("ad_copy") or ""
    out: dict[str, Any] = {
        "ad_id": ad_id,
        "source_id": ad_id,
        "campaign_id": ad["campaign_id"],
        "brand": ad["brand"],
        "ad_source": ad["ad_source"],
        "ad_copy": copy,
        "copy_sentences": [s for s in _SENTENCE_RE.split(copy.strip()) if s] if copy else [],
        "cta": ad.get("cta"),
        "media_path": raw_path,
        "media_paths": paths,
        "media_type": mtype,
        "media_exists": bool(paths) and all((DATASET_DIR / p).exists() for p in paths),
        "shared_media_ad_ids": sorted(
            {
                a["ad_id"]
                for a in idx.ad_by_id.values()
                if paths
                and a["ad_id"] != ad_id
                and bool(set(paths) & {x.strip() for x in (a.get("media_path") or "").splitlines() if x.strip()})
            },
            key=id_num,
        ),
    }

    descs = _descriptions()
    mans = _manifest()
    matched_descs = [descs[p] for p in paths if p in descs]
    out["media_description"] = (
        matched_descs[0] if len(paths) == 1 and matched_descs else (matched_descs if len(paths) > 1 and matched_descs else None)
    )
    out["media_descriptions"] = matched_descs
    if not paths:
        out["media_description_status"] = "no media"
    elif len(matched_descs) == len(paths):
        out["media_description_status"] = "cached"
    elif matched_descs:
        out["media_description_status"] = "partial"
    else:
        out["media_description_status"] = "not indexed"
    if len(matched_descs) < len(paths):
        unindexed_mans = [
            {"media_path": p, **{k: mans[p].get(k) for k in ("media_type", "ad_ids", "segment_windows", "keyframes")}}
            for p in paths
            if p not in descs and p in mans
        ]
        if unindexed_mans:
            out["media_manifest"] = unindexed_mans[0] if len(paths) == 1 else unindexed_mans

    case_scope_ids = {s["scope_id"] for s in idx.scopes_by_case.get(case_id, [])} if case_id else None
    segments, deliveries = [], []
    for d in sorted(idx.deliveries_by_ad.get(ad_id, []), key=lambda d: id_num(d["delivery_id"])):
        if case_scope_ids is not None and d["scope_id"] not in case_scope_ids:
            continue
        if as_of and not is_on_or_before(d["delivery_date"], as_of):
            continue
        segs = [s for s in idx.segments_by_delivery.get(d["delivery_id"], [])
                if not as_of or is_on_or_before(s["reported_on"], as_of)]
        if segs:
            deliveries.append(d["delivery_id"])
            segments.extend(_segment_view(s) for s in sorted(segs, key=lambda s: s["segment_start_ms"]))
    out["segment_delivery_ids"] = deliveries
    out["video_segments"] = segments
    if segments:
        best = max(segments, key=lambda s: (s.get("cta_clicks_per_100_starts") or 0, s["cta_clicks"] or 0))
        worst = max(segments, key=lambda s: s.get("drop_off_pct") or 0)
        out["segment_highlights"] = {
            "highest_cta_rate": {k: best[k] for k in ("segment_report_id", "timestamp", "cta_clicks", "cta_clicks_per_100_starts")},
            "largest_drop_off": {k: worst[k] for k in ("segment_report_id", "timestamp", "drop_off_pct")},
        }
    return out
