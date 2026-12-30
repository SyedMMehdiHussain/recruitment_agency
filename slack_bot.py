from __future__ import annotations

import atexit
import csv
import hashlib
import hmac
import logging
import os
import re
import signal
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from dotenv import load_dotenv
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from slack_sdk import WebClient

import mcp_client_bridge

BASE_DIR = Path(__file__).resolve().parent
CANDIDATES_PATH = BASE_DIR / "candidates.csv"
CANDIDATES_COLUMNS = ["candidate_id", "name", "email", "skills", "years"]
CANDIDATE_USERS_PATH = BASE_DIR / "candidate_users.csv"
CANDIDATE_USERS_COLUMNS = ["candidate_id", "email", "name", "password_hash", "created_at"]
APPLICATIONS_PATH = BASE_DIR / "applications.csv"
APPLICATIONS_COLUMNS = [
    "application_id",
    "candidate_id",
    "candidate_name",
    "email",
    "role_applied",
    "applied_date",
    "status",
    "interview_date",
    "cv_filename",
    "cv_match_pct",
    "match_details",
    "notes",
]
SLACK_SESSIONS_PATH = BASE_DIR / "slack_sessions.csv"
SLACK_SESSIONS_COLUMNS = ["slack_user_id", "candidate_id", "email", "name", "logged_in_at"]
SLACK_ACTIVITY_PATH = BASE_DIR / "slack_activity.csv"
SLACK_ACTIVITY_COLUMNS = [
    "timestamp",
    "event_type",
    "channel",
    "user_id",
    "candidate_id",
    "user_message",
    "bot_reply",
    "tools_used",
]
PID_FILE = BASE_DIR / ".slack_bot.pid"
LOG_FILE = BASE_DIR / "slack_bot.log"
TARGET_CHANNEL_NAME = os.getenv("SLACK_CHANNEL_NAME", "recruitment-desk").strip().lstrip("#").lower()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
    ],
)
logger = logging.getLogger("slack_bot")

# Thread-keyed Gemini conversation history: (channel_id, thread_ts) -> list[types.Content]
_CONVERSATIONS: dict[tuple[str, str], list[Any]] = {}
_PENDING_STATES: dict[tuple[str, str], dict[str, Any]] = {}
_USER_PENDING_CONV: dict[tuple[str, str], tuple[str, str]] = {}
_SLACK_EMAIL_CACHE: dict[str, str] = {}
_CACHED_CHANNEL_ID: str = ""
_BOT_TOKEN_RUNTIME: str = ""


def _verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt_hex, digest_hex = stored_hash.split("$", 1)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100_000)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _load_csv_safe(path: Path, columns: list[str]) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=columns)
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    for col in columns:
        if col not in df.columns:
            df[col] = ""
    return df[columns].copy()


def _save_csv_safe(df: pd.DataFrame, path: Path, columns: list[str]) -> None:
    df[columns].to_csv(path, index=False)


def resolve_recruitment_channel_id(bot_token: str) -> str:
    """Resolve the #recruitment-desk channel ID via env or Slack conversations.list."""
    global _CACHED_CHANNEL_ID
    env_cid = os.getenv("SLACK_CHANNEL_ID", "").strip()
    if env_cid:
        _CACHED_CHANNEL_ID = env_cid
        return env_cid
    if _CACHED_CHANNEL_ID:
        return _CACHED_CHANNEL_ID
    if not bot_token:
        return ""
    try:
        client = WebClient(token=bot_token)
        resp = client.conversations_list(types="public_channel,private_channel", limit=200)
        for ch in resp.get("channels", []):
            if (ch.get("name") or "").strip().lower() == TARGET_CHANNEL_NAME:
                _CACHED_CHANNEL_ID = ch.get("id", "")
                return _CACHED_CHANNEL_ID
    except Exception as exc:
        logger.warning("Could not resolve #%s channel ID: %s", TARGET_CHANNEL_NAME, exc)
    return ""


def _candidate_has_applied(candidate_id: str) -> bool:
    """Verify the candidate has at least one application in applications.csv."""
    apps_df = _load_csv_safe(APPLICATIONS_PATH, APPLICATIONS_COLUMNS)
    if apps_df.empty:
        return False
    return bool((apps_df["candidate_id"].str.strip().str.lower() == candidate_id.strip().lower()).any())


