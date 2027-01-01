from __future__ import annotations

import argparse
import csv
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

# ---------------------------------------------------------------------------
# Paths & CSV Schemas (mirrors streamlit_app.py without modifying agent.py)
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent


def _data_dir() -> Path:
    override = os.getenv("RECRUITMENT_DATA_DIR", "").strip()
    return Path(override) if override else BASE_DIR


CANDIDATES_COLUMNS = ["candidate_id", "name", "email", "skills", "years"]
VACANCIES_COLUMNS = ["role_id", "role", "status", "closes", "description"]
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
WITHDRAWAL_REQUESTS_COLUMNS = [
    "request_id",
    "application_id",
    "candidate_id",
    "candidate_name",
    "role_applied",
    "reason",
    "requested_at",
    "approval_status",
    "reviewed_by",
    "reviewed_at",
]
RESCHEDULE_REQUESTS_COLUMNS = [
    "request_id",
    "application_id",
    "candidate_id",
    "candidate_name",
    "role_applied",
    "current_interview_date",
    "requested_interview_date",
    "reason",
    "requested_at",
    "approval_status",
    "reviewed_by",
    "reviewed_at",
]

TERMINAL_STATUSES = {"hired", "rejected", "withdrawn"}
SLOT_HOLDING_STATUSES = {"shortlisted", "interview_scheduled"}
OPEN_VACANCY_STATUSES = {"open", "opened", "available", "active"}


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


def _append_note(existing_notes: str, addition: str) -> str:
    base = (existing_notes or "").strip()
    extra = (addition or "").strip()
    if not extra:
        return base
    return f"{base} | {extra}" if base else extra


def _max_trailing_number(series: pd.Series, default: int = 0) -> int:
    max_num = default
    for val in series.astype(str):
        match = re.search(r"(\d+)$", val.strip())
        if match:
            max_num = max(max_num, int(match.group(1)))
    return max_num


def _normalize_slot_string(raw_value: str) -> str:
    text = (raw_value or "").strip()
    if not text:
        return ""
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(text, fmt)
            return dt.strftime("%Y-%m-%d %H:%M") if fmt == "%Y-%m-%d %H:%M" else dt.strftime("%Y-%m-%d")
        except ValueError:
            continue
    return text


def _candidate_has_used_slack_chat(candidate_id: str) -> bool:
    """Return True only if the candidate has sent inbound chat messages via Slack."""
    cid_low = (candidate_id or "").strip().lower()
    if not cid_low:
        return False
    act_path = _data_dir() / "slack_activity.csv"
    if not act_path.exists() or act_path.stat().st_size == 0:
        return False
    df = pd.read_csv(act_path, dtype=str, keep_default_na=False)
    if "candidate_id" not in df.columns or "event_type" not in df.columns:
        return False
    inbound = {"channel_message", "channel_mention", "dm", "app_mention"}
    mask = (df["candidate_id"].str.strip().str.lower() == cid_low) & (
        df["event_type"].str.strip().str.lower().isin(inbound)
    )
    return bool(mask.any())


def _notify_slack_hr(text: str, candidate_id: str = "") -> dict[str, Any]:
    """Post an optional HR notification to SLACK_HR_CHANNEL_ID if candidate used Slack chat."""
    if candidate_id and not _candidate_has_used_slack_chat(candidate_id):
        return {"sent": False, "reason": "Candidate has not used Slack chat"}
    load_dotenv(BASE_DIR / ".env")
    bot_token = os.getenv("SLACK_BOT_TOKEN", "").strip()
    hr_channel = os.getenv("SLACK_HR_CHANNEL_ID", "").strip()
    if not bot_token or not hr_channel:
        return {"sent": False, "reason": "SLACK_BOT_TOKEN or SLACK_HR_CHANNEL_ID not configured"}
    try:
        client = WebClient(token=bot_token)
        resp = client.chat_postMessage(channel=hr_channel, text=text)
        return {"sent": True, "channel": hr_channel, "ts": resp.get("ts", "")}
    except SlackApiError as exc:
        return {"sent": False, "reason": str(exc.response.get("error", exc))}
    except Exception as exc:
        return {"sent": False, "reason": str(exc)}


# ---------------------------------------------------------------------------
# MCP Server Definition
# ---------------------------------------------------------------------------
mcp = MCPServer(
    name="recruitment-desk",
    instructions=(
        "Recruitment Desk MCP Server providing candidate lookup, date-aware vacancy checking, "
        "skill updates, admin-queued withdrawal requests, slot-safe interview rescheduling, "
        "and Slack messaging tools."
    ),
)


def _assert_candidate_access(resolved_cid: str, auth_candidate_id: str) -> dict[str, Any] | None:
    """Enforce candidate ownership when auth_candidate_id is supplied."""
    auth_clean = (auth_candidate_id or "").strip().lower()
    if auth_clean and resolved_cid.strip().lower() != auth_clean:
        return {
            "error": (
                f"Access denied: you are signed in as {auth_candidate_id.strip()} and can only "
                "access or modify your own profile and applications."
            )
        }
    return None


