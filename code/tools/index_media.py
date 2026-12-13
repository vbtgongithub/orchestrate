"""One-time media keyframe extractor and VLM indexer for dataset/media/.

Scans all media assets referenced in dataset/ads.sqlite (60 .jpg + 28 .mp4),
handles newline-separated carousel paths, extracts segment-aligned keyframes
for every .mp4 using OpenCV, and optionally runs a VLM pass via an
OpenAI-compatible endpoint to populate code/cache/media_descriptions.json.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import cv2
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
DATASET_DIR = REPO_ROOT / "dataset"
CACHE_DIR = REPO_ROOT / "code" / "cache"
KEYFRAMES_DIR = CACHE_DIR / "keyframes"
MANIFEST_PATH = CACHE_DIR / "media_manifest.json"
DESCRIPTIONS_PATH = CACHE_DIR / "media_descriptions.json"


def format_ms(ms: int) -> str:
    """Format milliseconds as MM:SS or MM:SS.s (matching sample_output.csv)."""
    sec = ms / 1000.0
    mins = int(sec // 60)
    rem = sec - mins * 60
    if abs(rem - round(rem)) < 0.05:
        return f"{mins:02d}:{int(round(rem)):02d}"
    return f"{mins:02d}:{rem:04.1f}"


def load_ads_and_segments() -> tuple[list[dict[str, Any]], dict[str, list[tuple[int, int]]]]:
    """Load ads from ads.sqlite and distinct segment windows per media_path."""
    ads_con = sqlite3.connect(f"file:{DATASET_DIR / 'ads.sqlite'}?mode=ro", uri=True)
    ads_con.row_factory = sqlite3.Row
    ads = [dict(r) for r in ads_con.execute("SELECT * FROM ads")]
    ads_con.close()

    del_con = sqlite3.connect(f"file:{DATASET_DIR / 'delivery_report.sqlite'}?mode=ro", uri=True)
    del_to_ad = dict(del_con.execute("SELECT delivery_id, ad_id FROM delivery_report").fetchall())
    del_con.close()

    vid_con = sqlite3.connect(f"file:{DATASET_DIR / 'video_segment_metrics.sqlite'}?mode=ro", uri=True)
    ad_to_segs: dict[str, set[tuple[int, int]]] = {}
    for did, s_ms, e_ms in vid_con.execute(
        "SELECT delivery_id, segment_start_ms, segment_end_ms FROM video_segment_metrics"
    ):
        ad_id = del_to_ad.get(did)
        if ad_id:
            ad_to_segs.setdefault(ad_id, set()).add((int(s_ms), int(e_ms)))
    vid_con.close()

    media_segments: dict[str, set[tuple[int, int]]] = {}
    for ad in ads:
        mp_raw = ad.get("media_path") or ""
        for rel in [line.strip() for line in mp_raw.splitlines() if line.strip()]:
            if ad["ad_id"] in ad_to_segs:
                media_segments.setdefault(rel, set()).update(ad_to_segs[ad["ad_id"]])

    return ads, {k: sorted(v) for k, v in media_segments.items()}


def extract_video_keyframes(
    rel_path: str,
    segment_windows: list[tuple[int, int]],
    out_dir: Path,
    max_frames: int = 10,
) -> list[dict[str, Any]]:
    """Extract keyframes aligned to video_segment_metrics midpoints plus uniform anchors."""
    video_path = DATASET_DIR / rel_path
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Could not open video: {video_path}")

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    duration_ms = int((total_frames / fps) * 1000) if fps > 0 and total_frames > 0 else 15000

    # Collect candidate timestamps: segment midpoints + start/end boundaries + uniform 2.5s anchors
    candidate_ms: set[int] = {0, min(500, duration_ms // 4)}
    for s_ms, e_ms in segment_windows:
        mid = (s_ms + e_ms) // 2
        candidate_ms.add(max(0, min(mid, max(0, duration_ms - 100))))
    step_ms = max(2000, duration_ms // max(1, max_frames - 2))
    for t in range(0, duration_ms, step_ms):
        candidate_ms.add(t)

    # Deduplicate timestamps within 450ms of each other while preferring segment midpoints
    sorted_ms = sorted(candidate_ms)
    chosen_ms: list[int] = []
    for t in sorted_ms:
        if not chosen_ms or (t - chosen_ms[-1]) >= 450:
            chosen_ms.append(t)
    if len(chosen_ms) > max_frames:
        # Subsample evenly preserving first and last
        idxs = [round(i * (len(chosen_ms) - 1) / (max_frames - 1)) for i in range(max_frames)]
        chosen_ms = [chosen_ms[i] for i in idxs]

    out_dir.mkdir(parents=True, exist_ok=True)
    frames_meta: list[dict[str, Any]] = []
    for idx, t_ms in enumerate(chosen_ms):
        cap.set(cv2.CAP_PROP_POS_MSEC, float(t_ms))
        ok, frame = cap.read()
        if not ok or frame is None:
            continue
        # Resize wide frames down to max 768px width to save VLM tokens
        h, w = frame.shape[:2]
        if w > 768:
            scale = 768.0 / w
            frame = cv2.resize(frame, (768, int(h * scale)), interpolation=cv2.INTER_AREA)
        fname = f"frame_{idx:02d}_{t_ms}ms.jpg"
        fpath = out_dir / fname
        cv2.imwrite(str(fpath), frame, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        frames_meta.append(
            {
                "timestamp_ms": t_ms,
                "timestamp": format_ms(t_ms),
                "frame_path": str(fpath.relative_to(REPO_ROOT)).replace("\\", "/"),
            }
        )
    cap.release()
    return frames_meta


def build_manifest(extract_frames: bool = True) -> dict[str, Any]:
    """Build manifest covering all unique media files and extract .mp4 keyframes."""
    ads, media_segments = load_ads_and_segments()
    unique_media: dict[str, dict[str, Any]] = {}

    for ad in ads:
        mp_raw = ad.get("media_path") or ""
        paths = [line.strip() for line in mp_raw.splitlines() if line.strip()]
        for rel in paths:
            entry = unique_media.setdefault(
                rel,
                {
                    "media_path": rel,
                    "media_type": "video" if rel.lower().endswith(".mp4") else "image",
                    "ad_ids": [],
                    "brands": [],
                    "segment_windows": media_segments.get(rel, []),
                    "keyframes": [],
                },
            )
            if ad["ad_id"] not in entry["ad_ids"]:
                entry["ad_ids"].append(ad["ad_id"])
            if ad["brand"] not in entry["brands"]:
                entry["brands"].append(ad["brand"])

    if extract_frames:
        for rel, entry in sorted(unique_media.items()):
            if entry["media_type"] == "video":
                slug = rel.replace("/", "__").replace(".mp4", "")
                entry["keyframes"] = extract_video_keyframes(
                    rel, entry["segment_windows"], KEYFRAMES_DIR / slug
                )

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(json.dumps(unique_media, indent=2), encoding="utf-8")
    return unique_media


def _encode_image_b64(path: Path) -> str:
    data = path.read_bytes()
    return base64.b64encode(data).decode("ascii")


def _extract_json(raw: str) -> dict[str, Any]:
    """Parse JSON from model output, tolerating markdown code fences."""
    text = (raw or "").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    if "```" in text:
        for part in text.split("```"):
            cand = part.strip()
            if cand.lower().startswith("json"):
                cand = cand[4:].strip()
            if cand.startswith("{"):
                try:
                    return json.loads(cand)
                except json.JSONDecodeError:
                    continue
    s, e = text.find("{"), text.rfind("}")
    if s != -1 and e > s:
        return json.loads(text[s : e + 1])
    raise json.JSONDecodeError("No JSON object found", text, 0)


async def _describe_one(
    client: Any,
    models: list[str],
    rel_path: str,
    entry: dict[str, Any],
    sem: asyncio.Semaphore,
) -> tuple[str, dict[str, Any], dict[str, int]]:
    """Call multimodal VLM for one image or video keyframe sequence with model fallback."""
    async with sem:
        content: list[dict[str, Any]] = []
        if entry["media_type"] == "image":
            img_path = DATASET_DIR / rel_path
            b64 = _encode_image_b64(img_path)
            content.append(
                {
                    "type": "text",
                    "text": (
                        f"Analyze this ad image ({rel_path}) for brand(s) {', '.join(entry['brands'])}. "
                        "Return strict JSON with keys: "
                        '"summary" (concise visual scene description), '
                        '"on_screen_text" (list of exact legible headlines/overlays/offers), '
                        '"visual_details" (list of key objects, people, counts, device/product shots, setting), '
                        '"cta_visual" (visible CTA/button/badge if any), '
                        '"potential_risks" (any misleading promises, eligibility caveats, or clutter).'
                    ),
                }
            )
            content.append(
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}
            )
        else:
            segs_txt = ", ".join(
                f"{format_ms(s)}–{format_ms(e)}" for s, e in entry.get("segment_windows", [])
            )
            kf_list = entry.get("keyframes", [])
            kf_labels = ", ".join(f"Frame {i+1}={kf['timestamp']}" for i, kf in enumerate(kf_list))
            content.append(
                {
                    "type": "text",
                    "text": (
                        f"Analyze these ordered keyframes from video ad ({rel_path}) for brand(s) {', '.join(entry['brands'])}.\n"
                        f"Keyframes: {kf_labels}\n"
                        f"Tracked video_segment_metrics windows: {segs_txt or 'none'}\n"
                        "Return strict JSON with keys: "
                        '"summary" (overall narrative & hook), '
                        '"on_screen_text" (list of exact on-screen captions/offers with timestamps), '
                        '"visual_details" (list of key objects/scenes), '
                        '"cta_visual" (visible CTA/app screen and when it appears), '
                        '"potential_risks" (late demo/hook, mismatch with offer, or unclear value prop), '
                        '"segments" (list of {"timestamp": "MM:SS", "visual_description": str, "on_screen_text": str} for each keyframe).'
                    ),
                }
            )
            for kf in kf_list:
                b64 = _encode_image_b64(REPO_ROOT / kf["frame_path"])
                content.append(
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}
                )

        last_err: Exception | None = None
        for attempt in range(3):
            for model in models:
                try:
                    resp = await client.chat.completions.create(
                        model=model,
                        temperature=0,
                        response_format={"type": "json_object"},
                        messages=[{"role": "user", "content": content}],
                    )
                    raw = resp.choices[0].message.content or "{}"
                    parsed = _extract_json(raw)
                    parsed["media_path"] = rel_path
                    parsed["media_type"] = entry["media_type"]
                    parsed["ad_ids"] = entry["ad_ids"]
                    usage = {
                        "prompt_tokens": getattr(resp.usage, "prompt_tokens", 0) or 0,
                        "completion_tokens": getattr(resp.usage, "completion_tokens", 0) or 0,
                    }
                    return rel_path, parsed, usage
                except Exception as exc:
                    last_err = exc
                    continue
            await asyncio.sleep(2 ** attempt)
        raise RuntimeError(f"All VLM models failed for {rel_path}: {last_err}")


async def run_vlm_pass(concurrency: int = 4, limit: int | None = None) -> None:
    """Populate code/cache/media_descriptions.json with incremental checkpointing."""
    from openai import AsyncOpenAI

    load_dotenv(REPO_ROOT / "code" / ".env")
    base_url = os.getenv("LLM_BASE_URL")
    api_key = os.getenv("LLM_API_KEY")
    raw_models = os.getenv("VLM_MODEL") or os.getenv("PLANNER_MODEL") or ""
    models = [m.strip() for m in raw_models.split(",") if m.strip()]
    if not base_url or not api_key or not models:
        raise RuntimeError(
            "Set LLM_BASE_URL, LLM_API_KEY, and VLM_MODEL in code/.env before --run-vlm."
        )

    if not MANIFEST_PATH.exists():
        manifest = build_manifest(extract_frames=True)
    else:
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))

    existing: dict[str, Any] = {}
    if DESCRIPTIONS_PATH.exists():
        existing = json.loads(DESCRIPTIONS_PATH.read_text(encoding="utf-8"))

    pending = [(k, v) for k, v in sorted(manifest.items()) if k not in existing]
    if limit is not None:
        pending = pending[:limit]

    if not pending:
        print(f"All {len(manifest)} media assets are already cached in {DESCRIPTIONS_PATH}.")
        return

    client = AsyncOpenAI(base_url=base_url, api_key=api_key, timeout=120.0)
    sem = asyncio.Semaphore(concurrency)
    total_in, total_out = 0, 0

    tasks = [_describe_one(client, models, k, v, sem) for k, v in pending]
    failed: list[str] = []
    for coro in asyncio.as_completed(tasks):
        try:
            rel_path, desc, usage = await coro
        except Exception as exc:
            print(f"ERROR: {exc}")
            failed.append(str(exc))
            continue
        existing[rel_path] = desc
        total_in += usage["prompt_tokens"]
        total_out += usage["completion_tokens"]
        DESCRIPTIONS_PATH.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Indexed {rel_path} ({len(existing)}/{len(manifest)})")

    print(f"Done. Indexed {len(existing)}/{len(manifest)} assets (failed={len(failed)}). Tokens: in={total_in}, out={total_out}")
    if failed:
        raise RuntimeError(f"{len(failed)} assets failed VLM indexing")


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract keyframes and VLM-index dataset/media/.")
    parser.add_argument("--extract-only", action="store_true", help="Extract keyframes & manifest only.")
    parser.add_argument("--run-vlm", action="store_true", help="Run VLM indexing over pending assets.")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()

    if args.extract_only or not args.run_vlm:
        manifest = build_manifest(extract_frames=True)
        n_img = sum(1 for v in manifest.values() if v["media_type"] == "image")
        n_vid = sum(1 for v in manifest.values() if v["media_type"] == "video")
        print(f"Built manifest with {len(manifest)} assets ({n_img} images, {n_vid} videos) at {MANIFEST_PATH}")

    if args.run_vlm:
        asyncio.run(run_vlm_pass(concurrency=args.concurrency, limit=args.limit))


if __name__ == "__main__":
    main()
