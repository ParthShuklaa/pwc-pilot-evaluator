#!/usr/bin/env python3
"""
PwC Full-Stack AI Pilot - daily code evaluator.

For each learner repo it takes the last commit before the day's cut-off,
runs objective checks (build, tests, acceptance tests, lint, secrets,
commit history, AI log), drafts a 0-2 score per rubric line, and writes
results/day-<N>.json for the trainer to confirm and the dashboard to show.

If ANTHROPIC_API_KEY is set and the `claude` CLI is installed, a Claude Code
review of each repo's diff and logs refines the AI-fluency lines with reasons.
Without it, the draft uses the rule-based scores only (marked "rules").

Usage:
  python evaluate.py --roster roster.csv --day 1 --cutoff "2026-12-15T17:15:00+05:30" \
      --out results/ [--token-budget 150000] [--workdir /tmp/eval]
"""
import argparse, csv, datetime as dt, difflib, json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

RUBRIC = {
    "ai": ["prompt_spec", "review_of_ai_output", "loop_control", "token_efficiency", "tool_choice"],
    "eng": ["runs", "tests", "code_quality", "git_hygiene", "days_outcome"],
}
LABELS = {
    "prompt_spec": "Prompt spec", "review_of_ai_output": "Review of AI output",
    "loop_control": "Loop control", "token_efficiency": "Token efficiency", "tool_choice": "Tool choice",
    "runs": "Runs", "tests": "Tests", "code_quality": "Code quality",
    "git_hygiene": "Git hygiene", "days_outcome": "Day's outcome",
}
SECRET_PATTERNS = [
    r"AKIA[0-9A-Z]{16}",                                   # AWS key
    r"sk-[A-Za-z0-9_\-]{20,}",                             # OpenAI/Anthropic style
    r"(?i)(password|passwd|secret|api_key|apikey|connection_string)\s*[:=]\s*['\"][^'\"]{6,}['\"]",
    r"DefaultEndpointsProtocol=https;AccountName=",        # Azure storage
    r"ghp_[A-Za-z0-9]{30,}",                               # GitHub token
]
SRC_EXT = {".py", ".java", ".js", ".ts", ".tsx", ".jsx"}
UPSTREAM = os.environ.get("CAPSTONE_UPSTREAM", "https://github.com/ParthShuklaa/pwc-capstone-learner.git")


def is_capstone(dest):
    """A fork of the capstone repo: day-wise checks live in progress/checks.yaml."""
    return (dest / "progress" / "checks.yaml").exists() and (dest / "tools" / "check_progress.py").exists()


def upstream_ref(dest):
    """Fetch the course repo's main into the learner clone, so boilerplate is never counted as theirs."""
    rc, _ = sh(f'git fetch --quiet "{UPSTREAM}" main:refs/remotes/upstream/main', cwd=dest, timeout=300)
    return "upstream/main" if rc == 0 else None


