from __future__ import annotations

import asyncio
import csv
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

# Ensure pywin32 DLL/site-packages directories are discoverable even in hot-reloaded processes
if os.name == "nt":
    for _sp in list(sys.path):
        _sp_path = Path(_sp)
        if _sp_path.name == "site-packages" and _sp_path.exists():
            for _sub in ("win32", "win32/lib", "Pythonwin", "pywin32_system32"):
                _candidate = _sp_path / _sub
                if _candidate.exists() and str(_candidate) not in sys.path:
                    sys.path.append(str(_candidate))
            _sys32 = _sp_path / "pywin32_system32"
            if _sys32.exists() and hasattr(os, "add_dll_directory"):
                os.add_dll_directory(str(_sys32))

from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

BASE_DIR = Path(__file__).resolve().parent
MCP_SERVER_PATH = BASE_DIR / "mcp_server.py"
GEMINI_MODEL = "gemini-3.1-flash-lite"
GEMINI_FALLBACK_MODELS = (
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
)
MAX_DAILY_MESSAGES = 50
MAX_REPEAT_MESSAGES = 10
GUARDRAILS_COLUMNS = ["timestamp", "date", "channel", "user_key", "message_norm"]

_BRIDGE_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mcp-bridge")


def unwrap_exception_message(exc: BaseException) -> str:
    """Recursively extract meaningful leaf error messages from BaseExceptionGroup wrappers."""
    if isinstance(exc, BaseExceptionGroup):
        parts = [unwrap_exception_message(sub) for sub in exc.exceptions]
        deduped = list(dict.fromkeys(p for p in parts if p))
        return "; ".join(deduped) if deduped else str(exc)
    return str(exc) or type(exc).__name__


def _run_coro_sync(coro: Any) -> Any:
    """Execute an async MCP client coroutine on a clean event loop in a worker thread."""
    try:
        return _BRIDGE_EXECUTOR.submit(lambda: asyncio.run(coro)).result()
    except BaseExceptionGroup as eg:
        raise RuntimeError(unwrap_exception_message(eg)) from eg


def _server_params() -> StdioServerParameters:
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    return StdioServerParameters(
        command=sys.executable,
        args=[str(MCP_SERVER_PATH), "--transport", "stdio"],
        env=env,
    )


def _extract_tool_result(result: Any) -> dict[str, Any]:
    """Normalize an MCP CallToolResult into a plain Python dictionary."""
    structured = getattr(result, "structured_content", None)
    if structured is None:
        structured = getattr(result, "structuredContent", None)
    if structured is not None:
        if isinstance(structured, dict):
            return structured
        return {"result": structured}

    texts: list[str] = []
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if text is not None:
            texts.append(text)

    combined = "\n".join(texts).strip()
    if combined:
        try:
            parsed = json.loads(combined)
            return parsed if isinstance(parsed, dict) else {"result": parsed}
        except json.JSONDecodeError:
            return {"text": combined}

    is_err = getattr(result, "is_error", None)
    if is_err is None:
        is_err = getattr(result, "isError", False)
    return {"isError": bool(is_err)}


def _tool_input_schema(tool_obj: Any) -> dict[str, Any]:
    """Read input schema across MCP v1 (inputSchema) and v2 (input_schema)."""
    schema = getattr(tool_obj, "input_schema", None)
    if schema is None:
        schema = getattr(tool_obj, "inputSchema", None)
    return schema or {"type": "object", "properties": {}}


async def _async_list_tools() -> list[dict[str, Any]]:
    async with stdio_client(_server_params()) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            resp = await session.list_tools()
            return [
                {
                    "name": t.name,
                    "description": t.description or "",
                    "inputSchema": _tool_input_schema(t),
                }
                for t in resp.tools
            ]


