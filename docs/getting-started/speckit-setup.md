# Spec Kit Setup Guide (Cursor, Claude Code, any repo)

**Last Updated**: 2026-03-18

This guide walks through installing [GitHub Spec Kit](https://github.com/github/spec-kit) in any repository so you can drive spec-driven development through Cursor, Claude Code, or any supported AI agent. It also explains how this repo (`langgraph-retrieval-agents`) is set up and how to extend the same setup to sibling repos (glass-box-be, thinky-proxy, document-extractor, etc.).

```mermaid
flowchart LR
    C[/speckit-constitution/] --> S[/speckit-specify/]
    S --> CL[/speckit-clarify/]
    CL --> P[/speckit-plan/]
    P --> T[/speckit-tasks/]
    T --> CHK[/speckit-checklist/]
    CHK --> AN[/speckit-analyze/]
    AN --> I[/speckit-implement/]
    I --> PR[(Merged code + specs)]

    C -.once per project.-> S

    style C fill:#faf5ff,stroke:#7c3aed,color:#4c1d95
    style S fill:#eff6ff,stroke:#2563eb,color:#1e3a5f
    style P fill:#ecfdf5,stroke:#059669,color:#064e3b
    style T fill:#fff7ed,stroke:#c2410c,color:#7c2d12
    style I fill:#fef3c7,stroke:#d97706,color:#78350f
    style PR fill:#1e40af,color:#fff,stroke:#1e3a8a
```

## What Spec Kit Gives You

A standardized `specs/NNN-feature-name/` folder layout (`spec.md` → `plan.md` → `research.md` → `data-model.md` → `contracts/` → `tasks.md`) plus a set of slash commands your AI agent can run to produce each artifact:

| Command | Produces | Run When |
|---------|----------|----------|
| `/speckit-constitution` | `.specify/memory/constitution.md` | Once per project, or when principles shift |
| `/speckit-specify` | `specs/NNN-name/spec.md` | Starting a new feature |
| `/speckit-clarify` | Q&A appended to `spec.md` | Before planning, to de-risk ambiguity |
| `/speckit-plan` | `specs/NNN-name/plan.md` + contracts | After the spec is reviewed |
| `/speckit-tasks` | `specs/NNN-name/tasks.md` | After the plan is reviewed |
| `/speckit-checklist` | `specs/NNN-name/checklists/*.md` | Before implementation, as a quality gate |
| `/speckit-analyze` | Cross-artifact consistency report | Between tasks and implement |
| `/speckit-implement` | Code changes | When specs + tasks are agreed |

All artifacts are markdown files committed to the repo. There is no vendor lock-in — the CLI just scaffolds templates and slash-command definitions.

## One-Time: Install the CLI (machine-wide)

Requires Python 3.11+ and [`uv`](https://github.com/astral-sh/uv).

```bash
uv tool install specify-cli --from git+https://github.com/github/spec-kit.git

specify --help
specify check
```

`specify check` confirms which agents are detected (Claude Code, Cursor IDE, Codex, etc.). "IDE-based, no CLI check" is normal for Cursor and VS Code.

## Per-Repo: Initialize

Run from inside the repo you want to enable. Use `--here` to scaffold into the current directory, `--force` to skip the "not empty" confirmation, and pass `--ai` to pick the agent integration.

### For Cursor

```bash
cd /path/to/your-repo
specify init --here --ai cursor-agent --force --no-git --ignore-agent-tools
```

- `--ai cursor-agent` installs skills to `.cursor/skills/speckit-*` which Cursor auto-loads.
- `--no-git` prevents re-initializing git in repos that already have it.
- `--ignore-agent-tools` skips the check for CLI-based agents (Cursor is IDE-based).

### For Claude Code

```bash
specify init --here --ai claude --force --no-git
```

Installs `.claude/commands/speckit-*.md` instead.

### For both (multi-agent repos)

Run both commands — they coexist. `/speckit-*` commands will be available in whichever tool you launch.

### Other supported agents

`specify init --ai <agent>` supports: `agy`, `amp`, `auggie`, `bob`, `claude`, `codebuddy`, `codex`, `copilot`, `cursor-agent`, `forge`, `gemini`, `goose`, `iflow`, `junie`, `kilocode`, `kimi`, `kiro-cli`, `opencode`, `pi`, `qodercli`, `qwen`, `roo`, `shai`, `tabnine`, `trae`, `vibe`, `windsurf`, or `generic` (with `--ai-commands-dir`).

## What Gets Scaffolded

After `specify init --ai cursor-agent` you'll find:

```text
.specify/
├── init-options.json              # Records the settings used
├── integration.json               # Which agent integration is active
├── memory/                        # Constitution (project principles) lives here
├── templates/
│   ├── agent-file-template.md
│   ├── checklist-template.md
│   ├── constitution-template.md
│   ├── plan-template.md           # Template used by /speckit-plan
│   ├── spec-template.md           # Template used by /speckit-specify
│   └── tasks-template.md          # Template used by /speckit-tasks
├── scripts/bash/
│   ├── check-prerequisites.sh
│   ├── common.sh
│   ├── create-new-feature.sh      # Creates specs/NNN-name/ scaffold
│   ├── setup-plan.sh
│   └── update-agent-context.sh
├── integrations/cursor-agent/scripts/
│   └── update-context.sh          # Injects active-tech summary into CLAUDE.md
└── workflows/                     # Automation hooks

.cursor/
├── rules/                         # (existing Cursor rules, untouched)
└── skills/
    ├── speckit-specify/SKILL.md
    ├── speckit-plan/SKILL.md
    ├── speckit-tasks/SKILL.md
    ├── speckit-implement/SKILL.md
    ├── speckit-clarify/SKILL.md
    ├── speckit-analyze/SKILL.md
    ├── speckit-checklist/SKILL.md
    ├── speckit-constitution/SKILL.md
    └── speckit-taskstoissues/SKILL.md
```

In Cursor, open the chat and type `/speckit-specify` followed by your feature description. The skill's `SKILL.md` is loaded into the agent's context and drives the flow.

## Daily Usage (Cursor IDE)

1. **Start a new feature**

   ```text
   /speckit-specify Add an exports-to-PDF endpoint that retrieves a conversation
   ```

   The agent:
   - Runs `.specify/scripts/bash/create-new-feature.sh` to allocate a feature number and branch name.
   - Writes `specs/NNN-exports-to-pdf/spec.md` from the template.
   - Stops and asks for review.

2. **(Optional) De-risk ambiguity**

   ```text
   /speckit-clarify
   ```

   The agent surfaces underspecified areas and records answers in `spec.md`.

3. **Generate the plan**

   ```text
   /speckit-plan
   ```

   Writes `plan.md`, `research.md`, `data-model.md`, `quickstart.md`, and contracts to the same feature folder.

4. **Generate tasks**

   ```text
   /speckit-tasks
   ```

   Writes `tasks.md` with phased, parallelizable task IDs.

5. **(Optional) Validate consistency**

   ```text
   /speckit-analyze
   ```

   Checks spec ↔ plan ↔ tasks alignment.

6. **Implement**

   ```text
   /speckit-implement
   ```

   The agent executes tasks.md top-to-bottom, checking off items and running tests.

## How This Repo Is Set Up

`langgraph-retrieval-agents` was initialized with:

```bash
specify init --here --ai cursor-agent --force --no-git --ignore-agent-tools
```

Its artifacts:

- `.specify/` — templates + scripts described above.
- `.cursor/skills/speckit-*` — 9 slash-command skills auto-loaded by Cursor.
- `specs/` — existing feature directories (001-perplexity-sonar-tools, 013-litellm-optimizations, 014-graph-latency-quality-optimization, 015-rolling-memory-distillation, 016-cross-session-memory, 017-lean-agent-architecture) all follow the same folder pattern.

When you start Feature 018 with `/speckit-specify`, it will land at `specs/018-<name>/` automatically — existing features are untouched.

## Claude Code in Parallel (Recommended)

Claude Code is already installed (see `CLAUDE.md`). To add Claude-Code-flavoured slash commands alongside the Cursor ones:

```bash
specify init --here --ai claude --force --no-git --ignore-agent-tools
```

This creates `.claude/commands/speckit-*.md` files. Same templates, same outputs — just a different command format so Claude Code can pick them up. Switching between Cursor and Claude Code on the same repo becomes lossless because all artifacts live in `specs/` markdown.

## Keeping Spec Kit Up To Date

```bash
uv tool upgrade specify-cli
```

Templates in `.specify/templates/` are not auto-updated (they're scaffolded once per repo). If you want a newer template revision, re-run `specify init --here --ai cursor-agent --force` — it will merge/overwrite and you review the diff in git.

## Applying to Sibling Repos

The same steps work for:

- `glass-box-be` (NestJS) — `.claude/commands/speckit-*.md` already exists from an earlier init; Cursor init is one command away.
- `glass-box-fe` (React/Vite) — already has `.claude/` and `.cursorrules`; `specify init --here --ai cursor-agent` adds skills without touching anything else.
- `thinky-proxy` (FastAPI) — has `.specify/scripts/powershell/` already; re-init with the bash/cursor combination will extend, not replace.
- `document-extractor` (FastAPI) — has a `.specify/memory/constitution.md` already; re-init with `--ai cursor-agent` will add the skills alongside.
- `agentic-knowledge-base` (Python) — has speckit configured; run `specify init --here --ai cursor-agent --force --no-git --ignore-agent-tools` to enable Cursor too.
- `personal-mini-rag` (Python) — has Claude commands already; one Cursor init adds the skills.
- `retrieval-agent-ui` (React) — no speckit yet; full init is appropriate.

**Pattern for every repo** (assumes you already cloned it and your terminal is inside):

```bash
specify init --here --ai cursor-agent --force --no-git --ignore-agent-tools
git add .specify .cursor/skills
git commit -m "chore: add spec-kit cursor skills"
```

## Known Issues

1. **Cursor CLI (`cursor-agent`) drops slash-command arguments** ([spec-kit#1264](https://github.com/github/spec-kit/issues/1264)). Impact: only when using the Cursor *CLI*, not the IDE. Workaround: use the Cursor IDE chat (what you're doing today) which passes arguments correctly.

2. **`--ai` is deprecated** in favor of `--integration` starting v1.0.0. Current `0.7.2.dev0` still accepts both; switch to `--integration cursor-agent` when you next re-init.

3. **Branch numbering** — by default Spec Kit uses `sequential` (001, 002, ...). Switch with `--branch-numbering timestamp` at init time if you prefer date-based IDs.

## Community Alternatives

- [`madebyaris/spec-kit-command-cursor`](https://github.com/madebyaris/spec-kit-command-cursor) — community fork Cursor-optimized; adds async subagents, deep research, conflict detection.
- [OpenSpec](https://github.com/Fission-AI/OpenSpec) — different SDD approach; markdown change proposals instead of numbered folders.

Both are viable but diverge from the folder layout we've standardized on across all our repos. Stick with official `github/spec-kit` for portability.

## FAQ

**Do I need to clone the spec-kit repo?**
No. `uv tool install specify-cli --from git+https://github.com/github/spec-kit.git` installs the CLI only; the templates are bundled inside the wheel.

**Can I use Spec Kit without Cursor or Claude Code?**
Yes. Use `--ai generic --ai-commands-dir .myagent/commands/` to write commands for any agent that supports file-based prompts. Or just read the templates in `.specify/templates/` and drive them manually.

**Can I customize the templates?**
Yes — edit the files in `.specify/templates/`. They're yours after `init`. Just document your deviations in the project constitution so future contributors know.

**Where does the feature number come from?**
`.specify/scripts/bash/create-new-feature.sh` scans `specs/` for the highest existing number and increments.

**Does Spec Kit integrate with Jira or GitHub Issues?**
Yes — the `/speckit-taskstoissues` skill converts `tasks.md` into issues. Cursor + Claude Code both support it.