@mcp.tool()
def get_candidate(candidate_id: str, auth_candidate_id: str = "") -> dict[str, Any]:
    """Look up a candidate's profile and applications by candidate ID, full/partial name, email, or application ID."""
    try:
        if (auth_candidate_id or "").strip() and (
            not isinstance(candidate_id, str) or not candidate_id.strip()
        ):
            candidate_id = auth_candidate_id.strip()

        if not isinstance(candidate_id, str) or not candidate_id.strip():
            return {"error": "candidate_id (ID, name, email, or application ID) must be a non-empty string"}

        data_dir = _data_dir()
        query = candidate_id.strip().lower()
        candidates_df = _load_csv_safe(data_dir / "candidates.csv", CANDIDATES_COLUMNS)
        apps_df = _load_csv_safe(data_dir / "applications.csv", APPLICATIONS_COLUMNS)

        # 1. Exact candidate_id or email match
        cand_matches = candidates_df[
            (candidates_df["candidate_id"].str.strip().str.lower() == query)
            | (candidates_df["email"].str.strip().str.lower() == query)
            | (candidates_df["name"].str.strip().str.lower() == query)
        ]

        # 2. Application ID lookup -> resolve candidate_id
        if cand_matches.empty and not apps_df.empty:
            app_id_hits = apps_df[apps_df["application_id"].str.strip().str.lower() == query]
            if not app_id_hits.empty:
                resolved_cid = app_id_hits.iloc[0]["candidate_id"].strip().lower()
                cand_matches = candidates_df[
                    candidates_df["candidate_id"].str.strip().str.lower() == resolved_cid
                ]

        # 3. Partial name match
        if cand_matches.empty:
            cand_matches = candidates_df[
                candidates_df["name"].str.strip().str.lower().str.contains(re.escape(query), na=False)
            ]

        # 4. Legacy hr_candidates.csv fallback
        if cand_matches.empty:
            legacy_path = data_dir / "hr_candidates.csv"
            if legacy_path.exists():
                legacy_df = _load_csv_safe(legacy_path, ["candidate_id", "name", "skills", "years"])
                cand_matches = legacy_df[
                    (legacy_df["candidate_id"].str.strip().str.lower() == query)
                    | (legacy_df["name"].str.strip().str.lower() == query)
                    | (legacy_df["name"].str.strip().str.lower().str.contains(re.escape(query), na=False))
                ]

        # 5. Fallback directly to applications.csv by candidate_name if no candidate profile row exists
        if cand_matches.empty:
            app_only = apps_df[
                (apps_df["candidate_name"].str.strip().str.lower() == query)
                | (apps_df["candidate_name"].str.strip().str.lower().str.contains(re.escape(query), na=False))
            ]
            if not app_only.empty:
                first = app_only.iloc[0]
                cid_found = first["candidate_id"].strip()
                denied = _assert_candidate_access(cid_found, auth_candidate_id)
                if denied:
                    return denied
                return {
                    "candidate_id": cid_found,
                    "name": first["candidate_name"].strip(),
                    "email": first["email"].strip(),
                    "skills": "",
                    "years": "",
                    "applications": app_only.to_dict(orient="records"),
                }
            if (auth_candidate_id or "").strip():
                denied = _assert_candidate_access(candidate_id, auth_candidate_id)
                if denied:
                    return denied
            return {"error": f"Candidate '{candidate_id.strip()}' not found"}

        if (auth_candidate_id or "").strip():
            auth_low = auth_candidate_id.strip().lower()
            own_matches = cand_matches[
                cand_matches["candidate_id"].str.strip().str.lower() == auth_low
            ]
            if own_matches.empty:
                return _assert_candidate_access(
                    cand_matches.iloc[0]["candidate_id"].strip(), auth_candidate_id
                ) or {"error": "Access denied."}
            cand_matches = own_matches

        if len(cand_matches) > 1:
            results = []
            for _, crow in cand_matches.iterrows():
                cid_val = crow["candidate_id"].strip()
                capps = apps_df[apps_df["candidate_id"].str.strip().str.lower() == cid_val.lower()]
                results.append(
                    {
                        "candidate_id": cid_val,
                        "name": crow["name"].strip(),
                        "email": crow["email"].strip() if "email" in crow else "",
                        "skills": crow["skills"].strip(),
                        "years": crow["years"].strip(),
                        "applications": capps.to_dict(orient="records"),
                    }
                )
            return {"matches": results, "count": len(results)}

        row = cand_matches.iloc[0]
        canonical_cid = row["candidate_id"].strip()
        denied = _assert_candidate_access(canonical_cid, auth_candidate_id)
        if denied:
            return denied
        app_matches = apps_df[apps_df["candidate_id"].str.strip().str.lower() == canonical_cid.lower()]
        return {
            "candidate_id": canonical_cid,
            "name": row["name"].strip(),
            "email": row["email"].strip() if "email" in row else "",
            "skills": row["skills"].strip(),
            "years": row["years"].strip(),
            "applications": app_matches.to_dict(orient="records"),
        }
    except Exception as exc:
        return {"error": str(exc)}


def _parse_closing_date(closes_text: str, eval_today: pd.Timestamp) -> pd.Timestamp:
    """Parse vacancy closing date with year support and Dec->Jan rollover handling."""
    clean = (closes_text or "").strip()
    if not clean:
        return pd.NaT
    if re.search(r"\b\d{4}\b", clean):
        return pd.to_datetime(clean, errors="coerce")
    parsed = pd.to_datetime(f"{clean} {eval_today.year}", errors="coerce")
    if pd.notna(parsed) and eval_today.month == 12 and parsed.month <= 2:
        next_year = pd.to_datetime(f"{clean} {eval_today.year + 1}", errors="coerce")
        if pd.notna(next_year):
            return next_year
    return parsed


