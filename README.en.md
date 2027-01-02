![TDD Agent Harness — Gem looks over her shoulder while adjusting her round glasses](assets/gem-banner.webp)

<p align="center"><a href="README.md">한국어</a> · <b>English</b>　 /　 <a href="#2-quick-start">Quick start</a> · <a href="#3-your-first-feature">Prompt it</a> · <a href="#4-project-board">Board</a> · <a href="HOW-IT-WORKS.md">How it works (Korean)</a></p>

# Is your agent’s code ready to merge?

Just describe what you want in plain language. No CLI flags to memorize and no edge-case test lists to spoon-feed. Built to minimize human hand-holding while keeping AI-written code tested and well-structured as your project grows.

Instead of trusting the coding agent’s word, **the harness runs tests and quality checks outside the chat**, and on risky or larger changes **a fresh AI session runs the code in an isolated copy to catch missed holes**. Once everything passes, you decide when to merge.

`core-v1.0` · Python 3.12+ · Git 2.28+ · [MIT](LICENSE)

Despite “harness” in the name, this is not an agent runtime or multi-agent SDK. Think of it as a **test and verification gatekeeper** that sits beside the coding agent you already use.

| Category | Well-known examples | Primary role |
|:---|:---|:---|
| **Coding agents** | Claude Code · Codex · Antigravity · Cursor | Write code and edit files from your prompts |
| **Agent frameworks** | LangGraph · CrewAI · AutoGen | Orchestrate prompts, tool loops, and multi-agent graphs |
| **Eval harnesses** | SWE-bench · Inspect AI · Promptfoo | Benchmark model capability on offline test suites |
| **`tdd_agent_harness`** | **This project** | **Verifies code from your existing agent via out-of-chat tests, static gates, and isolated fresh-session review** |

- **Best for**: people who prompt coding agents in plain language and want a one-card summary of **what was actually run and what could not be verified** before merging
- **Practically required**: **local Codex CLI** drives isolated fresh-session probing (`--probe`) and ad-hoc range review (`flow.py spot`) *(without it, `verify` still runs local test and static gates regardless of size, while `close` blocks large or risky edits lacking review)*
- **Not yet supported**: **officially supports new projects created via `new_project.py` only** (no automatic adoption or zero-install attachment for existing folders; default scaffolding targets Python 3.12+, while other languages require manual `generic` adapter setup after creation) · does not guarantee live production servers, paid external APIs, or visual polish

## 1. How it works

![Gem shows a ₩3,000 shipping fee on a ₩50,000 order. “Free shipping at ₩50,000, right?”](assets/gem-shipping.en.webp)

*“Free shipping from ₩50,000 up, otherwise ₩3,000.”*

That rough one-liner is all you gave, and the agent wrote `>` instead of `>=`. Orders at ₩49,999 and ₩50,001 pass — **at exactly ₩50,000 the customer gets charged an extra ₩3,000.**

![Using greater than fails only at ₩50,000. Greater than or equal passes all three shipping tests.](assets/wide-test.en.webp)

Even when you don’t spell out every boundary case yourself, here is what happens behind the scenes:

| Step | What happens under the hood |
|---|---|
| **1 · Your prompt** | Describe the rule you want in plain words. |
| **2 · Coding agent** | Guided by `AGENTS.md`, writes the feature alongside core and boundary tests (`₩50,000`), then commits to Git. |
| **3 · Fresh reviewer** | On high-risk changes or edits beyond the small-change threshold, **a separate session** runs the code in a disposable copy to catch holes the author missed. *(Skipped for small safe edits.)* |
| **4 · Harness checks** | Runs tests and static rules outside the chat session. Any failed, skipped, or zero-test run blocks completion. |
| **5 · Your call** | Review the pass report and open notes, then choose when to merge. *(By default, slices are tracked with tags on the current branch — create a feature branch first if you want a separate merge step.)* |

### Three real bugs caught

1. **Missed background jobs on shutdown**: a date-format mismatch in a Windows fallback query caused 4 running jobs to be skipped during cleanup — caught by isolated probe review.
2. **Disabled defense shown as active**: even with bot defense turned off, the admin view showed it enabled and counted unblocked requests in ban stats — caught in the first chunk of a 4-minute `flow.py spot` run.
3. **Two tests passing despite broken behavior**: a combo-score inflation bug and a dropped request on fast reload both slipped past existing tests until a fresh review session flagged them.