def _get_runtime_bot_token(bot_token: str = "") -> str:
    token = (bot_token or _BOT_TOKEN_RUNTIME or "").strip()
    if not token:
        load_dotenv(BASE_DIR / ".env")
        token = os.getenv("SLACK_BOT_TOKEN", "").strip()
    return token


def get_slack_user_email(slack_user_id: str, bot_token: str = "") -> tuple[str, str]:
    """Fetch a Slack user's profile email address via users.info (requires users:read.email)."""
    uid = (slack_user_id or "").strip()
    if not uid or uid == "unknown":
        return "", "Missing Slack user ID."
    if uid in _SLACK_EMAIL_CACHE:
        return _SLACK_EMAIL_CACHE[uid], ""

    token = _get_runtime_bot_token(bot_token)
    if not token:
        return "", "SLACK_BOT_TOKEN is not configured."

    try:
        client = WebClient(token=token)
        resp = client.users_info(user=uid)
        email = (resp.get("user", {}).get("profile", {}).get("email") or "").strip().lower()
        if not email:
            return "", "No email address found on your Slack profile."
        _SLACK_EMAIL_CACHE[uid] = email
        return email, ""
    except Exception as exc:
        logger.warning("Could not fetch Slack email for %s: %s", uid, exc)
        return "", f"Could not fetch Slack user email ({exc})."


def authenticate_slack_user_by_email(
    slack_user_id: str,
    bot_token: str = "",
) -> tuple[dict[str, str] | None, str]:
    """Verify the Slack user's email against candidates.csv and auto-login if matched."""
    slack_email, err = get_slack_user_email(slack_user_id, bot_token=bot_token)
    if not slack_email:
        return None, f"You are not authorised: {err}"

    candidates_df = _load_csv_safe(CANDIDATES_PATH, CANDIDATES_COLUMNS)
    matches = candidates_df[candidates_df["email"].str.strip().str.lower() == slack_email]
    if matches.empty:
        return (
            None,
            f"You are not authorised to access `#recruitment-desk` (`{slack_email}` is not registered in `candidates.csv`).",
        )

    row = matches.iloc[0]
    cand_info = {
        "candidate_id": row["candidate_id"].strip(),
        "email": row["email"].strip(),
        "name": row["name"].strip(),
    }
    set_slack_session(slack_user_id, cand_info)
    return cand_info, ""


def authenticate_candidate_with_reason(email: str, password: str) -> tuple[dict[str, str] | None, str]:
    """Verify applied candidate email & password against candidate_users.csv, returning failure reason."""
    clean_email = (email or "").strip().lower()
    if not clean_email:
        return None, "Authentication failed: Email is required."
    if not password:
        return None, "Authentication failed: Password is required."
    users_df = _load_csv_safe(CANDIDATE_USERS_PATH, CANDIDATE_USERS_COLUMNS)
    matches = users_df[users_df["email"].str.strip().str.lower() == clean_email]
    if matches.empty:
        return None, f"Authentication failed: No candidate account found for `{clean_email}`."
    row = matches.iloc[0]
    if not _verify_password(password, row["password_hash"].strip()):
        return None, f"Authentication failed: Incorrect password for `{clean_email}`."

    cid = row["candidate_id"].strip()
    if not _candidate_has_applied(cid):
        return (
            None,
            f"Authentication failed: `{clean_email}` (`{cid}`) has no submitted applications yet. "
            "Please apply in the Candidate Portal first.",
        )

    return {
        "candidate_id": cid,
        "email": row["email"].strip(),
        "name": row["name"].strip(),
    }, ""


def get_slack_session(slack_user_id: str) -> dict[str, str] | None:
    """Return the logged-in candidate record for a Slack user ID, if any."""
    uid = (slack_user_id or "").strip()
    if not uid:
        return None
    df = _load_csv_safe(SLACK_SESSIONS_PATH, SLACK_SESSIONS_COLUMNS)
    matches = df[df["slack_user_id"].str.strip() == uid]
    if matches.empty:
        return None
    row = matches.iloc[0]
    return {
        "slack_user_id": row["slack_user_id"].strip(),
        "candidate_id": row["candidate_id"].strip(),
        "email": row["email"].strip(),
        "name": row["name"].strip(),
        "logged_in_at": row["logged_in_at"].strip(),
    }


