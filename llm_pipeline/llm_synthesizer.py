# llm_pipeline/llm_synthesizer.py
import os, json, re, time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from openai import OpenAI
import httpx
try:
    from anthropic import Anthropic
except Exception:
    Anthropic = None


# Always load .env from project root (â€¦/SynthAI/.env or your repo root)
load_dotenv(dotenv_path=Path(__file__).resolve().parents[1] / ".env")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
ANTHROPIC_BASE_URL = (os.getenv("ANTHROPIC_BASE_URL") or "").strip() or None
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
XAI_API_KEY = os.getenv("XAI_API_KEY") or os.getenv("GROK_API_KEY")
if not OPENAI_API_KEY and not ANTHROPIC_API_KEY and not GEMINI_API_KEY and not XAI_API_KEY:
    raise RuntimeError(
        "Set at least one key in .env: OPENAI_API_KEY, ANTHROPIC_API_KEY, GEMINI_API_KEY, XAI_API_KEY"
    )

@dataclass(frozen=True)
class RuntimeConfig:
    timeout_seconds: float = 60.0
    client_retries: int = 1
    llm_call_attempts: int = 6
    backoff_base_seconds: float = float(os.getenv("LLM_BACKOFF_BASE_SECONDS", "3"))
    backoff_max_seconds: float = float(os.getenv("LLM_BACKOFF_MAX_SECONDS", "90"))
    max_examples: int = 3
    example_dirs_env: str = os.getenv("LLM_EXAMPLE_DIRS", "")
    context_files_env: str = os.getenv("LLM_CONTEXT_FILES", "")
    helper_java_path: str = os.getenv(
        "HELPER_JAVA_PATH",
        str(Path(__file__).resolve().parents[1] / "evalData_noPredicates" / "Helper.java"),
    )


CFG = RuntimeConfig()

_openai_client = None
_anthropic_client = None
_gemini_client = None
_xai_client = None


def _get_openai_client():
    global _openai_client
    if _openai_client is None:
        if not OPENAI_API_KEY:
            raise RuntimeError("OPENAI_API_KEY is missing, but provider=openai was selected.")
        _openai_client = OpenAI(
            api_key=OPENAI_API_KEY,
            timeout=CFG.timeout_seconds,
            max_retries=CFG.client_retries,
        )
    return _openai_client


def _get_anthropic_client():
    global _anthropic_client
    if _anthropic_client is None:
        if Anthropic is None:
            raise RuntimeError("Anthropic SDK not installed. Run: pip install anthropic")
        if not ANTHROPIC_API_KEY:
            raise RuntimeError("ANTHROPIC_API_KEY is missing, but provider=anthropic was selected.")
        kwargs: dict[str, Any] = {
            "api_key": ANTHROPIC_API_KEY,
            "timeout": CFG.timeout_seconds,
            "max_retries": CFG.client_retries,
        }
        if ANTHROPIC_BASE_URL:
            kwargs["base_url"] = ANTHROPIC_BASE_URL
            print(f">>> Using ANTHROPIC_BASE_URL={ANTHROPIC_BASE_URL}")
        _anthropic_client = Anthropic(**kwargs)
    return _anthropic_client


def _get_gemini_client():
    global _gemini_client
    if _gemini_client is None:
        if not GEMINI_API_KEY:
            raise RuntimeError("GEMINI_API_KEY is missing, but provider=gemini was selected.")
        _gemini_client = OpenAI(
            api_key=GEMINI_API_KEY,
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            timeout=CFG.timeout_seconds,
            max_retries=CFG.client_retries,
        )
    return _gemini_client


def _get_xai_client():
    global _xai_client
    if _xai_client is None:
        if not XAI_API_KEY:
            raise RuntimeError("XAI_API_KEY (or GROK_API_KEY) is missing, but provider=grok was selected.")
        _xai_client = OpenAI(
            api_key=XAI_API_KEY,
            base_url="https://api.x.ai/v1",
            timeout=CFG.timeout_seconds,
            max_retries=CFG.client_retries,
        )
    return _xai_client