async def _async_call_tool(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    async with stdio_client(_server_params()) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            result = await session.call_tool(tool_name, arguments)
            return _extract_tool_result(result)


def list_mcp_tools() -> list[dict[str, Any]]:
    """Fetch all tools exposed by mcp_server.py over MCP stdio."""
    return _run_coro_sync(_async_list_tools())


def call_mcp_tool(tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Invoke a single tool on mcp_server.py over MCP stdio."""
    return _run_coro_sync(_async_call_tool(tool_name, arguments or {}))


CANDIDATE_SCOPED_TOOLS = {
    "get_candidate",
    "update_skill",
    "withdraw_application",
    "reschedule_interview",
}
MUTATING_CANDIDATE_TOOLS = {
    "update_skill",
    "withdraw_application",
    "reschedule_interview",
}
ADMIN_ONLY_MCP_TOOLS = {
    "post_slack_message",
    "list_slack_channels",
    "run_auto_recruitment_pipeline",
}


def _guardrails_file_path() -> Path:
    override = os.getenv("RECRUITMENT_DATA_DIR", "").strip()
    data_dir = Path(override) if override else BASE_DIR
    return data_dir / "chat_guardrails.csv"


def _normalize_guardrail_message(text: str) -> str:
    return " ".join((text or "").strip().lower().split())


def check_and_record_message_guardrail(
    user_key: str,
    message_text: str,
    channel: str = "chatbot",
    today_str: str | None = None,
) -> tuple[bool, str]:
    """Enforce max 50 messages/day and no repetition of the same message > 10 times."""
    clean_key = (user_key or "").strip().lower() or "anonymous"
    date_label = (today_str or "").strip() or datetime.now().strftime("%Y-%m-%d")
    msg_norm = _normalize_guardrail_message(message_text)
    gpath = _guardrails_file_path()

    rows: list[dict[str, str]] = []
    if gpath.exists() and gpath.stat().st_size > 0:
        with gpath.open(mode="r", encoding="utf-8", newline="") as file:
            reader = csv.DictReader(file)
            for r in reader:
                rows.append({col: str(r.get(col, "")).strip() for col in GUARDRAILS_COLUMNS})

    today_rows = [r for r in rows if r.get("user_key") == clean_key and r.get("date") == date_label]
    if len(today_rows) >= MAX_DAILY_MESSAGES:
        return (
            False,
            f"Guardrail limit reached: Only {MAX_DAILY_MESSAGES} messages per day are allowed "
            f"(you have reached today's limit for `{date_label}`). Please try again tomorrow.",
        )

    if msg_norm:
        repeat_count = sum(1 for r in today_rows if r.get("message_norm") == msg_norm)
        if repeat_count >= MAX_REPEAT_MESSAGES:
            return (
                False,
                f"Guardrail limit reached: Repeating the same message more than {MAX_REPEAT_MESSAGES} times "
                "is not allowed. Please enter a different message.",
            )

    write_header = not gpath.exists() or gpath.stat().st_size == 0
    with gpath.open(mode="a", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=GUARDRAILS_COLUMNS)
        if write_header:
            writer.writeheader()
        writer.writerow(
            {
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "date": date_label,
                "channel": (channel or "chatbot").strip().lower(),
                "user_key": clean_key,
                "message_norm": msg_norm,
            }
        )
    return True, ""

_CONFIRMATION_PHRASES = {
    "yes",
    "y",
    "yeah",
    "yep",
    "confirm",
    "confirmed",
    "yes confirm",
    "confirm it",
    "yes please",
    "ok",
    "okay",
    "ok confirm",
    "sure",
    "proceed",
    "go ahead",
    "do it",
    "please do",
    "please proceed",
    "approved",
    "approve",
    "haan",
    "han",
    "ji",
    "ji haan",
    "theek hai",
    "thik hai",
    "bilkul",
    "kar do",
    "kardo",
    "kar dein",
    "kardein",
    "manzoor",
}
_CANCELLATION_PHRASES = {
    "no",
    "n",
    "nope",
    "cancel",
    "cancel it",
    "stop",
    "abort",
    "never mind",
    "nevermind",
    "dont",
    "don't",
    "do not",
    "no thanks",
    "decline",
    "nahi",
    "na",
    "mat karo",
    "mat karein",
    "rehne do",
    "rehnde",
    "mansookh",
}

_ROMAN_URDU_MARKERS = {
    "kya", "hai", "hain", "mera", "meri", "mere", "apna", "apni", "apne",
    "aap", "tum", "kaise", "kaisa", "kaisi", "kahan", "kab", "kyun", "kion",
    "nahi", "nhi", "haan", "han", "ji", "shukriya", "madad", "batao", "batain",
    "batayein", "btayen", "karein", "karo", "karna", "karni", "chahiye", "chahta",
    "chahti", "sakta", "sakti", "hogaya", "hoga", "hogi", "kardo", "karwa",
    "assalam", "salam", "khali", "naukri", "mulazmat", "waqt", "tareekh",
    "maloom", "dekhna", "bhejo", "bhej", "tabdeel", "badal", "wapis", "wapas",
    "darkhwast", "darj", "mujhe", "mujh", "hum", "yeh", "woh", "abhi",
    "kitni", "kitne", "konsi", "konse", "kaun", "zaroor", "acha", "theek",
}


def _looks_like_urdu_or_roman_urdu(text: str) -> bool:
    """Detect Arabic/Urdu script or common Roman Urdu vocabulary."""
    raw = text or ""
    if re.search(r"[\u0600-\u06FF]", raw):
        return True
    tokens = set(re.findall(r"[a-zA-Z]+", raw.lower()))
    return len(tokens & _ROMAN_URDU_MARKERS) >= 2 or bool(tokens & {"kya", "shukriya", "tareekh", "tabdeel", "batayein", "darkhwast", "naukri", "mulazmat"})


def _contains_devanagari(text: str) -> bool:
    """Return True if text contains Hindi/Devanagari characters."""
    return bool(re.search(r"[\u0900-\u097F]", text or ""))


def _normalize_short_reply(text: str) -> str:
    cleaned = (text or "").strip().lower()
    cleaned = cleaned.strip("`\"'")
    cleaned = " ".join(cleaned.replace(",", " ").replace(".", " ").replace("!", " ").replace("?", " ").split())
    return cleaned


_CONFIRMATION_FILLERS = {
    "i",
    "we",
    "both",
    "all",
    "them",
    "it",
    "that",
    "this",
    "please",
    "plz",
    "pls",
    "now",
    "for",
    "me",
}
_CONFIRMATION_CORES = {
    "yes",
    "y",
    "yeah",
    "yep",
    "confirm",
    "confirmed",
    "ok",
    "okay",
    "sure",
    "proceed",
    "approve",
    "approved",
}


def is_confirmation_reply(text: str) -> bool:
    """Return True when the user gave an explicit standalone confirmation reply."""
    norm = _normalize_short_reply(text)
    if norm in _CONFIRMATION_PHRASES:
        return True
    words = norm.split()
    if 1 <= len(words) <= 6:
        word_set = set(words)
        if word_set & _CONFIRMATION_CORES and word_set <= (_CONFIRMATION_CORES | _CONFIRMATION_FILLERS | {"go", "ahead", "do"}):
            return True
    return False


def is_cancellation_reply(text: str) -> bool:
    """Return True when the user explicitly declined or cancelled a pending confirmation."""
    return _normalize_short_reply(text) in _CANCELLATION_PHRASES


def _assistant_asked_confirmation(history: list[types.Content]) -> bool:
    """Check whether the most recent assistant turn asked the user to confirm an action."""
    for item in reversed(history):
        if getattr(item, "role", "") == "model":
            parts_text = " ".join(getattr(p, "text", "") or "" for p in (getattr(item, "parts", None) or []))
            low = parts_text.lower()
            return any(
                cue in low
                for cue in ("confirm", "would you like me to", "are you sure", "shall i", "proceed?")
            )
    return False


def _describe_pending_action(tool_name: str, args: dict[str, Any]) -> str:
    cid = str(args.get("candidate_id", "")).strip()
    if tool_name == "update_skill":
        return f"add skill '{args.get('new_skill', '')}' to your profile and applications ({cid})"
    if tool_name == "reschedule_interview":
        return (
            f"submit an interview reschedule request for {cid} to "
            f"{args.get('interview_date', '')} at {args.get('interview_time', '')} "
            "(pending admin confirmation)"
        )
    if tool_name == "withdraw_application":
        return f"submit a withdrawal request for {cid} (reason: {args.get('reason', 'Not provided')})"
    return f"run {tool_name} for {cid}"


def _format_executed_action_reply(tool_name: str, result_dict: dict[str, Any]) -> str:
    if "error" in result_dict:
        return f"Could not complete the requested change: {result_dict['error']}"
    if tool_name == "update_skill":
        apps = ", ".join(result_dict.get("updated_applications") or []) or "none"
        return (
            f"Task Completed: Added skill **{result_dict.get('new_skill', '')}** to candidate "
            f"`{result_dict.get('candidate_id', '')}` (updated applications: `{apps}`)."
        )
    if tool_name == "reschedule_interview":
        created = result_dict.get("created_requests") or []
        if created:
            ids = ", ".join(
                f"`{r.get('request_id', '')}` ({r.get('application_id', '')} -> {r.get('requested_interview_date', '')})"
                for r in created
            )
            return (
                f"Task Completed: Submitted interview reschedule request {ids}. "
                "An admin user must confirm it in the Admin Dashboard before your interview slot changes."
            )
        already = ", ".join(result_dict.get("already_pending") or [])
        if already:
            return f"An interview reschedule request is already pending admin confirmation for application(s): `{already}`."
        apps = ", ".join(result_dict.get("updated_applications") or []) or "none"
        slot_val = result_dict.get("requested_interview_datetime") or result_dict.get("new_interview_datetime", "")
        return (
            f"Task Completed: Submitted interview reschedule request for `{result_dict.get('candidate_id', '')}` (`{apps}`) "
            f"for **{slot_val}** (pending admin confirmation)."
        )
    if tool_name == "withdraw_application":
        if result_dict.get("status") == "not_eligible":
            return str(result_dict.get("message", "No eligible active applications found to withdraw."))
        created = result_dict.get("created_requests") or []
        if created:
            ids = ", ".join(f"`{r.get('request_id', '')}` ({r.get('application_id', '')})" for r in created)
            return (
                f"Task Completed: Submitted withdrawal request {ids}. "
                "An admin user must approve it in the Admin Dashboard before your application is withdrawn."
            )
        already = ", ".join(result_dict.get("already_pending") or [])
        if already:
            return f"A withdrawal request is already pending admin approval for application(s): `{already}`."
        return str(result_dict.get("message", "Withdrawal request processed."))
    return f"Task Completed: {json.dumps(result_dict)}"


def _format_executed_batch_reply(executed_pairs: list[tuple[str, dict[str, Any]]]) -> str:
    """Format one or more confirmed tool executions into a clear task-completion summary."""
    messages = [_format_executed_action_reply(tname, res) for tname, res in executed_pairs]
    return "\n".join(dict.fromkeys(m for m in messages if m))


def _sanitized_history_tail(history: list[types.Content], max_items: int = 16) -> list[types.Content]:
    """Trim history cleanly and convert any legacy role='tool' messages to Gemini-safe role='user'."""
    cleaned: list[types.Content] = []
    for item in history:
        role = getattr(item, "role", "user")
        if role == "tool":
            role = "user"
        parts = list(getattr(item, "parts", None) or [])
        cleaned.append(types.Content(role=role, parts=parts))
    if len(cleaned) > max_items:
        cleaned = cleaned[-max_items:]
    while cleaned and getattr(cleaned[0], "role", "") != "user":
        cleaned.pop(0)
    return cleaned


def _clean_json_schema_for_gemini(schema: dict[str, Any]) -> dict[str, Any]:
    """Strip fields like $schema / additionalProperties / auth_candidate_id from Gemini schemas."""
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}
    cleaned: dict[str, Any] = {}
    for k, v in schema.items():
        if k in {"$schema", "title", "additionalProperties", "default"}:
            continue
        if k == "properties" and isinstance(v, dict):
            cleaned[k] = {
                pk: _clean_json_schema_for_gemini(pv)
                for pk, pv in v.items()
                if pk != "auth_candidate_id"
            }
        elif k == "required" and isinstance(v, list):
            cleaned[k] = [item for item in v if item != "auth_candidate_id"]
        elif isinstance(v, dict):
            cleaned[k] = _clean_json_schema_for_gemini(v)
        else:
            cleaned[k] = v
    return cleaned


def _is_transient_gemini_error(exc: BaseException) -> bool:
    """Return True for temporary high-demand, rate-limit, or server errors worth model fallback."""
    if isinstance(exc, genai_errors.ServerError):
        return True
    if isinstance(exc, genai_errors.APIError) and getattr(exc, "code", None) in {429, 500, 502, 503, 504}:
        return True
    msg = str(exc).lower()
    return any(tok in msg for tok in ("503", "unavailable", "high demand", "429", "resource_exhausted", "timed out"))


def _generate_content_with_fallback(
    client: genai.Client,
    contents: list[types.Content],
    config: types.GenerateContentConfig,
) -> Any:
    """Try primary and backup Gemini models on transient 503/429 spikes."""
    last_exc: BaseException | None = None
    for model_name in GEMINI_FALLBACK_MODELS:
        try:
            return client.models.generate_content(
                model=model_name,
                contents=contents,
                config=config,
            )
        except Exception as exc:
            last_exc = exc
            if _is_transient_gemini_error(exc):
                continue
            raise
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("No Gemini models configured.")


def _is_vacancy_list_query(text: str) -> bool:
    low = (text or "").lower()
    return any(
        kw in low
        for kw in ("vacan", "vacacn", "open role", "open job", "open position", "available job", "available role", "openings")
    )


def _format_open_vacancies_fallback(vac_result: dict[str, Any]) -> str:
    open_roles = vac_result.get("open_roles") or []
    closed_roles = vac_result.get("closed_roles") or []
    if not open_roles:
        return "There are currently no open vacancies listed."
    lines = [f"Here are the currently open vacancies ({len(open_roles)}):"]
    for item in open_roles:
        rid = item.get("role_id", "")
        role = item.get("role", "")
        closes = item.get("closes", "")
        lines.append(f"- *{role}* (`{rid}`) — Closes: {closes or 'Open'}")
    if closed_roles:
        lines.append(f"\n_({len(closed_roles)} closed role(s) also on file.)_")
    return "\n".join(lines)


def _clean_api_key(raw: str) -> str:
    text = (raw or "").strip()
    if len(text) >= 2 and ((text[0] == '"' and text[-1] == '"') or (text[0] == "'" and text[-1] == "'")):
        text = text[1:-1].strip()
    return text


def _resolve_gemini_api_key() -> tuple[str, str]:
    """Resolve GEMINI_API_KEY from .env / os.environ or Streamlit secrets without leaking the secret."""
    load_dotenv(BASE_DIR / ".env")
    env_key = _clean_api_key(os.getenv("GEMINI_API_KEY", ""))
    if env_key:
        return env_key, (".env" if (BASE_DIR / ".env").exists() else "os.environ / st.secrets")

    try:
        from collections.abc import Mapping
        import streamlit as st

        secrets_dict = st.secrets.to_dict() if hasattr(st.secrets, "to_dict") else dict(st.secrets)
        if isinstance(secrets_dict.get("GEMINI_API_KEY"), (str, int, float)):
            sec_key = _clean_api_key(str(secrets_dict["GEMINI_API_KEY"]))
            if sec_key:
                os.environ["GEMINI_API_KEY"] = sec_key
                return sec_key, "st.secrets"
        for val in secrets_dict.values():
            if isinstance(val, Mapping) and "GEMINI_API_KEY" in val:
                sec_key = _clean_api_key(str(val["GEMINI_API_KEY"]))
                if sec_key:
                    os.environ["GEMINI_API_KEY"] = sec_key
                    return sec_key, "st.secrets"
    except Exception:
        pass
    return "", "none"


async def _async_run_mcp_gemini_turn(
    user_message: str,
    history: list[types.Content],
    eval_date_str: str,
    authenticated_candidate_id: str | None = None,
    pending_state: dict[str, Any] | None = None,
) -> tuple[str, list[dict[str, Any]], list[types.Content]]:
    api_key, key_source = _resolve_gemini_api_key()
    if not api_key or api_key.lower().startswith("your-gemini-api-key"):
        return (
            "GEMINI_API_KEY is missing or still set to the placeholder value. "
            "On Streamlit Cloud, open **Manage app → Settings → Secrets** and set a valid "
            "`GEMINI_API_KEY = \"...\"` (or update `.env` locally), then reboot the app.",
            [],
            history,
        )

    state = pending_state if pending_state is not None else {}
    pending_actions = list(state.get("pending_actions") or [])
    if not pending_actions and isinstance(state.get("pending_action"), dict):
        pending_actions = [state["pending_action"]]

    updated_history = _sanitized_history_tail(list(history))
    updated_history.append(types.Content(role="user", parts=[types.Part.from_text(text=user_message)]))

    auth_cid = (authenticated_candidate_id or "").strip()

    # Handle explicit cancellation of pending changes before calling the LLM
    if pending_actions and is_cancellation_reply(user_message):
        state["pending_action"] = None
        state["pending_actions"] = []
        cancel_text = "Cancelled — no changes were made to your profile or application."
        updated_history.append(types.Content(role="model", parts=[types.Part.from_text(text=cancel_text)]))
        return cancel_text, [], updated_history

    # Handle explicit confirmation of pending change(s) deterministically via MCP
    if pending_actions and is_confirmation_reply(user_message):
        state["pending_action"] = None
        state["pending_actions"] = []

        if not auth_cid:
            reply_text = (
                "You are not authorised yet. Please sign in through the Candidate Portal or message "
                "`#recruitment-desk` from a Slack account whose email is registered in `candidates.csv`."
            )
            updated_history.append(types.Content(role="model", parts=[types.Part.from_text(text=reply_text)]))
            return reply_text, [], updated_history

        tool_logs: list[dict[str, Any]] = []
        executed_pairs: list[tuple[str, dict[str, Any]]] = []
        async with stdio_client(_server_params()) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                for item in pending_actions:
                    pending_tool = str(item.get("tool", "")).strip()
                    pending_args = dict(item.get("args") or {})
                    pending_args.setdefault("candidate_id", auth_cid)
                    if not str(pending_args.get("candidate_id", "")).strip():
                        pending_args["candidate_id"] = auth_cid
                    exec_args = dict(pending_args)
                    exec_args["auth_candidate_id"] = auth_cid
                    mcp_result = await session.call_tool(pending_tool, exec_args)
                    result_dict = _extract_tool_result(mcp_result)
                    tool_logs.append({"name": pending_tool, "args": pending_args, "result": result_dict})
                    executed_pairs.append((pending_tool, result_dict))

        reply_text = _format_executed_batch_reply(executed_pairs)
        updated_history.append(types.Content(role="model", parts=[types.Part.from_text(text=reply_text)]))
        return reply_text, tool_logs, updated_history

    # Any other message resets stale pending confirmation and runs a fresh turn
    turn_is_confirmed = bool(is_confirmation_reply(user_message) and _assistant_asked_confirmation(updated_history))
    if pending_actions:
        state["pending_action"] = None
        state["pending_actions"] = []

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=25_000,
            retry_options=types.HttpRetryOptions(attempts=2),
        ),
    )

    if auth_cid:
        auth_instruction = (
            f"The user is authenticated ONLY as Candidate ID `{auth_cid}`. "
            f"They may ONLY view or modify their own profile and applications (`{auth_cid}`). "
            f"When they ask about 'my application' or 'my profile', pass `candidate_id='{auth_cid}'`. "
            "If they ask to view or modify any other candidate's data, refuse and explain they can only access their own application."
        )
    else:
        auth_instruction = (
            "The user is NOT signed in yet. They can browse open vacancies via `list_open_vacancies` / `check_vacancy`, "
            "but they MUST sign in via the Candidate Portal or use an authorized Slack account email registered in "
            "`candidates.csv` before viewing or modifying any candidate or application."
        )

    _urdu_focus = _looks_like_urdu_or_roman_urdu(user_message)
    urdu_directive = (
        " ACTIVE LANGUAGE OVERRIDE: The user just wrote in Urdu / Roman Urdu. "
        "Respond strictly in Roman Urdu (if they used Latin script) or Urdu script (اردو) ONLY. "
        "NEVER output Hindi / Devanagari characters or Hindi vocabulary."
        if _urdu_focus
        else ""
    )

    system_instruction = (
        f"You are the Recruitment Desk Assistant connected via MCP to mcp_server.py. "
        f"Today's evaluation date is {eval_date_str}. {auth_instruction} "
        "Always rely on live MCP tool results rather than guessing. "
        "1) Whenever a user asks what roles/jobs are open or asks for help finding a job, call `list_open_vacancies` (or `check_vacancy(role='all')`). "
        "2) When check_vacancy returns computed_status='closed', explain why. "
        "3) When withdraw_application or reschedule_interview returns status='pending_admin_approval', inform the user that their "
        "request has been queued for Admin Dashboard confirmation before taking effect. "
        "4) MANDATORY CONFIRMATION BEFORE CHANGES: Before making ANY change using `update_skill`, "
        "`reschedule_interview`, or `withdraw_application`, you MUST first ask the candidate a clear confirmation "
        "question summarizing the exact change (e.g., skill name, new interview date & time, or withdrawal reason) "
        "and wait for their explicit confirmation (`yes` / `confirm`). Never report a change as done without confirmation. "
        "5) TASK COMPLETION MESSAGE: Once a confirmed change succeeds, always respond clearly with a "
        "`Task Completed:` confirmation stating exactly what was updated. "
        "6) URDU / ROMAN URDU ONLY (NO HINDI): If the user writes in Roman Urdu or Urdu script, stay focused strictly "
        "on Roman Urdu or Urdu (اردو) only—reply in Roman Urdu when they write in Roman Urdu, or Urdu script when they "
        "write in Urdu script. NEVER use Hindi / Devanagari script or Sanskritized Hindi words (such as dhanyavaad, "
        "kripaya, aavedan, shubhkamnayein, namaste); use natural Urdu/Roman Urdu words (such as shukriya, meharbani, "
        "darkhwast, tareekh, maloomat, assalam-o-alaikum)."
        f"{urdu_directive}"
    )

    tool_logs: list[dict[str, Any]] = []
    executed_mutating_pairs: list[tuple[str, dict[str, Any]]] = []
    final_reply = ""
    confirmation_fallback_text = ""
    max_turns = 5

    async with stdio_client(_server_params()) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            mcp_tools_resp = await session.list_tools()

            declarations = [
                types.FunctionDeclaration(
                    name=t.name,
                    description=t.description or t.name,
                    parameters_json_schema=_clean_json_schema_for_gemini(_tool_input_schema(t)),
                )
                for t in mcp_tools_resp.tools
                if t.name not in ADMIN_ONLY_MCP_TOOLS
            ]
            gemini_tools = types.Tool(function_declarations=declarations)
            gen_config = types.GenerateContentConfig(
                system_instruction=system_instruction,
                tools=[gemini_tools],
            )

            for _ in range(max_turns):
                try:
                    response = await asyncio.to_thread(
                        _generate_content_with_fallback,
                        client,
                        updated_history,
                        gen_config,
                    )
                except Exception as exc:
                    if "API_KEY_INVALID" in str(exc) or "API key not valid" in str(exc):
                        return (
                            f"Gemini rejected the configured `GEMINI_API_KEY` (source: `{key_source}`, "
                            f"length: {len(api_key)}). Please verify you pasted a valid active Gemini API key "
                            "(without extra quotes or spaces) in **Streamlit Cloud → Manage app → Settings → Secrets** "
                            "or your local `.env`, then reboot the app.",
                            tool_logs,
                            history,
                        )
                    if _is_transient_gemini_error(exc):
                        if _is_vacancy_list_query(user_message):
                            mcp_result = await session.call_tool("list_open_vacancies", {})
                            vac_dict = _extract_tool_result(mcp_result)
                            tool_logs.append({"name": "list_open_vacancies", "args": {}, "result": vac_dict})
                            final_reply = _format_open_vacancies_fallback(vac_dict)
                        else:
                            final_reply = (
                                "The AI model is temporarily experiencing high demand (`503 UNAVAILABLE`). "
                                "Please try again in a few seconds."
                            )
                        return final_reply, tool_logs, history
                    raise

                if not response.function_calls:
                    final_reply = response.text or confirmation_fallback_text or "Done."
                    if _contains_devanagari(final_reply):
                        rewrite_prompt = updated_history + [
                            types.Content(
                                role="user",
                                parts=[
                                    types.Part.from_text(
                                        text=(
                                            "Your previous reply contained Hindi/Devanagari script. Rewrite the exact same "
                                            "factual answer strictly in Roman Urdu (Latin script) or Urdu script ONLY, with zero Hindi/Devanagari."
                                        )
                                    )
                                ],
                            )
                        ]
                        try:
                            rewrite_resp = await asyncio.to_thread(
                                _generate_content_with_fallback,
                                client,
                                rewrite_prompt,
                                types.GenerateContentConfig(system_instruction=system_instruction),
                            )
                            if (rewrite_resp.text or "").strip() and not _contains_devanagari(rewrite_resp.text):
                                final_reply = rewrite_resp.text.strip()
                        except Exception:
                            pass
                    if confirmation_fallback_text and "?" not in final_reply and "confirm" not in final_reply.lower():
                        final_reply = confirmation_fallback_text
                    if executed_mutating_pairs:
                        completion_summary = _format_executed_batch_reply(executed_mutating_pairs)
                        if "task completed" not in final_reply.lower():
                            final_reply = (
                                f"{completion_summary}\n\n{final_reply}".strip()
                                if final_reply and final_reply.strip().lower() not in {"done", "done."}
                                else completion_summary
                            )
                    if response.candidates and response.candidates[0].content:
                        updated_history.append(response.candidates[0].content)
                    break

                updated_history.append(response.candidates[0].content)
                tool_parts: list[types.Part] = []
                queued_in_turn: list[dict[str, Any]] = []

                for call in response.function_calls:
                    args = dict(call.args) if call.args else {}
                    if call.name in CANDIDATE_SCOPED_TOOLS:
                        if not auth_cid:
                            result_dict = {
                                "error": (
                                    "You are not authorised yet. Please sign in through the Candidate Portal or "
                                    "use a Slack account whose email is registered in `candidates.csv`."
                                )
                            }
                            tool_logs.append({"name": call.name, "args": args, "result": result_dict})
                            tool_parts.append(
                                types.Part.from_function_response(name=call.name, response=result_dict)
                            )
                            continue
                        if not str(args.get("candidate_id", "")).strip():
                            args["candidate_id"] = auth_cid
                        if str(args.get("candidate_id", "")).strip().lower() != auth_cid.lower():
                            result_dict = {
                                "error": (
                                    f"Access denied: you are signed in as {auth_cid} and can only "
                                    "access or modify your own profile and applications."
                                )
                            }
                            tool_logs.append({"name": call.name, "args": args, "result": result_dict})
                            tool_parts.append(
                                types.Part.from_function_response(name=call.name, response=result_dict)
                            )
                            continue

                        if call.name in MUTATING_CANDIDATE_TOOLS and not turn_is_confirmed:
                            safe_args = {k: v for k, v in args.items() if k != "auth_candidate_id"}
                            summary = _describe_pending_action(call.name, safe_args)
                            action_item = {
                                "tool": call.name,
                                "args": safe_args,
                                "summary": summary,
                            }
                            queued_in_turn.append(action_item)
                            state["pending_actions"] = list(queued_in_turn)
                            state["pending_action"] = queued_in_turn[0]
                            combined_summaries = "; and ".join(a["summary"] for a in queued_in_turn)
                            confirmation_fallback_text = (
                                f"Please confirm: would you like me to {combined_summaries}? "
                                "Reply `yes` / `confirm` to proceed, or `no` / `cancel` to abort."
                            )
                            result_dict = {
                                "status": "confirmation_required",
                                "action": call.name,
                                "action_summary": summary,
                                "instruction": (
                                    "DO NOT report this change as completed. Ask the candidate a clear "
                                    f"confirmation question now: '{confirmation_fallback_text}'"
                                ),
                            }
                            tool_parts.append(
                                types.Part.from_function_response(name=call.name, response=result_dict)
                            )
                            continue

                        args["auth_candidate_id"] = auth_cid

                    try:
                        mcp_result = await session.call_tool(call.name, args)
                        result_dict = _extract_tool_result(mcp_result)
                        if call.name in MUTATING_CANDIDATE_TOOLS:
                            executed_mutating_pairs.append((call.name, result_dict))
                            state["pending_action"] = None
                            state["pending_actions"] = []
                    except Exception as exc:
                        result_dict = {"error": str(exc)}

                    safe_log_args = {k: v for k, v in args.items() if k != "auth_candidate_id"}
                    tool_logs.append({"name": call.name, "args": safe_log_args, "result": result_dict})
                    tool_parts.append(
                        types.Part.from_function_response(name=call.name, response=result_dict)
                    )

                if turn_is_confirmed and executed_mutating_pairs:
                    # Confirmation applies to this batch of mutating tool calls
                    turn_is_confirmed = False

                updated_history.append(types.Content(role="user", parts=tool_parts))
            else:
                if executed_mutating_pairs:
                    final_reply = _format_executed_batch_reply(executed_mutating_pairs)
                else:
                    final_reply = (
                        confirmation_fallback_text
                        or "I reached the maximum number of tool steps without a final answer. Please try rephrasing."
                    )

    return final_reply, tool_logs, updated_history


def run_mcp_gemini_turn(
    user_message: str,
    history: list[types.Content] | None = None,
    eval_date_str: str | None = None,
    authenticated_candidate_id: str | None = None,
    pending_state: dict[str, Any] | None = None,
) -> tuple[str, list[dict[str, Any]], list[types.Content]]:
    """Run one Gemini + MCP tool-calling turn against mcp_server.py."""
    date_label = eval_date_str or datetime.now().strftime("%Y-%m-%d")
    return _run_coro_sync(
        _async_run_mcp_gemini_turn(
            user_message,
            history or [],
            date_label,
            authenticated_candidate_id=authenticated_candidate_id,
            pending_state=pending_state,
        )
    )