### Four-box Result Card

When `flow.py close` or a `flow.py spot` run with reviewable product files finishes, a one-screen summary (**what changed · verified/found · not verified · decision**) is emitted in the terminal and as an offline single-file HTML card (`reports/card.html`). The amber **Not verified** box is never left blank. *(If a `spot` range contains only excluded docs/config, it exits without creating a new card.)*

![Four-box Result Card: what changed, found, not verified, and decision](assets/result-card.en.png)

<details>
<summary>See the full workflow and retry paths</summary>

![Start, build, optional review, verify, then close. Fix and log review findings or fix failed checks, then verify again.](assets/wide-flow.en.webp)

</details>

## 2. Quick start

Clone `tdd_agent_harness`, open it in your coding agent (Codex, Claude, Antigravity, etc.), and say one line *(register `/harness-new-repo` globally to run this from any folder)*:

```text
Use this harness to create a new Python project at ../my-project (package my_project), make the initial commit, and set up its environment.
```

![Gem holds up two folders. “Which one are you looking for?”](assets/gem-folders.en.webp)

A new `my-project` folder appears next to the harness with agent instructions (`AGENTS.md` · `CLAUDE.md`) and verification tools already wired in. **Open `my-project` for your actual development.** Keep `tdd_agent_harness` only for spinning up new projects or opening the board.

<details>
<summary>Install manually from the terminal</summary>

Configure your Git author name and email first, and use Python 3.12+ (before `.venv`, replace `python` with `py -3.12` on Windows or `python3` on macOS/Linux if needed).

```bash
git clone https://github.com/rech4210/tdd_agent_harness.git
cd tdd_agent_harness
python harness/new_project.py ../my-project --package my_project --commit
cd ../my-project
```

On Windows without WSL2, append `--no-wsl` to **both** commands below.

```bash
python adapters/python/setup_env.py --dry-run
python adapters/python/setup_env.py
```

Setup checks your environment automatically. Use `.venv`’s Python interpreter if you re-run checks later:

**Windows PowerShell**

```powershell
.venv\Scripts\python.exe harness/doctor.py
.venv\Scripts\Activate.ps1
```

**macOS · Linux**

```bash
.venv/bin/python harness/doctor.py
source .venv/bin/activate
```

</details>

> [!IMPORTANT]
> **Codex CLI is effectively required**: isolated fresh-session review (`--probe`) and ad-hoc commit-range review (`flow.py spot`) run inside the local **Codex CLI** sandbox (pass `--agent claude` to have a Claude session review instead, using Codex CLI for sandbox isolation). Without Codex CLI, local automated gates (`flow.py verify`) still run regardless of change size, but large or risky edits cannot pass `flow.py close` without a review record.
> To use another language (JS/TS, Go, Rust, Java, etc.) inside a newly created harness project, update `config/gates.toml` (human-owned config) to set `adapter = "generic"`, supply your test command and JUnit XML report path, and adjust Python-specific `G1`, `G7`, and JSON coverage entries *(static `G1` import graphs are not supported)*.

## 3. Your first feature

Open `my-project` in your coding agent and ask for a feature the way you normally talk:

```text
Free shipping from ₩50,000 up, and ₩3,000 below that. Add a shipping fee calculator.
```

No task IDs or CLI scripts needed. Guided by `AGENTS.md`, your agent registers the task, commits the code and tests, runs any required review and verification gates, and pauses before merge or push unless you already delegated that scope.

![Gem reads the report. “All checks passed. Your call on the merge.”](assets/gem-workflow.en.webp)

If the review session requests changes, your agent fixes and logs pre-merge findings and moves straight to verification — no endless review loops.

**To review today’s commits without registering a task**, just say:

```text
Review what I changed today.
```

`flow.py spot` excludes harness, docs, and lockfiles, prioritizes risk-sensitive paths (auth, upload, storage, delete, visibility, outbound calls) up to 3 chunks by default (expandable or uncapped via flags), and reports deferred items in the terminal (up to 20 file names) plus file, line, and chunk counts in the Result Card’s **Not verified** box.

