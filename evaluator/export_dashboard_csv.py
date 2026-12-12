#!/usr/bin/env python3
"""Turn dashboard/data.json into the two CSV files the shared dashboard reads.
Usage: python export_dashboard_csv.py dashboard/data.json dashboard/  -> daily.csv, criteria.csv"""
import csv, json, sys
from pathlib import Path
d = json.load(open(sys.argv[1])); out = Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
AI = ["prompt_spec", "review_of_ai_output", "loop_control", "token_efficiency", "tool_choice"]
ENG = ["runs", "tests", "code_quality", "git_hygiene", "days_outcome"]
LABEL = dict(zip(AI + ENG, ["Prompt spec", "Review of AI output", "Loop control", "Token efficiency", "Tool choice",
                            "Runs", "Tests", "Code quality", "Git hygiene", "Day's outcome"]))
uc = {s["learner_id"]: s["use_case"] for s in d["summary"]}
with open(out / "daily.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["day", "learner_id", "name", "use_case", "ai", "eng", "total", "confirmed", "tests_passed", "tests_failed",
                "acceptance", "tokens", "commit", "flags", "scored_by"])
    for r in d["rows"]:
        t = r["tests"] or {}
        w.writerow([r["day"], r["learner_id"], r["name"], uc[r["learner_id"]], r["ai"], r["eng"], r["total"],
                    "yes" if r["confirmed"] else "no", t.get("passed", 0), t.get("failed", 0),
                    f"{t.get('acc_passed', 0)}/{t.get('acc_total', 0)}", r["tokens"] or "", r["commit"] or "",
                    "; ".join(r["flags"]), r["source"]])
with open(out / "criteria.csv", "w", newline="") as f:
    w = csv.writer(f); w.writerow(["day", "learner_id", "name", "area", "criterion", "score", "reason"])
    for r in d["rows"]:
        for k in AI + ENG:
            w.writerow([r["day"], r["learner_id"], r["name"], "AI fluency" if k in AI else "Engineering",
                        LABEL[k], r["scores"][k], r["reasons"][k]])
print("Wrote", out / "daily.csv", "and", out / "criteria.csv")