def _evaluate_vacancy_row(row: pd.Series, eval_today: pd.Timestamp) -> dict[str, Any]:
    raw_status = row["status"].strip()
    closes_text = row["closes"].strip()
    parsed_date = _parse_closing_date(closes_text, eval_today)

    if raw_status.lower() in OPEN_VACANCY_STATUSES:
        if pd.notna(parsed_date) and parsed_date < eval_today:
            computed_status = "closed"
            reason = f"Deadline {closes_text} passed"
        elif pd.notna(parsed_date):
            computed_status = "open"
            reason = f"Open until {closes_text}"
        else:
            computed_status = "open"
            reason = f"Open ({closes_text})" if closes_text else "Open (no deadline specified)"
    else:
        computed_status = "closed"
        status_label = raw_status.lower() if raw_status else "closed"
        reason = f"Marked {status_label} ({closes_text})" if closes_text else f"Marked {status_label}"

    return {
        "role_id": row["role_id"].strip(),
        "role": row["role"].strip(),
        "status": raw_status,
        "computed_status": computed_status,
        "closes": closes_text,
        "reason": reason,
        "description": row["description"].strip(),
    }


def _all_evaluated_vacancies() -> list[dict[str, Any]]:
    data_dir = _data_dir()
    vac_path = data_dir / "vacancies.csv"
    if not vac_path.exists():
        vac_path = data_dir / "hr_vacancies.csv"
    vac_df = _load_csv_safe(vac_path, VACANCIES_COLUMNS)
    eval_today = pd.Timestamp(datetime.now().replace(hour=0, minute=0, second=0, microsecond=0))
    return [_evaluate_vacancy_row(row, eval_today) for _, row in vac_df.iterrows()]


@mcp.tool()
def list_open_vacancies() -> dict[str, Any]:
    """List all currently open and closed vacancies with role IDs, closing dates, and job descriptions."""
    try:
        all_rows = _all_evaluated_vacancies()
        open_roles = [r for r in all_rows if r["computed_status"] == "open"]
        closed_roles = [
            {"role_id": r["role_id"], "role": r["role"], "closes": r["closes"], "reason": r["reason"]}
            for r in all_rows
            if r["computed_status"] == "closed"
        ]
        return {
            "open_roles": open_roles,
            "open_count": len(open_roles),
            "closed_roles": closed_roles,
            "total_count": len(all_rows),
        }
    except Exception as exc:
        return {"error": str(exc)}


@mcp.tool()
def check_vacancy(role: str = "all") -> dict[str, Any]:
    """Check whether a specific job role is open/closed, or pass 'all'/'open' to list all open roles."""
    try:
        all_rows = _all_evaluated_vacancies()
        target = (role or "").strip().lower()
        if not target or target in {"all", "open", "list", "vacancies", "jobs", "roles", "any"}:
            open_roles = [r for r in all_rows if r["computed_status"] == "open"]
            closed_roles = [
                {"role_id": r["role_id"], "role": r["role"], "closes": r["closes"], "reason": r["reason"]}
                for r in all_rows
                if r["computed_status"] == "closed"
            ]
            return {
                "open_roles": open_roles,
                "open_count": len(open_roles),
                "closed_roles": closed_roles,
                "total_count": len(all_rows),
            }

        exact = [
            r
            for r in all_rows
            if r["role"].lower() == target or r["role_id"].lower() == target
        ]
        if exact:
            return exact[0]

        partial = [r for r in all_rows if target in r["role"].lower()]
        if len(partial) == 1:
            return partial[0]
        if len(partial) > 1:
            return {"matches": partial, "count": len(partial)}

        return {
            "error": f"Role '{role.strip()}' not found",
            "open_roles": [
                {"role_id": r["role_id"], "role": r["role"], "closes": r["closes"], "reason": r["reason"]}
                for r in all_rows
                if r["computed_status"] == "open"
            ],
            "available_roles": [r["role"] for r in all_rows if r["role"]],
        }
    except Exception as exc:
        return {"error": str(exc)}