def set_slack_session(slack_user_id: str, candidate_info: dict[str, str]) -> None:
    """Persist an authenticated Slack user -> candidate_id mapping."""
    uid = (slack_user_id or "").strip()
    df = _load_csv_safe(SLACK_SESSIONS_PATH, SLACK_SESSIONS_COLUMNS)
    df = df[df["slack_user_id"].str.strip() != uid]
    new_row = {
        "slack_user_id": uid,
        "candidate_id": candidate_info["candidate_id"],
        "email": candidate_info["email"],
        "name": candidate_info["name"],
        "logged_in_at": datetime.now().isoformat(timespec="seconds"),
    }
    df = pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)
    _save_csv_safe(df, SLACK_SESSIONS_PATH, SLACK_SESSIONS_COLUMNS)


def clear_slack_session(slack_user_id: str) -> bool:
    """Remove any active Slack login session for a Slack user ID."""
    uid = (slack_user_id or "").strip()
    df = _load_csv_safe(SLACK_SESSIONS_PATH, SLACK_SESSIONS_COLUMNS)
    before = len(df)
    df = df[df["slack_user_id"].str.strip() != uid]
    _save_csv_safe(df, SLACK_SESSIONS_PATH, SLACK_SESSIONS_COLUMNS)
    return len(df) < before


def _ensure_slack_activity_schema() -> None:
    """Migrate slack_activity.csv cleanly if candidate_id column is missing."""
    if not SLACK_ACTIVITY_PATH.exists() or SLACK_ACTIVITY_PATH.stat().st_size == 0:
        return
    df = pd.read_csv(SLACK_ACTIVITY_PATH, dtype=str, keep_default_na=False)
    if "candidate_id" not in df.columns:
        df["candidate_id"] = ""
        df[SLACK_ACTIVITY_COLUMNS].to_csv(SLACK_ACTIVITY_PATH, index=False)


def _log_slack_activity(
    event_type: str,
    channel: str,
    user_id: str,
    candidate_id: str,
    user_message: str,
    bot_reply: str,
    tools_used: list[dict[str, Any]],
) -> None:
    _ensure_slack_activity_schema()
    write_header = not SLACK_ACTIVITY_PATH.exists() or SLACK_ACTIVITY_PATH.stat().st_size == 0
    tool_names = ", ".join(t["name"] for t in tools_used) if tools_used else "none"
    with SLACK_ACTIVITY_PATH.open(mode="a", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=SLACK_ACTIVITY_COLUMNS)
        if write_header:
            writer.writeheader()
        writer.writerow(
            {
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "event_type": event_type,
                "channel": channel,
                "user_id": user_id,
                "candidate_id": candidate_id,
                "user_message": user_message,
                "bot_reply": bot_reply,
                "tools_used": tool_names,
            }
        )


def _strip_bot_mention(text: str) -> str:
    return re.sub(r"<@[A-Z0-9]+>", "", text or "").strip()


def _clean_slack_email_token(raw_token: str) -> str:
    """Strip Slack auto-mailto formatting like <mailto:a@b.com|a@b.com>."""
    token = (raw_token or "").strip()
    mailto_match = re.match(r"^<mailto:([^|>]+)(?:\|[^>]+)?>$", token, re.IGNORECASE)
    if mailto_match:
        return mailto_match.group(1).strip()
    return token