### Six skills you’ll reach for as you go

`new_project.py` automatically installs the project skills (`templates/skills/*`) into both `.agents/skills/` and `.claude/skills/`. Register the global skills (`skills/global/*`) once in `~/.agents/skills/` to invoke them from any folder.

| Skill | When to use it | Guide |
|:---|:---|:---|
| `/harness-new-repo` | Spin up a new project folder, link your spec, and run initial setup in one go | [SKILL.md](skills/global/harness-new-repo/SKILL.md) |
| `/harness-install` | Check whether this PC has the required tools or upgrade an existing project’s harness | [SKILL.md](skills/global/harness-install/SKILL.md) |
| `/handoff` | Switch models or sessions without losing repo state and what already failed | [SKILL.md](templates/skills/handoff/SKILL.md) |
| `/harness-models` | Check or change per-role agent models, effort levels, and fallbacks | [SKILL.md](templates/skills/harness-models/SKILL.md) |
| `/harness-info` | Ask what a gate rule or config option does without changing anything | [SKILL.md](templates/skills/harness-info/SKILL.md) |
| `/harness-refactor` | **Explicit invocation only** — run structural diagnosis and safe `G1`/`G7` refactoring *(never auto-triggers on casual remarks)* | [SKILL.md](templates/skills/harness-refactor/SKILL.md) |

<details>
<summary><b>Real-world /harness-refactor results</b>　Before / After on 2 Python + JS projects</summary>

Measured on two live Python + JS codebases using `/harness-refactor` (existing unit test suites remained green; zero weakened tests or suppression comments).

| Codebase & goal | Key metric | Before | After | Change |
|:---|:---|---:|---:|:---|
| **66-module app** *(gate recovery)* | `G7 xenon` Rank B modules / target B funcs | 2 / 23 | **0 / 0** | **Gate restored · max CC 10→5 (-50%)** |
| **66-module app** *(gate recovery)* | `G2` unit tests / layer guard | 1,026 / open | **1,026 / `closed_layers` + 4 layers** | **0 regressions · tightened** |
| **95-module app** *(preventive cleanup)* | `CC = 10` funcs / 4 large modules LOC | 16 / 2,895 | **0 / 1,482** | **Ceiling -100% · LOC -48.8%** |
| **95-module app** *(preventive cleanup)* | `G2` unit tests / `never_import` rules | 1,308 / 3 | **1,314 / 27** | **+6 JS tests · +24 pure tightening** |

</details>

<details>
<summary><b>Curious what runs under the hood?</b>　4-file manual walkthrough, agent commands & gate list</summary>

**① Register a unit of work (`slice`).** Slices default to tagging the current branch (`main`), so create a feature branch first if you want a separate merge step. Save the shipping rule in `specs/shipping/spec.md` and append this entry to `config/slices.toml`:

```toml
[slice.WO-01]
title = "Calculate shipping"
files = ["src/my_project/domain/shipping.py"]
risk = "medium"
depends = []
```

```bash
git add specs/shipping/spec.md config/slices.toml
git commit -m "Define shipping rules"
python harness/flow.py start --slice WO-01
```

**② Create two files.** The first uses `>` on purpose to reproduce the boundary bug.

`src/my_project/domain/shipping.py`

```python
def shipping_fee(total: int) -> int:
    return 0 if total > 50_000 else 3_000
```

`tests/unit/test_shipping.py`

```python
from my_project.domain.shipping import shipping_fee

def test_below() -> None:
    assert shipping_fee(49_999) == 3_000

def test_at() -> None:
    assert shipping_fee(50_000) == 0

def test_above() -> None:
    assert shipping_fee(50_001) == 0
```

**③ Verify, fix, and commit.** The first run fails at `test_at`. Changing `>` to `>=` passes `G2`; running `verify` and `close` in step ④ below then records `reports/gate_report.json` and creates the `wo01-closed` tag.

```bash
python harness/run_gates.py --role implementer --base HEAD --only G2
git add src/my_project/domain/shipping.py tests/unit/test_shipping.py
git commit -m "Implement shipping fee and test threshold"
```

**④ Commands your agent runs under the hood**