def _load_helper_java_source() -> str:
    """
    Load the contents of Helper.java so the model can see the helper methods.
    If the file cannot be read, return an empty string and log a warning.
    """
    if not CFG.helper_java_path:
        print("!!! HELPER_JAVA_PATH not set; no Helper.java will be provided to the LLM.")
        return ""

    path = Path(CFG.helper_java_path)
    try:
        text = path.read_text(encoding="utf-8")
        # Optionally, you could truncate if this ever becomes very large.
        print(f">>> Loaded Helper.java from {path} (chars={len(text)})")
        return text
    except Exception as e:
        print(f"!!! Could not read Helper.java at {path}: {e}")
        return ""


# Cache so we do not re-read on every call
_HELPER_JAVA_SOURCE = _load_helper_java_source()



SYSTEM = """
You are a small-step synthesis assistant for Java updates in CbC/KeY workflows. 
Your task is to generate the minimal but logically sufficient Java statement block 
that transforms any state satisfying the PRE-condition into one satisfying the POST-condition.

Input format (JSON): { "variables": [{"name": str, "modifiable": bool, "type": str}, ...], "pre_text": str, "post_text": str, "is_loop_update": bool }

Rules:
- Modify only variables flagged "modifiable".
- Never modify or write to non-modifiable variables.
- Accessing members of the current object syntactically correctly.
- Prefer straight-line (loop-free) code unless "is_loop_update" is true.
- Only emit assignment statements and method-call statements on declared variables.
- Do not emit return statements. If available, use variable 'ret' for assigning return values.
- Do not emit control flow or branching constructs (`if`, `else`, `switch`, `for`, `while`, `do`, `try`, ternary `?:`, or extra block braces).
- Use only declared variables and their types. No new variables.
- You may read from non-modifiable arrays or objects to use their values in assignments.
- If a swap or movement between array partitions is required by the pre/post difference 
  (e.g., element classification boundaries shift or an element crosses between partitions), 
  you must perform the appropriate value swap using a temporary modifiable variable if available.
- Ensure array accesses remain within bounds implied by PRE.
- Always ensure that the variant variable strictly decreases when present.
- Produce all statements necessary to make POST true â€” not just the minimal syntactic change, 
  but the minimal *semantic* change that preserves all invariants and updates all affected variables.
- Use Java boolean literals `true` and `false` (lowercase), never `TRUE`/`FALSE`.
- You may call helper methods from provided context files (e.g., Helper.someMethod(...)),
  but you must not modify those files; treat them as already correctly implemented.
- Always output EXACTLY this JSON format: {"java": "<Java statements separated by semicolons>"}

The user message will contain:
1. A single JSON object with the synthesis task (variables, PRE, POST, is_loop_update).
2. After that JSON, one or more context source files in comment-style blocks.
"""

# remove low-value boilerplate from PRE/POST to shrink tokens/latency
NOISE_PATTERNS = [
    r'\bwellFormed\s*\(\s*heap\s*\)',
    r'\b[A-Za-z0-9_]+\.<created>\s*=\s*TRUE',
    r'\bheapAtPre\s*:=\s*heap',
    r'\s{2,}',  # collapse long spaces
]

def shrink_spec(text: str, limit: int = 6000) -> str:
    s = text
    for pat in NOISE_PATTERNS:
        s = re.sub(pat, ' ', s)
    # normalize whitespace and trim
    s = re.sub(r'\s+', ' ', s).strip()
    return s[:limit]

