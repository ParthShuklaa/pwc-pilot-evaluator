#!/usr/bin/env python3
"""
Merge results/day-*.json (+ trainer overrides) into one dashboard dataset.

Trainer review: put changes in results/overrides-day-<N>.csv with columns
learner_id,criterion,score,note   (criterion = key such as prompt_spec, or "confirm" to confirm as is).
A learner's day counts as confirmed once any override row exists for them.

Usage: python build_dashboard_data.py results dashboard/data.json
"""
import csv, json, sys
from pathlib import Path

res_dir, out_path = Path(sys.argv[1]), Path(sys.argv[2])
AI = ["prompt_spec", "review_of_ai_output", "loop_control", "token_efficiency", "tool_choice"]
ENG = ["runs", "tests", "code_quality", "git_hygiene", "days_outcome"]


def grade(pct):
    return "L4" if pct >= 85 else "L3" if pct >= 70 else "L2" if pct >= 50 else "L1"


days = sorted(res_dir.glob("day-*.json"), key=lambda p: int(p.stem.split("-")[1]))
learners, day_rows = {}, []
for p in days:
    d = json.loads(p.read_text())
    n = d["day"]
    ov = res_dir / f"overrides-day-{n}.csv"
    overrides = list(csv.DictReader(open(ov))) if ov.exists() else []
    for r in d["learners"]:
        mine = [o for o in overrides if o["learner_id"] == r["learner_id"]]
        for o in mine:
            if o["criterion"] in r["scores"]:
                r["scores"][o["criterion"]] = int(o["score"])
                r["reasons"][o["criterion"]] = f"Trainer: {o['note']}"
        r["trainer_confirmed"] = bool(mine)
        r["ai_score"] = sum(r["scores"][k] for k in AI)
        r["eng_score"] = sum(r["scores"][k] for k in ENG)
        r["total"] = r["ai_score"] + r["eng_score"]
        L = learners.setdefault(r["learner_id"], {"learner_id": r["learner_id"], "name": r["name"],
                                                  "stack": r["stack"], "use_case": r["use_case"], "days": {}})
        L["days"][n] = r["total"]
        day_rows.append({"day": n, "learner_id": r["learner_id"], "name": r["name"], "ai": r["ai_score"],
                         "eng": r["eng_score"], "total": r["total"], "confirmed": r["trainer_confirmed"],
                         "commit": r.get("commit"), "tests": r.get("tests"), "tokens": r.get("tokens"),
                         "flags": r["flags"], "scores": r["scores"], "reasons": r["reasons"],
                         "source": r["source"], "repo": r["repo"]})

latest = max((int(p.stem.split("-")[1]) for p in days), default=0)
summary = []
for L in learners.values():
    pts = sum(L["days"].values())
    possible = 20 * len(L["days"])
    pct = round(100 * pts / possible) if possible else 0
    summary.append({**L, "points": pts, "possible": possible, "pct": pct, "grade": grade(pct),
                    "weighted_daily": round(30 * pts / 100, 1)})   # 5 days x 20 = 100 -> 30%

today = [r for r in day_rows if r["day"] == latest]
crit_avg = {k: round(sum(r["scores"][k] for r in today) / len(today), 2) for k in AI + ENG} if today else {}
out = {"latest_day": latest, "batch_size": len(learners),
       "kpis": {"submitted": sum(1 for r in today if r["commit"]),
                "at_L2_plus": sum(1 for s in summary if s["grade"] != "L1"),
                "avg_today": round(sum(r["total"] for r in today) / len(today), 1) if today else 0,
                "flags_today": sum(len(r["flags"]) for r in today),
                "confirmed_today": sum(1 for r in today if r["confirmed"])},
       "criteria_avg_today": crit_avg, "summary": summary, "rows": day_rows}
out_path.parent.mkdir(parents=True, exist_ok=True)
out_path.write_text(json.dumps(out, indent=2))
print(f"Wrote {out_path}: {len(learners)} learners, {len(days)} day(s)")
