# StePO: Step-Controlled Structural Evolution and Causal Attribution for Task-Level Prompt Optimization

Official implementation of **StePO** (*Step-Controlled Prompt Optimization*), a training-free framework for automatically optimizing task-level prompts—from short reasoning instructions to 50k+ character multimodal planner system prompts—under noisy, multi-objective feedback.

<p align="center">
  <img src="assets/teaser.png" width="96%" alt="StePO Teaser" />
</p>

---

## Why StePO?

In real-world LLM and text-to-image (T2I) systems, a single **task-level system prompt** often governs how a planner or solver handles every incoming request. Optimizing such a prompt in production faces four practical obstacles that break standard automatic prompt optimization (APO):

1. **Evaluations are noisy and expensive**: Running the same prompt twice on a multimodal pipeline can fluctuate by several points. Accepting or rejecting an edit from a single pass mistakes evaluation noise for progress.
2. **LLM optimizers cannot predict their own impact**: When asked to forecast whether a proposed edit will help, an LLM optimizer routinely predicts $+5\text{ to }+7$ points even across consecutive rounds that actually degrade performance. Without step control, late-stage edits rewrite large portions of the prompt and cause severe regressions.
3. **Multiple objectives compete**: Improving one metric (e.g., character consistency or style agreement) often breaks previously passing cases on another metric (e.g., prompt fidelity or render rate). Collapsing all metrics into a single weighted average hides these trade-offs.
4. **Failures come from organization, and iterative edits bloat the prompt**: In long prompts, rules fail because steps are ordered poorly or a global rule overrides a local exception. Simply appending patches round after round swells the prompt with redundant and contradictory clauses.

**StePO** solves this by replacing unverified LLM guesses with **outcome-driven control**: every decision—*how much of the prompt to edit, how to reorganize its structure, which spans actually caused the improvement, and how to compress the prompt without losing performance*—is governed by measured results across repeated evaluations.

---

## How StePO Works

<p align="center">
  <img src="assets/overview.png" width="94%" alt="StePO Overview" />
</p>

### 1. The Regular Optimization Loop

Each optimization round runs a structured pipeline where deterministic Python code handles all score accounting, majority voting, diffing, and safety checks (`0` LLM tokens), while role-isolated models handle diagnosis and rewriting:

- **Chooser** selects the best parent prompt from the current candidate pool.
- **Examiner** inspects failed cases in parallel (supporting both text traces and multimodal reference/generated images) to produce per-case error diagnoses.
- **Categorizer** groups individual failure diagnoses into a small set of root-cause failure clusters.
- **Optimizer** rewrites the parent prompt to address the top failure clusters—guided by the **Stride Controller** and historical memory, and isolated from raw case inputs to prevent copying test examples into the prompt.
- **Test & Collector** run repeated evaluations on the training split, filter out one-off evaluation noise by keeping only failures that recur in at least $2/3$ of runs, and tally **Fixed** vs. **Broken** cases on every metric.
- **Judger** compares the parent and candidate across all primary metrics, guardrails, and case-level collateral damage to issue a `KEEP` or `REVERT` decision.
- **Verifier** compares the optimizer's expected effect against the measured outcome and updates **Long-Term Memory** (verified causal lessons) and **Short-Term Memory** (recent mistakes to avoid).

### 2. Four Core Mechanisms

- **Stride Controller — Adaptive Step Control (ASC)**<br>
  Instead of trusting the optimizer's self-forecast, StePO regulates the allowed edit budget (as a fraction of prompt length) using the measured outcome of the previous round: its realized character edit distance, net gain across metrics, and **Collateral Damage Ratio** (newly broken cases per fixed case). Efficient wins adjust the budget to match the effective edit scale; edits that cause collateral damage shrink the budget to protect working rules.

- **Reorganization — Structural Prompt Reparameterization (SPR)**<br>
  When the right rules are already in the prompt but poorly organized, local text insertions cannot fix the failure. StePO equips the optimizer with three structural moves without changing the downstream output schema:
  1. *Reordering execution steps* so prerequisite decisions happen first;
  2. *Inserting intermediate specifications and shared templates* so a single rule update propagates across sections;
  3. *Narrowing rule scope* so global constraints stop overriding local exceptions.

- **Causal Analyst — Multi-Ridge Span Attribution (MR-SAR)**<br>
  When optimization stalls and different accepted prompts lead on different metrics (forming a Pareto front of "ridges"), StePO traces those champions back to their lowest common ancestor, slices their differences into mechanism factors, and runs orthogonal factor ablations. This isolates which specific spans help on their own, which spans work synergistically together, and which edits were dead weight—locking the verified spans before compression.

- **Compressor — Causal-Locked Structure-Aware Compression**<br>
  Once causal attribution locks the essential spans, the compressor rewrites the prompt into a clean top-to-bottom execution flow, merges duplicate rules, and binds each rule $1:1$ to a terminal self-check item. An offline auditor verifies all required placeholders, output keys, and anti-overfitting constraints before evaluation, cutting prompt length substantially (e.g., $-37\%$ in production) while preserving or improving metric scores.

---

## Quickstart & Demo

### Installation

Requires **Python $\ge$ 3.9** and `PyYAML`.

```bash
pip install -e .
```

### Demo 1: Run the Full StePO Closed Loop in 30 Seconds (Zero API Cost)

`examples/01_quickstart_mock` provides a self-contained demo task (optimizing a structured slogan-generation system prompt under three metrics: `quality`, `no_absolute`, and `generated`). In `mock` mode, a deterministic local simulator acts as the task model and role LLMs so you can inspect every stage, artifact, and state transition offline with **zero API keys and zero network calls**:

```bash
cd examples/01_quickstart_mock
APO_LLM_BACKEND=mock bash scripts/run_quickstart.sh
```

