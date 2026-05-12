import os, time, shutil, re, json
from os.path import join, exists, normpath, dirname
from .prepost_extractor import extract_pre_post_from_key
from .readVariablesFromCorcModel import read_vars_from_corc_model
from .keyRunner import run_key
from .llm_synthesizer import synthesize_java_update
from .postprocess import write_timefile

TIME_POINTS = ["start","setup","extract","read_vars","prep_prompt","start_synth","end_synth","splice","verify","done"]

_SANITIZE_REPLACEMENTS = [
    # Only remove bootclasspath lines by default. We preserve \javaSource and \classpath so KeY
    # can resolve project classes and helper types.
    (r'(?mi)^\\s*\\bootclasspath\b.*\\n', ''),
    # Drop embedded proof replays from exported .key examples.
    # We want proving behavior to depend only on the generated code and current auto strategy.
    (r'(?s)\n?\\proof\s*\{.*\}\s*$', '\n'),
]

def _sanitize_key_file(path: str, replacement_java_src: str | None = None) -> None:
    with open(path, "r", encoding="utf-8") as f:
        txt = f.read()
    for pat, rep in _SANITIZE_REPLACEMENTS:
        txt = re.sub(pat, rep, txt)
    # If requested, override \javaSource for this run (temp key only).
    if replacement_java_src:
        normalized = replacement_java_src.replace("\\", "/")
        txt = re.sub(r'(?mi)^\s*\\javaSource\s+"[^"]+"\s*;?\s*\n?', '', txt)
        txt = f'\\javaSource "{normalized}";\n' + txt
        print(f">>> Using overridden \\\\javaSource for temp key: {normalized}")
    else:
        # Remove stale \javaSource / \classpath entries that point to missing locations.
        # This keeps KeY from failing during load due to old workstation-specific paths.
        lines = txt.splitlines(keepends=True)
        cleaned_lines = []
        java_source_re = re.compile(r'(?mi)^\s*\\javaSource\s+"([^"]+)"\s*;?\s*$')
        classpath_re = re.compile(r'(?mi)^\s*\\classpath\s+"([^"]+)"\s*;?\s*$')
        for line in lines:
            m_js = java_source_re.match(line.strip())
            if m_js:
                p = m_js.group(1)
                if not os.path.exists(p):
                    print(f">>> Removing missing \\\\javaSource from temp key: {p}")
                    continue
            m_cp = classpath_re.match(line.strip())
            if m_cp:
                p = m_cp.group(1)
                if not os.path.exists(p):
                    print(f">>> Removing missing \\\\classpath from temp key: {p}")
                    continue
            cleaned_lines.append(line)
        txt = "".join(cleaned_lines)
    with open(path, "w", encoding="utf-8") as f:
        f.write(txt)

def _setup_temp(
    statement_path: str,
    temp_folder: str,
    statement_file: str,
    java_source_override: str | None = None,
) -> str:
    os.makedirs(temp_folder, exist_ok=True)
    dst_key = join(temp_folder, statement_file + ".key")
    shutil.copyfile(statement_path, dst_key)
    # try copying helper.key from source dir
    helper_src = join(dirname(statement_path), "helper.key")
    if exists(helper_src):
        shutil.copyfile(helper_src, join(temp_folder, "helper.key"))
    _sanitize_key_file(dst_key, replacement_java_src=java_source_override)
    _warn_if_java_sources_missing(dst_key)
    return dst_key


def _warn_if_java_sources_missing(key_path: str) -> None:
    r"""Print a helpful message if any \javaSource or \classpath paths in the key do not exist.
    This helps diagnose KeY 'Could not find' errors due to missing runtime sources.
    """
    import re
    java_source_re = re.compile(r'(?mi)^\\javaSource\s+"([^"]+)";?')
    classpath_re = re.compile(r'(?mi)^\\classpath\s+"([^"]+)";?')
    try:
        with open(key_path, 'r', encoding='utf-8') as f:
            for i, line in enumerate(f):
                if i > 50:
                    break
                m = java_source_re.search(line)
                if m:
                    path = m.group(1)
                    if not os.path.exists(path):
                        print(f"!!! Warning: \\javaSource path not found: {path}")
                m2 = classpath_re.search(line)
                if m2:
                    path = m2.group(1)
                    if not os.path.exists(path):
                        print(f"!!! Warning: \\classpath path not found: {path}")
    except Exception:
        pass