| When | Command |
|---|---|
| Check active work / next step | `python harness/resume.py` · `python harness/step.py --slice WO-01` |
| Isolated review (when needed) | `python harness/flow.py review --slice WO-01 --agent codex` |
| Ad-hoc commit-range review | `python harness/flow.py spot --since <ref>` |
| Run required gates | `python harness/flow.py verify --slice WO-01` |
| Close the verified slice | `python harness/flow.py close --slice WO-01` |
| Models / handoff helpers | `python adapters/tools/harness_models.py show` · `python adapters/tools/handoff.py make` |

| ID | Gate | Purpose |
|:---|:---|:---|
| **G1** | Architecture | Layer boundaries & forbidden imports |
| **G2** | Unit / contract tests | JUnit XML blocks 0-run, skipped, failed |
| **G3** | Coverage | Branch & function summary *(advisory)* |
| **G4** | Acceptance / UI | Optional (web/UI suites) |
| **G5** | Integration | Optional (real DB / concurrency) |
| **G7** | Static quality | `xenon` · `mypy --strict` · `bandit` |

*(Legacy `GA`, `G0`, `GS`, `GT`, `GC`, and `G6` entries are safely skipped with a notice by `run_gates.py`.)*

`G1`, `G2`, and `G7` are required by default; `G3` is advisory. Configure optional checks and path rules in `config/gates.toml`.

</details>

## 4. Project board

Running agents across several projects at once? The board shows **what is moving smoothly and where an agent is waiting on your answer** in one place. Screenshots below show a sample project, `demo-shop`.

![Gem looks at the stars in her palm. “One constellation per task.”](assets/gem-map.en.webp)

![Constellation map showing six demo work items around the center star with status legend](assets/board-map.en.png)

Ask your agent *"open the board"* from `tdd_agent_harness`, or run:

```bash
python board/board.py
```

<details>
<summary>See approval prompts and the rewindable timeline</summary>

![Gem points at the bell. “Hey, there’s an approval request up top.”](assets/gem-items.en.webp)

**Items** surfaces questions waiting for your decision alongside the current stage of each task.

![Items tab showing pending approval banner, work plan sidebar, and active/returned cards](assets/board-items.en.png)

![Gem looks at the timeline. “Where did it go wrong? Let’s rewind.”](assets/gem-timeline.en.webp)

In **Flow**, drag the timeline slider left to see exactly where a task bounced back.

![Flow tab showing stage columns, timeline slider, and return arcs](assets/board-flow.en.png)

</details>

> [!NOTE]
> **Safe by default · Language switching**: the board reads local logs only (no credentials, no outbound requests). Live Claude / AGY quota lookups are opt-in via `HARNESS_BOARD_QUOTA_LIVE=1` when starting a fresh board process (stop and restart if already running; see [SECURITY.md](SECURITY.md)).
> Korean is the default UI. Click `EN` at the top right (or open `/?lang=en`), or pass `HARNESS_LANG=en` / `--lang en` to the four core workflow CLIs (`flow.py`, `step.py`, `resume.py`, `doctor.py`).

## Reference

<details>
<summary>Upgrade an existing project</summary>

Inside `my-project`, ask your agent *"preview upgrading the harness from upstream `main`"*, inspect the plan, and approve before applying:

```bash
# 1) Preview only (no file changes)
python harness/upgrade.py --remote upstream --ref main --dry-run

# 2) Apply after reviewing the preview
python harness/upgrade.py --remote upstream --ref main

# 3) Read-only update check (available after upgrading to main)
python harness/upgrade.py --remote upstream --check
```

*(Replace `main` with `core-v1.0` to pin to a specific release tag. `--check` was added after the `core-v1.0` tag.)*

To get notified on new releases, enable **Watch → Custom → Releases** on GitHub.

![Project and upstream folders and the direction of updates](assets/structure.en.svg)

</details>

## Docs

[HOW-IT-WORKS.md](HOW-IT-WORKS.md) (KO) · [CHANGELOG.md](CHANGELOG.md) · [SECURITY.md](SECURITY.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [Architecture](docs/architecture.md) · [Sync](docs/harness-sync.md) · [Threat Model](docs/threat-model.md)

This public repository is a clean release mirror exported from the internal development repo after passing the 62-suite selftest (`python tests/selftest_runner.py`).