def handle_user_query(
    event_type: str,
    channel: str,
    thread_ts: str,
    user_id: str,
    raw_text: str,
    bot_token: str = "",
) -> str:
    """Process a Slack #recruitment-desk message via Slack-email candidate verification + MCP server."""
    clean_text = _strip_bot_mention(raw_text)
    lower_text = clean_text.lower()

    # Check the Slack user's email against candidates.csv and auto-login if registered
    cand_info, auth_err = authenticate_slack_user_by_email(user_id, bot_token=bot_token)
    if not cand_info:
        clear_slack_session(user_id)
        _CONVERSATIONS.pop((channel, thread_ts), None)
        _PENDING_STATES.pop((channel, thread_ts), None)
        _USER_PENDING_CONV.pop((channel, user_id), None)
        _log_slack_activity(
            event_type,
            channel,
            user_id,
            "",
            clean_text or "(empty)",
            auth_err,
            [],
        )
        return auth_err

    auth_cid = cand_info["candidate_id"]

    allowed, guardrail_msg = mcp_client_bridge.check_and_record_message_guardrail(
        user_key=auth_cid,
        message_text=clean_text,
        channel="slack",
    )
    if not allowed:
        _log_slack_activity(
            event_type,
            channel,
            user_id,
            auth_cid,
            clean_text or "(empty)",
            guardrail_msg,
            [],
        )
        return guardrail_msg

    if not clean_text:
        reply_text = (
            f"Hi *{cand_info['name']}* (`{auth_cid}`, `{cand_info['email']}`)! "
            "You are signed in via your Slack email.\n"
            "• Ask about open vacancies (`give me a list of vacancies?`)\n"
            "• Check or manage *your own* application (`my application status`, `add Docker skill`, "
            "`reschedule my interview to 2026-12-26 at 14:00`, `withdraw my application`)."
        )
        _log_slack_activity(event_type, channel, user_id, auth_cid, "(empty)", reply_text, [])
        return reply_text

    if lower_text == "whoami":
        reply_text = (
            f"Signed in automatically via Slack email as *{cand_info['name']}* "
            f"(`{auth_cid}`, `{cand_info['email']}`)."
        )
        _log_slack_activity(event_type, channel, user_id, auth_cid, "whoami", reply_text, [])
        return reply_text

    if lower_text == "logout":
        clear_slack_session(user_id)
        _CONVERSATIONS.pop((channel, thread_ts), None)
        _PENDING_STATES.pop((channel, thread_ts), None)
        _USER_PENDING_CONV.pop((channel, user_id), None)
        reply_text = (
            f"Cleared active thread state for `{auth_cid}`. "
            "(Note: `#recruitment-desk` verifies your Slack email automatically on each message.)"
        )
        _log_slack_activity(event_type, channel, user_id, auth_cid, "logout", reply_text, [])
        return reply_text

    if lower_text == "login" or lower_text.startswith("login "):
        reply_text = (
            f"You are already authenticated automatically via your Slack email as *{cand_info['name']}* "
            f"(`{auth_cid}`, `{cand_info['email']}`). No password command is needed!"
        )
        _log_slack_activity(event_type, channel, user_id, auth_cid, "login", reply_text, [])
        return reply_text

    conv_key = (channel, thread_ts)
    if (
        conv_key not in _CONVERSATIONS
        and (channel, user_id) in _USER_PENDING_CONV
        and (
            mcp_client_bridge.is_confirmation_reply(clean_text)
            or mcp_client_bridge.is_cancellation_reply(clean_text)
        )
    ):
        conv_key = _USER_PENDING_CONV[(channel, user_id)]

    history = _CONVERSATIONS.get(conv_key, [])
    pending_state = _PENDING_STATES.setdefault(conv_key, {})
    try:
        reply_text, tool_logs, updated_history = mcp_client_bridge.run_mcp_gemini_turn(
            user_message=clean_text,
            history=history,
            eval_date_str=datetime.now().strftime("%Y-%m-%d"),
            authenticated_candidate_id=auth_cid,
            pending_state=pending_state,
        )
        _CONVERSATIONS[conv_key] = mcp_client_bridge._sanitized_history_tail(updated_history, max_items=16)
        if pending_state.get("pending_action") or pending_state.get("pending_actions"):
            _USER_PENDING_CONV[(channel, user_id)] = conv_key
        else:
            _USER_PENDING_CONV.pop((channel, user_id), None)
    except Exception as exc:
        logger.exception("Error running MCP Gemini turn")
        err_msg = mcp_client_bridge.unwrap_exception_message(exc)
        reply_text = f"Sorry, I encountered an error calling the MCP assistant: `{err_msg}`"
        tool_logs = []

    _log_slack_activity(
        event_type=event_type,
        channel=channel,
        user_id=user_id,
        candidate_id=auth_cid or "",
        user_message=clean_text,
        bot_reply=reply_text,
        tools_used=tool_logs,
    )
    return reply_text


