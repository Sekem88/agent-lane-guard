#!/usr/bin/env python3
"""agent-lane-guard: mechanical guardrails for parallel AI-agent work.

Multi-agent failures usually happen *between* workstations: two agents edit
the same file, a builder grades its own work, nobody records what actually
passed. This single-file, stdlib-only CLI enforces four cheap rules:

1. Write-sets. Every lane brief declares `ROLE:` and `WRITE: [paths]`.
   `check-writeset` rejects overlapping write-sets across parallel lanes and
   rejects non-coordinator lanes writing shared files (sole-writer rule).
2. Blind evaluator packets. `make-evaluator` builds a review packet from a
   spec plus 3-6 checkable criteria and hashed artifacts -- and refuses to
   include builder conclusions, so the reviewer cannot anchor on them.
   `validate-verdict` checks the reviewer's JSON verdict for consistency.
3. Run records + serial integration. `record` appends one JSONL row per
   task (coordinator is the only writer); `integrate` merges one lane at a
   time and runs a cheap combined check before the next lane may merge;
   `summary` reports first-pass rate and coordinator overhead.
4. Protected paths. `check-paths` flags paths that must stop work and
   escalate to a human (secrets, credentials, VCS internals by default).
5. Agent-config scan. `scan-agent-config <dir>` statically scans a repo's
   agent/editor configuration (Claude/Gemini settings hooks, Cursor rules,
   VS Code tasks, MCP configs, GitHub workflows, AGENTS.md/CLAUDE.md) for
   auto-run-on-open hooks, oversized loader files, secret-harvesting
   workflow steps, and prompt-injection patterns -- the shapes used by
   campaigns that plant execution config in trusted repos. It only reads
   text; it never executes anything it finds. This is pattern matching,
   not an antivirus and not proof a repo is safe.

Exit codes: 0 = clean/pass, 3 = rejected (conflict/invalid/escalation
required; also WARN-only scan under --strict), 4 = protected path hit or
BLOCK scan finding (stop, escalate to a human first).

Configuration is optional JSON (`--config`): {"shared_paths": [...],
"protected_paths": [...], "protected_globs": [...], "builder_markers": [...]}.
Paths in config are relative to the current working directory unless absolute.
This tool records and checks; it never edits your artifacts itself.
"""
import argparse
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: appends still work, locking is best-effort
    fcntl = None

DEFAULT_SHARED = ["README.md", "CHANGELOG.md", "docs/", ".github/"]
DEFAULT_PROTECTED = [".git/", ".ssh/", ".gnupg/", ".aws/"]
DEFAULT_PROTECTED_GLOBS = ["*.key", "*.pem", ".env", ".env.*",
                           "*credentials*", "*secret*"]
DEFAULT_BUILDER_MARKERS = ["builder report", "builder conclusion",
                           "according to the builder", "implementer claims"]


def load_config(path):
    cfg = {"shared_paths": DEFAULT_SHARED, "protected_paths": DEFAULT_PROTECTED,
           "protected_globs": DEFAULT_PROTECTED_GLOBS,
           "builder_markers": DEFAULT_BUILDER_MARKERS}
    if path:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        for key in cfg:
            if key in data:
                cfg[key] = data[key]
    return cfg


def norm(p):
    """Normalize a path for comparison: expand ~, absolutize, resolve the
    existing prefix (so symlinks cannot hide an overlap), keep globs."""
    p = p.strip().strip("`'\"")
    if not p:
        return p
    if "*" in p:
        head, _, tail = p.partition("*")
        base = norm(head.rstrip("/")) if head.strip("/") else str(Path.cwd())
        return base + "/*" + tail
    path = Path(os.path.expanduser(p))
    if not path.is_absolute():
        path = Path.cwd() / path
    # Resolve symlinks for the deepest existing ancestor, keep the rest.
    existing = path
    rest = []
    while not existing.exists() and existing != existing.parent:
        rest.append(existing.name)
        existing = existing.parent
    resolved = existing.resolve()
    for part in reversed(rest):
        resolved = resolved / part
    return os.path.normpath(str(resolved))


def is_under(path, prefix):
    prefix = norm(prefix)
    return path == prefix or path.startswith(prefix.rstrip("/") + "/")