def _parse_java_from_response(content: str) -> str:
    """
    We ask for JSON like: {"java": "<code>"}.
    If the model returns code fences or plain text, do a best-effort extract.
    """
    # Try JSON first
    try:
        data = json.loads(content)
        if isinstance(data, dict) and "java" in data:
            # Important: if "java" exists but is empty, return empty string here so
            # caller can reject it; do NOT fall through and return raw JSON text.
            java = str(data.get("java") or "").strip()
            return java
    except Exception:
        pass

    # Try extracting a JSON object from surrounding prose and parse it.
    # Some models prepend/append text around {"java": "..."}.
    try:
        start = content.find("{")
        end = content.rfind("}")
        if start != -1 and end != -1 and end > start:
            snippet = content[start : end + 1]
            data = json.loads(snippet)
            if isinstance(data, dict) and "java" in data:
                return str(data.get("java") or "").strip()
    except Exception:
        pass

    # Try fenced blocks like ```java ... ``` or ```json ... ``` and strip the language tag.
    m = re.search(r"```[^\n`]*\n(.*?)```", content, flags=re.S)
    if m:
        fenced = m.group(1).strip()
        # If fenced content is JSON, extract "java" from it.
        try:
            data = json.loads(fenced)
            java = (data.get("java") or "").strip()
            if java:
                return java
        except Exception:
            pass
        return fenced

    # Last structured fallback: regex out "java": "..." from text and decode escapes.
    m_java = re.search(r'"java"\s*:\s*"((?:\\.|[^"\\])*)"', content, flags=re.S)
    if m_java:
        raw = m_java.group(1)
        try:
            return json.loads(f'"{raw}"').strip()
        except Exception:
            return raw.strip()

    # Fallback: return content as-is (caller may validate)
    return content.strip()


def _split_dirs(raw: str | list[str] | None) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [d for d in raw if d]
    return [d.strip() for d in str(raw).split(os.pathsep) if d.strip()]


def _normalize_example(obj: dict[str, Any]) -> dict[str, Any] | None:
    pre = obj.get("pre_text")
    post = obj.get("post_text")
    java = obj.get("java")
    if not isinstance(pre, str) or not isinstance(post, str) or not isinstance(java, str):
        return None
    return {
        "pre_text": pre,
        "post_text": post,
        "java": java,
        "is_loop_update": bool(obj.get("is_loop_update", False)),
    }


def _read_examples_from_file(path: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        if path.suffix.lower() == ".jsonl":
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                entry = _normalize_example(json.loads(line))
                if entry:
                    out.append(entry)
            return out

        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    entry = _normalize_example(item)
                    if entry:
                        out.append(entry)
        elif isinstance(data, dict):
            if isinstance(data.get("examples"), list):
                for item in data["examples"]:
                    if isinstance(item, dict):
                        entry = _normalize_example(item)
                        if entry:
                            out.append(entry)
            else:
                entry = _normalize_example(data)
                if entry:
                    out.append(entry)
    except Exception as e:
        print(f"!!! Could not read examples from {path}: {e}")
    return out


def _token_set(text: str) -> set[str]:
    return set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text.lower()))


def _pick_examples(
    all_examples: list[dict[str, Any]],
    pre_text: str,
    post_text: str,
    is_loop_update: bool,
    max_examples: int,
) -> list[dict[str, Any]]:
    if not all_examples or max_examples <= 0:
        return []
    target_tokens = _token_set(pre_text + " " + post_text)

    scored: list[tuple[tuple[int, int], dict[str, Any]]] = []
    for ex in all_examples:
        ex_tokens = _token_set(ex["pre_text"] + " " + ex["post_text"])
        overlap = len(target_tokens & ex_tokens)
        loop_match = 1 if bool(ex.get("is_loop_update", False)) == bool(is_loop_update) else 0
        scored.append(((loop_match, overlap), ex))

    scored.sort(key=lambda t: t[0], reverse=True)
    return [ex for _, ex in scored[:max_examples]]


def _load_examples(example_dirs: str | list[str] | None = None) -> list[dict[str, Any]]:
    dirs = _split_dirs(example_dirs) if example_dirs is not None else _split_dirs(CFG.example_dirs_env)
    if not dirs:
        return []

    examples: list[dict[str, Any]] = []
    for raw_dir in dirs:
        d = Path(raw_dir)
        if not d.is_dir():
            print(f"!!! Example directory not found: {d}")
            continue
        files = sorted(list(d.glob("*.json")) + list(d.glob("*.jsonl")))
        for f in files:
            examples.extend(_read_examples_from_file(f))

    print(f">>> Loaded {len(examples)} candidate examples from {len(dirs)} directories")
    return examples


