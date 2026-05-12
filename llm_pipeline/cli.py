import argparse
import copy
import json
import time
from pathlib import Path

from .excel_updater import update_examples_workbook
from .orchestrator import execute_llm_pipeline


def _normalize_path(raw: str, base_dir: Path | None = None) -> str:
    p = Path(str(raw).strip()).expanduser()
    if not p.is_absolute() and base_dir is not None:
        p = base_dir / p
    return str(p.resolve())


def _normalize_path_or_paths(raw: object, base_dir: Path | None = None) -> str | list[str] | None:
    if raw is None:
        return None
    if isinstance(raw, list):
        vals = [_normalize_path(str(x), base_dir=base_dir) for x in raw if str(x).strip()]
        return vals or None
    s = str(raw).strip()
    if not s:
        return None
    return _normalize_path(s, base_dir=base_dir)


def _load_batch_jobs(path: Path) -> list[dict]:
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"Batch file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as e:
        raise ValueError(f"Could not parse batch JSON at {path}: {e}") from e

    if isinstance(data, dict):
        jobs = data.get("jobs")
        if not isinstance(jobs, list):
            raise ValueError("Batch JSON object must contain a 'jobs' array.")
    elif isinstance(data, list):
        jobs = data
    else:
        raise ValueError("Batch JSON must be either an array or an object with 'jobs'.")

    normalized: list[dict] = []
    base = path.parent
    for i, job in enumerate(jobs, start=1):
        if not isinstance(job, dict):
            raise ValueError(f"Batch job #{i} is not an object.")

        project = str(job.get("project") or "").strip()
        cbc = str(job.get("cbcmodel_path") or "").strip()
        provider = str(job.get("provider") or "").strip().lower()
        model = str(job.get("model") or "").strip()

        if not project:
            raise ValueError(f"Batch job #{i} is missing 'project'.")
        if not cbc:
            raise ValueError(f"Batch job #{i} is missing 'cbcmodel_path'.")
        if not provider:
            raise ValueError(f"Batch job #{i} is missing 'provider'.")
        if provider == "xai":
            provider = "grok"
        if provider not in {"openai", "anthropic", "gemini", "grok"}:
            raise ValueError(
                f"Batch job #{i} has unsupported provider '{provider}'. "
                "Use openai|anthropic|gemini|grok|xai."
            )
        if not model:
            raise ValueError(f"Batch job #{i} is missing 'model'.")

        raw_list = job.get("statement_paths")
        if not isinstance(raw_list, list) or not raw_list:
            raise ValueError(
                f"Batch job #{i} must provide non-empty 'statement_paths' list."
            )

        stmt_paths: list[str] = []
        seen: set[str] = set()
        for p in raw_list:
            s = str(p).strip()
            if not s:
                continue
            sp = _normalize_path(s, base_dir=base)
            if sp not in seen:
                seen.add(sp)
                stmt_paths.append(sp)

        if not stmt_paths:
            raise ValueError(f"Batch job #{i} has no valid statement paths.")

        run_info = {
            "project": project,
            "cbcmodel_path": _normalize_path(cbc, base_dir=base),
            "provider": provider,
            "model": model,
            "java_source": _normalize_path(str(job["java_source"]), base_dir=base) if job.get("java_source") else None,
            "context_files": _normalize_path_or_paths(job.get("context_files"), base_dir=base),
            "isLoopUpdate": bool(job.get("isLoopUpdate", False)),
            "statement_paths": stmt_paths,
        }
        normalized.append(run_info)
    return normalized


def _build_statement_infos(base_info: dict) -> list[dict]:
    infos: list[dict] = []
    for raw_path in base_info["statement_paths"]:
        p = Path(raw_path)
        run_info = copy.deepcopy(base_info)
        run_info["statement_path"] = str(p)
        run_info["statement_file"] = p.stem
        infos.append(run_info)
    return infos


def _run_single(base_info: dict, idx: int, temp_number_base: str) -> dict:
    run_info = copy.deepcopy(base_info)
    run_info["temp_number"] = f"{temp_number_base}_{idx:03d}"

    ok = False
    err = None
    try:
        ok = execute_llm_pipeline(run_info)
    except Exception as e:
        err = str(e)
        run_info["proof_status"] = "UNPROVEN"
        run_info["proof_reason"] = f"pipeline_exception:{e}"
        print(
            f"!!! Run failed for {run_info.get('statement_file')} "
            f"({run_info.get('statement_path')}): {e}"
        )

    return {
        "index": idx,
        "ok": bool(ok),
        "project": run_info.get("project"),
        "statement_file": run_info.get("statement_file"),
        "statement_path": run_info.get("statement_path"),
        "provider": run_info.get("llm_provider_used") or run_info.get("provider"),
        "model": run_info.get("llm_model_used") or run_info.get("model"),
        "proof_status": run_info.get("proof_status"),
        "proof_reason": run_info.get("proof_reason"),
        "temp_folder": run_info.get("temp_folder"),
        "llm_log_path": run_info.get("llm_log_path"),
        "key_open_goals": run_info.get("key_open_goals"),
        "synthesis_seconds": run_info.get("synthesis_seconds"),
        "error": err,
    }


def _write_batch_summary(results: list[dict]) -> str:
    stamp = time.strftime("%Y%m%d_%H%M%S")
    summary_path = Path.cwd() / f"batch_run_summary_{stamp}.json"
    payload = {
        "created_at": stamp,
        "runs": sorted(results, key=lambda r: r["index"]),
    }
    summary_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(summary_path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src_dir", required=True)
    ap.add_argument("--batch_file", required=True, help="Path to batch jobs JSON file.")
    ap.add_argument("--temp_number", default="0")
    args = ap.parse_args()

    # Keep behavior anchored to current working directory like before.
    _ = args.src_dir

    batch_file = Path(str(args.batch_file)).expanduser().resolve()
    jobs = _load_batch_jobs(batch_file)

    statement_infos: list[dict] = []
    for job in jobs:
        statement_infos.extend(_build_statement_infos(job))

    results: list[dict] = []
    for idx, info in enumerate(statement_infos, start=1):
        results.append(_run_single(info, idx, args.temp_number))

    summary_path = _write_batch_summary(results)
    try:
        summary_data = json.loads(Path(summary_path).read_text(encoding="utf-8-sig"))
        created_at = str(summary_data.get("created_at") or time.strftime("%Y%m%d_%H%M%S"))
        workbook_path = Path(__file__).resolve().parent / "llm_synthesis_examples.xlsx"
        update_examples_workbook(
            workbook_path=workbook_path,
            results=results,
            created_at=created_at,
            batch_file_path=str(batch_file),
        )
    except Exception as e:
        print(f"!!! Excel update failed: {e}")
        print("!!! Tip: close the Excel workbook if it is open, then rerun the batch.")

    total = len(results)
    proven = sum(1 for r in results if r.get("proof_status") == "PROVEN")
    print(f"BATCH-RUN: {proven}/{total} PROVEN")
    print(f"Summary: {summary_path}")
    print("SUCCESS" if proven > 0 else "NO-OP")


if __name__ == "__main__":
    main()