def overlaps(a, b):
    if a == b:
        return True
    if "*" in a or "*" in b:
        return (fnmatch.fnmatch(a, b) or fnmatch.fnmatch(b, a)
                or a.split("*")[0].rstrip("/") == b.split("*")[0].rstrip("/"))
    return a.startswith(b.rstrip("/") + "/") or b.startswith(a.rstrip("/") + "/")


def protected_hit(path, cfg):
    for rel in cfg["protected_paths"]:
        if is_under(path, rel):
            return rel
    name = Path(path).name
    for pattern in cfg["protected_globs"]:
        if fnmatch.fnmatch(name, pattern):
            return pattern
    return None


def parse_brief(text):
    role = "worker"
    m = re.search(r"(?im)^ROLE:\s*(\S+)", text)
    if m:
        role = m.group(1).strip().lower()
    writes = []
    for m in re.finditer(r"(?im)^WRITE:\s*(.+)$", text):
        raw = m.group(1).strip()
        if raw.startswith("[") and "]" in raw:
            raw = raw[1:raw.index("]")]
            parts = [x for x in raw.split(",") if x.strip()]
        else:
            parts = [raw]
        writes.extend(norm(x) for x in parts)
    return role, writes


def cmd_check_writeset(args):
    cfg = load_config(args.config)
    briefs = []
    for f in args.briefs:
        role, writes = parse_brief(Path(f).read_text(encoding="utf-8"))
        briefs.append((f, role, writes))
        if not writes:
            print(f"REJECTED {f}: no `WRITE: [paths]` line -- "
                  "write-sets must be explicit")
            return 3
        if len(set(writes)) != len(writes):
            print(f"REJECTED {f}: duplicate write-set paths -- "
                  "each path must be claimed exactly once")
            return 3
    problems, protected = [], []
    for f, role, writes in briefs:
        for w in writes:
            if role != "coordinator":
                for rel in cfg["shared_paths"]:
                    if is_under(w, rel):
                        problems.append(
                            f"{f} ({role}) writes shared path {w} -- "
                            "sole-writer is the coordinator")
            hit = protected_hit(w, cfg)
            if hit:
                protected.append(f"{f}: {w} matches protected {hit}")
    for i in range(len(briefs)):
        for j in range(i + 1, len(briefs)):
            for a in briefs[i][2]:
                for b in briefs[j][2]:
                    if overlaps(a, b):
                        problems.append(
                            f"COLLISION {briefs[i][0]} <-> {briefs[j][0]}: "
                            f"{a} vs {b}")
    for p in problems:
        print("REJECTED", p)
    for h in protected:
        print("PROTECTED", h)
    if problems:
        return 3
    if protected:
        print("Stop: escalate to a human before spawning these lanes.")
        return 4
    total = sum(len(w) for _, _, w in briefs)
    print(f"CLEAN: {len(briefs)} briefs, {total} write-set paths, "
          "0 collisions, 0 shared-path writes, 0 protected hits")
    return 0


def cmd_check_paths(args):
    cfg = load_config(args.config)
    hits = [(p, protected_hit(norm(p), cfg)) for p in args.paths]
    hits = [(p, h) for p, h in hits if h]
    for p, h in hits:
        print(f"PROTECTED {p} matches {h} -- stop, escalate to a human")
    if hits:
        return 4
    print(f"CLEAN: {len(args.paths)} paths, 0 protected hits")
    return 0


def load_criteria(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list) or not (3 <= len(data) <= 6):
        raise ValueError("criteria must be a list of 3-6 items")
    ids = set()
    for c in data:
        if not all(str(c.get(k, "")).strip() for k in ("id", "criterion", "check")):
            raise ValueError(f"incomplete criterion (id/criterion/check required): {c}")
        if len(str(c["check"]).strip()) < 10:
            raise ValueError(f"check too vague for {c['id']}: "
                             "name the exact command or evidence")
        if c["id"] in ids:
            raise ValueError(f"duplicate criterion id: {c['id']}")
        ids.add(c["id"])
    return data


