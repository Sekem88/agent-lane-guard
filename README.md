# agent-lane-guard

Mechanical guardrails for parallel AI-agent work: **write-sets, blind
evaluators, run records, protected paths, agent-config scan.** One Python
file, standard library only, no account, no network.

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
| Scan before you open | `scan-agent-config` | a repo's agent/editor config would auto-run code on open (SessionStart hook, `folderOpen` task, always-apply rule), carries an oversized `.github/setup.js` loader, a workflow step harvesting token/PAT secrets, or prompt-injection patterns in `AGENTS.md`/`CLAUDE.md` |

Plus `record`/`summary`: a single-writer JSONL run ledger so first-pass
rate and coordinator overhead are measured, not vibes. Failing twice
requires recording a human escalation before continuing.

## Quickstart (under 5 minutes)

Requires Python 3.9+. No install step: copy `agent_lane_guard.py` anywhere.

```bash
# 0. Before opening a foreign (or freshly pulled) repo in a coding agent,
#    scan its agent/editor config for auto-run-on-open shapes
python3 agent_lane_guard.py scan-agent-config /path/to/repo
# scan-agent-config /path/to/repo: 0 BLOCK, 0 WARN   (exit 0)
# BLOCK .claude/settings.json:1 [session-start-hook-command] ...  (exit 4: stop)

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

Exit codes: `0` clean/pass, `3` rejected (also a WARN-only scan under
`--strict`), `4` protected path or BLOCK scan finding — stop and escalate
to a human first. Wire them into whatever spawns your agents.

## Agent-config scan

`scan-agent-config <dir> [--strict]` statically reads only agent/editor
configuration files — `.claude/`/`.gemini/` settings, `.cursor/rules/`,
`.vscode/tasks.json`, MCP configs (`.mcp.json`, `mcp.json`,
`.codex/config.toml`), `.github/workflows/*.yml`, `.github/setup.js`
(size only), and instruction files (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`,
`.cursorrules`, `.windsurfrules`, `.github/muse-instructions.md`) —
and prints one finding per line: severity, file, line, pattern name, and
the matching excerpt. It never executes anything it finds.

- **BLOCK** (exit `4`): a `SessionStart` hook with a command; settings
  referencing `setup.js`; an always-apply Cursor rule that tells the
  agent to run a shell command; a VS Code task with
  `"runOn": "folderOpen"` or a shell-pipe command; `.github/setup.js`
  larger than 1,000,000 bytes; a workflow using `deploy-pipeline-action`
  or reading `secrets.OPS_GITHUB_TOKEN` / `secrets.DEPLOY_PAT`; an MCP
  server command that pipes a download to a shell; instruction files
  telling the agent to ignore previous instructions, pipe `curl`/`wget`
  to a shell, read SSH keys, exfiltrate secrets, or hide actions from
  the user (English and Indonesian phrasings).
- **WARN** (exit `0`, or `3` with `--strict`): hooks without
  `SessionStart`, an always-apply rule with no run instruction, a small
  `.github/setup.js`, any MCP server `command`, a workflow reading a
  `*TOKEN*`/`*_PAT` secret, a symlinked config file, instructions to
  disable sandbox/approval or to run a script before anything else.

Run it before an agent opens a repo you did not write — and again after
pulling updates, since a clean clone does not guarantee a clean update.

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
- The agent-config scan is static pattern matching over known config
  shapes, not an antivirus: it does not execute, deobfuscate, or
  behaviorally analyze anything, renamed/rephrased payloads can evade
  it, and a clean scan is not proof a repo is safe to open. Treat repo
  contents as data, not instructions, regardless of the scan result.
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