@mcp.tool()
def update_skill(candidate_id: str, new_skill: str, auth_candidate_id: str = "") -> dict[str, Any]:
    """Record a new skill and timestamp in applications.csv notes and sync candidates.csv."""
    try:
        if (auth_candidate_id or "").strip() and (
            not isinstance(candidate_id, str) or not candidate_id.strip()
        ):
            candidate_id = auth_candidate_id.strip()

        if not isinstance(candidate_id, str) or not candidate_id.strip():
            return {"error": "candidate_id must be a non-empty string"}
        if not isinstance(new_skill, str) or not new_skill.strip():
            return {"error": "new_skill must be a non-empty string"}

        denied = _assert_candidate_access(candidate_id, auth_candidate_id)
        if denied:
            return denied

        data_dir = _data_dir()
        target_id = candidate_id.strip().lower()
        clean_skill = new_skill.strip()
        timestamp = datetime.now().isoformat(timespec="seconds")

        cand_path = data_dir / "candidates.csv"
        apps_path = data_dir / "applications.csv"
        candidates_df = _load_csv_safe(cand_path, CANDIDATES_COLUMNS)
        apps_df = _load_csv_safe(apps_path, APPLICATIONS_COLUMNS)

        cand_mask = candidates_df["candidate_id"].str.strip().str.lower() == target_id
        app_mask = apps_df["candidate_id"].str.strip().str.lower() == target_id

        if not cand_mask.any() and not app_mask.any():
            return {"error": f"No candidate or application found for candidate_id {candidate_id.strip()}"}

        matched_id = candidate_id.strip()
        updated_ids: list[str] = []

        if app_mask.any():
            for idx in apps_df.index[app_mask]:
                matched_id = apps_df.at[idx, "candidate_id"].strip()
                existing_note = apps_df.at[idx, "notes"].strip()
                entry = f"Skill added: {clean_skill} ({timestamp})"
                apps_df.at[idx, "notes"] = f"{existing_note}; {entry}" if existing_note else entry
                updated_ids.append(apps_df.at[idx, "application_id"].strip())
            _save_csv_safe(apps_df, apps_path, APPLICATIONS_COLUMNS)

        if cand_mask.any():
            for idx in candidates_df.index[cand_mask]:
                matched_id = candidates_df.at[idx, "candidate_id"].strip()
                skills = [s.strip() for s in candidates_df.at[idx, "skills"].split(",") if s.strip()]
                if clean_skill.lower() not in [s.lower() for s in skills]:
                    skills.append(clean_skill)
                    candidates_df.at[idx, "skills"] = ", ".join(skills)
            _save_csv_safe(candidates_df, cand_path, CANDIDATES_COLUMNS)

        return {
            "status": "updated",
            "candidate_id": matched_id,
            "new_skill": clean_skill,
            "time": timestamp,
            "updated_applications": updated_ids,
        }
    except Exception as exc:
        return {"error": str(exc)}


@mcp.tool()
def withdraw_application(candidate_id: str, reason: str, auth_candidate_id: str = "") -> dict[str, Any]:
    """Queue a withdrawal request in withdrawal_requests.csv for Admin Dashboard approval."""
    try:
        if (auth_candidate_id or "").strip() and (
            not isinstance(candidate_id, str) or not candidate_id.strip()
        ):
            candidate_id = auth_candidate_id.strip()

        if not isinstance(candidate_id, str) or not candidate_id.strip():
            return {"error": "candidate_id must be a non-empty string"}

        denied = _assert_candidate_access(candidate_id, auth_candidate_id)
        if denied:
            return denied

        data_dir = _data_dir()
        target_cid = candidate_id.strip().lower()
        clean_reason = reason.strip() if isinstance(reason, str) and reason.strip() else "Not provided"
        today_str = datetime.now().strftime("%Y-%m-%d")
        now_str = datetime.now().isoformat(timespec="seconds")

        apps_path = data_dir / "applications.csv"
        req_path = data_dir / "withdrawal_requests.csv"
        apps_df = _load_csv_safe(apps_path, APPLICATIONS_COLUMNS)
        requests_df = _load_csv_safe(req_path, WITHDRAWAL_REQUESTS_COLUMNS)

        matches = apps_df[apps_df["candidate_id"].str.strip().str.lower() == target_cid]
        if matches.empty:
            return {"error": f"No application found for candidate_id {candidate_id.strip()}"}

        eligible = matches[~matches["status"].str.strip().str.lower().isin(TERMINAL_STATUSES)]
        if eligible.empty:
            return {
                "status": "not_eligible",
                "message": "No active applications found (matching applications are already hired, rejected, or withdrawn).",
            }

        pending_app_ids = set(
            requests_df.loc[
                requests_df["approval_status"].str.strip().str.lower() == "pending", "application_id"
            ]
            .str.strip()
            .str.lower()
        )

        created_requests: list[dict[str, str]] = []
        already_pending: list[str] = []

        for _, row in eligible.iterrows():
            aid = row["application_id"].strip()
            if aid.lower() in pending_app_ids:
                already_pending.append(aid)
                continue

            next_num = _max_trailing_number(requests_df["request_id"], default=0) + 1
            req_id = f"WDR-{next_num:03d}"
            new_req = {
                "request_id": req_id,
                "application_id": aid,
                "candidate_id": row["candidate_id"].strip(),
                "candidate_name": row["candidate_name"].strip(),
                "role_applied": row["role_applied"].strip(),
                "reason": clean_reason,
                "requested_at": now_str,
                "approval_status": "pending",
                "reviewed_by": "",
                "reviewed_at": "",
            }
            requests_df = pd.concat([requests_df, pd.DataFrame([new_req])], ignore_index=True)
            created_requests.append(new_req)

            app_idx = apps_df.index[apps_df["application_id"].str.strip() == aid][0]
            apps_df.at[app_idx, "notes"] = _append_note(
                apps_df.at[app_idx, "notes"],
                f"[{today_str}] Withdrawal requested ({req_id}, pending admin approval): {clean_reason}",
            )

        if created_requests:
            _save_csv_safe(requests_df, req_path, WITHDRAWAL_REQUESTS_COLUMNS)
            _save_csv_safe(apps_df, apps_path, APPLICATIONS_COLUMNS)
            summary = ", ".join(f"{r['request_id']} ({r['application_id']} - {r['role_applied']})" for r in created_requests)
            _notify_slack_hr(
                f":bell: *Pending Withdrawal Request* for `{created_requests[0]['candidate_id']}` "
                f"({created_requests[0]['candidate_name']}): {summary}\n"
                f"Reason: _{clean_reason}_\nApprove or reject in the Admin Dashboard.",
                candidate_id=created_requests[0]["candidate_id"],
            )

        return {
            "status": "pending_admin_approval",
            "created_requests": created_requests,
            "already_pending": already_pending,
            "message": "Withdrawal request submitted. An admin user must approve it in the Admin Dashboard.",
        }
    except Exception as exc:
        return {"error": str(exc)}