def _splice_llm_code(original_key_path: str, output_key_path: str, llm_code: str) -> None:
    with open(original_key_path, "r", encoding="utf-8") as f:
        src = f.read()

    # sanitize llm_code: remove outer braces and ensure it ends with a semicolon
    code = llm_code.strip()
    if code.startswith('{') and code.endswith('}'):
        code = code[1:-1].strip()
    # if last non-space character is not ';', add one
    if code and not code.rstrip().endswith(';'):
        code = code + ';'

    # Preferred: explicit marker
    if "//@SYNTHESIS_HOLE" in src:
        patched = src.replace("//@SYNTHESIS_HOLE", code)
    else:
        # Fallback A: replace first inline modality body \<{ ... }\>.
        # This supports classic KeY files that encode the program directly in \problem.
        modality_re = re.compile(r'(?s)\\<\s*\{.*?\}\s*\\>')
        m_mod = modality_re.search(src)
        if m_mod:
            patched = src[:m_mod.start()] + f"\\<{{{code}}}\\>" + src[m_mod.end():]
        else:
            # Fallback B: insert before the last '}' inside \program { ... }
            prog_re = re.compile(r'(?s)\\program\s*\{\s*(\{.*?\})\s*\}\s*\\endprogram')
            m = prog_re.search(src)
            if not m:
                raise RuntimeError(
                    "Could not locate //@SYNTHESIS_HOLE, inline modality \\\\<{...}\\\\>, "
                    "or \\program { ... } block in .key"
                )

            java_block = m.group(1)
            # insert before the final '}' of that Java block
            idx = java_block.rfind('}')
            if idx == -1:
                raise RuntimeError("Malformed program block: missing closing '}'")

            java_block_patched = java_block[:idx].rstrip() + "\n" + code + "\n" + java_block[idx:]
            patched = src[:m.start(1)] + java_block_patched + src[m.end(1):]

    with open(output_key_path, "w", encoding="utf-8") as f:
        f.write(patched)


# removed: _insert_java_source_after_invariant was removed to avoid injecting \javaSource causing Helper.java compilation issues


def _normalize_llm_java_block(llm_code: str) -> str:
    """Normalize synthesized Java for emptiness checks."""
    code = (llm_code or "").strip()
    if code.startswith("{") and code.endswith("}"):
        code = code[1:-1].strip()
    return code


def _rewrite_this_to_self(code: str) -> tuple[str, int]:
    """
    Rewrite current-object member access from `this.` (or `this   .`) to `self.`
    before handing code to KeY.
    """
    rewritten, count = re.subn(r"\bthis\s*\.", "self.", code or "")
    return rewritten, count



def _parse_is_loop_update_from_key(path: str) -> bool | None:
    """Parse the top-of-file comment `//isLoopUpdate:{true|false};` and return True/False if present, else None.
    Case-insensitive. Only the first occurrence is considered.
    """
    import re
    pat = re.compile(r'(?mi)//\s*isLoopUpdate\s*:\s*\{\s*(true|false)\s*\}\s*;')
    try:
        with open(path, "r", encoding="utf-8") as f:
            # Only read the first 50 lines to be fast
            for _ in range(50):
                line = f.readline()
                if not line:
                    break
                m = pat.search(line)
                if m:
                    return m.group(1).lower() == 'true'
    except Exception:
        return None
    return None


def _coerce_to_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in ("true", "1", "yes", "y")


