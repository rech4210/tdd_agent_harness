![TDD Agent Harness — Gem looks over her shoulder while adjusting her round glasses](assets/gem-banner.webp)

<p align="center"><a href="README.md">한국어</a> · <b>English</b>　 /　 <a href="#2-quick-start">Quick start</a> · <a href="#3-your-first-feature">Prompt it</a> · <a href="#4-project-board">Board</a> · <a href="HOW-IT-WORKS.md">How it works (Korean)</a></p>

# Is your agent’s code ready to merge?

**You don’t have to memorize CLI commands.** Describe what you want in plain language — your coding agent runs the tests, reviews, and gate checks for you. **You just review the results and decide when to merge.**

`core-v0.9` · Python 3.12+ · Git 2.28+ · [MIT](LICENSE)

## 1. How it works

![Gem shows a ₩3,000 shipping fee on a ₩50,000 order. “Free shipping at ₩50,000, right?”](assets/gem-shipping.en.webp)

Shipping is free on orders of **₩50,000 or more**. Suppose the agent uses `>` instead of `>=`. Orders just above and below the threshold look fine. **At exactly ₩50,000 the customer pays an extra ₩3,000.** We tested all three orders. The headings show order totals and each row shows the shipping fees.

![Using greater than fails only at ₩50,000. Greater than or equal passes all three shipping tests.](assets/wide-test.en.webp)

The **boundary test** catches the bug. The harness runs that test outside the coding session and checks the report. By default, a failed, skipped or empty test run blocks completion.

### Who does what?

You only do **Step 1 (ask)** and **Step 5 (merge)**. Everything in between runs automatically.

| Step | Responsibility |
|---|---|
| **1 · You** | Describe the expected behavior and a failure that matters. This unit of work is a **slice**. |
| **2 · Coding agent** | Write the spec, implementation, and tests, then commit. Writing code first is fine. |
| **3 · Fresh reviewer** | When required, a separate session runs the code in a disposable copy. Fix and record the findings. |
| **4 · Harness** | Run the required checks (**gates**) for the change. Results go to `reports/gate_report.json`. |
| **5 · You** | Check the results and open issues, then choose when to merge. |

<details>
<summary>See the workflow and retry paths</summary>

![Start, build, optional review, verify, then close. Fix and log review findings or fix failed checks, then verify again.](assets/wide-flow.en.webp)

</details>

## 2. Quick start

**Start in plain language with your agent.**

1. Clone `tdd_agent_harness` and open it with your coding agent (Codex, Claude, Antigravity, etc.).
2. Paste this sentence *(register `/harness-new-repo` globally to run it from any folder)*:

```text
Use this harness to create a new Python project at ../my-project (package my_project) and set up its environment.
```

![Gem holds up two folders. “Which one are you looking for?”](assets/gem-folders.en.webp)

You now have two sibling folders. **Work in `my-project`.** Keep `tdd_agent_harness` for creating new projects and opening the board.

<details>
<summary>Prefer running commands manually? (Install & environment check)</summary>

Start with a new Python project. Configure your Git author name and email first. Use Python 3.12+ (before activating `.venv`, replace `python` with `py -3.12` on Windows or `python3` on macOS/Linux if needed).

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

Setup checks the environment automatically. To rerun checks later, use `.venv`'s Python interpreter.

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

> [!NOTE]
> **Optional isolated AI review**: uses the Codex CLI sandbox (`--probe`). Choosing `--agent claude` also requires the Claude CLI. The small shipping example below skips review automatically.

## 3. Your first feature

Open `my-project` in your coding agent and paste this prompt. **That single message is all you type.**

```text
Shipping costs ₩3,000 on orders below ₩50,000 and is free from ₩50,000 up.
Commit a spec and slice entry for WO-01, then start it with the harness.
Test orders of ₩49,999, ₩50,000 and ₩50,001.
Commit the implementation, follow step.py and show me the results and open issues.
Leave merging and pushing to me.
```

Behind the scenes, your agent commits the spec and slice, writes the code and tests, runs an isolated review when required (`--probe`), verifies the required gates (`G1`, `G2`, `G7`), and reports back.

![Gem reads the report. “All checks passed. Your call on the merge.”](assets/gem-workflow.en.webp)

The example ends with the `wo01-closed` tag. If review returns `REVISE`, your agent resolves and logs pre-merge findings, then verifies. A second review is optional.

### Five skills instead of CLI flags