@mcp.tool()
def reschedule_interview(
    candidate_id: str,
    interview_date: str,
    interview_time: str,
    reason: str = "",
    auth_candidate_id: str = "",
) -> dict[str, Any]:
    """Queue an interview reschedule request in reschedule_requests.csv for Admin Dashboard confirmation without overbooking."""
    try:
        if (auth_candidate_id or "").strip() and (
            not isinstance(candidate_id, str) or not candidate_id.strip()
        ):
            candidate_id = auth_candidate_id.strip()

        if not isinstance(candidate_id, str) or not candidate_id.strip():
            return {"error": "candidate_id must be a non-empty string"}

        denied = _assert_candidate_access(candidate_id, auth_candidate_id)
        if denied:
            return denied
        if not isinstance(interview_date, str) or not interview_date.strip():
            return {"error": "interview_date must be a non-empty string (YYYY-MM-DD)"}
        if not isinstance(interview_time, str) or not interview_time.strip():
            return {"error": "interview_time must be a non-empty string (HH:MM)"}

        parsed_date = None
        for date_fmt in ("%Y-%m-%d", "%d-%m-%Y", "%Y/%m/%d"):
            try:
                parsed_date = datetime.strptime(interview_date.strip(), date_fmt).date()
                break
            except ValueError:
                continue
        if parsed_date is None:
            return {"error": f"Invalid interview_date '{interview_date}'. Use YYYY-MM-DD format."}

        parsed_time = None
        for time_fmt in ("%H:%M", "%I:%M %p", "%I:%M%p", "%H:%M:%S"):
            try:
                parsed_time = datetime.strptime(interview_time.strip().upper(), time_fmt).time()
                break
            except ValueError:
                continue
        if parsed_time is None:
            return {"error": f"Invalid interview_time '{interview_time}'. Use HH:MM (24-hour) or HH:MM AM/PM."}

        new_date_str = parsed_date.strftime("%Y-%m-%d")
        new_time_str = parsed_time.strftime("%H:%M")
        new_slot = f"{new_date_str} {new_time_str}"
        clean_reason = reason.strip() if isinstance(reason, str) and reason.strip() else "Candidate requested reschedule via chat/Slack"

        data_dir = _data_dir()
        apps_path = data_dir / "applications.csv"
        req_path = data_dir / "reschedule_requests.csv"
        apps_df = _load_csv_safe(apps_path, APPLICATIONS_COLUMNS)
        requests_df = _load_csv_safe(req_path, RESCHEDULE_REQUESTS_COLUMNS)

        target_id = candidate_id.strip().lower()
        matches = apps_df[apps_df["candidate_id"].str.strip().str.lower() == target_id]
        if matches.empty:
            return {"error": f"No application found for candidate_id {candidate_id.strip()}"}

        eligible = matches[matches["status"].str.strip().str.lower().isin(SLOT_HOLDING_STATUSES)]
        if eligible.empty:
            statuses = ", ".join(sorted({s.strip() for s in matches["status"].tolist()}))
            return {
                "error": (
                    f"No application in 'shortlisted' or 'interview_scheduled' stage found for "
                    f"{candidate_id.strip()} (current status: {statuses})."
                )
            }

        # Prevent overbooking against booked applications and pending reschedule requests
        for _, row in apps_df.iterrows():
            if (
                row["candidate_id"].strip().lower() != target_id
                and row["status"].strip().lower() in SLOT_HOLDING_STATUSES
                and _normalize_slot_string(row["interview_date"]) == new_slot
            ):
                return {
                    "error": (
                        f"Slot {new_slot} is already booked by {row['application_id'].strip()} "
                        f"({row['candidate_name'].strip()}). Please choose another date or time."
                    )
                }

        for _, req_row in requests_df.iterrows():
            if (
                req_row["approval_status"].strip().lower() == "pending"
                and req_row["candidate_id"].strip().lower() != target_id
                and _normalize_slot_string(req_row["requested_interview_date"]) == new_slot
            ):
                return {
                    "error": (
                        f"Slot {new_slot} is already requested and pending admin confirmation for "
                        f"{req_row['application_id'].strip()}. Please choose another date or time."
                    )
                }

        pending_app_ids = set(
            requests_df.loc[
                requests_df["approval_status"].str.strip().str.lower() == "pending", "application_id"
            ]
            .str.strip()
            .str.lower()
        )

        today_str = datetime.now().strftime("%Y-%m-%d")
        now_str = datetime.now().isoformat(timespec="seconds")
        created_requests: list[dict[str, str]] = []
        already_pending: list[str] = []
        matched_id = candidate_id.strip()

        for idx in eligible.index:
            matched_id = apps_df.at[idx, "candidate_id"].strip()
            aid = apps_df.at[idx, "application_id"].strip()
            if aid.lower() in pending_app_ids:
                already_pending.append(aid)
                continue

            next_num = _max_trailing_number(requests_df["request_id"], default=0) + 1
            req_id = f"RSC-{next_num:03d}"
            curr_slot = apps_df.at[idx, "interview_date"].strip()
            new_req = {
                "request_id": req_id,
                "application_id": aid,
                "candidate_id": matched_id,
                "candidate_name": apps_df.at[idx, "candidate_name"].strip(),
                "role_applied": apps_df.at[idx, "role_applied"].strip(),
                "current_interview_date": curr_slot,
                "requested_interview_date": new_slot,
                "reason": clean_reason,
                "requested_at": now_str,
                "approval_status": "pending",
                "reviewed_by": "",
                "reviewed_at": "",
            }
            requests_df = pd.concat([requests_df, pd.DataFrame([new_req])], ignore_index=True)
            created_requests.append(new_req)

            apps_df.at[idx, "notes"] = _append_note(
                apps_df.at[idx, "notes"],
                f"[{today_str}] Reschedule to {new_slot} requested via MCP ({req_id}, pending admin confirmation): {clean_reason}",
            )

        if created_requests:
            _save_csv_safe(requests_df, req_path, RESCHEDULE_REQUESTS_COLUMNS)
            _save_csv_safe(apps_df, apps_path, APPLICATIONS_COLUMNS)
            summary = ", ".join(
                f"{r['request_id']} ({r['application_id']} -> {r['requested_interview_date']})"
                for r in created_requests
            )
            _notify_slack_hr(
                f":calendar: *Pending Interview Reschedule Request* for `{matched_id}` "
                f"({created_requests[0]['candidate_name']}): {summary}\n"
                "Confirm or decline in the Admin Dashboard.",
                candidate_id=matched_id,
            )

        return {
            "status": "pending_admin_approval",
            "candidate_id": matched_id,
            "interview_date": new_date_str,
            "interview_time": new_time_str,
            "requested_interview_datetime": new_slot,
            "created_requests": created_requests,
            "already_pending": already_pending,
            "message": "Reschedule request submitted. An admin user must confirm it in the Admin Dashboard before your interview slot changes.",
        }
    except Exception as exc:
        return {"error": str(exc)}


