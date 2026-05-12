# keyRunner.py
import subprocess, os, re, glob
import shutil

def _find_java_executable():
    # 1) explicit env var JAVA
    java_env = os.getenv("JAVA")
    if java_env and os.path.isfile(java_env):
        return java_env
    # 2) JAVA_HOME -> bin\java.exe
    java_home = os.getenv("JAVA_HOME")
    if java_home:
        candidate = os.path.join(java_home, "bin", "java.exe")
        if os.path.isfile(candidate):
            return candidate
    # 3) on PATH
    which = shutil.which("java")
    if which and os.path.isfile(which):
        return which
    # 4) last-resort: keep original hardcoded path if present
    fallback = r"C:\Program Files\Eclipse Adoptium\jdk-17.0.11.9-hotspot\bin\java.exe"
    if os.path.isfile(fallback):
        return fallback
    return None

# Resolve once
JAVA = _find_java_executable()

def _parse_open_goals(output_text: str):
    """Extract open-goal counts from KeY output and return the last seen value."""
    matches = re.findall(
        r"(?:Number of open goals(?:\s+after loading)?|Number of goals remaining open)\s*:\s*(\d+)",
        output_text,
        flags=re.IGNORECASE,
    )
    return int(matches[-1]) if matches else None


def _is_proved_signal(line: str) -> bool:
    l = line.lower()
    if "consoleuserinterfacecontrol" not in l:
        return False
    if "not proved" in l:
        return False
    if "number of goals remaining open: 0" in l:
        return True
    return bool(re.search(r"\bproved\b", l))


def _parse_remaining_open_goals_line(line: str):
    m = re.search(r"Number of goals remaining open\s*:\s*(\d+)", line, flags=re.IGNORECASE)
    if not m:
        return None
    return int(m.group(1))


def _clear_old_goal_smt_files(output_folder: str) -> None:
    pattern = os.path.join(output_folder, "*_goal_*.smt2")
    for path in glob.glob(pattern):
        try:
            os.remove(path)
        except OSError:
            # Ignore cleanup failures; parsing can still fall back to stdout.
            pass


def _count_goal_smt_files(output_folder: str):
    pattern = os.path.join(output_folder, "*_goal_*.smt2")
    return len(glob.glob(pattern))


def _cleanup_numbered_auto_proofs(output_folder: str, input_file: str) -> None:
    stem = os.path.splitext(os.path.basename(input_file))[0]
    pattern = os.path.join(output_folder, f"{stem}.auto.*.proof")
    for path in glob.glob(pattern):
        try:
            os.remove(path)
        except OSError:
            pass


def _terminate_process_tree(proc: subprocess.Popen) -> None:
    """Best-effort termination of KeY including child GUI processes on Windows."""
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
    except OSError:
        pass
    try:
        proc.wait(timeout=3)
        return
    except subprocess.TimeoutExpired:
        pass

    if os.name == "nt":
        # Ensure child processes (GUI handover) are also terminated.
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        except Exception:
            pass

    try:
        proc.kill()
        proc.wait(timeout=2)
    except Exception:
        pass


def _kill_orphan_key_processes_for_run(run_marker: str) -> None:
    """
    Windows-only: kill detached Java/KeY processes whose command line contains
    this run's unique marker path (temp folder / key_user_home / input key path).
    """
    if os.name != "nt" or not run_marker:
        return
    marker = run_marker.replace("'", "''").lower()
    ps_script = (
        f"$m='{marker}'; "
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.CommandLine -and $_.CommandLine.ToLower().Contains($m) } | "
        "ForEach-Object { try { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } catch {} }"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except Exception:
        pass


