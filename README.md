# LLM Synthesis Pipeline (Reproducible Batch Mode)

This pipeline is now intentionally reduced to one workflow: run predefined batch jobs sequentially and repeat them for evaluation.

## Scope of this version

Only the following execution path is supported:

1. Batch jobs are defined in a JSON file (for example `llm_pipeline/batch_jobs_gemini.json`).
2. The batch is executed sequentially (no parallel runs).
3. Optional repeated execution is done with `run_batch_repeats.py`.

Removed from the public workflow:

- single-statement CLI mode
- model/provider CLI overrides
- multi-model sweeps
- statement-paths-file loading
- parallel execution controls
- `.env` knobs for LLM timeout/retries/example-count

## Prerequisites

- Python 3.10+
- Java (available via `JAVA`, `JAVA_HOME`, or `PATH`)
- KeY jar at `pythonScripts/key-2.13.0-exe.jar`
- At least one provider API key in `.env`

Supported providers in batch files:

- `openai`
- `anthropic`
- `gemini`
- `grok` (or `xai` alias in JSON)

## Installation

From repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```

## `.env` setup

Create `.env` in repository root with your keys.

Example:

```env
OPENAI_API_KEY=...
# ANTHROPIC_API_KEY=...
# GEMINI_API_KEY=...
# XAI_API_KEY=...
```

Important:

- Use the pipeline as-is for reproducibility; runtime behavior is intentionally not user-tunable in this reduced version.

## Batch file format

Use an object with `jobs` array (or a top-level array). Each job must include:

- `project`
- `cbcmodel_path`
- `statement_paths` (non-empty list)
- `provider`
- `model`

Optional per job:

- `java_source`
- `context_files` (string path or list of paths)
- `isLoopUpdate`

## Exact commands

### Run one batch once

```powershell
python -m llm_pipeline.cli \
  --src_dir "." \
  --batch_file "llm_pipeline\batch_jobs_gemini.json"
```

### Run the same batch 10 times (your evaluation flow)

```powershell
python .\run_batch_repeats.py \
  --repeats 10 \
  --batch_file "llm_pipeline\batch_jobs_gemini.json" \
  --src_dir "."
```

Optional:

- `--per_run_timeout <seconds>` on `run_batch_repeats.py`

## Path setup checklist

When moving this project to another machine, only these path locations should need updates:

1. `llm_pipeline/batch_jobs_*.json`
- `cbcmodel_path`
- every entry in `statement_paths`
- optional `java_source`
- optional `context_files`
2. Optional `.env` value: `HELPER_JAVA_PATH` (if you want to override the default helper location)
3. Optional helper list file: `llm_pipeline/statement_paths.txt` (only if you use it manually)

## Outputs

Per statement run, a temp directory is created next to the statement file:

- `temp_<StatementFile>_<temp_number>`

Typical files there:

- `<Statement>.key` (sanitized input copy)
- `<Statement>_withLLM.key` (LLM code spliced)
- `javaCode.txt`
- `llm_conversation_log.json`
- `<Statement>_withLLM.auto.proof` (when produced by KeY)

Summaries:

- `batch_run_summary_<timestamp>.json` (from one CLI batch run)
- `batch_repeat_summary_<timestamp>.json` (from repeated runs)

## Troubleshooting

- `Batch file not found`
  - Verify absolute path passed to `--batch_file`.

- `Batch job #... is missing 'provider'/'model'/'statement_paths'`
  - Update the corresponding job in the JSON.

- `java.exe not found`
  - Set `JAVA_HOME` or ensure `java` is on `PATH`.

- `KeY jar not found`
  - Confirm `pythonScripts/key-2.13.0-exe.jar` exists.

- `UNPROVEN`
  - Inspect each run's `llm_conversation_log.json`, `javaCode.txt`, and summary `proof_reason`.