What this demo executes end-to-end:
1. **`apo-kit check`** — Validates `apo.yaml`, dataset splits (`pilot` / `full`), metric definitions, and prompt invariants.
2. **`apo-kit loop --rounds 2 --local`** — Evaluates the baseline prompt `v0` across repeated runs, diagnoses all failing cases, clusters the root causes, generates an improved prompt `mock_r001_mock1` (+792 chars), verifies it passes the pilot and full gates (`0.0% → 100.0%`), updates the ASC step budget, and records verified lessons into `state/lessons.md`.
3. **`apo-kit ridge-attr --run-factor-analysis --no-eval`** — Runs the Causal Analyst (MR-SAR) between `v0` and the new champion, writing attribution and ablation reports to `state/factor_analysis/`.
4. **`apo-kit prune --run-compression --no-eval --no-record --max-iters 1`** — Runs the Structure-Aware Compressor, shrinking the champion prompt from 948 characters to 162 characters ($82.9\%$ reduction) while passing all invariant, contract, $1:1$ self-check binding, and anti-overfitting audits.

After the script finishes, you can inspect the generated artifacts in `examples/01_quickstart_mock/`:
- `prompts/` — Every candidate prompt version (`v0`, `mock_r001_mock1`, `mock_r001_mock1_structprune_p50_clean`).
- `state/lineage.json` & `state/lessons.md` — The optimization lineage tree, ASC step-budget trace, and accumulated causal lessons.
- `state/factor_analysis/` — MR-SAR causal attribution reports (`multi_ridge_attribution.md`, `ablation_summary.md`).
- `workspace/runs/` — Per-case outputs, evaluation summaries, review diagnoses, cluster reports, and optimizer packets (`packet.md`).

### Demo 2: Plug StePO into Your Own Task

You can scaffold a clean project in one command:

```bash
apo-kit init my_project --template blank
cd my_project
cp .env.example .env
```

Then complete three simple steps:
1. **Set your model endpoint** in `.env`:
   ```bash
   APO_LLM_BACKEND=openai
   APO_LLM_BASE_URL=https://api.openai.com/v1
   APO_LLM_API_KEY=sk-...
   APO_LLM_MODEL=gpt-4o
   ```
2. **Put your initial prompt and task rules** in `prompts/v0/prompt.md`, `task/`, and `apo.yaml` (define your `primary` metrics, `guardrail` metrics, and `invariants` such as required placeholders or JSON keys).
3. **Implement your task runner and metric evaluators** in `plugins/runner.py` and `plugins/evaluators.py`, then start optimizing:
   ```bash
   apo-kit check
   apo-kit loop --rounds 15
   ```

Useful CLI commands during optimization:
```bash
apo-kit status                                    # View champion, Pareto front, and step-budget status
apo-kit step                                      # Advance the state machine by a single phase
apo-kit ridge-attr --run-factor-analysis          # Trigger MR-SAR causal attribution manually
apo-kit prune --run-compression                   # Trigger structure-aware prompt compression manually
```

To run the unit test suite (63 tests):
```bash
python3 -m unittest discover -s tests -q
```

---

## Repository Structure

```text
stepo/
├── README.md
├── LICENSE                          # MIT License
├── pyproject.toml                   # Package config & `apo-kit` CLI entry point
├── assets/
│   ├── teaser.png                   # Paper Figure 1: StePO at a glance
│   └── overview.png                 # Paper Figure 2: StePO architecture & loop overview
├── apo_kit/                         # Core StePO framework (pure Python, task-agnostic)
│   ├── cli.py                       # CLI entry points (check / loop / step / status / ridge-attr / prune)
│   ├── loop.py                      # Main optimization state machine & stopping conditions
│   ├── scope_controller.py          # Stride Controller: Adaptive Step Control (ASC)
│   ├── optimizer.py                 # Optimizer & Structural Prompt Reparameterization (SPR)
│   ├── packet.py                    # Recurring failure table, Fixed/Broken tallies & Broken-Case Guard
│   ├── multi_ridge.py               # Causal Analyst: Multi-Ridge Span Attribution (MR-SAR)
│   ├── prune.py                     # Compressor: Causal-Locked Structure-Aware Compression & audits
│   ├── review.py / cluster.py       # Parallel Examiner & Categorizer
│   ├── gate.py / judge.py           # Repeated-eval noise gate & multi-objective Judger
│   ├── verifier.py / experience.py  # Verifier & long-/short-term lesson memory
│   ├── llm.py / agent.py            # OpenAI-compatible API client & external CLI runner
│   ├── prompts/                     # Built-in system prompt templates for each StePO role
│   └── templates/                   # Project templates (`blank` and `toy_slogan`)
├── docs/
│   ├── ARCHITECTURE.md              # Detailed state machine & dataflow design
│   ├── CONFIGURATION.md             # `apo.yaml` and `trajectory.yaml` configuration guide
│   ├── BACKENDS.md                  # Using OpenAI-compatible APIs vs. external CLI agents
│   ├── skill_multi_ridge_attribution/SKILL.md
│   └── skill_system_prompt_compression/SKILL.md
├── examples/
│   └── 01_quickstart_mock/          # Self-contained zero-cost runnable demo
└── tests/                           # 63 unit tests
```

---

## Citation

```bibtex
@article{li2026stepo,
  title   = {StePO: Step-Controlled Structural Evolution and Causal Attribution for Task-Level Prompt Optimization},
  author  = {Li, Shanshan and Ding, Zixin and Zhang, Xinru and Chen, Zining and Tian, Shiyu and Shi, Peng and Zhao, Zhiyuan and Lu, Qinglin},
  year    = {2026},
  note    = {Preprint}
}
```

## License

This project is released under the [MIT License](LICENSE).