Copy global skills (`skills/global/*`) to `~/.agents/skills/`, and project skills (`templates/skills/*`) to `.agents/skills/` or `.claude/skills/` inside your consumer repository. *(Korean by default; they reply in English when you ask in English.)*

| Skill | When to ask for it | Path |
|:---|:---|:---|
| `/harness-new-repo` | Create a new consumer repo, link specs, run initial checks | [Guide](skills/global/harness-new-repo/SKILL.md) |
| `/harness-install` | Check PC tools, detect upstream vs consumer repo, guide upgrades | [Guide](skills/global/harness-install/SKILL.md) |
| `/handoff` | Collect repo state and context when switching sessions or models | [Guide](templates/skills/handoff/SKILL.md) |
| `/harness-models` | Inspect or update model, effort, fallback, and session policy | [Guide](templates/skills/harness-models/SKILL.md) |
| `/harness-info` | Read-only explanation of gates, config, and failure causes | [Guide](templates/skills/harness-info/SKILL.md) |

<details>
<summary><b>Manual walkthrough</b>　4-file example, commands your agent runs & gate list</summary>

**① Register the task.** Save the shipping rule in `specs/shipping/spec.md`, then append this to `config/slices.toml`:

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

**② Create these two files.** The first uses `>` deliberately to reproduce the bug.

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

**③ Verify, fix, and commit.** The first run fails at `test_at`; changing `>` to `>=` passes `G2`.

```bash
python harness/run_gates.py --role implementer --base HEAD --only G2
git add src/my_project/domain/shipping.py tests/unit/test_shipping.py
git commit -m "Implement shipping fee and test threshold"
```

**④ Commands your agent runs under the hood**

| When | Command |
|---|---|
| Find active work / next step | `python harness/resume.py` · `python harness/step.py --slice WO-01` |
| Isolated review (when needed) | `python harness/flow.py review --slice WO-01 --agent codex` |
| Run required checks | `python harness/flow.py verify --slice WO-01` |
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

**Switching between projects?** Scan the constellation map for activity, then open an item to see what is blocking it. Screenshots show a sample project, `demo-shop`.

![Gem looks at the stars in her palm. “One constellation per task.”](assets/gem-map.en.webp)

![Constellation map showing six demo work items around the center star with status legend](assets/board-map.png)

Ask your agent *"open the board"* from the `tdd_agent_harness` folder, or run:

```bash
python -c "import sys; sys.path.insert(0, 'board'); import board; board.serve('.', open_browser=True)"
```

<details>
<summary>See review details and the timeline</summary>

![Gem points at the bell. “Hey, there’s an approval request up top.”](assets/gem-items.en.webp)

Open **Items** to see approval requests and the current stage of each task.

![Items tab showing pending approval banner, work plan sidebar, and active/returned cards](assets/board-items.png)

![Gem looks at the timeline. “Where did it go wrong? Let’s rewind.”](assets/gem-timeline.en.webp)

In **Flow**, drag the timeline slider left to see which stage a task returned to.

![Flow tab showing stage columns, timeline slider, and return arcs](assets/board-flow.png)

</details>

> [!NOTE]
> **Safe by default · Language switching**: the board reads local logs only (no credentials, no outbound requests). Live Claude/AGY quota lookups are opt-in via `HARNESS_BOARD_QUOTA_LIVE=1` (stop and restart if already running; see [SECURITY.md](SECURITY.md)).
> **English UX**: Korean is the default. Click the top-right `EN` button (or open `/?lang=en`) to switch the board to English. Core CLI commands (`flow.py`, `step.py`, `resume.py`, `doctor.py`) accept `HARNESS_LANG=en` or `--lang en`, and skills / `AGENTS.md` reply in English when you write in English.

## Reference

<details>
<summary>Upgrade an existing project</summary>

Ask your agent *"preview upgrading from upstream `core-v0.9`"*, or run inside `my-project`:

```bash
python harness/upgrade.py --remote upstream --ref core-v0.9 --dry-run
python harness/upgrade.py --remote upstream --ref core-v0.9
```

![Project and upstream folders and the direction of updates](assets/structure.en.svg)

</details>

## Docs

[HOW-IT-WORKS.md](HOW-IT-WORKS.md) (KO) · [CHANGELOG.md](CHANGELOG.md) · [SECURITY.md](SECURITY.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [Architecture](docs/architecture.md) · [Sync](docs/harness-sync.md) · [Threat Model](docs/threat-model.md)
