"""Batch CLI: run every request through the agent loop and write output.csv."""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import sys
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent
REPO_ROOT = CODE_DIR.parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from agent.llm_client import LLMClient  # noqa: E402  (also loads code/.env)
from agent.runner import run_case  # noqa: E402
from agent.schemas import CSV_COLUMNS  # noqa: E402


def read_requests(path: Path) -> list[dict]:
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def load_checkpoint(path: Path) -> dict[str, dict]:
    """Return {case_id: entry} from a JSONL checkpoint, ignoring a torn last line."""
    done: dict[str, dict] = {}
    if not path.exists():
        return done
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict) and "case_id" in entry and "row" in entry:
                done[entry["case_id"]] = entry
    return done


def write_output(path: Path, requests: list[dict], rows: dict[str, dict]) -> int:
    """Write rows in input order (UTF-8, LF). Returns the number of rows written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(CSV_COLUMNS)
        for req in requests:
            row = rows.get(req["case_id"])
            if row is not None:
                w.writerow([row[c] for c in CSV_COLUMNS])
                n += 1
    return n


async def run_batch(requests: list[dict], llm: LLMClient, checkpoint: Path, concurrency: int,
                    resume: bool = True, traces_dir: Path | None = None,
                    progress: bool = True) -> tuple[dict[str, dict], dict[str, str]]:
    """Run all requests with bounded concurrency. Returns (rows_by_case, failures_by_case)."""
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    if not resume and checkpoint.exists():
        checkpoint.unlink()
    wanted = {r["case_id"] for r in requests}
    done = {k: v for k, v in load_checkpoint(checkpoint).items() if k in wanted} if resume else {}
    rows = {cid: e["row"] for cid, e in done.items()}
    for e in done.values():
        llm.usage.load_records(e.get("usage", []))
    failures: dict[str, str] = {}
    todo = [r for r in requests if r["case_id"] not in rows]
    if progress:
        print(f"{len(rows)} cases resumed from checkpoint, {len(todo)} to run", flush=True)

    sem = asyncio.Semaphore(max(1, concurrency))
    lock = asyncio.Lock()

    async def worker(req: dict) -> None:
        cid = req["case_id"]
        async with sem:
            try:
                plan, trace = await run_case(req, llm, traces_dir=traces_dir)
            except Exception as exc:  # noqa: BLE001
                failures[cid] = f"{type(exc).__name__}: {exc}"
                if progress:
                    print(f"[FAIL] {cid}: {failures[cid]}", flush=True)
                return
        row = plan.to_csv_row()
        entry = {"case_id": cid, "row": row, "converged": trace.get("converged"),
                 "usage": trace.get("usage", [])}
        async with lock:
            with open(checkpoint, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            rows[cid] = row
        if progress:
            print(f"[OK] {cid} converged={trace.get('converged')}", flush=True)

    await asyncio.gather(*(worker(r) for r in todo))
    return rows, failures


def _path(value: str | Path) -> Path:
    p = Path(value)
    return p if p.is_absolute() else Path.cwd() / p


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", default=str(REPO_ROOT / "dataset" / "marketing_requests.csv"))
    ap.add_argument("--output", default=str(REPO_ROOT / "output.csv"))
    ap.add_argument("--limit", type=int, default=None, help="only run the first N rows")
    ap.add_argument("--concurrency", type=int, default=int(os.getenv("MAX_CONCURRENCY", "8")))
    ap.add_argument("--checkpoint", default=str(CODE_DIR / "cache" / "checkpoint.jsonl"))
    ap.add_argument("--usage-out", default=str(CODE_DIR / "cache" / "usage_stats.json"))
    ap.add_argument("--no-resume", action="store_true", help="ignore and reset the checkpoint")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    requests = read_requests(_path(args.input))
    if args.limit is not None:
        requests = requests[: args.limit]
    llm = LLMClient()
    rows, failures = asyncio.run(run_batch(requests, llm, _path(args.checkpoint), args.concurrency,
                                           resume=not args.no_resume))
    n = write_output(_path(args.output), requests, rows)
    usage_path = _path(args.usage_out)
    usage_path.parent.mkdir(parents=True, exist_ok=True)
    usage_path.write_text(json.dumps({"summary": llm.usage.summary(), "calls": llm.usage.records()},
                                     indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {n}/{len(requests)} rows to {args.output}; failures={len(failures)}")
    for cid, msg in failures.items():
        print(f"  {cid}: {msg}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