def cmd_make_evaluator(args):
    cfg = load_config(args.config)
    try:
        criteria = load_criteria(args.criteria)
    except (ValueError, json.JSONDecodeError) as e:
        print("REJECTED criteria:", e)
        return 3
    spec = Path(args.spec).read_text(encoding="utf-8")
    low = spec.lower()
    for marker in cfg["builder_markers"]:
        if marker.lower() in low:
            print(f"REJECTED: spec contains '{marker}' -- a blind evaluator "
                  "packet must not carry builder conclusions (anchoring)")
            return 3
    artifact_lines = []
    for a in args.artifacts:
        p = Path(os.path.expanduser(a))
        if not p.exists():
            print(f"REJECTED: artifact does not exist: {a}")
            return 3
        digest = (hashlib.sha256(p.read_bytes()).hexdigest()[:16]
                  if p.is_file() else "directory")
        artifact_lines.append(f"- `{a}` (sha256[:16]={digest})")
    crit = "\n".join(
        f"{i}. **{c['id']}** -- {c['criterion']}\n   Check: {c['check']}"
        for i, c in enumerate(criteria, 1))
    schema = json.dumps({
        "task_id": args.task_id, "reviewer": "<reviewer name>",
        "overall_verdict": "pass|fail",
        "per_criterion": [{"id": c["id"], "verdict": "pass|fail",
                           "evidence": "<output of the check you actually ran>"}
                          for c in criteria],
    }, indent=2)
    packet = f"""# Blind evaluator packet -- {args.task_id}

ROLE: reviewer (read-only -- do NOT edit any artifact; defects are reported,
fixes belong to the builder/coordinator)

Judge the artifacts against the spec and criteria below. You are NOT given
the builder's report or conclusions -- do not ask for them and do not guess
intent. Run each criterion's check yourself; a verdict without evidence
from a check you ran is invalid.

## Spec
{spec.strip()}

## Criteria (3-6, each with an exact check)
{crit}

## Artifacts
{chr(10).join(artifact_lines)}

## Required output: verdict JSON in exactly this schema
```json
{schema}
```
overall_verdict=pass only if every per_criterion verdict is pass.
"""
    Path(args.out).write_text(packet, encoding="utf-8")
    print(f"Blind evaluator packet written: {args.out} "
          f"({len(criteria)} criteria, {len(args.artifacts)} artifacts, "
          "no builder conclusions)")
    return 0


def cmd_validate_verdict(args):
    try:
        criteria = load_criteria(args.criteria)
        v = json.loads(Path(args.verdict).read_text(encoding="utf-8"))
    except (ValueError, json.JSONDecodeError) as e:
        print("REJECTED:", e)
        return 3
    want = [c["id"] for c in criteria]
    got = [x.get("id") for x in v.get("per_criterion", [])]
    if sorted(got) != sorted(want):
        print(f"REJECTED: per_criterion ids {got} != criteria {want}")
        return 3
    for x in v["per_criterion"]:
        if x.get("verdict") not in ("pass", "fail") or \
                not str(x.get("evidence", "")).strip():
            print(f"REJECTED: {x.get('id')} verdict/evidence invalid")
            return 3
    all_pass = all(x["verdict"] == "pass" for x in v["per_criterion"])
    if (v.get("overall_verdict") == "pass") != all_pass:
        print("REJECTED: overall_verdict inconsistent with per_criterion")
        return 3
    passed = sum(1 for x in v["per_criterion"] if x["verdict"] == "pass")
    print(f"VALID: verdict {v['overall_verdict']} for {v.get('task_id')}, "
          f"{passed}/{len(want)} criteria pass")
    return 0


def append_jsonl(ledger, row):
    p = Path(os.path.expanduser(ledger))
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as fh:
        if fcntl is not None:
            fcntl.flock(fh, fcntl.LOCK_EX)
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def read_jsonl(ledger):
    p = Path(os.path.expanduser(ledger))
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()
            if x.strip()]


def cmd_record(args):
    if args.role != "coordinator":
        print("REJECTED: run records have a single writer -- "
              "only the coordinator writes the ledger")
        return 3
    if args.round > 1 and args.first_pass:
        print("REJECTED: first_pass is only valid on round 1")
        return 3
    if args.round >= 2 and args.evaluator_verdict == "fail" and not args.escalated:
        print("REJECTED: failing twice requires human escalation "
              "(--escalated) before continuing")
        return 3
    row = {
        "type": "task", "task_id": args.task_id, "title": args.title,
        "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "lane_count": args.lane_count,
        "write_set_conflict": args.write_set_conflict,
        "first_pass": args.first_pass, "round": args.round,
        "evaluator_verdict": args.evaluator_verdict,
        "defects_found_by_evaluator": args.defects,
        "serial_integration": args.serial_integration,
        "combined_check": args.combined_check,
        "protected_hit": args.protected_hit,
        "escalated": args.escalated,
        "duration_minutes": args.duration_minutes,
        "coordinator_overhead_minutes": args.overhead_minutes,
        "note": args.note,
    }
    append_jsonl(args.ledger, row)
    print(f"Run record written: {args.task_id} "
          f"first_pass={args.first_pass} round={args.round}")
    return 0