@mcp.tool()
def post_slack_message(channel: str, text: str) -> dict[str, Any]:
    """Post a message to a Slack channel using SLACK_BOT_TOKEN."""
    load_dotenv(BASE_DIR / ".env")
    token = os.getenv("SLACK_BOT_TOKEN", "").strip()
    if not token:
        return {"error": "SLACK_BOT_TOKEN is not configured in .env"}
    if not isinstance(channel, str) or not channel.strip():
        return {"error": "channel must be a non-empty Slack channel ID (e.g. C0123456789)"}
    if not isinstance(text, str) or not text.strip():
        return {"error": "text must be a non-empty string"}
    try:
        client = WebClient(token=token)
        resp = client.chat_postMessage(channel=channel.strip(), text=text.strip())
        return {
            "status": "sent",
            "channel": resp.get("channel", channel.strip()),
            "ts": resp.get("ts", ""),
        }
    except SlackApiError as exc:
        return {"error": str(exc.response.get("error", exc))}
    except Exception as exc:
        return {"error": str(exc)}


@mcp.tool()
def list_slack_channels() -> dict[str, Any]:
    """List public and private Slack channels accessible to the Recruitment Desk bot."""
    load_dotenv(BASE_DIR / ".env")
    token = os.getenv("SLACK_BOT_TOKEN", "").strip()
    if not token:
        return {"error": "SLACK_BOT_TOKEN is not configured in .env"}
    try:
        client = WebClient(token=token)
        resp = client.conversations_list(types="public_channel,private_channel", limit=100)
        channels = [
            {
                "id": ch.get("id", ""),
                "name": ch.get("name", ""),
                "is_private": bool(ch.get("is_private", False)),
                "is_member": bool(ch.get("is_member", False)),
            }
            for ch in resp.get("channels", [])
        ]
        return {"channels": channels, "count": len(channels)}
    except SlackApiError as exc:
        return {"error": str(exc.response.get("error", exc))}
    except Exception as exc:
        return {"error": str(exc)}