def _build_user_content(
    payload_text: str,
    context_sources: list[tuple[str, str]],
    selected_examples: list[dict[str, Any]],
) -> str:
    blocks = [payload_text]
    if selected_examples:
        ex_block = {"examples": selected_examples}
        blocks.append(
            "/*\n"
            + "==================== Retrieved Examples ====================\n"
            + json.dumps(ex_block, ensure_ascii=False)
            + "\n============================================================\n"
            + "*/\n"
        )
    for label, src in context_sources:
        if not src:
            continue
        blocks.append(
            "/*\n"
            + f"==================== {label} (available context source) ====================\n"
            + src
            + "\n===============================================================================\n"
            + "*/\n"
        )
    return "\n\n".join(blocks)


def _collect_context_sources(
    context_files: str | list[str] | None = None,
    include_default_helper: bool = True,
) -> list[tuple[str, str]]:
    sources: list[tuple[str, str]] = []
    if include_default_helper and _HELPER_JAVA_SOURCE:
        sources.append(("Helper.java", _HELPER_JAVA_SOURCE))

    paths = _split_dirs(context_files) if context_files is not None else _split_dirs(CFG.context_files_env)
    for raw in paths:
        p = Path(raw)
        try:
            txt = p.read_text(encoding="utf-8")
            sources.append((p.name, txt))
            print(f">>> Loaded context file from {p} (chars={len(txt)})")
        except Exception as e:
            print(f"!!! Could not read context file at {p}: {e}")
    return sources


def _normalize_provider(requested_provider: str | None) -> str:
    p = (requested_provider or "").strip().lower()
    if p == "xai":
        p = "grok"
    if p not in ("openai", "anthropic", "gemini", "grok"):
        raise ValueError("Provider must be one of: openai, anthropic, gemini, grok, xai.")
    return p


def _is_network_error(err: Exception) -> bool:
    text = str(err).lower()
    if isinstance(
        err,
        (
            httpx.TimeoutException,
            httpx.ReadError,
            httpx.ConnectError,
            httpx.NetworkError,
            httpx.RemoteProtocolError,
        ),
    ):
        return True
    return (
        "connection error" in text
        or "connection reset" in text
        or "timed out" in text
        or "timeout" in text
        or "econnreset" in text
        or "network is unreachable" in text
        or "temporary failure in name resolution" in text
    )


def _resolve_provider_and_model(
    requested_model: str | None,
    requested_provider: str | None,
) -> tuple[str, str]:
    model_id = (requested_model or "").strip()
    if not model_id:
        raise ValueError("Model is required for synthesis.")
    if "--" in model_id or any(ch.isspace() for ch in model_id):
        raise ValueError(f"Invalid model value '{requested_model}'. Expected a plain model id.")
    return model_id, _normalize_provider(requested_provider)


def _is_insufficient_quota_error(err: Exception) -> bool:
    text = str(err).lower()
    return "insufficient_quota" in text or "exceeded your current quota" in text


def _is_invalid_api_key_error(err: Exception) -> bool:
    text = str(err).lower()
    return (
        "api_key_invalid" in text
        or "api key not found" in text
        or "invalid api key" in text
        or "incorrect api key" in text
    )


def _is_non_chat_model_error(err: Exception) -> bool:
    text = str(err).lower()
    return (
        "not a chat model" in text
        and "chat/completions" in text
    )


def _is_overloaded_error(err: Exception) -> bool:
    text = str(err).lower()
    return (
        "overloaded_error" in text
        or "error code: 529" in text
        or "status code: 529" in text
        or "error code: 429" in text
        or "status code: 429" in text
        or "rate limit" in text
        or "too many requests" in text
        or "concurrency limit" in text
        or " too many requests " in f" {text} "
    )