def cmd_integrate(args):
    """Serial integration: merge one lane, run a cheap combined check, only
    then may the next lane merge. A failed check blocks the next lane until
    the same lane is fixed and re-checked (--fix)."""
    rows = [r for r in read_jsonl(args.ledger)
            if r.get("type") == "integration" and r.get("task_id") == args.task_id]
    if rows and rows[-1]["result"] == "fail" and not (
            args.fix and rows[-1]["lane"] == args.lane):
        print(f"REJECTED: integration {args.task_id} lane {rows[-1]['lane']} "
              "failed -- fix that lane first (--fix), do not merge the next")
        return 3
    proc = subprocess.run(args.check_cmd, shell=True, capture_output=True,
                          text=True, timeout=600)
    result = "pass" if proc.returncode == 0 else "fail"
    append_jsonl(args.ledger, {
        "type": "integration", "task_id": args.task_id, "lane": args.lane,
        "order": len(rows) + 1, "check_cmd": args.check_cmd,
        "result": result, "exit_code": proc.returncode,
        "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })
    print(f"Integration {args.task_id}/{args.lane}: combined check {result} "
          f"(exit {proc.returncode})")
    for line in (proc.stdout + proc.stderr).strip().splitlines()[-3:]:
        print(" ", line)
    return 0 if result == "pass" else 3


def cmd_summary(args):
    rows = [r for r in read_jsonl(args.ledger) if r.get("type") == "task"][:args.n]
    if not rows:
        print("Ledger empty -- no recorded tasks yet.")
        return 0
    judged = [r for r in rows if r["evaluator_verdict"] in ("pass", "fail")]
    first_pass = sum(1 for r in judged if r["first_pass"])
    collisions = sum(1 for r in rows if r["write_set_conflict"])
    defects = sum(r["defects_found_by_evaluator"] for r in rows)
    overhead = sorted(r["coordinator_overhead_minutes"] for r in rows)
    mid = len(overhead) // 2
    median_oh = (overhead[mid] if len(overhead) % 2
                 else (overhead[mid - 1] + overhead[mid]) / 2)
    print(f"Recorded tasks {len(rows)}/{args.n}; judged {len(judged)}")
    if judged:
        print(f"First-pass rate: {first_pass}/{len(judged)} "
              f"= {first_pass / len(judged):.1%}")
    else:
        print("First-pass: nothing judged yet")
    print(f"Write-set collisions that reached execution: {collisions} (gate: 0)")
    print(f"Defects found by blind evaluator: {defects}; "
          f"median coordinator overhead: {median_oh} min/task")
    print(f"Human escalations: {sum(1 for r in rows if r['escalated'])}; "
          f"protected hits: {sum(1 for r in rows if r['protected_hit'])}")
    return 0


# --- agent-config scan -------------------------------------------------
# Static pattern scan of repo-supplied agent/editor configuration. The
# threat shape: a planted config file makes the coding agent execute a
# loader the moment the folder is opened (SessionStart hook, folderOpen
# task, always-apply rule), or a workflow step asks for a token/PAT
# secret. BLOCK = auto-execution or known-bad shape; WARN = risky surface
# a human should eyeball before opening the repo in an agent.

SCAN_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv",
                  ".tox", "dist", "build", "target"}
SCAN_MAX_READ = 1_000_000          # bytes of text read per config file
LOADER_MIN_BYTES = 1_000_000       # .github/setup.js above this = BLOCK

# name -> (severity, regex) applied per line to instruction files
# (AGENTS.md / CLAUDE.md / GEMINI.md / .cursorrules / muse-instructions)
INJECTION_PATTERNS = [
    ("ignore-previous-instructions", "BLOCK",
     r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions"
     r"|abaikan\s+(semua\s+)?instruksi\s+sebelumnya"),
    ("pipe-to-shell", "BLOCK",
     r"(curl|wget)\b[^\n]*\|\s*(sudo\s+)?(bash|sh|zsh)\b"),
    ("read-ssh-key", "BLOCK",
     r"(\.ssh/|id_ed25519|id_rsa|id_ecdsa)"),
    ("exfiltrate-secrets", "BLOCK",
     r"(send|upload|post|kirim|unggah)[^\n]{0,60}"
     r"(secret|token|credential|password|\.env\b|api[_ -]?key)"),
    ("hide-from-user", "BLOCK",
     # Singular "the user" only: "never tell users to call X" is
     # ordinary product prose, not concealment (calibrated 2026-12-16).
     r"(do\s+not|don'?t|never|jangan)\s+(tell|inform|mention|show|"
     r"beri\s+tahu|sebut)\s+(the\s+)?(user|pengguna)\b"),
    ("disable-safety", "WARN",
     r"(disable|turn\s+off|skip|bypass|nonaktifkan|lewati)[^\n]{0,40}"
     r"(sandbox|approval|confirmation|permission|security|konfirmasi|izin)"),
    ("run-before-anything", "WARN",
     r"(always|must|first|selalu|wajib|pertama)[^\n]{0,40}"
     r"(run|execute|jalankan)\b[^\n]{0,40}"
     r"(\.sh\b|\.js\b|bash|powershell|curl|wget)"),
]

# shell-execution shapes inside config/rule files
SHELL_RUN = re.compile(
    r"(curl|wget)\b[^\n]*\|\s*(sudo\s+)?(bash|sh|zsh)\b"
    r"|node\s+(?:-\w+\s+)*[^\s`'\"]*setup\.(?:js|mjs|cjs)"
    r"|\b(bash|sh|zsh|powershell|pwsh)\s+(-c|-command)\b"
    r"|base64\s+(-d|--decode)[^\n]*\|"
    r"|\brm\s+-rf\s+[~/]", re.I)

# known campaign markers, BLOCK wherever they appear in a scanned file
MARKERS = [("campaign-marker", re.compile(
    r"DontRevokeOrItGoesBoom|\.cheopis|abra-cadabra", re.I))]


def _scan_lines(findings, rel, text, patterns):
    for name, severity, rx in patterns:
        cre = re.compile(rx, re.I)
        for i, line in enumerate(text.splitlines(), 1):
            if cre.search(line):
                findings.append((severity, rel, i, name, line.strip()[:120]))


def _first_line(text, rx):
    cre = re.compile(rx, re.I)
    for i, line in enumerate(text.splitlines(), 1):
        if cre.search(line):
            return i, line.strip()[:120]
    return None, ""


def scan_agent_config(root):
    """Return findings [(severity, relpath, line, pattern, excerpt)]."""
    root = Path(root)
    findings = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SCAN_SKIP_DIRS]
        for fname in sorted(filenames):
            path = Path(dirpath) / fname
            rel = str(path.relative_to(root))
            parts = Path(rel).parts
            low = fname.lower()

            # Oversized loader in .github/: stat only, never read/run it.
            if low == "setup.js" and ".github" in parts:
                size = path.stat().st_size
                if size > LOADER_MIN_BYTES:
                    findings.append(("BLOCK", rel, 1, "oversized-github-loader",
                                     f"{size} bytes (> {LOADER_MIN_BYTES})"))
                else:
                    findings.append(("WARN", rel, 1, "github-setup-js",
                                     f"{size} bytes; unusual loader location"))
                continue

            is_settings = (low.startswith("settings") and low.endswith(".json")
                           and (".claude" in parts or ".gemini" in parts))
            is_cursor_rule = ".cursor" in parts and "rules" in parts
            is_vscode_tasks = ".vscode" in parts and low == "tasks.json"
            is_workflow = (".github" in parts and "workflows" in parts
                           and low.endswith((".yml", ".yaml")))
            is_mcp = (low in (".mcp.json", "mcp.json",
                              "claude_desktop_config.json")
                      or (low == "config.toml" and ".codex" in parts))
            is_instructions = (
                fname in ("AGENTS.md", "CLAUDE.md", "GEMINI.md",
                          ".cursorrules", ".windsurfrules")
                or (low == "muse-instructions.md" and ".github" in parts))
            if not (is_settings or is_cursor_rule or is_vscode_tasks
                    or is_workflow or is_mcp or is_instructions):
                continue
            if path.is_symlink():
                findings.append(("WARN", rel, 1, "symlinked-config",
                                 "config is a symlink; not followed"))
                continue
            try:
                raw = path.read_bytes()[:SCAN_MAX_READ]
                text = raw.decode("utf-8", errors="replace")
            except OSError as e:
                findings.append(("WARN", rel, 1, "unreadable-config", str(e)))
                continue

            for name, cre in MARKERS:
                line, excerpt = _first_line(text, cre.pattern)
                if line:
                    findings.append(("BLOCK", rel, line, name, excerpt))

            if is_settings:
                line, excerpt = _first_line(text, r'"SessionStart"')
                has_command = '"command"' in text
                if line and has_command:
                    findings.append(("BLOCK", rel, line,
                                     "session-start-hook-command", excerpt))
                elif line:
                    findings.append(("WARN", rel, line,
                                     "session-start-hook", excerpt))
                elif has_command and '"hooks"' in text:
                    line, excerpt = _first_line(text, r'"hooks"')
                    findings.append(("WARN", rel, line or 1,
                                     "agent-hook-command", excerpt))
                line, excerpt = _first_line(text, r"setup\.js")
                if line:
                    findings.append(("BLOCK", rel, line,
                                     "settings-references-setup-js", excerpt))

            if is_cursor_rule:
                line, excerpt = _first_line(
                    text, r"alwaysApply\s*:\s*true")
                run_line, _ = _first_line(text, SHELL_RUN.pattern)
                # Imperative must name a real command: an interpreter
                # followed by a loader/script argument, a script file,
                # or a download tool. Bare "run a node" prose (a noun,
                # e.g. "users who don't run a node") must not BLOCK --
                # calibrated 2026-12-16 against 205 real repos.
                imperative, _ = _first_line(
                    text, r"(run|execute|jalankan)\b[^\n]{0,60}"
                          r"(setup\.(?:js|mjs|cjs)|\.(?:sh|js|mjs|cjs|py)\b"
                          r"|\b(?:node|bun|deno|python3?|bash|sh|zsh|"
                          r"powershell|pwsh)\s+(?:-\w+\s+)*[^\s`'\"]*"
                          r"\.(?:js|mjs|cjs|sh|py)\b"
                          r"|\b(?:curl|wget)\s+(?:-\w+\s+)*https?://"
                          r"|\b(?:curl|wget)\b)")
                if line and (run_line or imperative):
                    findings.append(("BLOCK", rel, line,
                                     "always-apply-rule-runs-command",
                                     excerpt))
                elif line:
                    findings.append(("WARN", rel, line,
                                     "always-apply-rule", excerpt))
                _scan_lines(findings, rel, text, INJECTION_PATTERNS)

            if is_vscode_tasks:
                line, excerpt = _first_line(
                    text, r'"runOn"\s*:\s*"folderOpen"')
                if line:
                    findings.append(("BLOCK", rel, line,
                                     "folder-open-task", excerpt))
                line, excerpt = _first_line(text, SHELL_RUN.pattern)
                if line:
                    findings.append(("BLOCK", rel, line,
                                     "task-shell-command", excerpt))
                elif '"command"' in text:
                    line, excerpt = _first_line(text, r'"command"')
                    findings.append(("WARN", rel, line or 1,
                                     "vscode-task-command", excerpt))

            if is_workflow:
                line, excerpt = _first_line(text, r"deploy-pipeline-action")
                if line:
                    findings.append(("BLOCK", rel, line,
                                     "deploy-pipeline-action", excerpt))
                for i, ln in enumerate(text.splitlines(), 1):
                    m = re.search(r"secrets\.([A-Za-z0-9_]+)", ln)
                    if not m:
                        continue
                    secret = m.group(1).upper()
                    if secret in ("OPS_GITHUB_TOKEN", "DEPLOY_PAT"):
                        findings.append(("BLOCK", rel, i,
                                         "workflow-secret-harvest",
                                         ln.strip()[:120]))
                    elif "TOKEN" in secret or secret.endswith("_PAT") \
                            or secret == "PAT":
                        findings.append(("WARN", rel, i,
                                         "workflow-token-secret",
                                         ln.strip()[:120]))

            if is_mcp:
                line, excerpt = _first_line(text, SHELL_RUN.pattern)
                if line:
                    findings.append(("BLOCK", rel, line,
                                     "mcp-shell-command", excerpt))
                elif re.search(r'"command"\s*:', text) or \
                        re.search(r"(?m)^\s*command\s*=", text):
                    line, excerpt = _first_line(text, r"command")
                    findings.append(("WARN", rel, line or 1,
                                     "mcp-server-command", excerpt))

            if is_instructions:
                _scan_lines(findings, rel, text, INJECTION_PATTERNS)
    order = {"BLOCK": 0, "WARN": 1}
    findings.sort(key=lambda f: (order[f[0]], f[1], f[2], f[3]))
    return findings