def create_slack_app(bot_token: str) -> App:
    """Construct the slack_bolt App routing all candidate conversations to #recruitment-desk."""
    global _BOT_TOKEN_RUNTIME
    _BOT_TOKEN_RUNTIME = bot_token
    app = App(token=bot_token)
    recruitment_channel_id = resolve_recruitment_channel_id(bot_token)
    logger.info("Configured primary Slack channel #%s (id=%s)", TARGET_CHANNEL_NAME, recruitment_channel_id or "unresolved")

    @app.event("app_mention")
    def on_app_mention(event: dict[str, Any], say: Any) -> None:
        channel = event.get("channel", "")
        if recruitment_channel_id and channel != recruitment_channel_id:
            say(
                text=f"Please join <#{recruitment_channel_id}> (`#{TARGET_CHANNEL_NAME}`) — all Recruitment Desk conversations take place there.",
                thread_ts=event.get("thread_ts") or event.get("ts", ""),
            )
            return
        thread_ts = event.get("thread_ts") or event.get("ts", "")
        user_id = event.get("user", "unknown")
        raw_text = event.get("text", "")
        logger.info("Received app_mention in #%s (%s) from %s", TARGET_CHANNEL_NAME, channel, user_id)
        reply = handle_user_query("channel_mention", channel, thread_ts, user_id, raw_text, bot_token=bot_token)
        say(text=reply, thread_ts=thread_ts)

    @app.event("message")
    def on_message(event: dict[str, Any], say: Any) -> None:
        if event.get("subtype") or event.get("bot_id"):
            return

        channel = event.get("channel", "")
        channel_type = event.get("channel_type", "")

        # Redirect Apps DM conversations to #recruitment-desk
        if channel_type == "im":
            target_label = f"<#{recruitment_channel_id}>" if recruitment_channel_id else f"`#{TARGET_CHANNEL_NAME}`"
            say(
                text=(
                    f"Direct messages under Apps are disabled. Please chat in {target_label} — "
                    "all Recruitment Desk conversations and applied candidate updates happen there."
                )
            )
            return

        # Handle every message posted in #recruitment-desk (even without @mention)
        if recruitment_channel_id and channel == recruitment_channel_id:
            raw_text = event.get("text", "")
            # Avoid double-handling messages that explicitly @mention the bot (handled by app_mention)
            if re.search(r"<@[A-Z0-9]+>", raw_text):
                return
            thread_ts = event.get("thread_ts") or event.get("ts", "")
            user_id = event.get("user", "unknown")
            logger.info("Received channel message in #%s (%s) from %s", TARGET_CHANNEL_NAME, channel, user_id)
            reply = handle_user_query("channel_message", channel, thread_ts, user_id, raw_text, bot_token=bot_token)
            say(text=reply, thread_ts=thread_ts)

    return app


def _cleanup_pid() -> None:
    try:
        if PID_FILE.exists():
            PID_FILE.unlink()
    except OSError:
        pass


def main() -> int:
    load_dotenv(BASE_DIR / ".env")
    bot_token = os.getenv("SLACK_BOT_TOKEN", "").strip()
    app_token = os.getenv("SLACK_APP_TOKEN", "").strip()

    if not bot_token or not app_token:
        logger.error(
            "Missing SLACK_BOT_TOKEN (xoxb-...) or SLACK_APP_TOKEN (xapp-...) in .env. "
            "See MCP_README.md for Slack Socket Mode setup instructions."
        )
        return 1

    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    atexit.register(_cleanup_pid)

    def _handle_sig(_signum: int, _frame: Any) -> None:
        logger.info("Shutting down Slack Socket Mode bot...")
        _cleanup_pid()
        sys.exit(0)

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    logger.info("Starting Recruitment Desk Slack Socket Mode bot (#%s, MCP-backed)...", TARGET_CHANNEL_NAME)
    app = create_slack_app(bot_token)
    handler = SocketModeHandler(app, app_token)
    handler.start()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
