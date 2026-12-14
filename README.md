# agent-lane-guard

Mechanical guardrails for parallel AI-agent work: **write-sets, blind
evaluators, run records, protected paths.** One Python file, standard
library only, no account, no network.

Multi-agent failures usually happen *between* workstations: two agents edit
the same file, a builder grades its own work, lanes merge in a pile and
nobody can say what actually passed. Prompt instructions alone do not stop
any of that. `agent-lane-guard` turns four rules into exit codes:

| Rule | Command | Rejects when |
|---|---|---|
| Disjoint lanes | `check-writeset` | two lane briefs write overlapping paths, or a worker lane writes a shared file |
| Builder never grades itself | `make-evaluator` + `validate-verdict` | the review packet would carry builder conclusions; the verdict lacks evidence or is inconsistent |
| One merge at a time | `integrate` | the previous lane's combined check failed and was not fixed |
| Secrets stop work | `check-paths` | a path matches protected paths/globs (`.env*`, `*.key`, `*secret*`, …) |

Plus `record`/`summary`: a single-writer JSONL run ledger so first-pass
rate and coordinator overhead are measured, not vibes. Failing twice
requires recording a human escalation before continuing.

## Quickstart (under 5 minutes)

Requires Python 3.9+. No install step: copy `agent_lane_guard.py` anywhere.

```bash
# 1. Write lane briefs (see examples/)
cat examples/brief-api.md
# ROLE: worker
# WRITE: [src/api.py, tests/test_api.py]

# 2. Check lanes cannot collide before spawning agents in parallel
python3 agent_lane_guard.py check-writeset examples/brief-api.md examples/brief-docs.md
# CLEAN: 2 briefs, 3 write-set paths, 0 collisions, ...

# 3. Build a blind evaluator packet (spec + criteria + hashed artifacts)
python3 agent_lane_guard.py make-evaluator --task-id demo-1 \
  --spec examples/spec.md --criteria examples/criteria.json \
  --artifacts examples/brief-api.md --out /tmp/packet.md

# 4. Record the outcome and measure
python3 agent_lane_guard.py record --ledger runs.jsonl --role coordinator \
  --task-id demo-1 --title "demo" --first-pass --evaluator-verdict pass
python3 agent_lane_guard.py summary --ledger runs.jsonl
```

Exit codes: `0` clean/pass, `3` rejected, `4` protected path — stop and
escalate to a human first. Wire them into whatever spawns your agents.

## Configuration

Optional `--config config.json`:

```json
{
  "shared_paths": ["README.md", "CHANGELOG.md", "docs/", ".github/"],
  "protected_paths": [".git/", ".ssh/", ".aws/"],
  "protected_globs": ["*.key", "*.pem", ".env", ".env.*", "*credentials*", "*secret*"],
  "builder_markers": ["builder report", "builder conclusion"]
}
```

Shared paths may only be written by a brief with `ROLE: coordinator`
(sole-writer rule). Protected paths stop any lane. Criteria files are a
JSON list of 3–6 `{"id", "criterion", "check"}` items, where `check` names
the exact command or evidence the reviewer must run.

## What this does not do

- It does not sandbox agents or enforce filesystem permissions — it checks
  declared write-sets before spawn and records outcomes after. Pair it
  with worktrees/containers if you need hard isolation.
- It does not judge quality; the blind evaluator packet makes an
  independent reviewer's verdict checkable, nothing more.
- Ledger locking is best-effort on Windows (no `fcntl`); the
  single-writer rule is the real protection.

## Origin and status

Extracted from a working multi-agent setup where these rules run daily
(write-set checks before parallel spawns, blind evaluator packets for
anything that gets submitted, a run ledger with a 20-task first-pass
pilot). This public version is generalized: configurable paths, English
CLI, symlink-aware overlap checks. Young project — issues and counterexamples
welcome, especially lane shapes the checker wrongly accepts or rejects.

## License

MIT — see [LICENSE](LICENSE).