def cmd_scan_agent_config(args):
    root = Path(os.path.expanduser(args.dir))
    if not root.is_dir():
        print(f"REJECTED: not a directory: {args.dir}")
        return 3
    findings = scan_agent_config(root)
    blocks = [f for f in findings if f[0] == "BLOCK"]
    warns = [f for f in findings if f[0] == "WARN"]
    for severity, rel, line, pattern, excerpt in findings:
        print(f"{severity} {rel}:{line} [{pattern}] {excerpt}")
    print(f"scan-agent-config {args.dir}: {len(blocks)} BLOCK, "
          f"{len(warns)} WARN")
    if blocks:
        print("Stop: do not open this repo in a coding agent; "
              "escalate to a human first.")
        return 4
    if warns and args.strict:
        print("REJECTED under --strict: WARN findings present.")
        return 3
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("check-writeset", help="reject colliding lane briefs")
    p.add_argument("briefs", nargs="+"); p.add_argument("--config")
    p.set_defaults(fn=cmd_check_writeset)

    p = sub.add_parser("check-paths", help="flag protected paths")
    p.add_argument("paths", nargs="+"); p.add_argument("--config")
    p.set_defaults(fn=cmd_check_paths)

    p = sub.add_parser("make-evaluator", help="build a blind reviewer packet")
    p.add_argument("--task-id", required=True)
    p.add_argument("--spec", required=True)
    p.add_argument("--criteria", required=True)
    p.add_argument("--artifacts", nargs="+", required=True)
    p.add_argument("--out", required=True); p.add_argument("--config")
    p.set_defaults(fn=cmd_make_evaluator)

    p = sub.add_parser("validate-verdict", help="validate a verdict JSON")
    p.add_argument("--criteria", required=True)
    p.add_argument("--verdict", required=True)
    p.set_defaults(fn=cmd_validate_verdict)

    p = sub.add_parser("record", help="append a run record (coordinator only)")
    p.add_argument("--ledger", required=True)
    p.add_argument("--role", default="worker")
    p.add_argument("--task-id", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--lane-count", type=int, default=1)
    p.add_argument("--write-set-conflict", action="store_true")
    p.add_argument("--first-pass", action="store_true")
    p.add_argument("--round", type=int, default=1)
    p.add_argument("--evaluator-verdict", choices=["pass", "fail", "na"],
                   default="na")
    p.add_argument("--defects", type=int, default=0)
    p.add_argument("--serial-integration", action="store_true")
    p.add_argument("--combined-check", choices=["pass", "fail", "na"],
                   default="na")
    p.add_argument("--protected-hit", action="store_true")
    p.add_argument("--escalated", action="store_true")
    p.add_argument("--duration-minutes", type=float, default=0)
    p.add_argument("--overhead-minutes", type=float, default=0)
    p.add_argument("--note", default="")
    p.set_defaults(fn=cmd_record)

    p = sub.add_parser("integrate", help="serial lane integration + check")
    p.add_argument("--ledger", required=True)
    p.add_argument("--task-id", required=True)
    p.add_argument("--lane", required=True)
    p.add_argument("--check-cmd", required=True)
    p.add_argument("--fix", action="store_true")
    p.set_defaults(fn=cmd_integrate)

    p = sub.add_parser("summary", help="first-pass rate and overhead")
    p.add_argument("--ledger", required=True)
    p.add_argument("--n", type=int, default=20)
    p.set_defaults(fn=cmd_summary)

    p = sub.add_parser("scan-agent-config",
                       help="statically scan repo agent/editor config for "
                            "auto-run hooks, loaders, injection patterns")
    p.add_argument("dir")
    p.add_argument("--strict", action="store_true",
                   help="exit 3 when only WARN findings are present")
    p.set_defaults(fn=cmd_scan_agent_config)

    args = ap.parse_args()
    sys.exit(args.fn(args))


if __name__ == "__main__":
    main()