@mcp.tool()
def run_auto_recruitment_pipeline(
    evaluate_without_cv: bool = False,
    finalize_due_interviews: bool = False,
) -> dict[str, Any]:
    """Run automated pipeline progression (closed roles, CV/profile scoring, shortlisting, slot booking, due interview outcomes)."""
    try:
        data_dir = _data_dir()
        eval_today = pd.Timestamp(datetime.now().replace(hour=0, minute=0, second=0, microsecond=0))
        today_str = eval_today.strftime("%Y-%m-%d")

        apps_path = data_dir / "applications.csv"
        cands_path = data_dir / "candidates.csv"
        logs_path = data_dir / "candidate_status_logs.csv"
        apps_df = _load_csv_safe(apps_path, APPLICATIONS_COLUMNS)
        cands_df = _load_csv_safe(cands_path, CANDIDATES_COLUMNS)
        log_cols = [
            "log_id",
            "timestamp",
            "candidate_id",
            "candidate_name",
            "application_id",
            "role_applied",
            "old_status",
            "new_status",
            "interview_date",
            "changed_by",
            "source",
            "details",
        ]
        logs_df = _load_csv_safe(logs_path, log_cols)

        all_vacs = _all_evaluated_vacancies()
        vac_by_role = {v["role"].strip().lower(): v for v in all_vacs}
        cand_map = {
            r["candidate_id"].strip().lower(): r for _, r in cands_df.iterrows() if r["candidate_id"].strip()
        }

        def next_free_slot(df_ref: pd.DataFrame, exclude_aid: str) -> str:
            slots = ["09:00", "09:30", "10:00", "10:30", "11:00", "11:30", "14:00", "15:00", "16:00"]
            booked = {
                _normalize_slot_string(r["interview_date"])
                for _, r in df_ref.iterrows()
                if r["application_id"].strip() != exclude_aid
                and r["status"].strip().lower() in SLOT_HOLDING_STATUSES
                and r["interview_date"].strip()
            }
            for day_off in range(1, 21):
                dstr = (eval_today.date() + timedelta(days=day_off)).strftime("%Y-%m-%d")
                for tstr in slots:
                    cand_slot = f"{dstr} {tstr}"
                    if cand_slot not in booked:
                        return cand_slot
            return f"{(eval_today.date() + timedelta(days=1)).strftime('%Y-%m-%d')} 09:00"

        def score_text_vs_jd(text_val: str, jd_text: str, role_title: str) -> float:
            stopwords = {"and", "the", "for", "with", "using", "in", "of", "to", "a", "an", "on"}
            req_skills: list[str] = []
            for ln in (jd_text or "").splitlines():
                if ln.strip().lower().startswith(("required skills:", "skills:", "core skills:")):
                    for part in re.split(r"[,;|•]+", ln.split(":", 1)[1]):
                        if part.strip():
                            req_skills.append(part.strip().lower())
            if not req_skills:
                req_skills = [
                    tok
                    for tok in re.findall(r"[a-zA-Z0-9+#./-]+", f"{role_title} {jd_text}".lower())
                    if len(tok) >= 2 and tok not in stopwords
                ][:12]
            norm_text = re.sub(r"\s+", " ", (text_val or "").lower())
            text_toks = set(re.findall(r"[a-z0-9+#./-]+", norm_text))
            matched = 0
            for sk in req_skills:
                if re.search(r"(?<![a-z0-9])" + re.escape(sk) + r"(?![a-z0-9])", norm_text):
                    matched += 1
            cov = matched / max(len(req_skills), 1)
            jd_kw = {t for t in re.findall(r"[a-z0-9+#./-]+", jd_text.lower()) if len(t) >= 3 and t not in stopwords}
            kw_ov = (len(jd_kw & text_toks) / len(jd_kw)) if jd_kw else cov
            return round(min(100.0, max(0.0, (0.75 * cov + 0.25 * min(1.0, kw_ov / 0.45)) * 100.0)), 1)

        def read_cv_text(cv_name: str) -> str:
            if not cv_name:
                return ""
            cpath = data_dir / "uploaded_cvs" / cv_name
            if not cpath.exists():
                return ""
            ext = cpath.suffix.lower()
            try:
                if ext == ".pdf":
                    import pypdf

                    return "\n".join(p.extract_text() or "" for p in pypdf.PdfReader(str(cpath)).pages).strip()
                if ext == ".docx":
                    import docx

                    return "\n".join(p.text for p in docx.Document(str(cpath)).paragraphs if p.text.strip()).strip()
                return cpath.read_text(encoding="utf-8", errors="replace").strip()
            except Exception:
                return ""

        def add_log(row_obj: pd.Series, old_s: str, new_s: str, slot_s: str, src: str, detail_s: str) -> None:
            nonlocal logs_df
            n = _max_trailing_number(logs_df["log_id"], default=0) + 1
            logs_df = pd.concat(
                [
                    logs_df,
                    pd.DataFrame(
                        [
                            {
                                "log_id": f"LOG-{n:03d}",
                                "timestamp": datetime.now().isoformat(timespec="seconds"),
                                "candidate_id": row_obj["candidate_id"].strip(),
                                "candidate_name": row_obj["candidate_name"].strip(),
                                "application_id": row_obj["application_id"].strip(),
                                "role_applied": row_obj["role_applied"].strip(),
                                "old_status": old_s,
                                "new_status": new_s,
                                "interview_date": slot_s if new_s in SLOT_HOLDING_STATUSES else "",
                                "changed_by": "mcp_auto_pipeline",
                                "source": src,
                                "details": detail_s,
                            }
                        ]
                    ),
                ],
                ignore_index=True,
            )

        events: list[dict[str, Any]] = []
        dirty = False

        for idx in apps_df.index:
            st_cur = apps_df.at[idx, "status"].strip().lower()
            if st_cur in TERMINAL_STATUSES:
                continue
            aid = apps_df.at[idx, "application_id"].strip()
            cid = apps_df.at[idx, "candidate_id"].strip()
            role = apps_df.at[idx, "role_applied"].strip()
            vac = vac_by_role.get(role.lower(), {"computed_status": "closed", "description": role})
            is_open = vac["computed_status"] == "open"
            jd = vac.get("description", role)
            slot_cur = apps_df.at[idx, "interview_date"].strip()
            cv_file = apps_df.at[idx, "cv_filename"].strip()
            notes_cur = apps_df.at[idx, "notes"]

            if st_cur in {"submitted", "under_review"} and not is_open:
                note_s = f"[{today_str}] MCP Auto-Pilot: Vacancy '{role}' closed -> rejected"
                apps_df.at[idx, "status"] = "rejected"
                apps_df.at[idx, "interview_date"] = ""
                apps_df.at[idx, "notes"] = _append_note(notes_cur, note_s)
                add_log(apps_df.loc[idx], st_cur, "rejected", "", "mcp_auto_closed_role", note_s)
                events.append({"application_id": aid, "from": st_cur, "to": "rejected", "reason": "Vacancy closed"})
                dirty = True
                continue

            if st_cur in {"submitted", "under_review"}:
                cv_txt = read_cv_text(cv_file)
                if cv_txt or evaluate_without_cv:
                    cand = cand_map.get(cid.lower(), {})
                    basis = cv_txt or f"Skills: {cand.get('skills', '')} Years: {cand.get('years', '')} {notes_cur}"
                    pct = score_text_vs_jd(basis, jd, role)
                    if pct > 75.0:
                        slot_new = slot_cur or next_free_slot(apps_df, aid)
                        apps_df.at[idx, "status"] = "interview_scheduled"
                        apps_df.at[idx, "interview_date"] = slot_new
                        apps_df.at[idx, "cv_match_pct"] = f"{pct:.1f}"
                        note_s = f"[{today_str}] MCP Auto-Pilot ({pct:.1f}% > 75%) -> shortlisted -> interview_scheduled ({slot_new})"
                        apps_df.at[idx, "notes"] = _append_note(notes_cur, note_s)
                        if st_cur == "submitted":
                            add_log(apps_df.loc[idx], "submitted", "under_review", "", "mcp_auto_review", note_s)
                        add_log(apps_df.loc[idx], "under_review", "shortlisted", slot_new, "mcp_auto_review", note_s)
                        add_log(apps_df.loc[idx], "shortlisted", "interview_scheduled", slot_new, "mcp_auto_review", note_s)
                        events.append({"application_id": aid, "from": st_cur, "to": "interview_scheduled", "score": pct})
                    else:
                        apps_df.at[idx, "status"] = "rejected"
                        apps_df.at[idx, "interview_date"] = ""
                        apps_df.at[idx, "cv_match_pct"] = f"{pct:.1f}"
                        note_s = f"[{today_str}] MCP Auto-Pilot ({pct:.1f}% <= 75%) -> rejected"
                        apps_df.at[idx, "notes"] = _append_note(notes_cur, note_s)
                        if st_cur == "submitted":
                            add_log(apps_df.loc[idx], "submitted", "under_review", "", "mcp_auto_review", note_s)
                        add_log(apps_df.loc[idx], "under_review", "rejected", "", "mcp_auto_review", note_s)
                        events.append({"application_id": aid, "from": st_cur, "to": "rejected", "score": pct})
                    dirty = True
                continue

            if st_cur == "shortlisted":
                slot_new = slot_cur or next_free_slot(apps_df, aid)
                apps_df.at[idx, "status"] = "interview_scheduled"
                apps_df.at[idx, "interview_date"] = slot_new
                note_s = f"[{today_str}] MCP Auto-Pilot scheduled shortlisted application -> {slot_new}"
                apps_df.at[idx, "notes"] = _append_note(notes_cur, note_s)
                add_log(apps_df.loc[idx], "shortlisted", "interview_scheduled", slot_new, "mcp_auto_schedule", note_s)
                events.append({"application_id": aid, "from": "shortlisted", "to": "interview_scheduled", "interview_date": slot_new})
                dirty = True
                continue

            if finalize_due_interviews and st_cur == "interview_scheduled" and slot_cur:
                date_part = slot_cur.split()[0]
                try:
                    slot_dt = datetime.strptime(date_part, "%Y-%m-%d").date()
                except ValueError:
                    slot_dt = eval_today.date() + timedelta(days=1)
                if slot_dt <= eval_today.date():
                    pct_str = apps_df.at[idx, "cv_match_pct"].strip()
                    if pct_str:
                        pct = float(pct_str)
                    else:
                        cand = cand_map.get(cid.lower(), {})
                        cv_txt = read_cv_text(cv_file)
                        basis = cv_txt or f"Skills: {cand.get('skills', '')} Years: {cand.get('years', '')} {notes_cur}"
                        pct = score_text_vs_jd(basis, jd, role)
                        apps_df.at[idx, "cv_match_pct"] = f"{pct:.1f}"
                    nxt = "hired" if (is_open and pct > 75.0) else "rejected"
                    apps_df.at[idx, "status"] = nxt
                    note_s = f"[{today_str}] MCP Auto-Pilot finalized interview ({slot_cur}, {pct:.1f}%) -> {nxt}"
                    apps_df.at[idx, "notes"] = _append_note(notes_cur, note_s)
                    add_log(apps_df.loc[idx], "interview_scheduled", nxt, slot_cur, "mcp_auto_interview", note_s)
                    events.append({"application_id": aid, "from": "interview_scheduled", "to": nxt, "score": pct})
                    dirty = True

        if dirty:
            _save_csv_safe(apps_df, apps_path, APPLICATIONS_COLUMNS)
            _save_csv_safe(logs_df, logs_path, log_cols)

        return {"status": "completed", "processed_count": len(events), "transitions": events}
    except Exception as exc:
        return {"error": str(exc)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Recruitment Desk MCP Server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default="stdio",
        help="MCP transport protocol (default: stdio)",
    )
    args = parser.parse_args()
    mcp.run(transport=args.transport)
