# LLM-based Program Synthesis in Correctness-by-Construction Engineering

In this repository, we provide supplementary material for the paper "LLM-based Program Synthesis in Correctness-by-Construction Engineering" by Maximilian Kodetzki, Hannah Grimm, Fynn Demmler, and Ina Schaefer.

- `evalData` contains the subject systems of the evaluation and all logs of LLM conversations derived from the evaluation.
- `llm_pipeline` contains the implementation of the evaluation pipeline of LLM-based program synthesis. It can be run using the instructions below.
- `results` contains the collected results of both, the classic and LLM-based synthesis, as excel sheets.
 
# LLM Synthesis Pipeline

Only the following execution path is supported:

1. Batch jobs are defined in a JSON file (for example `llm_pipeline/batch_jobs_gemini.json`).
2. The batch is executed sequentially (no parallel runs).
3. Optional repeated execution is done with `run_batch_repeats.py`.

## Prerequisites

- Python 3.10+
- Java (available via `JAVA`, `JAVA_HOME`, or `PATH`)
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
pip install python-dotenv
pip install openai
pip install anthropic
pip install google-genai
```

## `.env` setup

Paste your API keys in `.env` in repository root.

Example:

```env
OPENAI_API_KEY=...
ANTHROPIC_API_KEY=...
GEMINI_API_KEY=...
XAI_API_KEY=...
```

## Run the pipeline

### Run one batch once

```powershell
python -m llm_pipeline.cli \
  --src_dir "." \
  --batch_file "llm_pipeline\batch_jobs_gemini.json"
```

### Run the same batch 10 times

```powershell
python .\run_batch_repeats.py \
  --repeats 10 \
  --batch_file "llm_pipeline\batch_jobs_gemini.json" \
  --src_dir "."
```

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
  - Confirm `key-2.13.0-exe.jar` exists.