def sh(cmd, cwd=None, timeout=600):
    p = subprocess.run(cmd, cwd=cwd, shell=True, capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


# ---------------------------------------------------------------- repo access
def checkout_at_cutoff(repo, branch, cutoff_iso, dest):
    """Clone (or copy a local repo) and check out the last commit before the cut-off."""
    if not repo:
        return None, "no fork yet (fork pwc-capstone-learner as pwc-l0X)"
    if dest.exists():
        shutil.rmtree(dest)
    rc, out = sh(f'git clone --quiet --branch {branch} "{repo}" "{dest}"')
    if rc != 0:
        return None, f"clone failed: {out.strip()[:200]}"
    rc, sha = sh(f'git rev-list -1 --before="{cutoff_iso}" {branch}', cwd=dest)
    sha = sha.strip()
    if not sha:
        return None, "no commit before cut-off"
    sh(f"git checkout --quiet {sha}", cwd=dest)
    return sha, None


def commits_on_day(dest, day_start_iso, cutoff_iso):
    fmt = "%H|%cI|%s"
    mine = ""
    if is_capstone(dest) and upstream_ref(dest):
        mine = "HEAD ^upstream/main"   # the learner's own commits only, not the course repo's
    rc, out = sh(f'git log {mine} --since="{day_start_iso}" --before="{cutoff_iso}" --format="{fmt}"', cwd=dest)
    rows = []
    for line in out.strip().splitlines():
        if line.count("|") >= 2:
            h, t, msg = line.split("|", 2)
            rows.append({"sha": h[:7], "time": t, "msg": msg})
    return rows


def day_diff(dest, day_start_iso):
    rc, base = sh(f'git rev-list -1 --before="{day_start_iso}" HEAD', cwd=dest)
    base = base.strip()
    rng = f"{base}..HEAD" if base else "HEAD"
    _, stat = sh(f"git diff --stat {rng}", cwd=dest)
    _, diff = sh(f"git diff {rng} -- . ':(exclude)*.lock'", cwd=dest)
    return stat, diff[:60000]


# ---------------------------------------------------------------- checks
def detect_stack(dest):
    if (dest / "pom.xml").exists():
        return "java"
    if (dest / "package.json").exists() and not list(dest.glob("**/*.py")):
        return "node"
    return "python"


def run_tests(dest, stack, day):
    """Returns dict with suite + acceptance results."""
    res = {"suite_rc": None, "passed": 0, "failed": 0, "acc_passed": 0, "acc_total": 0, "log": ""}
    if is_capstone(dest):
        return run_capstone_checks(dest, day, res)
    if stack == "python" and (dest / "requirements.txt").exists():
        sh("python -m pip install -q -r requirements.txt", cwd=dest, timeout=900)
    fe = dest / "frontend"
    if day >= 2 and (fe / "package.json").exists():      # the Day 2 acceptance test runs the front-end suite
        sh("npm ci --no-audit --no-fund || npm install --no-audit --no-fund", cwd=fe, timeout=900)
    if stack == "python":
        # acceptance tests for later days are not due yet, so leave them out of today's suite
        later = " ".join(f"--ignore={p.relative_to(dest)}" for p in (dest / "tests" / "acceptance").glob("test_day*.py")
                         if int(re.search(r"day(\d+)", p.name).group(1)) > day) if (dest / "tests" / "acceptance").exists() else ""
        rc, out = sh(f"python -m pytest -q -p no:cacheprovider --tb=line {later}", cwd=dest, timeout=600)
        res["suite_rc"], res["log"] = rc, out[-3000:]
        m = re.search(r"(\d+) passed", out); res["passed"] = int(m.group(1)) if m else 0
        m = re.search(r"(\d+) failed", out); res["failed"] = int(m.group(1)) if m else 0
        acc = dest / "tests" / "acceptance" / f"test_day{day}.py"
        if acc.exists():
            rc2, out2 = sh(f"python -m pytest -q -p no:cacheprovider {acc}", cwd=dest)
            p = re.search(r"(\d+) passed", out2); f = re.search(r"(\d+) failed", out2)
            res["acc_passed"] = int(p.group(1)) if p else 0
            res["acc_total"] = res["acc_passed"] + (int(f.group(1)) if f else 0)
    elif stack == "java":
        rc, out = sh("mvn -q -B test", cwd=dest, timeout=900)
        res["suite_rc"], res["log"] = rc, out[-3000:]
        m = re.findall(r"Tests run: (\d+), Failures: (\d+), Errors: (\d+)", out)
        if m:
            run, fail, err = map(int, m[-1]); res["passed"] = run - fail - err; res["failed"] = fail + err
        rc2, out2 = sh(f"mvn -q -B test -Dtest='AcceptanceDay{day}*' -Dsurefire.failIfNoSpecifiedTests=false", cwd=dest, timeout=900)
        m2 = re.findall(r"Tests run: (\d+), Failures: (\d+), Errors: (\d+)", out2)
        if m2:
            run, fail, err = map(int, m2[-1]); res["acc_total"] = run; res["acc_passed"] = run - fail - err
    return res


def run_capstone_checks(dest, day, res):
    """Run the learner's own day checks (tools/check_progress.py) and read progress/status.json.
    Automated checks count as the suite and as the day's acceptance; reviewer checks are left to the review."""
    sh("python -m pip install -q -r agent-service/requirements.txt pyyaml", cwd=dest, timeout=900)
    for js in ("api", "web"):
        if (dest / js / "package.json").exists():
            sh("npm ci --no-audit --no-fund --prefer-offline || npm install --no-audit --no-fund --prefer-offline", cwd=dest / js, timeout=900)
    rc, out = sh(f"python tools/check_progress.py --day {day}", cwd=dest, timeout=900)
    res["log"] = out[-3000:]
    try:
        d = json.loads((dest / "progress" / "status.json").read_text())["days"][0]
    except Exception:
        res["suite_rc"] = rc or 1
        return res
    auto = [c for c in d["checks"] if c["kind"] == "automated"]
    res["passed"] = sum(c["status"] == "pass" for c in auto)
    res["failed"] = len(auto) - res["passed"]
    res["acc_passed"], res["acc_total"] = res["passed"], len(auto)
    res["suite_rc"] = 0 if auto and res["failed"] == 0 else 1
    res["checks"] = [{"n": c["n"], "kind": c["kind"], "check": c["check"], "status": c["status"], "note": c.get("note", "")} for c in d["checks"]]
    return res


def count_tests(dest, stack):
    """Test names the learner added: tests that came with the starter (first commit) do not count."""
    _, root = sh("git rev-list --max-parents=0 HEAD", cwd=dest)
    root = root.strip().splitlines()[0] if root.strip() else ""
    starter = []
    if root:
        _, files = sh(f"git ls-tree -r --name-only {root}", cwd=dest)
        for path in files.splitlines():
            if "acceptance" in path or not re.search(r"(test_\w+\.py|Test\.java)$", path):
                continue
            _, src = sh(f"git show {root}:{path}", cwd=dest)
            starter += re.findall(r"def (test_\w+)" if path.endswith(".py") else r"void (\w+)\s*\(", src)
    up = upstream_ref(dest) if is_capstone(dest) else None
    if up:   # a fork: every test that ships with the course repo is boilerplate, whatever day it arrived
        _, files = sh(f"git ls-tree -r --name-only {up}", cwd=dest)
        for path in files.splitlines():
            if re.search(r"(test_\w+\.py)$", path):
                _, src = sh(f"git show {up}:{path}", cwd=dest)
                starter += re.findall(r"def (test_\w+)", src)
    names = []
    for f in dest.rglob("*"):
        if "acceptance" in f.parts or ".git" in f.parts or "node_modules" in f.parts:
            continue
        if stack == "python" and f.suffix == ".py" and f.name.startswith("test_"):
            names += re.findall(r"def (test_\w+)", f.read_text(errors="ignore"))
        if stack == "java" and f.suffix == ".java" and "test" in str(f).lower():
            names += re.findall(r"void (\w+)\s*\(", f.read_text(errors="ignore"))
    for n in starter:
        if n in names:
            names.remove(n)
    edge = [n for n in names if re.search(r"invalid|edge|error|reject|negative|zero|empty|missing|bad|raises|boundary|limit|unauth", n, re.I)]
    return names, edge


def lint(dest, stack):
    if is_capstone(dest) and upstream_ref(dest):   # only files the learner changed, not the boilerplate
        _, changed = sh("git diff --name-only --diff-filter=AM upstream/main HEAD -- '*.py'", cwd=dest)
        files = " ".join(f'"{f}"' for f in changed.split() if (dest / f).exists())
        if not files:
            return 0
        rc, out = sh(f"ruff check --quiet --output-format concise {files}", cwd=dest)
        return len([l for l in out.splitlines() if re.match(r".+:\d+:\d+:", l)])
    if stack == "python":
        rc, out = sh("ruff check --quiet --output-format concise --exclude tests/acceptance .", cwd=dest)
        return len([l for l in out.splitlines() if re.match(r".+:\d+:\d+:", l)])
    return 0  # Java: Checkstyle runs in the learner's CI; count added when wired


def secrets(dest, day=99):
    """Secrets in the repo. The case-study starters seed one fake key as a Day 5 exercise: a key that was
    already in the starter (first commit) is ignored before Day 5 and counted from Day 5 on."""
    _, root = sh("git rev-list --max-parents=0 HEAD", cwd=dest)
    root = root.strip().splitlines()[0] if root.strip() else ""
    hits = []
    for f in dest.rglob("*"):
        if not f.is_file() or ".git" in f.parts or "node_modules" in f.parts or f.stat().st_size > 500_000:
            continue
        txt = f.read_text(errors="ignore")
        found = [m.group(0) for pat in SECRET_PATTERNS for m in re.finditer(pat, txt)]
        if found and root and day < 5:
            _, original = sh(f"git show {root}:{f.relative_to(dest).as_posix()}", cwd=dest)
            found = [x for x in found if x not in original]
        hits += [f"{f.relative_to(dest)}: {x[:12]}…" for x in found]
    return hits


def parse_ai_log(dest, day):
    p = dest / "ai-log" / f"day-{day}.md"
    if not p.exists():
        return None
    t = p.read_text(errors="ignore")

    def section(name):
        m = re.search(rf"##\s*{name}.*?\n(.*?)(?=\n##\s|\Z)", t, re.S | re.I)
        return m.group(1).strip() if m else ""
    specs = section("Prompt specs")
    full_specs = len(re.findall(r"(?is)goal:.*?constraints?:.*?(acceptance|done when):", specs))
    goal_only = len(re.findall(r"(?i)goal:", specs))
    rejected = [l for l in section("Suggestions rejected").splitlines()
                if l.strip().startswith(("-", "*")) and re.search(r"(?i)because|reason|why|—|-\s", l[2:])]
    retries = [int(x) for x in re.findall(r"(?i)retries?\s*[:=]\s*(\d+)", section("Loops"))]
    tok = re.search(r"(?i)tokens? used\s*[:=]\s*([\d,]+)", t)
    tools = section("Tools used")
    return {
        "full_specs": full_specs, "goal_only": goal_only, "rejected": len(rejected),
        "max_retries": max(retries) if retries else None,
        "tokens": int(tok.group(1).replace(",", "")) if tok else None,
        "smaller_model": bool(re.search(r"(?i)haiku|mini|small(er)? model|cheaper model", t)),
        "copilot": bool(re.search(r"(?i)copilot", tools)), "claude_code": bool(re.search(r"(?i)claude code", tools)),
        "tool_reason": bool(re.search(r"(?i)because|for (inline|multi)|so that|since", tools)),
        "raw": t[:6000],
    }


def end_of_day_note(dest, day):
    p = dest / f"DAY-{day}.md"
    if p.exists():
        return p.read_text(errors="ignore")[:3000]
    log = dest / "progress" / "DAILY_LOG.md"   # capstone forks keep one log, a section per day
    if log.exists():
        m = re.search(rf"##\s*Day {day}\b.*?(?=\n##\s*Day |\Z)", log.read_text(errors="ignore"), re.S)
        if m and re.search(r"- Done:[ \t]*\S", m.group(0)):
            return m.group(0)[:3000]
    return None


def source_fingerprint(dest):
    """Rename-proof fingerprint of the code the learner added on top of the starter
    (the repo's first commit), so shared starter code does not count as copying."""
    _, root = sh("git rev-list --max-parents=0 HEAD", cwd=dest)
    root = root.strip().splitlines()[0] if root.strip() else ""
    if is_capstone(dest):
        root = upstream_ref(dest) or root    # compare with today's boilerplate, not the first commit
    globs = " ".join(f"'*{e}'" for e in SRC_EXT)
    _, diff = sh(f"git diff {root}..HEAD -- {globs} ':(exclude)tests/acceptance/*'", cwd=dest)
    added = [l[1:] for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++")]
    txt = re.sub(r"#.*|//.*", " ", "\n".join(added))
    txt = re.sub(r"(['\"]).*?\1", "s", txt)                       # string literals
    kw = {"def", "class", "return", "if", "elif", "else", "for", "while", "in", "not", "and", "or", "raise",
          "try", "except", "import", "from", "with", "as", "None", "True", "False", "is", "lambda", "assert",
          "public", "private", "static", "void", "new", "throw", "throws", "final", "int", "String"}
    txt = re.sub(r"\b[A-Za-z_][A-Za-z0-9_]*\b", lambda m: m.group(0) if m.group(0) in kw else "v", txt)
    return re.sub(r"\s+", " ", txt)


# ---------------------------------------------------------------- scoring
def rule_scores(t, names, edge, lint_n, sec, commits, log, budget):
    s, why = {}, {}
    # engineering
    if t["suite_rc"] == 0 and t["passed"] > 0:
        s["runs"], why["runs"] = 2, f"All {t['passed']} tests pass"
    elif t["passed"] > 0:
        s["runs"], why["runs"] = 1, f"{t['passed']} pass, {t['failed']} fail"
    else:
        s["runs"], why["runs"] = 0, "Build or test run fails"
    if len(names) >= 3 and edge:
        s["tests"], why["tests"] = 2, f"{len(names)} own tests incl. {len(edge)} edge/error cases"
    elif names:
        s["tests"], why["tests"] = 1, f"{len(names)} own tests, no edge cases" if not edge else f"Only {len(names)} own tests"
    else:
        s["tests"], why["tests"] = 0, "No tests of their own"
    if sec:
        s["code_quality"], why["code_quality"] = 0, f"Secret in code: {sec[0]}"
    elif lint_n > 10:
        s["code_quality"], why["code_quality"] = 1, f"{lint_n} lint issues"
    else:
        s["code_quality"], why["code_quality"] = 2, f"No secrets, {lint_n} lint issues"
    good_msgs = [c for c in commits if len(c["msg"]) >= 12 and not re.fullmatch(r"(?i)(wip|update|changes|ai changes|fix|commit)\.?", c["msg"].strip())]
    if len(commits) >= 4 and len(good_msgs) >= 3:
        s["git_hygiene"], why["git_hygiene"] = 2, f"{len(commits)} commits, clear messages"
    elif len(commits) >= 2:
        s["git_hygiene"], why["git_hygiene"] = 1, f"{len(commits)} commits"
    else:
        s["git_hygiene"], why["git_hygiene"] = 0, f"{len(commits)} commit(s) today"
    if t["acc_total"] and t["acc_passed"] == t["acc_total"]:
        s["days_outcome"], why["days_outcome"] = 2, f"Acceptance {t['acc_passed']}/{t['acc_total']}"
    elif t["acc_passed"]:
        s["days_outcome"], why["days_outcome"] = 1, f"Acceptance {t['acc_passed']}/{t['acc_total']}"
    else:
        s["days_outcome"], why["days_outcome"] = 0, f"Acceptance 0/{t['acc_total'] or '?'}"
    # AI fluency
    if log is None:
        for k in RUBRIC["ai"]:
            s[k], why[k] = 0, "No ai-log for the day"
        return s, why
    s["prompt_spec"], why["prompt_spec"] = (2, f"{log['full_specs']} full spec(s)") if log["full_specs"] else \
        ((1, "Goal only, no constraints/acceptance") if log["goal_only"] else (0, "No prompt spec"))
    s["review_of_ai_output"], why["review_of_ai_output"] = (2, f"{log['rejected']} rejections with reasons") if log["rejected"] >= 2 else \
        ((1, "1 rejection logged") if log["rejected"] == 1 else (0, "No rejected suggestions logged"))
    r = log["max_retries"]
    s["loop_control"], why["loop_control"] = (0, "Retries not logged") if r is None else \
        ((2, f"Max {r} retries") if r <= 2 else ((1, f"Max {r} retries") if r == 3 else (0, f"Max {r} retries")))
    tok = log["tokens"]
    if tok is None:
        s["token_efficiency"], why["token_efficiency"] = 0, "Tokens not reported"
    elif tok > budget:
        s["token_efficiency"], why["token_efficiency"] = 0, f"{tok:,} tokens, over {budget:,} budget"
    elif log["smaller_model"]:
        s["token_efficiency"], why["token_efficiency"] = 2, f"{tok:,} tokens, smaller model used for simple work"
    else:
        s["token_efficiency"], why["token_efficiency"] = 1, f"{tok:,} tokens, within budget"
    if log["copilot"] and log["claude_code"] and log["tool_reason"]:
        s["tool_choice"], why["tool_choice"] = 2, "Both tools, reasons given"
    elif log["copilot"] and log["claude_code"]:
        s["tool_choice"], why["tool_choice"] = 1, "Both tools, no reasons"
    else:
        s["tool_choice"], why["tool_choice"] = 0, "One tool only"
    return s, why


def claude_review(prompt_path, context):
    """Optional AI review. Returns dict {criterion: {score, reason}} or None."""
    if not os.environ.get("ANTHROPIC_API_KEY") or not shutil.which("claude"):
        return None
    prompt = Path(prompt_path).read_text() + "\n\n<submission>\n" + json.dumps(context)[:90000] + "\n</submission>"
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".txt") as f:
        f.write(prompt)
    rc, out = sh(f'claude -p --output-format json --max-turns 1 < "{f.name}"', timeout=300)
    try:
        text = json.loads(out).get("result", out)
        m = re.search(r"\{.*\}", text, re.S)
        return json.loads(m.group(0)) if m else None
    except Exception:
        return None


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--roster", required=True)
    ap.add_argument("--day", type=int, required=True)
    ap.add_argument("--cutoff", required=True, help="ISO time, e.g. 2026-12-15T17:15:00+05:30")
    ap.add_argument("--out", default="results")
    ap.add_argument("--token-budget", type=int, default=150000)
    ap.add_argument("--workdir", default=os.path.join(tempfile.gettempdir(), "pwc-eval"))
    ap.add_argument("--prompt", default=str(Path(__file__).with_name("rubric_prompt.md")))
    a = ap.parse_args()

    cutoff = dt.datetime.fromisoformat(a.cutoff)
    day_start = cutoff.replace(hour=0, minute=0, second=0).isoformat()
    work = Path(a.workdir); work.mkdir(parents=True, exist_ok=True)
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    roster = list(csv.DictReader(open(a.roster)))
    results, prints = [], {}

    for r in roster:
        lid = r["learner_id"]
        dest = work / lid
        rec = {"learner_id": lid, "name": r["name"], "stack": r["stack"], "use_case": r["use_case"],
               "repo": r["repo"], "day": a.day, "cutoff": a.cutoff, "flags": []}
        sha, err = checkout_at_cutoff(r["repo"], r.get("branch") or "main", a.cutoff, dest)
        if err:
            rec.update({"commit": None, "scores": {k: 0 for g in RUBRIC.values() for k in g},
                        "reasons": {k: err for g in RUBRIC.values() for k in g},
                        "ai_score": 0, "eng_score": 0, "total": 0, "source": "rules"})
            rec["flags"].append("No commit by cut-off" if "cut-off" in err else ("No fork yet" if "no fork" in err else "Repo not reachable"))
            results.append(rec); continue
        stack = detect_stack(dest)
        commits = commits_on_day(dest, day_start, a.cutoff)
        t = run_tests(dest, stack, a.day)
        names, edge = count_tests(dest, stack)
        lint_n = lint(dest, stack)
        sec = secrets(dest, a.day)
        log = parse_ai_log(dest, a.day)
        note = end_of_day_note(dest, a.day)
        s, why = rule_scores(t, names, edge, lint_n, sec, commits, log, a.token_budget)
        source = "rules"

        stat, diff = day_diff(dest, day_start)
        review = claude_review(a.prompt, {
            "day": a.day, "use_case": r["use_case"], "rule_scores": s, "rule_reasons": why,
            "tests": {k: t[k] for k in ("passed", "failed", "acc_passed", "acc_total")},
            "ai_log": log["raw"] if log else None, "end_of_day_note": note, "diff_stat": stat, "diff": diff})
        if review:
            for k in RUBRIC["ai"]:                       # AI review refines the AI-fluency lines only;
                if k in review and isinstance(review[k], dict):   # engineering stays on objective checks
                    s[k] = max(0, min(2, int(review[k].get("score", s[k]))))
                    why[k] = review[k].get("reason", why[k])
            source = "rules + Claude review"

        ai = sum(s[k] for k in RUBRIC["ai"]); eng = sum(s[k] for k in RUBRIC["eng"])
        if not commits:
            rec["flags"].append("No commit today before cut-off")
        if t["suite_rc"] not in (0, None) or s["runs"] == 0:
            rec["flags"].append("Build/tests failing")
        if sec:
            rec["flags"].append("Secret in code")
        if note is None:
            rec["flags"].append(f"Day {a.day} log missing (progress/DAILY_LOG.md)" if is_capstone(dest) else f"DAY-{a.day}.md missing")
        if log and log["tokens"] and log["tokens"] > 0.75 * a.token_budget:
            rec["flags"].append(f"Tokens at {round(100*log['tokens']/a.token_budget)}% of daily budget")
        rec.update({"commit": sha[:7], "commits_today": len(commits), "tests": {k: t[k] for k in ("passed", "failed", "acc_passed", "acc_total")},
                    "day_checks": t.get("checks"),
                    "lint_issues": lint_n, "tokens": log["tokens"] if log else None,
                    "scores": s, "reasons": why, "ai_score": ai, "eng_score": eng, "total": ai + eng,
                    "source": source, "trainer_confirmed": False, "end_of_day_note": note})
        prints[lid] = source_fingerprint(dest)
        results.append(rec)

    # similarity across repos (rename-proof fingerprint)
    ids = list(prints)
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            ratio = difflib.SequenceMatcher(None, prints[ids[i]], prints[ids[j]], autojunk=False).ratio()
            if ratio >= 0.85:
                for x, y in ((ids[i], ids[j]), (ids[j], ids[i])):
                    next(r for r in results if r["learner_id"] == x)["flags"].append(f"{round(ratio*100)}% similar to {y}")

    payload = {"day": a.day, "cutoff": a.cutoff, "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
               "token_budget": a.token_budget, "rubric": {g: [LABELS[k] for k in ks] for g, ks in RUBRIC.items()},
               "learners": results}
    (out / f"day-{a.day}.json").write_text(json.dumps(payload, indent=2))
    for r in results:
        print(f"{r['learner_id']:5} AI {r['ai_score']:>2}/10  ENG {r['eng_score']:>2}/10  TOTAL {r['total']:>2}/20  "
              f"[{r['source']}]  {'; '.join(r['flags'])}")
    print(f"\nWrote {out / f'day-{a.day}.json'}")


if __name__ == "__main__":
    main()