def run_key(key_file, input_file, output_folder, export_open_goals_smt: bool = False):
    # Preflight checks (helpful error messages)
    if not os.path.isfile(JAVA):
        raise FileNotFoundError(f"java.exe not found:\n  {JAVA}")
    if not os.path.isfile(key_file):
        raise FileNotFoundError(f"KeY jar not found:\n  {key_file}")
    if not os.path.isdir(output_folder):
        os.makedirs(output_folder, exist_ok=True)
    key_user_home = os.path.join(output_folder, ".key_user_home")
    os.makedirs(os.path.join(key_user_home, ".key"), exist_ok=True)
    _cleanup_numbered_auto_proofs(output_folder, input_file)
    if export_open_goals_smt:
        _clear_old_goal_smt_files(output_folder)

    java_command = [
        JAVA,
        f"-Duser.home={key_user_home}",
        "-jar",
        key_file,
        "--auto",
    ]
    if export_open_goals_smt:
        java_command.extend(["--openGoalsSmtPath", output_folder])
    java_command.append(input_file)

    print(" ".join(java_command))
    try:
        popen_kwargs = {
            "text": True,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "bufsize": 1,
            # Keep KeY-generated side files (e.g., key.csv) inside the run folder.
            "cwd": output_folder,
        }
        if os.name == "nt":
            # Hide any transient Java/KeY windows on Windows.
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0
            popen_kwargs["startupinfo"] = startupinfo

        # Stream output so we can stop after "Proved" before KeY switches to GUI mode.
        proc = subprocess.Popen(java_command, **popen_kwargs)
        lines = []
        proved_detected = False
        final_open_goals_from_stream = None
        assert proc.stdout is not None
        for line in proc.stdout:
            print(line, end="")
            lines.append(line)
            parsed_remaining = _parse_remaining_open_goals_line(line)
            if parsed_remaining is not None:
                final_open_goals_from_stream = parsed_remaining
                if parsed_remaining == 0:
                    proved_detected = True
                # Auto strategy completed; stop before GUI handover.
                _terminate_process_tree(proc)
                _kill_orphan_key_processes_for_run(key_user_home)
                break
            if _is_proved_signal(line):
                proved_detected = True
                # KeY may continue by opening interactive GUI after proving.
                # Stop it here once we have a successful proof signal.
                _terminate_process_tree(proc)
                _kill_orphan_key_processes_for_run(key_user_home)
                break

        # Ensure process exits.
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _terminate_process_tree(proc)
            _kill_orphan_key_processes_for_run(key_user_home)

        all_output = "".join(lines)
        open_goals_from_output = _parse_open_goals(all_output)
        if final_open_goals_from_stream is not None:
            open_goals_from_output = final_open_goals_from_stream
        if proved_detected and open_goals_from_output not in (None, 0):
            # We intentionally stop once KeY reports success; normalize to closed proof.
            open_goals_from_output = 0
        open_goals_from_smt = _count_goal_smt_files(output_folder) if export_open_goals_smt else None
        open_goals = open_goals_from_smt if open_goals_from_smt is not None else open_goals_from_output

        if open_goals_from_smt is not None:
            print(f">>> Parsed KeY open goals from SMT files: {open_goals_from_smt}")
        if open_goals_from_output is not None:
            print(f">>> Parsed KeY open goals from output: {open_goals_from_output}")
        if open_goals_from_smt is not None and open_goals_from_output is not None and open_goals_from_smt != open_goals_from_output:
            print(">>> Warning: KeY output/open-goal SMT count mismatch; using SMT file count.")
        if proved_detected:
            print(">>> KeY proof finished; terminated process before GUI handover.")
        # Final cleanup in case KeY detached another process late.
        _kill_orphan_key_processes_for_run(key_user_home)
        _cleanup_numbered_auto_proofs(output_folder, input_file)
        if open_goals is None:
            print(">>> Could not parse KeY open goals from output or SMT files.")

        rc = 0 if (proved_detected or final_open_goals_from_stream is not None) else int(proc.returncode or 0)
        return {
            "returncode": rc,
            "open_goals": open_goals,
            "open_goals_from_output": open_goals_from_output,
            "open_goals_from_smt": open_goals_from_smt,
            "stdout": all_output,
            "stderr": "",
        }
    except Exception as e:
        print(f"KeY failed: {e}")
        return {
            "returncode": 1,
            "open_goals": None,
            "open_goals_from_output": None,
            "open_goals_from_smt": None,
            "stdout": "",
            "stderr": str(e),
        }
