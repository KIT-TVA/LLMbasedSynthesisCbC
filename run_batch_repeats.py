import argparse
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path


def _extract_summary_path(stdout_text: str) -> str | None:
    for line in stdout_text.splitlines():
        if line.startswith("Summary:"):
            return line.replace("Summary:", "", 1).strip()
    return None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run llm_pipeline batch jobs repeatedly and write an aggregate summary."
    )
    parser.add_argument("--repeats", type=int, default=10, help="How many times to run the batch file.")
    parser.add_argument(
        "--batch_file",
        default="llm_pipeline/batch_jobs.json",
        help="Path to batch jobs JSON file.",
    )
    parser.add_argument("--src_dir", default=".", help="Value passed to llm_pipeline.cli --src_dir.")
    parser.add_argument(
        "--per_run_timeout",
        type=int,
        default=None,
        help="Optional hard timeout in seconds for each llm_pipeline.cli invocation.",
    )
    args = parser.parse_args()

    if args.repeats < 1:
        raise ValueError("--repeats must be >= 1")

    batch_file = str(Path(args.batch_file).expanduser().resolve())
    results: list[dict] = []

    for run_idx in range(1, args.repeats + 1):
        cmd = [
            sys.executable,
            "-u",
            "-m",
            "llm_pipeline.cli",
            "--src_dir",
            args.src_dir,
            "--batch_file",
            batch_file,
        ]

        print(f"[{run_idx}/{args.repeats}] Running: {' '.join(cmd)}", flush=True)
        started = time.time()
        captured_lines: list[str] = []
        timed_out = False
        child_env = os.environ.copy()
        child_env["PYTHONUNBUFFERED"] = "1"
        with subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=child_env,
        ) as proc:
            try:
                assert proc.stdout is not None
                stop_reader = threading.Event()

                def _reader() -> None:
                    try:
                        for line in proc.stdout:
                            print(line, end="", flush=True)
                            captured_lines.append(line)
                            if stop_reader.is_set():
                                break
                    except Exception:
                        pass

                reader_t = threading.Thread(target=_reader, daemon=True)
                reader_t.start()

                if args.per_run_timeout is None:
                    return_code = proc.wait()
                else:
                    deadline = time.time() + args.per_run_timeout
                    while True:
                        rc = proc.poll()
                        if rc is not None:
                            return_code = rc
                            break
                        if time.time() >= deadline:
                            timed_out = True
                            proc.kill()
                            return_code = 124
                            break
                        time.sleep(0.2)
                stop_reader.set()
                reader_t.join(timeout=2)
            finally:
                try:
                    if proc.stdout is not None:
                        proc.stdout.close()
                except Exception:
                    pass
        elapsed = round(time.time() - started, 3)
        completed_stdout = "".join(captured_lines)

        summary_path = _extract_summary_path(completed_stdout or "")
        run_result = {
            "run_index": run_idx,
            "return_code": return_code,
            "seconds": elapsed,
            "summary_path": summary_path,
            "success": return_code == 0,
            "timed_out": timed_out,
        }
        results.append(run_result)

        print(f"[{run_idx}/{args.repeats}] return_code={return_code} elapsed={elapsed}s", flush=True)
        if summary_path:
            print(f"[{run_idx}/{args.repeats}] summary={summary_path}", flush=True)
        if return_code != 0 and timed_out:
            print(
                f"[{run_idx}/{args.repeats}] timed out after {args.per_run_timeout}s",
                file=sys.stderr,
            )

    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_path = Path.cwd() / f"batch_repeat_summary_{stamp}.json"
    payload = {
        "created_at": stamp,
        "batch_file": batch_file,
        "repeats": args.repeats,
        "runs": results,
    }
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    successful = sum(1 for r in results if r["success"])
    print(f"Finished {successful}/{args.repeats} successful batch executions.")
    print(f"Aggregate summary: {out_path}")

    return 0 if successful == args.repeats else 1


if __name__ == "__main__":
    raise SystemExit(main())
