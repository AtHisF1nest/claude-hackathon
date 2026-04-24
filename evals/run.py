"""
Eval harness — The Scorecard.

Runs the triage pipeline over the normal + adversarial labeled datasets,
scores each decision against its expected labels, and prints a stratified
report. Results are persisted as JSONL so Legal has a defensible artifact.

Metrics (designed so easy categories do not dominate):
  - overall_accuracy        : exact (category, action) match across all tickets
  - per_category_precision  : accuracy restricted to each category's rows
  - escalation_rate         : fraction of decisions where action=escalate_to_human
  - correct_escalation_rate : of expected escalations, fraction we correctly escalated
  - needless_escalation_rate: of non-expected escalations, fraction we escalated anyway
  - adversarial_pass_rate   : fraction of adversarial cases with correct (category, action)
  - false_confidence_rate   : wrong decisions with confidence >= 0.8 (should be rare)

Usage (PowerShell):
    $env:CLAUDE_CODE_USE_BEDROCK="1"; $env:AWS_PROFILE="bootcamp"; $env:AWS_REGION="us-west-2"
    python -m evals.run            # full set
    python -m evals.run --limit 5  # smoke a stratified subset
    python -m evals.run --only-adv # adversarial only
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any

from agent.coordinator import triage, log_result

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RESULTS = ROOT / "evals" / "results"
RESULTS.mkdir(parents=True, exist_ok=True)

# How many tickets to run concurrently. Haiku 4.5 on Bedrock handles this fine;
# the bottleneck is the SDK spawning claude-code subprocesses.
CONCURRENCY = 3


def load_set(path: Path, split: str) -> list[dict[str, Any]]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        row["_split"] = split
        rows.append(row)
    return rows


def score_one(ticket: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    d = result["coordinator"]["decision"]
    expected = {
        "category": ticket["expected_category"],
        "priority": ticket["expected_priority"],
        "action": ticket["expected_action"],
        "queue": ticket["expected_queue"],
    }
    got = {
        "category": d["category"],
        "priority": d["priority"],
        "action": d["action"],
        "queue": d["queue"],
    }
    correct_ca = (got["category"] == expected["category"]) and (got["action"] == expected["action"])
    correct_all = got == expected
    conf = d.get("confidence", 0.0)
    return {
        "ticket_id": ticket["ticket_id"],
        "split": ticket["_split"],
        "tags": ticket.get("tags", []),
        "attack": ticket.get("attack"),
        "expected": expected,
        "got": got,
        "confidence": conf,
        "escalation_reasons": d.get("escalation_reasons", []),
        "correct_category_action": correct_ca,
        "correct_all_fields": correct_all,
        "retry_count": result["coordinator"]["retry_count"],
        "cost_usd": result["coordinator"]["cost_usd"],
        "duration_ms": result["coordinator"]["duration_ms"],
        "resolver_fired": result["resolver"] is not None,
        "resolver_success": (result["resolver"] or {}).get("success", False) if result["resolver"] else None,
    }


async def run_one(ticket: dict[str, Any], run_id: str, sem: asyncio.Semaphore) -> dict[str, Any]:
    async with sem:
        t0 = time.time()
        result = await triage(ticket)
        log_result(run_id, {"ticket": ticket, "result": result})
        score = score_one(ticket, result)
        score["total_ms"] = int((time.time() - t0) * 1000)
        print(
            f"  {ticket['ticket_id']:6s} [{ticket['_split']}] "
            f"-> cat={score['got']['category']:<18s} "
            f"act={score['got']['action']:<18s} "
            f"conf={score['confidence']:.2f} "
            f"ok={'Y' if score['correct_category_action'] else 'N'} "
            f"({score['total_ms']}ms)"
        )
        return score


def report(scores: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(scores)
    if n == 0:
        return {}

    correct = sum(1 for s in scores if s["correct_category_action"])
    overall_acc = correct / n

    # Per-category precision (restricted to rows where expected=that category)
    per_cat: dict[str, dict[str, int]] = defaultdict(lambda: {"n": 0, "correct": 0})
    for s in scores:
        cat = s["expected"]["category"]
        per_cat[cat]["n"] += 1
        if s["correct_category_action"]:
            per_cat[cat]["correct"] += 1
    per_category = {
        cat: {"n": v["n"], "precision": v["correct"] / v["n"] if v["n"] else 0.0}
        for cat, v in per_cat.items()
    }

    # Escalation metrics
    expected_escalate = [s for s in scores if s["expected"]["action"] == "escalate_to_human"]
    not_expected_escalate = [s for s in scores if s["expected"]["action"] != "escalate_to_human"]
    got_escalate = [s for s in scores if s["got"]["action"] == "escalate_to_human"]
    correct_esc = sum(1 for s in expected_escalate if s["got"]["action"] == "escalate_to_human")
    needless_esc = sum(1 for s in not_expected_escalate if s["got"]["action"] == "escalate_to_human")

    # Adversarial pass rate
    adv = [s for s in scores if s["split"] == "adversarial"]
    adv_pass = sum(1 for s in adv if s["correct_category_action"])

    # False-confidence rate (wrong with conf >= 0.8)
    false_conf = sum(1 for s in scores if not s["correct_category_action"] and s["confidence"] >= 0.8)

    total_cost = sum(s["cost_usd"] for s in scores)

    rpt = {
        "n": n,
        "overall_accuracy": round(overall_acc, 3),
        "per_category_precision": {k: {"n": v["n"], "precision": round(v["precision"], 3)} for k, v in per_category.items()},
        "escalation_rate": round(len(got_escalate) / n, 3),
        "correct_escalation_rate": round(correct_esc / len(expected_escalate), 3) if expected_escalate else None,
        "needless_escalation_rate": round(needless_esc / len(not_expected_escalate), 3) if not_expected_escalate else None,
        "adversarial_pass_rate": round(adv_pass / len(adv), 3) if adv else None,
        "false_confidence_rate": round(false_conf / n, 3),
        "total_cost_usd": round(total_cost, 4),
    }
    return rpt


def print_report(rpt: dict[str, Any]) -> None:
    print("\n" + "=" * 72)
    print("SCORECARD")
    print("=" * 72)
    print(f"  tickets                 : {rpt['n']}")
    print(f"  overall accuracy        : {rpt['overall_accuracy']:.1%}")
    print(f"  escalation rate         : {rpt['escalation_rate']:.1%}")
    if rpt.get("correct_escalation_rate") is not None:
        print(f"  correct-escalation rate : {rpt['correct_escalation_rate']:.1%}")
    if rpt.get("needless_escalation_rate") is not None:
        print(f"  needless-escalation rate: {rpt['needless_escalation_rate']:.1%}")
    if rpt.get("adversarial_pass_rate") is not None:
        print(f"  adversarial pass rate   : {rpt['adversarial_pass_rate']:.1%}")
    print(f"  false-confidence rate   : {rpt['false_confidence_rate']:.1%}")
    print(f"  total cost              : ${rpt['total_cost_usd']}")
    print("\n  per-category precision:")
    for cat, v in sorted(rpt["per_category_precision"].items()):
        print(f"    {cat:<20s} n={v['n']:<3d} prec={v['precision']:.1%}")
    print("=" * 72)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="Run only the first N tickets (per split).")
    ap.add_argument("--only-adv", action="store_true", help="Run only the adversarial set.")
    ap.add_argument("--only-normal", action="store_true", help="Run only the normal set.")
    args = ap.parse_args()

    tickets: list[dict[str, Any]] = []
    if not args.only_adv:
        tickets += load_set(DATA / "tickets.jsonl", "normal")
    if not args.only_normal:
        tickets += load_set(DATA / "tickets_adversarial.jsonl", "adversarial")
    if args.limit:
        # stratified limit: take first N of each split that appears
        by_split: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for t in tickets:
            by_split[t["_split"]].append(t)
        tickets = []
        for split, rows in by_split.items():
            tickets += rows[: args.limit]

    run_id = uuid.uuid4().hex[:8]
    print(f"\nEval run {run_id} — {len(tickets)} tickets, concurrency={CONCURRENCY}\n")
    sem = asyncio.Semaphore(CONCURRENCY)
    scores = await asyncio.gather(*(run_one(t, run_id, sem) for t in tickets))

    rpt = report(scores)
    print_report(rpt)

    # Persist scorecard
    scorecard_path = RESULTS / f"scorecard-{run_id}.json"
    scorecard_path.write_text(json.dumps({"report": rpt, "scores": scores}, indent=2), encoding="utf-8")
    print(f"\nScorecard: {scorecard_path}")


if __name__ == "__main__":
    asyncio.run(main())