def _parse_modifiable_list_from_key(path: str) -> list[str]:
    """Parse top comment `//mutable:{a,b,c}` and return listed variable names."""
    pat = re.compile(r"(?mi)//\s*mutable\s*:\s*\{([^}]*)\}")
    try:
        with open(path, "r", encoding="utf-8") as f:
            txt = f.read()
        m = pat.search(txt)
        if not m:
            return []
        return [x.strip() for x in m.group(1).split(",") if x.strip()]
    except Exception:
        return []


def execute_llm_pipeline(info: dict) -> bool:
    info["proof_status"] = "UNPROVEN"
    info["proof_reason"] = "verification_not_run"
    info["timestamps"] = [time.time()]

    # derive working folder near the original .key
    statement_path = normpath(info["statement_path"])
    statement_dir  = dirname(statement_path)
    temp_folder    = normpath(join(statement_dir, f"temp_{info['statement_file']}_{info['temp_number']}"))
    # expose temp folder for downstream tooling / results
    info["temp_folder"] = temp_folder

    # copy & sanitize
    temp_key = _setup_temp(
        statement_path,
        temp_folder,
        info["statement_file"],
        java_source_override=info.get("java_source"),
    )
    info["timestamps"].append(time.time())

    # Prefer CLI flag; otherwise try to read `//isLoopUpdate:{true|false};` from the temp key
    cli_flag_true = _coerce_to_bool(info.get("isLoopUpdate", False))
    if not cli_flag_true:
        parsed = _parse_is_loop_update_from_key(temp_key)
        if parsed is not None:
            info["isLoopUpdate"] = parsed
            print(f">>> isLoopUpdate from key comment: {parsed}")

    # extract PRE/POST from the original .key (or from the sanitized copy)
    pre_text, post_text = extract_pre_post_from_key(temp_key)
    info["timestamps"].append(time.time())

    # attach extracted texts for later reporting
    info["pre_text"] = pre_text
    info["post_text"] = post_text

    # read variables from the given cbcmodel
    if not exists(info["cbcmodel_path"]):
        raise FileNotFoundError(f"cbcmodel not found:\n  {info['cbcmodel_path']}")
    cbc_id = info.get("cbc_id")
    if cbc_id:
        variables = read_vars_from_corc_model(info["cbcmodel_path"], cbc_id)
    else:
        modifiables_from_key = _parse_modifiable_list_from_key(temp_key)
        print(
            f">>> No cbc_id provided; using //mutable list from key "
            f"(count={len(modifiables_from_key)})"
        )
        variables = read_vars_from_corc_model(
            info["cbcmodel_path"],
            node_id_to_find=None,
            modifiables_override=modifiables_from_key,
        )
    info["timestamps"].append(time.time())

    # include variables in the info dict for reporting
    info["variables"] = variables

    # LLM synthesis
    info["timestamps"].append(time.time())
    run_meta = {}
    java_codeblock = synthesize_java_update(
        variables=variables,
        pre_condition_text=pre_text,
        post_condition_text=post_text,
        is_loop_update=info.get("isLoopUpdate", False),
        model=info.get("model"),
        example_dirs=info.get("example_dirs"),
        context_files=info.get("context_files"),
        include_default_helper=not _coerce_to_bool(info.get("no_default_helper", False)),
        provider=info.get("provider"),
        run_meta=run_meta,
    )
    info["timestamps"].append(time.time())
    java_codeblock, replaced_this_count = _rewrite_this_to_self(java_codeblock)
    if replaced_this_count:
        print(f">>> Rewrote {replaced_this_count} occurrence(s): this. -> self.")
    if not _normalize_llm_java_block(java_codeblock):
        print(">>> Rejecting candidate: empty Java synthesis output.")
        info["proof_status"] = "UNPROVEN"
        info["proof_reason"] = "llm_empty_java"
        return False

    # save LLM input/output and synthesis timing into info for downstream consumers
    info["llm_input"] = {
        "variables": variables,
        "pre_condition_text": pre_text,
        "post_condition_text": post_text,
        "is_loop_update": info.get("isLoopUpdate", False),
    }
    info["llm_output"] = java_codeblock
    info["llm_provider_used"] = run_meta.get("used_provider")
    info["llm_model_used"] = run_meta.get("used_model")
    # estimate synth time from the two most recent timestamps (start/end synth)
    try:
        synth_end = info["timestamps"][-1]
        synth_start = info["timestamps"][-2]
        info["synthesis_seconds"] = float(synth_end - synth_start)
    except Exception:
        info["synthesis_seconds"] = None

    # Persist full LLM conversation log (prompt + attempts + raw outputs) for this run.
    llm_log_path = join(temp_folder, "llm_conversation_log.json")
    try:
        with open(llm_log_path, "w", encoding="utf-8") as f:
            json.dump(run_meta, f, ensure_ascii=False, indent=2)
        info["llm_log_path"] = llm_log_path
        print(f">>> Saved LLM conversation log: {llm_log_path}")
    except Exception as e:
        print(f"!!! Could not save LLM conversation log: {e}")

    # persist snippet
    with open(join(temp_folder, "javaCode.txt"), "w", encoding="utf-8") as f:
        f.write(java_codeblock)

    # splice code into a verification .key and run KeY once
    verify_key = join(temp_folder, info["statement_file"] + "_withLLM.key")
    _splice_llm_code(temp_key, verify_key, java_codeblock)
    # NOTE: we no longer inject a \javaSource line here to avoid KeY trying to compile
    # Helper.java in isolation; the pipeline continues to copy helper.key into the temp folder.
    info["timestamps"].append(time.time())

    # Resolve KeY jar BEFORE calling run_key
    key_file = normpath(join(dirname(__file__), "..", "pythonScripts", "key-2.13.0-exe.jar"))
    if not exists(key_file):
        alt = normpath(join(info.get("src_dir", ""), "pythonScripts", "key-2.13.0-exe.jar"))
        if exists(alt):
            key_file = alt
        else:
            raise FileNotFoundError(f"KeY jar not found at:\n  {key_file}\n  {alt}")

    # Run KeY (headless)
    # Prove from .key only (GUI-like auto run). We avoid --openGoalsSmtPath here
    # because it can alter execution behavior; use it only for explicit diagnostics.
    key_result = run_key(key_file, verify_key, temp_folder, export_open_goals_smt=False)
    info["timestamps"].append(time.time())

    # record timing file and return truthy only on success
    with open(join(temp_folder, "times.txt"), "w", encoding="utf-8") as f:
        write_timefile(
            f.name,
            TIME_POINTS,
            info["timestamps"],
            metadata={
                "provider": info.get("llm_provider_used"),
                "model": info.get("llm_model_used"),
            },
        )

    rc = key_result.get("returncode")
    open_goals = key_result.get("open_goals")
    info["key_returncode"] = rc
    info["key_open_goals"] = open_goals
    info["key_open_goals_from_output"] = key_result.get("open_goals_from_output")
    info["key_open_goals_from_smt"] = key_result.get("open_goals_from_smt")

    if rc != 0:
        info["proof_status"] = "UNPROVEN"
        info["proof_reason"] = f"key_nonzero_returncode:{rc}"
        return False
    # Proof is only accepted when KeY reports zero open goals.
    if open_goals is None:
        print(">>> Rejecting candidate: could not determine number of open goals.")
        info["proof_status"] = "UNPROVEN"
        info["proof_reason"] = "key_open_goals_unavailable"
        return False
    if open_goals == 0:
        info["proof_status"] = "PROVEN"
        info["proof_reason"] = "key_closed_proof"
        return True

    print(f">>> Rejecting candidate: proof not closed (open goals = {open_goals}).")
    info["proof_status"] = "UNPROVEN"
    info["proof_reason"] = f"key_open_goals:{open_goals}"
    return False
