#!/usr/bin/env python3
"""Build roster.csv from the learners' forks of the capstone repo.

Every learner forks ParthShuklaa/pwc-capstone-learner and names it pwc-l0X. This script lists the
forks through the public GitHub API, matches pwc-l0X to learners.csv, and writes roster.csv.
Learners without a fork yet are written with an empty repo, so the evaluator flags them.

Usage:  python evaluator/discover_forks.py [--upstream ParthShuklaa/pwc-capstone-learner] [--out roster.csv]
        Extra links (a learner whose fork has another name): add rows to repo-overrides.csv (learner_id,repo).
"""
import argparse, csv, json, os, re, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def list_forks(upstream):
    forks, page = [], 1
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "pwc-pilot-evaluator"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    while True:
        req = urllib.request.Request(f"https://api.github.com/repos/{upstream}/forks?per_page=100&page={page}", headers=headers)
        with urllib.request.urlopen(req, timeout=30) as r:
            batch = json.load(r)
        forks += batch
        if len(batch) < 100:
            return forks
        page += 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--upstream", default="ParthShuklaa/pwc-capstone-learner")
    ap.add_argument("--learners", default=str(ROOT / "learners.csv"))
    ap.add_argument("--overrides", default=str(ROOT / "repo-overrides.csv"))
    ap.add_argument("--out", default=str(ROOT / "roster.csv"))
    a = ap.parse_args()

    learners = list(csv.DictReader(open(a.learners)))
    by_user = {l["github_username"].lower(): l["learner_id"] for l in learners if l.get("github_username")}
    found = {}
    for f in list_forks(a.upstream):
        m = re.fullmatch(r"pwc-(l\d{2})", f["name"].lower())
        lid = m.group(1).upper() if m else by_user.get(f["owner"]["login"].lower())  # any fork name works for a known user
        if lid:
            # several forks with the same name: keep the most recently pushed one
            if lid not in found or f["pushed_at"] > found[lid]["pushed_at"]:
                found[lid] = {"repo": f["clone_url"], "branch": f.get("default_branch") or "main", "pushed_at": f["pushed_at"]}
    if Path(a.overrides).exists():
        for row in csv.DictReader(open(a.overrides)):
            found[row["learner_id"].upper()] = {"repo": row["repo"], "branch": row.get("branch") or "main", "pushed_at": ""}

    with open(a.out, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["learner_id", "name", "stack", "use_case", "repo", "branch"])
        for l in learners:
            f = found.get(l["learner_id"], {})
            w.writerow([l["learner_id"], l["name"], "capstone", l["project"], f.get("repo", ""), f.get("branch", "main")])
    print(f"Forks found for {sum(1 for l in learners if l['learner_id'] in found)}/{len(learners)} learners -> {a.out}")
    for l in learners:
        print(f"  {l['learner_id']} {l['name']:<20} {found.get(l['learner_id'], {}).get('repo', '(no fork yet)')}")


if __name__ == "__main__":
    main()
