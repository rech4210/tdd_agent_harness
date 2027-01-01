![TDD Agent Harness — Gem looks over her shoulder while adjusting her round glasses](assets/gem-banner.webp)

<p align="center"><a href="README.md">한국어</a> · <b>English</b>　 /　 <a href="#2-quick-start">Quick start</a> · <a href="#3-your-first-feature">Tutorial</a> · <a href="#4-project-board">Board</a> · <a href="HOW-IT-WORKS.md">How it works (Korean)</a></p>

# Is your agent’s code ready to merge?

**TDD Agent Harness** runs checks on the Python code you build with a coding agent. It tracks each task in your Git repository, tells you what to run next, and records the results. **You decide when to merge.**

`core-v0.9` · Python 3.12+ · Git 2.28+ · [MIT](LICENSE)

## 1. How it works

![Gem shows a ₩3,000 shipping fee on a ₩50,000 order. “Free shipping at ₩50,000, right?”](assets/gem-shipping.en.webp)

Shipping is free on orders of **₩50,000 or more**. Suppose the agent uses `>` instead of `>=`. Orders just above and below the threshold look fine. **At exactly ₩50,000 the customer pays an extra ₩3,000.** We tested all three orders. The headings show order totals and each row shows the shipping fees.

![Using greater than fails only at ₩50,000. Greater than or equal passes all three shipping tests.](assets/wide-test.en.webp)

The **boundary test** catches the bug. The harness runs that test outside the coding session and checks the report. By default, a failed, skipped or empty test run blocks completion.

### Who does what?

| Step | Responsibility |
|---|---|
| **1 · You** | Describe the expected behavior and a failure that matters. This unit of work is a **slice**. |
| **2 · Coding agent** | Implement the feature and commit it with tests. Writing the implementation first is fine. |
| **3 · Fresh reviewer** | When required, a separate session runs the code in a disposable copy. Fix and record the findings. |
| **4 · Harness** | Run the required checks (**gates**) for the change. Read the results in `reports/gate_report.json`. |
| **5 · You** | Check the results and outstanding issues. Closing creates a Git tag. You choose when to merge. |

<details>
<summary>See the workflow and retry paths</summary>

![Start, build, optional review, verify, then close. Fix and log review findings or fix failed checks, then verify again.](assets/wide-flow.en.webp)

</details>

## 2. Quick start

Start with a **new Python project**. Configure your Git author name and email first. Use Python 3.12 or newer. Before activating the virtual environment, replace `python` with `py -3.12` on Windows or `python3` on macOS and Linux if needed.

### Clone the tools and create a project

```bash
git clone https://github.com/rech4210/tdd_agent_harness.git
cd tdd_agent_harness
python harness/new_project.py ../my-project --package my_project --commit
cd ../my-project
```

![Gem holds up two folders. “Which one are you looking for?”](assets/gem-folders.en.webp)

You now have two sibling folders. **Work in `my-project`.** Keep `tdd_agent_harness` for creating projects and running the board. The `--commit` flag creates the first commit in the new repository.

### Set up the environment

Preview the install plan, then run it. On Windows without WSL2, append `--no-wsl` to **both** commands.

```bash
python adapters/python/setup_env.py --dry-run
python adapters/python/setup_env.py
```

Setup runs the environment check automatically. Use the Python interpreter in `.venv` for subsequent steps.

<details>
<summary>Activate the environment and rerun the check</summary>

**Windows PowerShell**

```powershell
.\.venv\Scripts\python.exe harness/doctor.py
.\.venv\Scripts\Activate.ps1
```

**macOS · Linux**

```bash
.venv/bin/python harness/doctor.py
source .venv/bin/activate
```

If you skip activation, use the interpreter path above wherever the tutorial says `python`.

</details>

> [!NOTE]
> **Isolated AI review** uses the Codex CLI sandbox (`--probe`). Choosing `--agent claude` also requires the Claude CLI. The small example below can skip review.

## 3. Your first feature

Open `my-project` in your coding agent and paste the following request, or try the manual walkthrough below.

```text
Shipping costs ₩3,000 on orders below ₩50,000 and is free from ₩50,000 up.
Commit a spec and slice entry for WO-01, then start it with the harness.
Test orders of ₩49,999, ₩50,000 and ₩50,001.
Commit the implementation, follow step.py and show me the results and open issues.
Leave merging and pushing to me.
```

<details>
<summary><b>Manual walkthrough</b>　Reproduce and fix the bug with four files</summary>

**① Register the task.** Save the first sentence above in a new file called `specs/shipping/spec.md`. Append the following to `config/slices.toml`. `WO-01` identifies this task.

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

**③ Run the unit test gate (`G2`).** The first run fails at `test_at` because the function returns `3000` instead of `0`.

```bash
python harness/run_gates.py --role implementer --base HEAD --only G2
```

**④ Change `>` to `>=`.** Rerun the check, confirm `G2 PASS` and commit.

```bash
python harness/run_gates.py --role implementer --base HEAD --only G2
git add src/my_project/domain/shipping.py tests/unit/test_shipping.py
git commit -m "Implement shipping fee and test threshold"
```

</details>

### Pick up where you left off