def synthesize_java_update(
    variables,
    pre_condition_text,
    post_condition_text,
    is_loop_update=False,
    model: str | None = None,
    example_dirs: str | list[str] | None = None,
    context_files: str | list[str] | None = None,
    include_default_helper: bool = True,
    provider: str | None = None,
    run_meta: dict | None = None,
) -> str:
    """
    variables: list[(name, modifiable: bool, type)]
    pre_condition_text / post_condition_text: KeY/Java-style logic strings
    is_loop_update: bool (we pass it through so the model may choose a loop-friendly update)

    This version additionally provides the contents of Helper.java to the LLM so that
    the synthesized Java update is allowed to call methods defined there (e.g., Helper.foo()).
    """
    # Prepare payload
    var_list = [{"name": n, "modifiable": m, "type": t} for (n, m, t) in variables]
    payload = {
        "variables": var_list,
        "pre_text":  shrink_spec(pre_condition_text),
        "post_text": shrink_spec(post_condition_text),
        "style": "emit Java statement block only",
        "is_loop_update": bool(is_loop_update),
    }
    payload_text = json.dumps(payload, ensure_ascii=False)
    selected_model, selected_provider = _resolve_provider_and_model(model, provider)

    all_examples = _load_examples(example_dirs=example_dirs)
    chosen_examples = _pick_examples(
        all_examples=all_examples,
        pre_text=payload["pre_text"],
        post_text=payload["post_text"],
        is_loop_update=payload["is_loop_update"],
        max_examples=CFG.max_examples,
    )
    compact_examples = [
        {
            "pre_text": shrink_spec(ex["pre_text"], limit=1200),
            "post_text": shrink_spec(ex["post_text"], limit=1200),
            "java": ex["java"].strip(),
            "is_loop_update": bool(ex.get("is_loop_update", False)),
        }
        for ex in chosen_examples
    ]
    context_sources = _collect_context_sources(
        context_files=context_files,
        include_default_helper=include_default_helper,
    )
    user_content = _build_user_content(payload_text, context_sources, compact_examples)
    if run_meta is not None:
        run_meta["system_prompt"] = SYSTEM
        run_meta["user_content"] = user_content
        run_meta["attempts"] = []
        run_meta["errors"] = []

    def _call(model: str, provider_name: str) -> str:
        print(f">>> Calling LLM provider={provider_name} model={model} (payload chars={len(payload_text)}, "
              f"user_content chars={len(user_content)})")
        if run_meta is not None:
            run_meta["used_provider"] = provider_name
            run_meta["used_model"] = model
        t0 = time.time()
        if provider_name == "openai":
            # OpenAI models are mostly chat-completions-compatible, but Codex family
            # models can require the completions endpoint.
            try:
                resp = _get_openai_client().chat.completions.create(
                    model=model,
                    messages=[
                        {"role": "system", "content": SYSTEM},
                        {"role": "user",    "content": user_content},
                    ],
                    timeout=CFG.timeout_seconds,
                    store=True
                )
                content = resp.choices[0].message.content or ""
            except Exception as chat_err:
                if "codex" not in model.lower() and not _is_non_chat_model_error(chat_err):
                    raise
                prompt = f"{SYSTEM}\n\n{user_content}"
                resp = _get_openai_client().completions.create(
                    model=model,
                    prompt=prompt,
                    max_tokens=1600,
                    temperature=0.2,
                    timeout=CFG.timeout_seconds,
                )
                content = (resp.choices[0].text or "").strip()
        elif provider_name == "gemini":
            resp = _get_gemini_client().chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": user_content},
                ],
                timeout=CFG.timeout_seconds,
            )
            content = resp.choices[0].message.content or ""
        elif provider_name == "grok":
            resp = _get_xai_client().chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": user_content},
                ],
                timeout=CFG.timeout_seconds,
            )
            content = resp.choices[0].message.content or ""
        elif provider_name == "anthropic":
            client = _get_anthropic_client()
            # Prefer streaming for long requests to avoid idle-connection drop issues.
            # This follows Anthropic guidance and still yields one final message object.
            try:
                with client.messages.stream(
                    model=model,
                    system=SYSTEM,
                    max_tokens=1600,
                    messages=[{"role": "user", "content": user_content}],
                    timeout=CFG.timeout_seconds,
                ) as stream:
                    final = stream.get_final_message()
                content = "".join(
                    getattr(block, "text", "")
                    for block in (final.content or [])
                    if getattr(block, "type", "") == "text"
                )
            except Exception:
                # Fallback for SDK/version combos where stream helpers differ.
                resp = client.messages.create(
                    model=model,
                    system=SYSTEM,
                    max_tokens=1600,
                    messages=[{"role": "user", "content": user_content}],
                    timeout=CFG.timeout_seconds,
                )
                content = "".join(
                    getattr(block, "text", "")
                    for block in (resp.content or [])
                    if getattr(block, "type", "") == "text"
                )
        else:
            raise RuntimeError(f"Unsupported provider '{provider_name}'")

        took = time.time() - t0
        java = _parse_java_from_response(content)
        if run_meta is not None:
            run_meta["attempts"].append(
                {
                    "provider": provider_name,
                    "model": model,
                    "seconds": took,
                    "raw_response": content,
                    "parsed_java": java,
                }
            )
        print(f">>> LLM finished in {took:.1f}s, code chars={len(java)}")
        if not java:
            raise RuntimeError("Model returned empty 'java' code.")
        return java

    attempt = 0
    last_err: Exception | None = None
    while True:
        attempt += 1
        try:
            return _call(selected_model, selected_provider)
        except Exception as e:
            last_err = e
            retriable = _is_network_error(e) or _is_overloaded_error(e)
            if retriable and attempt < max(1, CFG.llm_call_attempts):
                wait_s = min(CFG.backoff_max_seconds, CFG.backoff_base_seconds * (2 ** (attempt - 1)))
                print(
                    f"!!! LLM transient error (attempt {attempt}/{CFG.llm_call_attempts}) "
                    f"provider={selected_provider} model={selected_model}: {e}"
                )
                print(f">>> Backing off for {wait_s:.1f}s before retry...")
                time.sleep(wait_s)
                continue
            break

    # Final error handling (last exception from retry loop)
    if last_err is None:
        raise RuntimeError("LLM call failed without an exception object.")
    e = last_err
    if run_meta is not None:
        kind = "general"
        if _is_network_error(e):
            kind = "timeout_or_network"
        elif _is_overloaded_error(e):
            kind = "overloaded"
        run_meta["errors"].append(
            {
                "provider": selected_provider,
                "model": selected_model,
                "error": str(e),
                "kind": kind,
            }
        )
    if _is_invalid_api_key_error(e):
        provider_hint = {
            "gemini": (
                "Gemini API key rejected by Google. "
                "Create/verify a key in Google AI Studio, ensure "
                "'generativelanguage.googleapis.com' is enabled, "
                "and set GEMINI_API_KEY in .env."
            ),
            "grok": (
                "Grok/xAI API key rejected. "
                "Verify your xAI key and set XAI_API_KEY (or GROK_API_KEY) in .env."
            ),
            "openai": (
                "OpenAI API key rejected. Verify OPENAI_API_KEY in .env."
            ),
            "anthropic": (
                "Anthropic API key rejected. Verify ANTHROPIC_API_KEY in .env."
            ),
        }
        raise RuntimeError(
            f"Invalid API key for provider '{selected_provider}'. "
            f"{provider_hint.get(selected_provider, 'Verify the provider API key in .env.')}"
        ) from e
    # Stop immediately on provider/model quota limits when configured.
    if _is_insufficient_quota_error(e):
        raise RuntimeError(
            f"LLM quota exceeded for provider '{selected_provider}'. "
            f"Configure billing or use a different provider key."
        ) from e
    raise e