```bash
python harness/resume.py
python harness/step.py --slice WO-01
```

`resume.py` finds work in progress. `step.py` tells you **which command to run next**. CLI messages are in Korean. After we committed the small fix with its tests, the harness directed us straight to `verify`.

Run **only the step requested**.

| When | Command |
|---|---|
| A fresh review is required | `python harness/flow.py review --slice WO-01 --agent codex` |
| Run the required checks | `python harness/flow.py verify --slice WO-01` |
| Close the verified task | `python harness/flow.py close --slice WO-01` |

![Gem reads the report. “All checks passed. Your call on the merge.”](assets/gem-workflow.en.webp)

The example ends with the `wo01-closed` tag. If review returns `REVISE`, resolve and record the pre-merge findings, then verify. A second review is optional.

<details>
<summary><b>Show/hide utility commands & gate list</b></summary>

```bash
python harness/run_gates.py --role implementer --base HEAD --only G1,G2,G7
python adapters/tools/harness_models.py show                # Model & session config
python adapters/tools/harness_models.py slots               # Preview empty config slots
python adapters/tools/handoff.py make                       # Generate handoff note
python adapters/tools/handoff.py check                      # Check handoff state
```

| ID | Gate | Purpose |
|:---|:---|:---|
| **G1** | Architecture | Layer boundaries & forbidden imports |
| **G2** | Unit / contract tests | JUnit XML blocks 0-run, skipped, failed |
| **G3** | Coverage | Branch & function summary *(advisory)* |
| **G4** | Acceptance / UI | Optional (web/UI suites) |
| **G5** | Integration | Optional (real DB / concurrency) |
| **G7** | Static quality | `xenon` · `mypy --strict` · `bandit` |

*(Legacy `GA`, `G0`, `GS`, `GT`, `GC`, and `G6` entries are safely skipped with a notice by `run_gates.py`.)*

G1, G2 and G7 are required by default. G3 is advisory. See `config/gates.toml` for optional checks and path rules. Passing results can be reused when code and tests are unchanged.

</details>

## 4. Project board

**Switching between projects?** Scan the constellation map for activity, then open an item to see what is blocking it. These screenshots show a sample project, `demo-shop`.

![Gem looks at the stars in her palm. “One constellation per task.”](assets/gem-map.en.webp)

![Constellation map showing six demo work items around the center star with status legend](assets/board-map.png)

From the **`tdd_agent_harness` folder** you cloned earlier, run this to view local work history in your browser.

```bash
python -c "import sys; sys.path.insert(0, 'board'); import board; board.serve('.', open_browser=True)"
```

<details>
<summary>See review details and the timeline</summary>

![Gem points at the bell. “Hey, there’s an approval request up top.”](assets/gem-items.en.webp)

Open **Items** to see the approval request and the current stage of the task.

![Items tab showing pending approval banner, work plan sidebar, and active/returned cards](assets/board-items.png)

![Gem looks at the timeline. “Where did it go wrong? Let’s rewind.”](assets/gem-timeline.en.webp)

In **Flow**, drag the timeline slider left to see which stage a task returned to.

![Flow tab showing stage columns, timeline slider, and return arcs](assets/board-flow.png)

</details>

> [!NOTE]
> By default, the board reads local logs only (no credentials, no outbound requests). Live Claude/AGY quota lookups are opt-in via `HARNESS_BOARD_QUOTA_LIVE=1` (stop and restart if already running). See [SECURITY.md](SECURITY.md).

## Reference

<details>
<summary>Five agent skills for setup, projects, handoffs, models and help</summary>

Copy global skills (`skills/global/*`) to `~/.agents/skills/`, and project skills (`templates/skills/*`) to `.agents/skills/` or `.claude/skills/` inside your consumer repository.

| Skill | When to use | Path |
|:---|:---|:---|
| `/harness-install` | Check PC tools, detect upstream vs consumer repo, guide upgrades | [Guide](skills/global/harness-install/SKILL.md) |
| `/harness-new-repo` | Create a new consumer repo, link specs, run initial checks | [Guide](skills/global/harness-new-repo/SKILL.md) |
| `/handoff` | Collect repo state and context when switching sessions or models | [Guide](templates/skills/handoff/SKILL.md) |
| `/harness-models` | Inspect or update model, effort, fallback, and session policy | [Guide](templates/skills/harness-models/SKILL.md) |
| `/harness-info` | Read-only explanation of gates, config, and failure causes | [Guide](templates/skills/harness-info/SKILL.md) |

</details>

<details>
<summary>Upgrade an existing project</summary>

In `my-project`, preview the changes first. Run the second command only after checking the target version. `core-v0.9` is an example tag.

```bash
python harness/upgrade.py --remote upstream --ref core-v0.9 --dry-run
python harness/upgrade.py --remote upstream --ref core-v0.9
```

![Project and upstream folders and the direction of updates](assets/structure.en.svg)

</details>

## Docs

[HOW-IT-WORKS.md](HOW-IT-WORKS.md) (KO) · [CHANGELOG.md](CHANGELOG.md) · [SECURITY.md](SECURITY.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [Architecture](docs/architecture.md) · [Sync](docs/harness-sync.md) · [Threat Model](docs/threat-model.md)
