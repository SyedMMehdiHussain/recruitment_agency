from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import smtplib
import subprocess
import sys
import zipfile
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

import docx
import pandas as pd
import pypdf
import streamlit as st
from dotenv import load_dotenv

import mcp_client_bridge

# ---------------------------------------------------------------------------
# Paths & CSV Schemas
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
CANDIDATES_PATH = BASE_DIR / "candidates.csv"
VACANCIES_PATH = BASE_DIR / "vacancies.csv"
APPLICATIONS_PATH = BASE_DIR / "applications.csv"
WITHDRAWALS_PATH = BASE_DIR / "withdrawals.csv"
ADMIN_USERS_PATH = BASE_DIR / "admin_users.csv"
CANDIDATE_USERS_PATH = BASE_DIR / "candidate_users.csv"
WITHDRAWAL_REQUESTS_PATH = BASE_DIR / "withdrawal_requests.csv"
RESCHEDULE_REQUESTS_PATH = BASE_DIR / "reschedule_requests.csv"
EMAIL_LOGS_PATH = BASE_DIR / "email_logs.csv"
SLACK_ACTIVITY_PATH = BASE_DIR / "slack_activity.csv"
SLACK_SESSIONS_PATH = BASE_DIR / "slack_sessions.csv"
PORTAL_NOTIFICATIONS_PATH = BASE_DIR / "portal_notifications.csv"
CANDIDATE_STATUS_LOGS_PATH = BASE_DIR / "candidate_status_logs.csv"
AUTOMATION_CONFIG_PATH = BASE_DIR / "automation_config.json"
SLACK_BOT_PATH = BASE_DIR / "slack_bot.py"
SLACK_PID_FILE = BASE_DIR / ".slack_bot.pid"
SLACK_LOG_FILE = BASE_DIR / "slack_bot.log"
UPLOADED_CVS_DIR = BASE_DIR / "uploaded_cvs"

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
ADMIN_USERS_COLUMNS = ["username", "full_name", "password_hash", "created_at"]
CANDIDATE_USERS_COLUMNS = ["candidate_id", "email", "name", "password_hash", "created_at"]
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
EMAIL_LOGS_COLUMNS = [
    "email_id",
    "application_id",
    "candidate_id",
    "to_email",
    "subject",
    "body",
    "delivery_status",
    "sent_at",
]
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
SLACK_SESSIONS_COLUMNS = ["slack_user_id", "candidate_id", "email", "name", "logged_in_at"]
PORTAL_NOTIFICATIONS_COLUMNS = ["timestamp", "candidate_id", "source", "message", "tools_used"]
CANDIDATE_STATUS_LOGS_COLUMNS = [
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

# Pipeline: submitted -> under_review -> shortlisted / rejected -> interview_scheduled -> hired / rejected
PIPELINE_STAGES = [
    "submitted",
    "under_review",
    "shortlisted",
    "interview_scheduled",
    "hired",
]

APPLICATION_STATUSES = [
    "submitted",
    "under_review",
    "shortlisted",
    "rejected",
    "interview_scheduled",
    "hired",
    "withdrawn",
]

ALLOWED_STATUS_TRANSITIONS: dict[str, list[str]] = {
    "submitted": ["submitted", "under_review"],
    "under_review": ["under_review", "shortlisted", "rejected"],
    "shortlisted": ["shortlisted", "interview_scheduled", "rejected"],
    "interview_scheduled": ["interview_scheduled", "hired", "rejected"],
    "hired": ["hired"],
    "rejected": ["rejected"],
    "withdrawn": ["withdrawn"],
}

TERMINAL_STATUSES = {"hired", "rejected", "withdrawn"}
ACTIVE_STATUSES = {"submitted", "under_review", "shortlisted", "interview_scheduled"}
SLOT_HOLDING_STATUSES = {"shortlisted", "interview_scheduled"}
OPEN_VACANCY_STATUSES = {"open", "opened", "available", "active"}
SLACK_INBOUND_CHAT_EVENTS = {"channel_message", "channel_mention", "dm", "app_mention"}
CV_SHORTLIST_THRESHOLD = 75.0

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

INTERVIEW_TIME_SLOTS = [
    "09:00",
    "09:30",
    "10:00",
    "10:30",
    "11:00",
    "11:30",
    "12:00",
    "13:00",
    "13:30",
    "14:00",
    "14:30",
    "15:00",
    "15:30",
    "16:00",
    "16:30",
    "17:00",
]

DEFAULT_ROLE_DESCRIPTIONS: dict[str, str] = {
    "react developer": (
        "Role Overview: Build responsive, accessible web applications using modern React and TypeScript.\n"
        "Key Responsibilities: Architect reusable UI components, integrate REST and GraphQL APIs, "
        "optimize frontend performance, and write unit and integration tests.\n"
        "Required Skills: React, TypeScript, JavaScript, Next.js, HTML5, CSS3, Redux, REST APIs, Jest, Git"
    ),
    "data analyst": (
        "Role Overview: Transform business and HR datasets into actionable dashboards and executive insights.\n"
        "Key Responsibilities: Write optimized SQL queries, build automated reporting pipelines, "
        "design Power BI or Tableau visualizations, and partner with stakeholders on KPIs.\n"
        "Required Skills: SQL, Python, Excel, Power BI, Tableau, Data Analysis, Statistical Modeling, Reporting"
    ),
    "hr officer": (
        "Role Overview: Lead end-to-end recruitment, onboarding, employee relations, and HR operations.\n"
        "Key Responsibilities: Manage full-cycle recruiting, screen candidates, coordinate interviews, "
        "maintain HRIS and ATS records, and ensure policy and payroll compliance.\n"
        "Required Skills: Talent Acquisition, Recruitment, Onboarding, HRIS, Employee Relations, "
        "ATS Management, Policy Compliance, Payroll, Interviews, Communication"
    ),
    "ceo": (
        "Role Overview: Provide executive leadership, company vision, and strategic growth across all divisions.\n"
        "Key Responsibilities: Define corporate strategy, lead executive teams, manage board and investor "
        "relations, drive P&L performance, and foster organizational culture.\n"
        "Required Skills: Executive Leadership, Corporate Strategy, P&L Management, Board Relations, "
        "Fundraising, Operations, Stakeholder Management, Business Development"
    ),
    "cfo": (
        "Role Overview: Oversee financial strategy, budgeting, forecasting, risk management, and compliance.\n"
        "Key Responsibilities: Lead FP&A, oversee audits and GAAP/IFRS reporting, manage cash flow and "
        "capital allocation, and advise the CEO and board on financial performance.\n"
        "Required Skills: Financial Modeling, FP&A, Budgeting, Forecasting, GAAP, IFRS, Audit, "
        "Risk Management, Capital Allocation, Corporate Finance, Excel"
    ),
    "ml engineer": (
        "Role Overview: Design, train, deploy, and monitor production machine learning systems at scale.\n"
        "Key Responsibilities: Build ML training and inference pipelines, optimize deep learning and NLP "
        "models, manage MLOps workflows, and deploy containerized services.\n"
        "Required Skills: Python, Machine Learning, Deep Learning, PyTorch, TensorFlow, Scikit-learn, "
        "MLOps, Docker, Kubernetes, SQL, NLP"
    ),
    "spring boot developer": (
        "Role Overview: Develop scalable, secure enterprise backend microservices using Java and Spring Boot.\n"
        "Key Responsibilities: Design RESTful APIs, manage JPA/Hibernate persistence, integrate Kafka or "
        "messaging queues, write JUnit tests, and deploy containerized microservices.\n"
        "Required Skills: Java, Spring Boot, Microservices, REST APIs, Hibernate, JPA, SQL, PostgreSQL, "
        "Maven, Docker, JUnit, Git"
    ),
    "data scientist": (
        "Role Overview: Apply statistical modeling, experimentation, and machine learning to solve product problems.\n"
        "Key Responsibilities: Perform exploratory data analysis, design A/B tests, build predictive models "
        "in Python, and communicate findings to product and engineering leaders.\n"
        "Required Skills: Python, SQL, Machine Learning, Statistics, Pandas, Scikit-learn, "
        "Data Visualization, A/B Testing, Feature Engineering, Predictive Modeling"
    ),
    "backend dev": (
        "Role Overview: Build reliable, high-throughput backend APIs, data services, and cloud infrastructure.\n"
        "Key Responsibilities: Architect REST/GraphQL endpoints, optimize relational and NoSQL databases, "
        "implement authentication and caching, and maintain CI/CD pipelines.\n"
        "Required Skills: Python, Node.js, Java, REST APIs, SQL, PostgreSQL, Redis, Docker, "
        "Microservices, Git, CI/CD"
    ),
}

SEED_CANDIDATES = [
    {"candidate_id": "C-001", "name": "Ayesha Khan", "email": "ayesha.khan@example.com", "skills": "React, TypeScript, Next.js, Tailwind CSS", "years": "3"},
    {"candidate_id": "C-002", "name": "Bilal Ahmed", "email": "bilal.ahmed@example.com", "skills": "SQL, Python, Excel, HR Analytics, Power BI", "years": "4"},
    {"candidate_id": "C-003", "name": "Zainab Raza", "email": "zainab.raza@example.com", "skills": "Talent Acquisition, Onboarding, HRIS, Employee Relations", "years": "5"},
    {"candidate_id": "C-004", "name": "Usman Tariq", "email": "usman.tariq@example.com", "skills": "JavaScript, React, Node.js, Recruitment Coordination", "years": "2"},
    {"candidate_id": "C-005", "name": "Fatima Noor", "email": "fatima.noor@example.com", "skills": "Full-Cycle Recruiting, Policy Compliance, Payroll, Interviews", "years": "4"},
    {"candidate_id": "C-006", "name": "Hamza Siddiqui", "email": "hamza.siddiqui@example.com", "skills": "SQL, Python, Tableau, Statistical Modeling", "years": "3"},
    {"candidate_id": "C-007", "name": "Sara Malik", "email": "sara.malik@example.com", "skills": "React, Redux, GraphQL, Jest", "years": "4"},
    {"candidate_id": "C-008", "name": "Omer Farooq", "email": "omer.farooq@example.com", "skills": "HR Operations, Sourcing, ATS Management, Communication", "years": "2"},
    {"candidate_id": "C-009", "name": "Hina Javed", "email": "hina.javed@example.com", "skills": "React, JavaScript, HTML5, CSS3, REST APIs", "years": "3"},
    {"candidate_id": "C-010", "name": "Kamran Yousuf", "email": "kamran.yousuf@example.com", "skills": "Recruitment, Screening, Training & Development, MS Office", "years": "3"},
]

SEED_VACANCIES = [
    {"role_id": "JOB-001", "role": "React developer", "status": "open", "closes": "31 December", "description": DEFAULT_ROLE_DESCRIPTIONS["react developer"]},
    {"role_id": "JOB-002", "role": "Data analyst", "status": "closed", "closes": "filled on 10 November", "description": DEFAULT_ROLE_DESCRIPTIONS["data analyst"]},
    {"role_id": "JOB-003", "role": "HR officer", "status": "open", "closes": "31 December", "description": DEFAULT_ROLE_DESCRIPTIONS["hr officer"]},
    {"role_id": "JOB-004", "role": "Data Scientist", "status": "open", "closes": "31 December", "description": DEFAULT_ROLE_DESCRIPTIONS["data scientist"]},
]

SEED_APPLICATIONS = [
    {
        "application_id": "APP-1001",
        "candidate_id": "C-001",
        "candidate_name": "Ayesha Khan",
        "email": "ayesha.khan@example.com",
        "role_applied": "React developer",
        "applied_date": "2026-11-18",
        "status": "withdrawn",
        "interview_date": "",
        "cv_filename": "",
        "cv_match_pct": "",
        "match_details": "",
        "notes": "Strong frontend portfolio; pending tech lead review",
    },
    {
        "application_id": "APP-1002",
        "candidate_id": "C-002",
        "candidate_name": "Bilal Ahmed",
        "email": "bilal.ahmed@example.com",
        "role_applied": "Data analyst",
        "applied_date": "2026-11-02",
        "status": "rejected",
        "interview_date": "",
        "cv_filename": "",
        "cv_match_pct": "",
        "match_details": "",
        "notes": "Role filled on 10 November",
    },
    {
        "application_id": "APP-1003",
        "candidate_id": "C-003",
        "candidate_name": "Zainab Raza",
        "email": "zainab.raza@example.com",
        "role_applied": "HR officer",
        "applied_date": "2026-12-01",
        "status": "interview_scheduled",
        "interview_date": "2026-12-08 10:00",
        "cv_filename": "",
        "cv_match_pct": "",
        "match_details": "",
        "notes": "First-round HR screening confirmed",
    },
    {
        "application_id": "APP-1004",
        "candidate_id": "C-004",
        "candidate_name": "Usman Tariq",
        "email": "usman.tariq@example.com",
        "role_applied": "React developer",
        "applied_date": "2026-11-25",
        "status": "submitted",
        "interview_date": "",
        "cv_filename": "",
        "cv_match_pct": "",
        "match_details": "",
        "notes": "Applied before 30 November deadline",
    },
    {
        "application_id": "APP-1005",
        "candidate_id": "C-005",
        "candidate_name": "Fatima Noor",
        "email": "fatima.noor@example.com",
        "role_applied": "HR officer",
        "applied_date": "2026-12-02",
        "status": "under_review",
        "interview_date": "",
        "cv_filename": "",
        "cv_match_pct": "",
        "match_details": "",
        "notes": "4 years recruitment experience",
    },
    {
        "application_id": "APP-1006",
        "candidate_id": "C-006",
        "candidate_name": "Hamza Siddiqui",
        "email": "hamza.siddiqui@example.com",
        "role_applied": "Data analyst",
        "applied_date": "2026-11-05",
        "status": "hired",
        "interview_date": "",
        "cv_filename": "",
        "cv_match_pct": "",
        "match_details": "",
        "notes": "Accepted offer on 10 November",
    },
    {
        "application_id": "APP-1007",
        "candidate_id": "C-007",
        "candidate_name": "Sara Malik",
        "email": "sara.malik@example.com",
        "role_applied": "React developer",
        "applied_date": "2026-11-20",
        "status": "withdrawn",
        "interview_date": "",
        "cv_filename": "",
        "cv_match_pct": "",
        "match_details": "",
        "notes": "Candidate accepted another offer",
    },
    {
        "application_id": "APP-1008",
        "candidate_id": "C-008",
        "candidate_name": "Omer Farooq",
        "email": "omer.farooq@example.com",
        "role_applied": "HR officer",
        "applied_date": "2026-12-03",
        "status": "submitted",
        "interview_date": "",
        "cv_filename": "",
        "cv_match_pct": "",
        "match_details": "",
        "notes": "Requested evening interview slot",
    },
    {
        "application_id": "APP-1009",
        "candidate_id": "C-009",
        "candidate_name": "Hina Javed",
        "email": "hina.javed@example.com",
        "role_applied": "React developer",
        "applied_date": "2026-11-28",
        "status": "interview_scheduled",
        "interview_date": "2026-12-07 14:00",
        "cv_filename": "",
        "cv_match_pct": "",
        "match_details": "",
        "notes": "Technical round scheduled via Google Meet",
    },
    {
        "application_id": "APP-1010",
        "candidate_id": "C-010",
        "candidate_name": "Kamran Yousuf",
        "email": "kamran.yousuf@example.com",
        "role_applied": "HR officer",
        "applied_date": "2026-12-04",
        "status": "submitted",
        "interview_date": "",
        "cv_filename": "",
        "cv_match_pct": "",
        "match_details": "",
        "notes": "New application; skills match HR generalist criteria",
    },
    {
        "application_id": "APP-1011",
        "candidate_id": "C-002",
        "candidate_name": "Bilal Ahmed",
        "email": "bilal.ahmed@example.com",
        "role_applied": "HR officer",
        "applied_date": "2026-11-15",
        "status": "under_review",
        "interview_date": "",
        "cv_filename": "",
        "cv_match_pct": "",
        "match_details": "",
        "notes": "Re-applied after Data analyst role closed",
    },
    {
        "application_id": "APP-1012",
        "candidate_id": "C-004",
        "candidate_name": "Usman Tariq",
        "email": "usman.tariq@example.com",
        "role_applied": "HR officer",
        "applied_date": "2026-12-03",
        "status": "submitted",
        "interview_date": "",
        "cv_filename": "",
        "cv_match_pct": "",
        "match_details": "",
        "notes": "Secondary application submitted",
    },
]


def _default_jd_for_role(role_title: str) -> str:
    """Return a known detailed JD or synthesize a structured fallback JD for custom roles."""
    key = (role_title or "").strip().lower()
    if key in DEFAULT_ROLE_DESCRIPTIONS:
        return DEFAULT_ROLE_DESCRIPTIONS[key]
    clean = (role_title or "Specialist").strip()
    return (
        f"Role Overview: Serve as {clean} contributing to core engineering, operations, and business objectives.\n"
        f"Key Responsibilities: Deliver high-quality {clean} initiatives, collaborate across teams, "
        "document workflows, and maintain operational excellence.\n"
        f"Required Skills: {clean}, Communication, Problem Solving, Project Management, Teamwork"
    )


# ---------------------------------------------------------------------------
# Password Hashing & Admin Auth Helpers
# ---------------------------------------------------------------------------
def hash_password(password: str) -> str:
    """Hash a plaintext password using salted PBKDF2-SHA256."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100_000)
    return f"{salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored PBKDF2-SHA256 hash."""
    try:
        salt_hex, digest_hex = stored_hash.split("$", 1)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100_000)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def generate_random_password(length: int = 10) -> str:
    """Generate a random alphanumeric password for new candidate portal accounts."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def authenticate_candidate_with_reason(email: str, password: str) -> tuple[dict | None, str]:
    """Authenticate candidate by email & password and return (user_dict, failure_reason)."""
    clean_email = (email or "").strip().lower()
    if not clean_email:
        return None, "Authentication failed: Email (Login ID) is required."
    if not EMAIL_REGEX.match(clean_email):
        return None, f"Authentication failed: '{clean_email}' is not a valid email address."
    if not password:
        return None, "Authentication failed: Password is required."

    users_df = load_csv(CANDIDATE_USERS_PATH, CANDIDATE_USERS_COLUMNS)
    matches = users_df[users_df["email"].str.strip().str.lower() == clean_email]
    if matches.empty:
        return (
            None,
            f"Authentication failed: No candidate account found for '{clean_email}'. "
            "Apply for a role first to generate your password.",
        )

    row = matches.iloc[0]
    if not verify_password(password, row["password_hash"].strip()):
        return None, f"Authentication failed: Incorrect password for '{clean_email}'."

    return {
        "candidate_id": row["candidate_id"].strip(),
        "email": row["email"].strip(),
        "name": row["name"].strip(),
    }, ""


def authenticate_candidate(email: str, password: str) -> dict | None:
    """Return matching candidate account dict if email and password are valid, else None."""
    user_info, _ = authenticate_candidate_with_reason(email, password)
    return user_info


def update_candidate_password(
    candidate_id: str,
    current_password: str,
    new_password: str,
) -> tuple[bool, str]:
    """Verify current_password and update the candidate's hashed password in candidate_users.csv."""
    cid = (candidate_id or "").strip()
    if not cid:
        return False, "Missing candidate ID."
    if not current_password or not new_password:
        return False, "Current password and new password are required."
    if len(new_password) < 6:
        return False, "New password must be at least 6 characters long."
    if new_password == current_password:
        return False, "New password must be different from your current password."

    users_df = load_csv(CANDIDATE_USERS_PATH, CANDIDATE_USERS_COLUMNS)
    mask = users_df["candidate_id"].str.strip().str.lower() == cid.lower()
    if not mask.any():
        return False, f"Candidate account `{cid}` was not found."

    idx = users_df.index[mask][0]
    if not verify_password(current_password, users_df.at[idx, "password_hash"].strip()):
        return False, "Current password is incorrect."

    users_df.at[idx, "password_hash"] = hash_password(new_password)
    save_csv(users_df, CANDIDATE_USERS_PATH, CANDIDATE_USERS_COLUMNS)
    return True, "Your password has been updated successfully."


def admin_reset_candidate_password(
    candidate_id: str,
    admin_username: str,
    override_email: str = "",
) -> tuple[bool, str, dict | None]:
    """Reset a candidate's password to a temporary password and email them."""
    cid = (candidate_id or "").strip()
    if not admin_username:
        return False, "Admin authentication is required.", None
    if not cid:
        return False, "Please select a candidate.", None

    cands_df = load_csv(CANDIDATES_PATH, CANDIDATES_COLUMNS)
    cmatch = cands_df[cands_df["candidate_id"].str.strip().str.lower() == cid.lower()]
    if cmatch.empty:
        return False, f"Candidate `{cid}` not found.", None

    crow = cmatch.iloc[0]
    canon_cid = crow["candidate_id"].strip()
    cand_name = crow["name"].strip()
    target_email = (override_email or "").strip() or crow["email"].strip()
    if not target_email or not EMAIL_REGEX.match(target_email):
        return False, f"A valid email address is required for candidate `{canon_cid}`.", None

    temp_password = generate_random_password(10)
    pw_hash = hash_password(temp_password)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    users_df = load_csv(CANDIDATE_USERS_PATH, CANDIDATE_USERS_COLUMNS)
    umask = users_df["candidate_id"].str.strip().str.lower() == canon_cid.lower()
    if umask.any():
        uidx = users_df.index[umask][0]
        users_df.at[uidx, "password_hash"] = pw_hash
        users_df.at[uidx, "email"] = target_email
    else:
        users_df = pd.concat(
            [
                users_df,
                pd.DataFrame(
                    [
                        {
                            "candidate_id": canon_cid,
                            "email": target_email,
                            "name": cand_name,
                            "password_hash": pw_hash,
                            "created_at": now_str,
                        }
                    ]
                ),
            ],
            ignore_index=True,
        )
    save_csv(users_df, CANDIDATE_USERS_PATH, CANDIDATE_USERS_COLUMNS)

    email_record = send_applicant_email(
        application_id="ACCT-RESET",
        candidate_id=canon_cid,
        candidate_name=cand_name,
        to_email=target_email,
        role_id="ACCOUNT",
        role_title="Candidate Portal",
        match_pct=0.0,
        outcome_status="password_reset",
        generated_password=temp_password,
        status_note=admin_username,
    )
    return (
        True,
        f"Temporary password generated for **{cand_name}** (`{canon_cid}`) and email dispatched to "
        f"`{target_email}` (`{email_record['delivery_status']}`).",
        {"email_record": email_record, "temp_password": temp_password, "email": target_email, "candidate_id": canon_cid},
    )


def authenticate_admin_with_reason(username: str, password: str) -> tuple[dict | None, str]:
    """Authenticate admin by username & password and return (user_dict, failure_reason)."""
    clean_user = (username or "").strip().lower()
    if not clean_user:
        return None, "Authentication failed: Username is required."
    if not password:
        return None, "Authentication failed: Password is required."

    users_df = load_csv(ADMIN_USERS_PATH, ADMIN_USERS_COLUMNS)
    matches = users_df[users_df["username"].str.strip().str.lower() == clean_user]
    if matches.empty:
        return None, f"Authentication failed: Admin user '{username.strip()}' does not exist."

    row = matches.iloc[0]
    if not verify_password(password, row["password_hash"].strip()):
        return None, f"Authentication failed: Incorrect password for admin user '{row['username'].strip()}'."

    return {
        "username": row["username"].strip(),
        "full_name": row["full_name"].strip(),
    }, ""


def authenticate_admin(username: str, password: str) -> dict | None:
    """Return matching admin user row dict if credentials are valid, else None."""
    user_info, _ = authenticate_admin_with_reason(username, password)
    return user_info


# ---------------------------------------------------------------------------
# Sequential ID Generators
# ---------------------------------------------------------------------------
def _max_trailing_number(series: pd.Series, default: int = 0) -> int:
    max_num = default
    for val in series.astype(str):
        match = re.search(r"(\d+)$", val.strip())
        if match:
            max_num = max(max_num, int(match.group(1)))
    return max_num


def next_candidate_id(candidates_df: pd.DataFrame, applications_df: pd.DataFrame | None = None) -> str:
    """Generate the next collision-free sequential candidate ID (e.g., C-011)."""
    max_num = _max_trailing_number(candidates_df["candidate_id"], default=0)
    if applications_df is not None and not applications_df.empty:
        max_num = max(max_num, _max_trailing_number(applications_df["candidate_id"], default=0))
    return f"C-{max_num + 1:03d}"


def next_application_id(applications_df: pd.DataFrame) -> str:
    """Generate the next sequential application ID (e.g., APP-1013)."""
    next_num = _max_trailing_number(applications_df["application_id"], default=1000) + 1
    return f"APP-{next_num}"


def next_role_id(vacancies_df: pd.DataFrame) -> str:
    """Generate the next sequential vacancy role ID (e.g., JOB-010)."""
    if "role_id" not in vacancies_df.columns:
        return "JOB-001"
    next_num = _max_trailing_number(vacancies_df["role_id"], default=0) + 1
    return f"JOB-{next_num:03d}"


def next_withdrawal_request_id(requests_df: pd.DataFrame) -> str:
    """Generate the next sequential withdrawal request ID (e.g., WDR-001)."""
    next_num = _max_trailing_number(requests_df["request_id"], default=0) + 1
    return f"WDR-{next_num:03d}"


def next_reschedule_request_id(requests_df: pd.DataFrame) -> str:
    """Generate the next sequential reschedule request ID (e.g., RSC-001)."""
    next_num = _max_trailing_number(requests_df["request_id"], default=0) + 1
    return f"RSC-{next_num:03d}"


def next_email_id(emails_df: pd.DataFrame) -> str:
    """Generate the next sequential email log ID (e.g., MAIL-001)."""
    next_num = _max_trailing_number(emails_df["email_id"], default=0) + 1
    return f"MAIL-{next_num:03d}"


# ---------------------------------------------------------------------------
# CSV Persistence & Schema Migration Helpers
# ---------------------------------------------------------------------------
def _normalize_candidate_id_value(raw_cid: str) -> str:
    """Normalize legacy CAND-### IDs cleanly to C-###."""
    text = (raw_cid or "").strip()
    if not text:
        return ""
    match = re.match(r"^(?:cand|c)-(\d+)$", text, flags=re.IGNORECASE)
    if match:
        return f"C-{int(match.group(1)):03d}"
    return text


def _migrate_candidate_id_prefixes() -> None:
    """Ensure all CSVs consistently use C-### candidate IDs instead of CAND-###."""
    csv_targets = [
        (CANDIDATES_PATH, CANDIDATES_COLUMNS),
        (APPLICATIONS_PATH, APPLICATIONS_COLUMNS),
        (CANDIDATE_USERS_PATH, CANDIDATE_USERS_COLUMNS),
        (WITHDRAWAL_REQUESTS_PATH, WITHDRAWAL_REQUESTS_COLUMNS),
        (RESCHEDULE_REQUESTS_PATH, RESCHEDULE_REQUESTS_COLUMNS),
        (WITHDRAWALS_PATH, ["application_id", "candidate_id", "candidate_name", "role_applied", "reason", "time"]),
        (EMAIL_LOGS_PATH, EMAIL_LOGS_COLUMNS),
        (SLACK_ACTIVITY_PATH, SLACK_ACTIVITY_COLUMNS),
        (SLACK_SESSIONS_PATH, SLACK_SESSIONS_COLUMNS),
        (CANDIDATE_STATUS_LOGS_PATH, CANDIDATE_STATUS_LOGS_COLUMNS),
    ]
    for path, cols in csv_targets:
        if not path.exists() or path.stat().st_size == 0:
            continue
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
        for col in cols:
            if col not in df.columns:
                df[col] = ""
        if "candidate_id" not in df.columns or df.empty:
            continue
        updated = [_normalize_candidate_id_value(val) for val in df["candidate_id"]]
        if updated != df["candidate_id"].tolist():
            df["candidate_id"] = updated
            df[cols].to_csv(path, index=False)


def _migrate_vacancies_schema() -> None:
    """Backfill role_id and description onto existing vacancies.csv rows if missing."""
    df = pd.read_csv(VACANCIES_PATH, dtype=str, keep_default_na=False)
    changed = False
    for col in VACANCIES_COLUMNS:
        if col not in df.columns:
            df[col] = ""
            changed = True

    used_max = _max_trailing_number(df["role_id"], default=0)
    for idx in df.index:
        if not df.at[idx, "role_id"].strip():
            used_max += 1
            df.at[idx, "role_id"] = f"JOB-{used_max:03d}"
            changed = True
        if not df.at[idx, "description"].strip():
            df.at[idx, "description"] = _default_jd_for_role(df.at[idx, "role"])
            changed = True

    if changed:
        df[VACANCIES_COLUMNS].to_csv(VACANCIES_PATH, index=False)


def _migrate_columns(path: Path, columns: list[str]) -> None:
    """Ensure any newly added columns exist in an existing CSV without altering rows."""
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    changed = False
    for col in columns:
        if col not in df.columns:
            df[col] = ""
            changed = True
    if changed:
        df[columns].to_csv(path, index=False)


def _build_dummy_email(name: str, candidate_id: str, existing_emails: set[str]) -> str:
    slug = re.sub(r"[^a-z0-9]+", ".", (name or "").strip().lower()).strip(".")
    base = slug or candidate_id.strip().lower()
    candidate_email = f"{base}@example.com"
    if candidate_email in existing_emails:
        candidate_email = f"{base}.{candidate_id.strip().lower()}@example.com"
    existing_emails.add(candidate_email)
    return candidate_email


def _migrate_candidate_emails_and_accounts() -> None:
    """Populate dummy emails in candidates.csv/applications.csv and backfill candidate_users.csv."""
    cand_df = pd.read_csv(CANDIDATES_PATH, dtype=str, keep_default_na=False)
    apps_df = pd.read_csv(APPLICATIONS_PATH, dtype=str, keep_default_na=False)
    users_df = (
        pd.read_csv(CANDIDATE_USERS_PATH, dtype=str, keep_default_na=False)
        if CANDIDATE_USERS_PATH.exists()
        else pd.DataFrame(columns=CANDIDATE_USERS_COLUMNS)
    )
    for col in CANDIDATE_USERS_COLUMNS:
        if col not in users_df.columns:
            users_df[col] = ""

    existing_emails = {
        e.strip().lower() for e in cand_df["email"].tolist() if str(e).strip()
    }
    cand_changed = False
    email_by_cid: dict[str, str] = {}

    for idx in cand_df.index:
        cid = cand_df.at[idx, "candidate_id"].strip()
        email_val = cand_df.at[idx, "email"].strip()
        if not email_val:
            email_val = _build_dummy_email(cand_df.at[idx, "name"], cid, existing_emails)
            cand_df.at[idx, "email"] = email_val
            cand_changed = True
        email_by_cid[cid.lower()] = email_val

    if cand_changed:
        cand_df[CANDIDATES_COLUMNS].to_csv(CANDIDATES_PATH, index=False)

    apps_changed = False
    for idx in apps_df.index:
        if not apps_df.at[idx, "email"].strip():
            cid_low = apps_df.at[idx, "candidate_id"].strip().lower()
            if cid_low in email_by_cid:
                apps_df.at[idx, "email"] = email_by_cid[cid_low]
                apps_changed = True
    if apps_changed:
        apps_df[APPLICATIONS_COLUMNS].to_csv(APPLICATIONS_PATH, index=False)

    known_user_cids = {c.strip().lower() for c in users_df["candidate_id"].tolist() if str(c).strip()}
    known_user_emails = {e.strip().lower() for e in users_df["email"].tolist() if str(e).strip()}
    users_changed = False
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    default_demo_hash = hash_password("cand123")

    for _, crow in cand_df.iterrows():
        cid = crow["candidate_id"].strip()
        cemail = crow["email"].strip()
        cname = crow["name"].strip()
        if cid.lower() not in known_user_cids and cemail.lower() not in known_user_emails and cemail:
            users_df = pd.concat(
                [
                    users_df,
                    pd.DataFrame(
                        [
                            {
                                "candidate_id": cid,
                                "email": cemail,
                                "name": cname,
                                "password_hash": default_demo_hash,
                                "created_at": now_str,
                            }
                        ]
                    ),
                ],
                ignore_index=True,
            )
            known_user_cids.add(cid.lower())
            known_user_emails.add(cemail.lower())
            users_changed = True

    if users_changed or not CANDIDATE_USERS_PATH.exists():
        users_df[CANDIDATE_USERS_COLUMNS].to_csv(CANDIDATE_USERS_PATH, index=False)


def _clean_secret_value(val: object) -> str:
    text = str(val).strip()
    if len(text) >= 2 and ((text[0] == '"' and text[-1] == '"') or (text[0] == "'" and text[-1] == "'")):
        text = text[1:-1].strip()
    return text


def _sync_streamlit_secrets_to_env() -> None:
    """Populate os.environ from Streamlit Secrets when deployed on Streamlit Community Cloud."""
    from collections.abc import Mapping

    has_local_env = (BASE_DIR / ".env").exists()
    try:
        secrets_obj = st.secrets
        raw_items = secrets_obj.to_dict() if hasattr(secrets_obj, "to_dict") else dict(secrets_obj)
    except Exception:
        # Running outside a Streamlit secrets context (e.g. CLI/local without secrets.toml)
        return

    def _apply(k: object, v: object) -> None:
        key_str = str(k).strip()
        if not key_str or isinstance(v, Mapping):
            return
        if isinstance(v, (str, int, float, bool)):
            cleaned = _clean_secret_value(v)
            if not cleaned:
                return
            current = os.environ.get(key_str, "").strip()
            if not current or not has_local_env:
                os.environ[key_str] = cleaned

    for key, val in raw_items.items():
        if isinstance(val, Mapping):
            for sub_k, sub_v in val.items():
                _apply(sub_k, sub_v)
        else:
            _apply(key, val)


def ensure_csv_files() -> None:
    """Create any missing CSV files with exact headers and seed data, and migrate schemas."""
    specs = [
        (CANDIDATES_PATH, CANDIDATES_COLUMNS, SEED_CANDIDATES),
        (VACANCIES_PATH, VACANCIES_COLUMNS, SEED_VACANCIES),
        (APPLICATIONS_PATH, APPLICATIONS_COLUMNS, SEED_APPLICATIONS),
        (CANDIDATE_USERS_PATH, CANDIDATE_USERS_COLUMNS, []),
        (WITHDRAWAL_REQUESTS_PATH, WITHDRAWAL_REQUESTS_COLUMNS, []),
        (RESCHEDULE_REQUESTS_PATH, RESCHEDULE_REQUESTS_COLUMNS, []),
        (EMAIL_LOGS_PATH, EMAIL_LOGS_COLUMNS, []),
        (SLACK_ACTIVITY_PATH, SLACK_ACTIVITY_COLUMNS, []),
        (SLACK_SESSIONS_PATH, SLACK_SESSIONS_COLUMNS, []),
        (PORTAL_NOTIFICATIONS_PATH, PORTAL_NOTIFICATIONS_COLUMNS, []),
        (CANDIDATE_STATUS_LOGS_PATH, CANDIDATE_STATUS_LOGS_COLUMNS, []),
    ]
    for path, columns, seed_rows in specs:
        if not path.exists():
            pd.DataFrame(seed_rows, columns=columns).to_csv(path, index=False)

    if not ADMIN_USERS_PATH.exists():
        seed_admin = [
            {
                "username": "admin",
                "full_name": "HR Administrator",
                "password_hash": hash_password("admin12345678"),
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
        ]
        pd.DataFrame(seed_admin, columns=ADMIN_USERS_COLUMNS).to_csv(ADMIN_USERS_PATH, index=False)
    else:
        admin_df = pd.read_csv(ADMIN_USERS_PATH, dtype=str, keep_default_na=False)
        for col in ADMIN_USERS_COLUMNS:
            if col not in admin_df.columns:
                admin_df[col] = ""
        adm_mask = admin_df["username"].str.strip().str.lower() == "admin"
        if adm_mask.any():
            aidx = admin_df.index[adm_mask][0]
            if verify_password("admin123", admin_df.at[aidx, "password_hash"].strip()):
                admin_df.at[aidx, "password_hash"] = hash_password("admin12345678")
                admin_df[ADMIN_USERS_COLUMNS].to_csv(ADMIN_USERS_PATH, index=False)

    _migrate_vacancies_schema()
    _migrate_columns(CANDIDATES_PATH, CANDIDATES_COLUMNS)
    _migrate_columns(APPLICATIONS_PATH, APPLICATIONS_COLUMNS)
    _migrate_candidate_id_prefixes()
    _migrate_candidate_emails_and_accounts()


def load_csv(path: Path, columns: list[str]) -> pd.DataFrame:
    """Load a CSV preserving all columns as strings without NaN conversion."""
    ensure_csv_files()
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    for col in columns:
        if col not in df.columns:
            df[col] = ""
    return df[columns].copy()


def save_csv(df: pd.DataFrame, path: Path, columns: list[str]) -> None:
    """Persist DataFrame back to CSV with strict schema and index=False."""
    df[columns].to_csv(path, index=False)


def append_note(existing_notes: str, addition: str) -> str:
    """Append a timestamped or plain note without overwriting existing history."""
    base = (existing_notes or "").strip()
    extra = (addition or "").strip()
    if not extra:
        return base
    return f"{base} | {extra}" if base else extra


# ---------------------------------------------------------------------------
# CV Parsing, Job Description Matching & Email Dispatch
# ---------------------------------------------------------------------------
STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have",
    "in", "into", "is", "it", "its", "of", "on", "or", "our", "role", "such", "that",
    "the", "their", "this", "to", "using", "we", "will", "with", "you", "your",
    "overview", "responsibilities", "key", "required", "skills", "experience",
    "ability", "strong", "work", "teams", "team", "build", "manage", "ensure",
    "drive", "lead", "across", "all", "modern", "scalable", "high", "well",
}


def parse_cv_bytes(filename: str, raw_bytes: bytes) -> str:
    """Extract plain text from an uploaded PDF, DOCX, or TXT/MD CV file."""
    ext = Path(filename or "").suffix.lower()
    if ext == ".pdf":
        reader = pypdf.PdfReader(io.BytesIO(raw_bytes))
        pages = [page.extract_text() or "" for page in reader.pages]
        return "\n".join(pages).strip()
    if ext == ".docx":
        document = docx.Document(io.BytesIO(raw_bytes))
        chunks = [p.text for p in document.paragraphs if p.text.strip()]
        for table in document.tables:
            for row in table.rows:
                row_text = " ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    chunks.append(row_text)
        return "\n".join(chunks).strip()
    for encoding in ("utf-8", "latin-1"):
        try:
            return raw_bytes.decode(encoding).strip()
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace").strip()


MAX_CV_FILE_BYTES = 10 * 1024 * 1024  # 10 MB
DANGEROUS_EXTENSIONS = {
    ".exe", ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh",
    ".sh", ".dll", ".scr", ".pif", ".msi", ".jar", ".hta", ".com", ".cpl", ".msc",
    ".reg", ".php", ".py", ".rb", ".pl", ".html", ".htm", ".svg",
}
ALLOWED_CV_EXTENSIONS = {".pdf", ".docx", ".txt", ".md"}

CV_STRONG_HEADERS = {
    "curriculum vitae", "resume", "work experience", "professional experience",
    "experience", "employment history", "work history", "education", "academic background",
    "skills", "technical skills", "core competencies", "projects", "certifications",
    "achievements", "publications", "career objective", "professional summary", "summary",
    "qualification", "qualifications", "internship", "internships", "references",
}
CV_CREDENTIAL_TERMS = {
    "bachelor", "master", "phd", "b.sc", "bsc", "bs", "m.sc", "msc", "ms", "mba",
    "university", "college", "institute", "cgpa", "gpa", "degree", "diploma",
    "responsibilities", "developed", "engineered", "managed", "designed", "implemented",
    "python", "java", "javascript", "sql", "react", "docker", "excel", "recruitment",
}
NON_CV_DOC_TERMS = {
    "invoice number", "invoice #", "amount due", "billing address", "subtotal",
    "tax total", "purchase order", "receipt no", "bank statement", "account balance",
    "import ", "public static void", "def ", "<!doctype html", "<html",
}


def scan_uploaded_cv_file(filename: str, raw_bytes: bytes) -> dict:
    """Scan an uploaded file for malware/spoofing threats and verify it is a genuine CV/Resume."""
    clean_name = (filename or "").strip()
    suffixes = [s.lower() for s in Path(clean_name).suffixes]
    ext = suffixes[-1] if suffixes else ""
    threats: list[str] = []

    if not clean_name or ext not in ALLOWED_CV_EXTENSIONS:
        threats.append(
            f"Unsupported or disallowed file extension `{ext or '(none)'}`. "
            "Only PDF, DOCX, TXT, and MD files are allowed."
        )
    if any(s in DANGEROUS_EXTENSIONS for s in suffixes):
        threats.append(f"Executable or script extension detected in `{clean_name}`.")

    if not raw_bytes:
        threats.append("Uploaded file is empty (0 bytes).")
    elif len(raw_bytes) > MAX_CV_FILE_BYTES:
        threats.append(
            f"File exceeds maximum allowed size ({len(raw_bytes) / (1024 * 1024):.1f} MB > 10 MB)."
        )

    # Signature / binary executable header checks across every extension
    head = raw_bytes[:64]
    if head.startswith(b"MZ"):
        threats.append("Windows executable binary signature (`MZ`) detected inside file.")
    elif head.startswith(b"\x7fELF"):
        threats.append("Linux ELF executable signature detected inside file.")
    elif head[:4] in {b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"}:
        threats.append("Mach-O executable signature detected inside file.")
    elif head.lstrip().startswith(b"#!"):
        threats.append("Shell/script shebang (`#!`) detected inside file.")
    elif head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        threats.append("Legacy OLE compound binary (potential macro container) disguised as CV.")

    if not threats and ext == ".pdf":
        if b"%PDF-" not in raw_bytes[:1024]:
            threats.append("Invalid PDF header: file does not start with `%PDF-` magic signature.")
        pdf_suspicious_tokens = [
            (b"/JavaScript", "Embedded `/JavaScript` action in PDF"),
            (b"/JS", "Embedded `/JS` script action in PDF"),
            (b"/OpenAction", "Automatic `/OpenAction` trigger in PDF"),
            (b"/Launch", "External `/Launch` command execution in PDF"),
            (b"/EmbeddedFile", "Hidden `/EmbeddedFile` payload in PDF"),
            (b"/RichMedia", "Embedded `/RichMedia` flash/media object in PDF"),
            (b"/SubmitForm", "Unauthorized `/SubmitForm` network action in PDF"),
            (b"/GoToR", "Remote `/GoToR` file launch action in PDF"),
            (b"/ImportData", "External `/ImportData` action in PDF"),
        ]
        raw_lower = raw_bytes.lower()
        for token, desc in pdf_suspicious_tokens:
            if re.search(rb"(?<![a-z0-9])" + re.escape(token.lower()) + rb"(?![a-z0-9])", raw_lower):
                threats.append(desc)
        if re.search(rb"(javascript|vbscript|data:text/html)\s*:", raw_lower):
            threats.append("Suspicious script URI (`javascript:` / `vbscript:`) inside PDF.")

    elif not threats and ext == ".docx":
        if not raw_bytes[:4].startswith(b"PK\x03\x04"):
            threats.append("Invalid DOCX archive signature (spoofed `.docx` extension).")
        else:
            try:
                with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                    names = zf.namelist()
                    total_uncompressed = sum(info.file_size for info in zf.infolist())
                    if total_uncompressed > 50 * 1024 * 1024:
                        threats.append("ZIP bomb / oversized archive structure inside DOCX.")
                    if "word/document.xml" not in names:
                        threats.append("Missing `word/document.xml` in DOCX archive.")
                    for member in names:
                        mlow = member.lower()
                        if "vbaproject" in mlow or mlow.endswith(".bin") or "activex" in mlow or "embeddings/" in mlow:
                            threats.append(f"Unsafe embedded/macro component (`{member}`) inside DOCX.")
                        if mlow.endswith((".xml", ".rels")):
                            xml_bytes = zf.read(member)[:500_000]
                            xml_low = xml_bytes.lower()
                            if b"<!entity" in xml_low or b"<!doctype" in xml_low:
                                threats.append(f"XML External Entity (`<!ENTITY` / `<!DOCTYPE`) payload in `{member}`.")
                            if b'targetmode="external"' in xml_low and re.search(
                                rb'target\s*=\s*["\']\s*(?:file:|javascript:|vbscript:|\\\\)', xml_low
                            ):
                                threats.append(f"Dangerous external URI relationship in `{member}`.")
            except zipfile.BadZipFile:
                threats.append("Corrupted or malformed DOCX ZIP container.")

    elif not threats and ext in {".txt", ".md"}:
        if b"\x00" in raw_bytes:
            threats.append("Binary null bytes detected inside plain-text file.")
        decoded_low = raw_bytes.decode("utf-8", errors="ignore").lower()
        script_patterns = [
            (r"<\s*script\b", "HTML `<script>` tag detected"),
            (r"<\s*iframe\b", "HTML `<iframe>` tag detected"),
            (r"\bon(error|load|click|mouseover)\s*=", "Inline HTML/JS event handler detected"),
            (r"\b(powershell(\.exe)?|invoke-expression|iex\s*\(|cmd\.exe|/bin/sh|/bin/bash)\b", "Shell command payload detected"),
            (r"\b(eval|exec|__import__|os\.system|subprocess\.run)\s*\(", "Executable code snippet detected"),
        ]
        for pat, desc in script_patterns:
            if re.search(pat, decoded_low):
                threats.append(desc)

    if threats:
        return {
            "ok": False,
            "safe": False,
            "is_cv": False,
            "threats": threats,
            "cv_signals": [],
            "extracted_text": "",
            "reason": "Security scan blocked potential malicious or unsafe file: " + "; ".join(threats),
        }

    try:
        extracted_text = parse_cv_bytes(clean_name, raw_bytes)
    except Exception as exc:
        return {
            "ok": False,
            "safe": False,
            "is_cv": False,
            "threats": [f"Parser error ({exc})"],
            "cv_signals": [],
            "extracted_text": "",
            "reason": f"Could not safely parse `{clean_name}`: {exc}",
        }

    cleaned_text = (extracted_text or "").strip()
    if not cleaned_text:
        return {
            "ok": False,
            "safe": True,
            "is_cv": False,
            "threats": [],
            "cv_signals": [],
            "extracted_text": "",
            "reason": "The uploaded file contains no extractable text (blank or image-only PDF), so it cannot be verified as a CV.",
        }

    alpha_words = re.findall(r"[a-zA-Z]{2,}", cleaned_text)
    if len(cleaned_text) < 80 or len(alpha_words) < 15:
        return {
            "ok": False,
            "safe": True,
            "is_cv": False,
            "threats": [],
            "cv_signals": [],
            "extracted_text": cleaned_text,
            "reason": (
                f"File `{clean_name}` does not look like a complete CV "
                f"(only {len(alpha_words)} words extracted; please upload a detailed resume/CV)."
            ),
        }

    norm_low = re.sub(r"\s+", " ", cleaned_text.lower())
    header_hits = [h for h in CV_STRONG_HEADERS if re.search(r"(?<![a-z])" + re.escape(h) + r"(?![a-z])", norm_low)]
    cred_hits = [c for c in CV_CREDENTIAL_TERMS if re.search(r"(?<![a-z0-9.])" + re.escape(c) + r"(?![a-z0-9])", norm_low)]
    has_email = bool(re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", cleaned_text))
    has_phone = bool(re.search(r"(?:\+?\d[\d\s().-]{7,}\d)", cleaned_text))
    has_year_span = bool(re.search(r"\b(19|20)\d{2}\s*(?:-|–|to)\s*(?:(19|20)\d{2}|present|current)\b", norm_low))
    has_profile_link = any(dom in norm_low for dom in ("linkedin.com", "github.com", "portfolio"))
    non_cv_hits = [n for n in NON_CV_DOC_TERMS if n in norm_low]

    cv_signals: list[str] = []
    if header_hits:
        cv_signals.append(f"CV sections ({', '.join(header_hits[:4])})")
    if cred_hits:
        cv_signals.append(f"career/education/skill terms ({len(cred_hits)})")
    if has_email:
        cv_signals.append("email contact")
    if has_phone:
        cv_signals.append("phone number")
    if has_year_span:
        cv_signals.append("timeline dates")
    if has_profile_link:
        cv_signals.append("LinkedIn/GitHub link")

    score = len(header_hits) * 2 + min(len(cred_hits), 4) + (2 if has_email else 0) + (1 if has_phone else 0) + (2 if has_year_span else 0) + (1 if has_profile_link else 0)
    is_cv = (len(header_hits) >= 1 and score >= 4) or (score >= 6)
    if non_cv_hits and len(header_hits) < 2:
        is_cv = False

    if not is_cv:
        non_cv_note = f" (detected non-CV document markers: {', '.join(non_cv_hits[:3])})" if non_cv_hits else ""
        return {
            "ok": False,
            "safe": True,
            "is_cv": False,
            "threats": [],
            "cv_signals": cv_signals,
            "extracted_text": cleaned_text,
            "reason": (
                f"File `{clean_name}` passed malware checks but does not appear to be a valid CV/Resume{non_cv_note}. "
                "Please upload a CV containing standard sections (e.g., Experience, Education, Skills, Contact details)."
            ),
        }

    return {
        "ok": True,
        "safe": True,
        "is_cv": True,
        "threats": [],
        "cv_signals": cv_signals,
        "extracted_text": cleaned_text,
        "reason": f"Scanner verified `{clean_name}` as safe and a valid CV ({', '.join(cv_signals[:4])}).",
    }


def extract_jd_skills(jd_text: str, role_title: str = "") -> list[str]:
    """Extract required skill phrases from a job description."""
    skills: list[str] = []
    for line in (jd_text or "").splitlines():
        stripped = line.strip()
        if stripped.lower().startswith(("required skills:", "skills:", "core skills:")):
            payload = stripped.split(":", 1)[1]
            for item in re.split(r"[,;|•]+", payload):
                cleaned = item.strip()
                if cleaned and cleaned.lower() not in {s.lower() for s in skills}:
                    skills.append(cleaned)

    if not skills:
        tokens = re.findall(r"[a-zA-Z0-9+#./-]+", f"{role_title} {jd_text}".lower())
        seen: set[str] = set()
        for tok in tokens:
            if len(tok) >= 2 and tok not in STOPWORDS and tok not in seen:
                seen.add(tok)
                skills.append(tok)
            if len(skills) >= 12:
                break
    return skills


def _phrase_in_text(phrase: str, normalized_text: str, text_tokens: set[str]) -> bool:
    """Match a skill phrase against normalized CV text using boundary/token checks."""
    clean_phrase = re.sub(r"\s+", " ", phrase.strip().lower())
    if not clean_phrase:
        return False
    # Exact boundary match for short terms (e.g., sql, ai, ml, p&l) or multi-word phrases
    pattern = r"(?<![a-z0-9])" + re.escape(clean_phrase) + r"(?![a-z0-9])"
    if re.search(pattern, normalized_text):
        return True
    # Multi-word phrase fallback: match if all meaningful sub-words appear in CV
    sub_words = [w for w in re.findall(r"[a-z0-9+#./-]+", clean_phrase) if w not in STOPWORDS]
    if len(sub_words) >= 2 and all(w in text_tokens for w in sub_words):
        return True
    return False


def score_cv_against_jd(cv_text: str, jd_text: str, role_title: str = "") -> dict:
    """Compute a deterministic percentage match (0-100) between parsed CV and JD."""
    normalized_cv = re.sub(r"\s+", " ", (cv_text or "").lower())
    cv_tokens = set(re.findall(r"[a-z0-9+#./-]+", normalized_cv))

    req_skills = extract_jd_skills(jd_text, role_title)
    matched_skills: list[str] = []
    missing_skills: list[str] = []

    for skill in req_skills:
        if _phrase_in_text(skill, normalized_cv, cv_tokens):
            matched_skills.append(skill)
        else:
            missing_skills.append(skill)

    skill_coverage = len(matched_skills) / max(len(req_skills), 1)

    jd_keywords = {
        tok
        for tok in re.findall(r"[a-z0-9+#./-]+", (jd_text or "").lower())
        if len(tok) >= 3 and tok not in STOPWORDS
    }
    if jd_keywords:
        keyword_overlap = len(jd_keywords & cv_tokens) / len(jd_keywords)
    else:
        keyword_overlap = skill_coverage

    raw_score = (0.75 * skill_coverage + 0.25 * min(1.0, keyword_overlap / 0.45)) * 100.0
    match_pct = round(min(100.0, max(0.0, raw_score)), 1)

    matched_str = ", ".join(matched_skills) if matched_skills else "None"
    missing_str = ", ".join(missing_skills) if missing_skills else "None"
    details = f"Matched ({len(matched_skills)}/{len(req_skills)}): {matched_str} | Missing: {missing_str}"
    return {
        "match_pct": match_pct,
        "matched_terms": matched_skills,
        "missing_terms": missing_skills,
        "details": details,
    }


def score_profile_against_jd(
    skills: str,
    years: str,
    notes: str,
    jd_text: str,
    role_title: str = "",
) -> dict:
    """Compute a deterministic JD fit score using candidate profile skills, years, and notes when no CV is attached."""
    synthetic_text = (
        f"Role: {role_title}\n"
        f"Skills: {skills or ''}\n"
        f"Years of Experience: {years or '0'}\n"
        f"Profile Notes: {notes or ''}"
    )
    return score_cv_against_jd(synthetic_text, jd_text, role_title)


DEFAULT_AUTOMATION_CONFIG: dict[str, bool] = {
    "auto_pilot_on_load": True,
    "auto_schedule_shortlisted": True,
    "auto_close_expired_role_apps": True,
    "auto_review_without_cv": False,
    "auto_finalize_due_interviews": False,
}


def load_automation_config() -> dict[str, bool]:
    """Load persistent Auto-Pilot recruitment settings from automation_config.json."""
    cfg = dict(DEFAULT_AUTOMATION_CONFIG)
    if AUTOMATION_CONFIG_PATH.exists() and AUTOMATION_CONFIG_PATH.stat().st_size > 0:
        try:
            loaded = json.loads(AUTOMATION_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for key in cfg:
                    if key in loaded:
                        cfg[key] = bool(loaded[key])
        except Exception:
            pass
    return cfg


def save_automation_config(cfg: dict[str, bool]) -> dict[str, bool]:
    """Save persistent Auto-Pilot recruitment settings to automation_config.json."""
    merged = dict(DEFAULT_AUTOMATION_CONFIG)
    for key in merged:
        if key in cfg:
            merged[key] = bool(cfg[key])
    AUTOMATION_CONFIG_PATH.write_text(json.dumps(merged, indent=2), encoding="utf-8")
    return merged


def send_applicant_email(
    application_id: str,
    candidate_id: str,
    candidate_name: str,
    to_email: str,
    role_id: str,
    role_title: str,
    match_pct: float,
    outcome_status: str,
    interview_slot: str = "",
    missing_terms: list[str] | None = None,
    generated_password: str = "",
    status_note: str = "",
    account_created: bool = False,
) -> dict:
    """Dispatch an applicant decision email via SMTP if configured, and always log to email_logs.csv."""
    load_dotenv()
    creds_block = ""
    if generated_password:
        creds_block = (
            "\nCandidate Portal Login Credentials:\n"
            f"- Candidate ID: {candidate_id}\n"
            f"- Login Email: {to_email}\n"
            f"- Temporary Password: {generated_password}\n"
            "Please sign in on the Candidate Portal and update your password under Account & Password.\n"
        )
    elif account_created:
        creds_block = (
            "\nCandidate Portal Account:\n"
            f"- Candidate ID: {candidate_id}\n"
            f"- Login Email: {to_email}\n"
            "Use the password you created during registration to sign in. "
            "You can change your password anytime after logging in under Account & Password.\n"
        )

    if outcome_status == "password_reset":
        subject = f"[Recruitment Desk] Password Reset for Your Candidate Account ({candidate_id})"
        body = (
            f"Dear {candidate_name},\n\n"
            "An HR administrator has reset the password for your Recruitment Desk Candidate Portal account.\n"
            f"{creds_block}\n"
            "If you did not request this reset, please contact HR immediately.\n\n"
            "Best regards,\nRecruitment Desk"
        )
    elif outcome_status == "withdrawal_approved":
        subject = f"[{role_id}] Withdrawal Approved for {role_title} ({application_id})"
        body = (
            f"Dear {candidate_name},\n\n"
            f"Your withdrawal request for {role_title} ({role_id}, Application {application_id}) "
            "has been approved by HR/Admin.\n"
            f"Your application status is now updated to 'withdrawn'"
            + (f" (Reason: {status_note}).\n\n" if status_note else ".\n\n")
            + "Thank you for your interest, and we wish you all the best.\n\nBest regards,\nRecruitment Desk"
        )
    elif outcome_status == "withdrawal_rejected":
        subject = f"[{role_id}] Withdrawal Request Declined for {role_title} ({application_id})"
        body = (
            f"Dear {candidate_name},\n\n"
            f"Your withdrawal request for {role_title} ({role_id}, Application {application_id}) "
            "was reviewed and declined by HR/Admin.\n"
            f"Your application remains active (current status: {status_note or 'active'}).\n\n"
            "Please sign in to the Candidate Portal or message #recruitment-desk if you have any questions.\n\n"
            "Best regards,\nRecruitment Desk"
        )
    elif outcome_status == "reschedule_approved":
        subject = f"[{role_id}] Interview Reschedule Confirmed for {role_title} ({application_id})"
        body = (
            f"Dear {candidate_name},\n\n"
            f"Your interview reschedule request for {role_title} ({role_id}, Application {application_id}) "
            "has been confirmed by HR/Admin.\n"
            f"Confirmed New Interview Slot: {interview_slot}\n"
            + (f"Note: {status_note}\n\n" if status_note else "\n")
            + "Please sign in to the Candidate Portal or message #recruitment-desk if you have any questions.\n\n"
            + "Best regards,\nRecruitment Desk"
        )
    elif outcome_status == "reschedule_rejected":
        subject = f"[{role_id}] Interview Reschedule Declined for {role_title} ({application_id})"
        body = (
            f"Dear {candidate_name},\n\n"
            f"Your interview reschedule request for {role_title} ({role_id}, Application {application_id}) "
            "was reviewed and declined by HR/Admin.\n"
            f"Your existing interview slot remains unchanged: {interview_slot or 'Unscheduled'}.\n\n"
            "Please sign in to the Candidate Portal or message #recruitment-desk to propose another slot if needed.\n\n"
            "Best regards,\nRecruitment Desk"
        )
    elif outcome_status == "cv_pending":
        subject = f"[{role_id}] Application Received — Please Upload Your CV for {role_title} ({application_id})"
        body = (
            f"Dear {candidate_name},\n\n"
            f"Thank you for submitting your application ({application_id}) for {role_title} ({role_id}).\n"
            "You submitted your application without attaching a CV.\n\n"
            "Action Required: Please sign in to the Candidate Portal (Track / Modify Application → Upload CV) "
            "and upload your CV (PDF, DOCX, or TXT) so our system can evaluate your fit against the job description.\n"
            f"{creds_block}\n"
            "Best regards,\nRecruitment Desk"
        )
    elif outcome_status == "interview_scheduled":
        subject = f"[{role_id}] Shortlisted & Interview Scheduled for {role_title} ({application_id})"
        score_line = (
            f"Your application achieved a {match_pct:.1f}% match with our job description "
            "(threshold: > 75%), and has been shortlisted.\n\n"
            if match_pct > 0
            else "Your application has been shortlisted for the next stage.\n\n"
        )
        body = (
            f"Dear {candidate_name},\n\n"
            f"Great news regarding your application ({application_id}) for {role_title} ({role_id})!\n"
            f"{score_line}"
            f"Confirmed Interview Slot: {interview_slot}\n"
            "Need a different slot? Sign in to the Candidate Portal (Track / Modify Application → Reschedule Interview) "
            "or reply in #recruitment-desk.\n"
            f"{creds_block}\n"
            "Best regards,\nRecruitment Desk"
        )
    elif outcome_status == "hired":
        subject = f"[{role_id}] Offer / Hired Confirmation for {role_title} ({application_id})"
        body = (
            f"Dear {candidate_name},\n\n"
            f"Congratulations! Following your evaluation and interview for {role_title} ({role_id}), "
            f"your application ({application_id}) has been updated to 'hired'.\n\n"
            "Our HR team will share your formal onboarding documents shortly.\n"
            f"{creds_block}\n"
            "Welcome aboard,\nRecruitment Desk"
        )
    elif outcome_status == "shortlisted":
        subject = f"[{role_id}] Shortlisted for {role_title} ({application_id})"
        body = (
            f"Dear {candidate_name},\n\n"
            f"Thank you for applying for {role_title} ({role_id}).\n"
            f"Your CV achieved a {match_pct:.1f}% match with our job description (threshold: > 75%), "
            f"and your application ({application_id}) has been shortlisted.\n\n"
            f"Provisional / Scheduled Interview Slot: {interview_slot}\n"
            f"{creds_block}\n"
            "Our HR team will confirm any final details shortly.\n\n"
            "Best regards,\nRecruitment Desk"
        )
    else:
        missing_note = ", ".join(missing_terms[:5]) if missing_terms else "core role requirements"
        subject = f"[{role_id}] Application Update for {role_title} ({application_id})"
        body = (
            f"Dear {candidate_name},\n\n"
            f"Thank you for applying for {role_title} ({role_id}).\n"
            f"After reviewing your CV against our job description, your match score was {match_pct:.1f}% "
            f"(minimum required for shortlisting is > 75%). As a result, your application ({application_id}) "
            "was not shortlisted at this stage.\n\n"
            f"Key areas for future applications: {missing_note}.\n"
            f"{creds_block}\n"
            "We appreciate your interest and wish you success.\n\n"
            "Best regards,\nRecruitment Desk"
        )

    smtp_host = os.getenv("SMTP_HOST", "").strip()
    smtp_port = int(os.getenv("SMTP_PORT", "587").strip() or "587")
    smtp_user = os.getenv("SMTP_USER", "").strip()
    smtp_password = os.getenv("SMTP_PASSWORD", "").strip()
    smtp_from = os.getenv("SMTP_FROM", smtp_user).strip()

    delivery_status = "logged_local (SMTP not configured)"
    if smtp_host and smtp_user and smtp_password:
        try:
            msg = EmailMessage()
            msg["Subject"] = subject
            msg["From"] = smtp_from or smtp_user
            msg["To"] = to_email
            msg.set_content(body)
            with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
                server.starttls()
                server.login(smtp_user, smtp_password)
                server.send_message(msg)
            delivery_status = "sent_smtp"
        except Exception as exc:
            delivery_status = f"smtp_error_logged ({exc})"

    emails_df = load_csv(EMAIL_LOGS_PATH, EMAIL_LOGS_COLUMNS)
    email_id = next_email_id(emails_df)
    sent_at = datetime.now().isoformat(timespec="seconds")
    record = {
        "email_id": email_id,
        "application_id": application_id,
        "candidate_id": candidate_id,
        "to_email": to_email,
        "subject": subject,
        "body": body,
        "delivery_status": delivery_status,
        "sent_at": sent_at,
    }
    emails_df = pd.concat([emails_df, pd.DataFrame([record])], ignore_index=True)
    save_csv(emails_df, EMAIL_LOGS_PATH, EMAIL_LOGS_COLUMNS)
    return record


# ---------------------------------------------------------------------------
# Date-Aware Vacancy Evaluation Engine
# ---------------------------------------------------------------------------
def get_eval_today() -> pd.Timestamp:
    """Return today's local date normalized to midnight 00:00:00."""
    now = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return pd.Timestamp(now)


def _parse_vacancy_closing_date(closes_text: str, eval_date: pd.Timestamp) -> pd.Timestamp:
    """Parse vacancy closing date supporting explicit years and Dec->Jan rollover."""
    clean = (closes_text or "").strip()
    if not clean:
        return pd.NaT
    if re.search(r"\b\d{4}\b", clean):
        return pd.to_datetime(clean, errors="coerce")
    parsed = pd.to_datetime(f"{clean} {eval_date.year}", errors="coerce")
    if pd.notna(parsed) and eval_date.month == 12 and parsed.month <= 2:
        next_year = pd.to_datetime(f"{clean} {eval_date.year + 1}", errors="coerce")
        if pd.notna(next_year):
            return next_year
    return parsed


def evaluate_vacancies(vacancies_df: pd.DataFrame, today: pd.Timestamp | None = None) -> pd.DataFrame:
    """Compute computed_status and human-readable reason for each vacancy row."""
    eval_date = today if today is not None else get_eval_today()

    evaluated = vacancies_df.copy()
    computed_statuses: list[str] = []
    reasons: list[str] = []

    for _, row in evaluated.iterrows():
        raw_status = str(row["status"]).strip()
        closes_text = str(row["closes"]).strip()
        parsed_date = _parse_vacancy_closing_date(closes_text, eval_date)

        if raw_status.lower() in OPEN_VACANCY_STATUSES:
            if pd.notna(parsed_date) and parsed_date < eval_date:
                computed_statuses.append("closed")
                reasons.append(f"Deadline {closes_text} passed")
            elif pd.notna(parsed_date):
                computed_statuses.append("open")
                reasons.append(f"Open until {closes_text}")
            else:
                computed_statuses.append("open")
                reasons.append(f"Open ({closes_text})" if closes_text else "Open (no deadline specified)")
        else:
            computed_statuses.append("closed")
            status_label = raw_status.lower() if raw_status else "closed"
            if closes_text:
                reasons.append(f"Marked {status_label} ({closes_text})")
            else:
                reasons.append(f"Marked {status_label}")

    evaluated["role_id_clean"] = evaluated["role_id"].astype(str).str.strip()
    evaluated["role_clean"] = evaluated["role"].astype(str).str.strip()
    evaluated["status_clean"] = evaluated["status"].astype(str).str.strip()
    evaluated["closes_clean"] = evaluated["closes"].astype(str).str.strip()
    evaluated["description_clean"] = evaluated["description"].astype(str).str.strip()
    evaluated["computed_status"] = computed_statuses
    evaluated["reason"] = reasons
    return evaluated


def get_open_roles(eval_vacancies_df: pd.DataFrame) -> list[str]:
    """Return list of role names whose computed_status is 'open'."""
    mask = eval_vacancies_df["computed_status"] == "open"
    return eval_vacancies_df.loc[mask, "role_clean"].tolist()


def is_role_open(role_name: str, eval_vacancies_df: pd.DataFrame) -> bool:
    """Globally verify whether a role is currently open for applications/switches."""
    target = (role_name or "").strip().lower()
    if not target:
        return False
    matches = eval_vacancies_df[eval_vacancies_df["role_clean"].str.lower() == target]
    if matches.empty:
        return False
    return bool((matches["computed_status"] == "open").all())


# ---------------------------------------------------------------------------
# Pipeline & Interview Slot Helpers
# ---------------------------------------------------------------------------
def get_allowed_next_statuses(current_status: str) -> list[str]:
    """Return allowed status options for the hiring pipeline state machine."""
    curr = (current_status or "").strip().lower()
    if curr in ALLOWED_STATUS_TRANSITIONS:
        return ALLOWED_STATUS_TRANSITIONS[curr]
    return [curr] if curr else ["submitted"]


def is_valid_status_transition(current_status: str, target_status: str) -> bool:
    """Check whether moving from current_status to target_status follows the pipeline."""
    curr = (current_status or "").strip().lower()
    nxt = (target_status or "").strip().lower()
    return nxt in get_allowed_next_statuses(curr)


def parse_interview_slot(raw_value: str, fallback_date: pd.Timestamp) -> tuple[datetime.date, str]:
    """Parse 'YYYY-MM-DD HH:MM' or 'YYYY-MM-DD' into (date, time_slot_str)."""
    text = (raw_value or "").strip()
    if text:
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text, fmt)
                slot_time = dt.strftime("%H:%M") if fmt == "%Y-%m-%d %H:%M" else INTERVIEW_TIME_SLOTS[0]
                if slot_time not in INTERVIEW_TIME_SLOTS:
                    slot_time = INTERVIEW_TIME_SLOTS[0]
                return dt.date(), slot_time
            except ValueError:
                continue
    return fallback_date.date(), INTERVIEW_TIME_SLOTS[0]


def normalize_slot_string(raw_value: str) -> str:
    """Normalize an interview_date string to 'YYYY-MM-DD HH:MM' when time is present."""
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


def get_booked_slots_for_date(
    apps_df: pd.DataFrame,
    date_str: str,
    exclude_app_id: str | None = None,
) -> list[dict]:
    """Return scheduled/shortlisted interview entries on a given YYYY-MM-DD date."""
    booked: list[dict] = []
    for _, row in apps_df.iterrows():
        app_id = row["application_id"].strip()
        if exclude_app_id and app_id == exclude_app_id:
            continue
        if row["status"].strip().lower() not in SLOT_HOLDING_STATUSES:
            continue
        slot_val = normalize_slot_string(row["interview_date"])
        if slot_val.startswith(date_str):
            time_part = slot_val.split(" ", 1)[1] if " " in slot_val else "(time unspecified)"
            booked.append(
                {
                    "application_id": app_id,
                    "candidate_name": row["candidate_name"].strip(),
                    "slot": slot_val,
                    "time": time_part,
                }
            )
    return booked


def find_slot_conflict(
    apps_df: pd.DataFrame,
    target_slot: str,
    exclude_app_id: str | None = None,
) -> dict | None:
    """Return conflicting application info if target_slot (YYYY-MM-DD HH:MM) is already booked."""
    normalized_target = normalize_slot_string(target_slot)
    if not normalized_target:
        return None
    for _, row in apps_df.iterrows():
        app_id = row["application_id"].strip()
        if exclude_app_id and app_id == exclude_app_id:
            continue
        if row["status"].strip().lower() not in SLOT_HOLDING_STATUSES:
            continue
        existing = normalize_slot_string(row["interview_date"])
        if existing == normalized_target:
            return {
                "application_id": app_id,
                "candidate_id": row["candidate_id"].strip(),
                "candidate_name": row["candidate_name"].strip(),
                "slot": existing,
            }
    return None


def find_next_available_slot(
    apps_df: pd.DataFrame,
    start_date: datetime.date,
    exclude_app_id: str | None = None,
    horizon_days: int = 30,
) -> str:
    """Find the earliest non-overbooked YYYY-MM-DD HH:MM interview slot."""
    for offset in range(horizon_days):
        candidate_day = (start_date + timedelta(days=offset)).strftime("%Y-%m-%d")
        for time_slot in INTERVIEW_TIME_SLOTS:
            slot_str = f"{candidate_day} {time_slot}"
            if find_slot_conflict(apps_df, slot_str, exclude_app_id=exclude_app_id) is None:
                return slot_str
    return f"{start_date.strftime('%Y-%m-%d')} {INTERVIEW_TIME_SLOTS[0]}"


# ---------------------------------------------------------------------------
# Withdrawal Request Helpers (Admin-Only Approval)
# ---------------------------------------------------------------------------
def log_candidate_status_change(
    candidate_id: str,
    candidate_name: str,
    application_id: str,
    role_applied: str,
    old_status: str,
    new_status: str,
    admin_username: str,
    interview_date: str = "",
    source: str = "admin_pipeline",
    details: str = "",
) -> dict:
    """Persist an admin-side candidate status change entry into candidate_status_logs.csv."""
    logs_df = load_csv(CANDIDATE_STATUS_LOGS_PATH, CANDIDATE_STATUS_LOGS_COLUMNS)
    next_num = _max_trailing_number(logs_df["log_id"], default=0) + 1
    record = {
        "log_id": f"LOG-{next_num:03d}",
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "candidate_id": (candidate_id or "").strip(),
        "candidate_name": (candidate_name or "").strip(),
        "application_id": (application_id or "").strip(),
        "role_applied": (role_applied or "").strip(),
        "old_status": (old_status or "").strip(),
        "new_status": (new_status or "").strip(),
        "interview_date": (interview_date or "").strip(),
        "changed_by": (admin_username or "").strip(),
        "source": (source or "admin_pipeline").strip(),
        "details": (details or "").strip(),
    }
    logs_df = pd.concat([logs_df, pd.DataFrame([record])], ignore_index=True)
    save_csv(logs_df, CANDIDATE_STATUS_LOGS_PATH, CANDIDATE_STATUS_LOGS_COLUMNS)
    return record


def load_candidate_status_logs(candidate_id: str | None = None) -> pd.DataFrame:
    """Read admin candidate status change logs, optionally filtered to one candidate_id."""
    df = load_csv(CANDIDATE_STATUS_LOGS_PATH, CANDIDATE_STATUS_LOGS_COLUMNS)
    if candidate_id and not df.empty:
        cid_low = candidate_id.strip().lower()
        df = df[df["candidate_id"].str.strip().str.lower() == cid_low].copy()
    return df


def submit_withdrawal_request(candidate_id: str, reason: str, application_id: str | None = None) -> dict:
    """Create a pending withdrawal request in withdrawal_requests.csv awaiting admin approval."""
    target_cid = (candidate_id or "").strip().lower()
    clean_reason = (reason or "").strip() or "Not provided"
    today_str = get_eval_today().strftime("%Y-%m-%d")
    now_str = datetime.now().isoformat(timespec="seconds")

    apps_df = load_csv(APPLICATIONS_PATH, APPLICATIONS_COLUMNS)
    requests_df = load_csv(WITHDRAWAL_REQUESTS_PATH, WITHDRAWAL_REQUESTS_COLUMNS)

    if application_id:
        matches = apps_df[apps_df["application_id"].str.strip().str.lower() == application_id.strip().lower()]
    else:
        matches = apps_df[apps_df["candidate_id"].str.strip().str.lower() == target_cid]

    if matches.empty:
        return {"error": f"No application found for {application_id or candidate_id}"}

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

    created_requests: list[dict] = []
    already_pending: list[str] = []

    for _, row in eligible.iterrows():
        aid = row["application_id"].strip()
        if aid.lower() in pending_app_ids:
            already_pending.append(aid)
            continue

        req_id = next_withdrawal_request_id(requests_df)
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
        apps_df.at[app_idx, "notes"] = append_note(
            apps_df.at[app_idx, "notes"],
            f"[{today_str}] Withdrawal requested ({req_id}, pending admin approval): {clean_reason}",
        )

    if created_requests:
        save_csv(requests_df, WITHDRAWAL_REQUESTS_PATH, WITHDRAWAL_REQUESTS_COLUMNS)
        save_csv(apps_df, APPLICATIONS_PATH, APPLICATIONS_COLUMNS)

    return {
        "status": "pending_admin_approval",
        "created_requests": created_requests,
        "already_pending": already_pending,
        "message": "Withdrawal request submitted. An admin user must approve it in the Admin Dashboard.",
    }


def review_withdrawal_request(request_id: str, approve: bool, admin_username: str) -> tuple[bool, str]:
    """Approve or reject a pending withdrawal request (admin users only)."""
    if not admin_username:
        return False, "Admin authentication is required."

    requests_df = load_csv(WITHDRAWAL_REQUESTS_PATH, WITHDRAWAL_REQUESTS_COLUMNS)
    req_mask = requests_df["request_id"].str.strip() == request_id.strip()
    if not req_mask.any():
        return False, f"Withdrawal request {request_id} not found."

    req_idx = requests_df.index[req_mask][0]
    if requests_df.at[req_idx, "approval_status"].strip().lower() != "pending":
        return False, f"Withdrawal request {request_id} has already been reviewed."

    aid = requests_df.at[req_idx, "application_id"].strip()
    reason = requests_df.at[req_idx, "reason"].strip()
    now_str = datetime.now().isoformat(timespec="seconds")
    today_str = get_eval_today().strftime("%Y-%m-%d")

    apps_df = load_csv(APPLICATIONS_PATH, APPLICATIONS_COLUMNS)
    app_mask = apps_df["application_id"].str.strip() == aid
    if not app_mask.any():
        return False, f"Application {aid} not found."

    app_idx = apps_df.index[app_mask][0]
    cid = apps_df.at[app_idx, "candidate_id"].strip()
    cand_name = apps_df.at[app_idx, "candidate_name"].strip()
    role_applied = apps_df.at[app_idx, "role_applied"].strip()
    to_email = apps_df.at[app_idx, "email"].strip()
    if not to_email:
        cands_df = load_csv(CANDIDATES_PATH, CANDIDATES_COLUMNS)
        chit = cands_df[cands_df["candidate_id"].str.strip().str.lower() == cid.lower()]
        if not chit.empty:
            to_email = chit.iloc[0]["email"].strip()

    vac_df = load_csv(VACANCIES_PATH, VACANCIES_COLUMNS)
    vhit = vac_df[vac_df["role"].str.strip().str.lower() == role_applied.lower()]
    role_id = vhit.iloc[0]["role_id"].strip() if not vhit.empty and "role_id" in vhit.columns else "JOB-000"
    cand_payload = {"candidate_id": cid, "name": cand_name, "email": to_email}

    if approve:
        old_app_status = apps_df.at[app_idx, "status"].strip()
        apps_df.at[app_idx, "status"] = "withdrawn"
        apps_df.at[app_idx, "notes"] = append_note(
            apps_df.at[app_idx, "notes"],
            f"[{today_str}] Withdrawal approved by {admin_username} ({old_app_status} -> withdrawn): {reason}",
        )
        save_csv(apps_df, APPLICATIONS_PATH, APPLICATIONS_COLUMNS)

        log_candidate_status_change(
            candidate_id=cid,
            candidate_name=cand_name,
            application_id=aid,
            role_applied=role_applied,
            old_status=old_app_status,
            new_status="withdrawn",
            admin_username=admin_username,
            interview_date=apps_df.at[app_idx, "interview_date"].strip(),
            source="withdrawal_approval",
            details=f"Approved {request_id}: {reason}",
        )

        requests_df.at[req_idx, "approval_status"] = "approved"
        requests_df.at[req_idx, "reviewed_by"] = admin_username
        requests_df.at[req_idx, "reviewed_at"] = now_str
        save_csv(requests_df, WITHDRAWAL_REQUESTS_PATH, WITHDRAWAL_REQUESTS_COLUMNS)

        write_header = not WITHDRAWALS_PATH.exists() or WITHDRAWALS_PATH.stat().st_size == 0
        w_fields = ["application_id", "candidate_id", "candidate_name", "role_applied", "reason", "time"]
        with WITHDRAWALS_PATH.open(mode="a", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=w_fields)
            if write_header:
                writer.writeheader()
            writer.writerow(
                {
                    "application_id": aid,
                    "candidate_id": cid,
                    "candidate_name": cand_name,
                    "role_applied": role_applied,
                    "reason": reason,
                    "time": now_str,
                }
            )
        _notify_hr_slack_if_configured(
            f":white_check_mark: Withdrawal request *{request_id}* for `{aid}` "
            f"approved by `{admin_username}`.",
            candidate_id=cid,
        )
        if to_email:
            send_applicant_email(
                application_id=aid,
                candidate_id=cid,
                candidate_name=cand_name,
                to_email=to_email,
                role_id=role_id,
                role_title=role_applied,
                match_pct=0.0,
                outcome_status="withdrawal_approved",
                status_note=reason,
            )
        sent_to_slack = notify_candidate_task_completion(
            cand_payload,
            f"Withdrawal Approved: Your withdrawal request **{request_id}** for **{aid}** ({role_applied}) "
            f"was approved by admin (`{admin_username}`). Your application status is now `withdrawn`.",
            tool_names=["review_withdrawal_request"],
            source="admin_review",
            prefix_task_completed=False,
        )
        channel_note = "email, Slack `#recruitment-desk`, and Portal" if sent_to_slack else "email and Portal"
        return (
            True,
            f"Approved withdrawal request **{request_id}** for **{aid}** (candidate notified via {channel_note}).",
        )

    apps_df.at[app_idx, "notes"] = append_note(
        apps_df.at[app_idx, "notes"],
        f"[{today_str}] Withdrawal request {request_id} rejected by {admin_username}.",
    )
    save_csv(apps_df, APPLICATIONS_PATH, APPLICATIONS_COLUMNS)

    requests_df.at[req_idx, "approval_status"] = "rejected"
    requests_df.at[req_idx, "reviewed_by"] = admin_username
    requests_df.at[req_idx, "reviewed_at"] = now_str
    save_csv(requests_df, WITHDRAWAL_REQUESTS_PATH, WITHDRAWAL_REQUESTS_COLUMNS)
    _notify_hr_slack_if_configured(
        f":x: Withdrawal request *{request_id}* for `{aid}` rejected by `{admin_username}`.",
        candidate_id=cid,
    )
    current_app_status = apps_df.at[app_idx, "status"].strip()
    log_candidate_status_change(
        candidate_id=cid,
        candidate_name=cand_name,
        application_id=aid,
        role_applied=role_applied,
        old_status=current_app_status,
        new_status=current_app_status,
        admin_username=admin_username,
        interview_date=apps_df.at[app_idx, "interview_date"].strip(),
        source="withdrawal_rejection",
        details=f"Rejected withdrawal {request_id} (status remained {current_app_status})",
    )
    if to_email:
        send_applicant_email(
            application_id=aid,
            candidate_id=cid,
            candidate_name=cand_name,
            to_email=to_email,
            role_id=role_id,
            role_title=role_applied,
            match_pct=0.0,
            outcome_status="withdrawal_rejected",
            status_note=current_app_status,
        )
    sent_to_slack = notify_candidate_task_completion(
        cand_payload,
        f"Withdrawal Declined: Your withdrawal request **{request_id}** for **{aid}** ({role_applied}) "
        f"was rejected by admin (`{admin_username}`). Your application remains `{current_app_status}`.",
        tool_names=["review_withdrawal_request"],
        source="admin_review",
        prefix_task_completed=False,
    )
    channel_note = "email, Slack `#recruitment-desk`, and Portal" if sent_to_slack else "email and Portal"
    return (
        True,
        f"Rejected withdrawal request **{request_id}**; **{aid}** remains `{current_app_status}` "
        f"(candidate notified via {channel_note}).",
    )


def submit_reschedule_request(
    candidate_id: str,
    requested_slot: str,
    reason: str = "",
    application_id: str | None = None,
) -> dict:
    """Create a pending interview reschedule request in reschedule_requests.csv awaiting admin confirmation."""
    target_cid = (candidate_id or "").strip().lower()
    clean_slot = normalize_slot_string(requested_slot)
    clean_reason = (reason or "").strip() or "Candidate requested reschedule"
    today_str = get_eval_today().strftime("%Y-%m-%d")
    now_str = datetime.now().isoformat(timespec="seconds")

    apps_df = load_csv(APPLICATIONS_PATH, APPLICATIONS_COLUMNS)
    requests_df = load_csv(RESCHEDULE_REQUESTS_PATH, RESCHEDULE_REQUESTS_COLUMNS)

    if application_id:
        matches = apps_df[apps_df["application_id"].str.strip().str.lower() == application_id.strip().lower()]
    else:
        matches = apps_df[apps_df["candidate_id"].str.strip().str.lower() == target_cid]

    if matches.empty:
        return {"error": f"No application found for {application_id or candidate_id}"}

    eligible = matches[matches["status"].str.strip().str.lower().isin(SLOT_HOLDING_STATUSES)]
    if eligible.empty:
        return {
            "error": (
                "Only `shortlisted` or `interview_scheduled` applications can request an interview reschedule."
            )
        }

    for _, row in eligible.iterrows():
        aid = row["application_id"].strip()
        conflict = find_slot_conflict(apps_df, clean_slot, exclude_app_id=aid)
        if conflict:
            return {
                "error": (
                    f"Time slot **{clean_slot}** is already booked by `{conflict['application_id']}` "
                    f"({conflict['candidate_name']}). Please choose another date or time."
                )
            }
        for _, req_r in requests_df.iterrows():
            if (
                req_r["approval_status"].strip().lower() == "pending"
                and req_r["application_id"].strip().lower() != aid.lower()
                and normalize_slot_string(req_r["requested_interview_date"]) == clean_slot
            ):
                return {
                    "error": (
                        f"Time slot **{clean_slot}** already has a pending reschedule request for "
                        f"`{req_r['application_id']}`. Please choose another slot."
                    )
                }

    pending_app_ids = set(
        requests_df.loc[
            requests_df["approval_status"].str.strip().str.lower() == "pending", "application_id"
        ]
        .str.strip()
        .str.lower()
    )

    created_requests: list[dict] = []
    already_pending: list[str] = []

    for _, row in eligible.iterrows():
        aid = row["application_id"].strip()
        if aid.lower() in pending_app_ids:
            already_pending.append(aid)
            continue

        req_id = next_reschedule_request_id(requests_df)
        new_req = {
            "request_id": req_id,
            "application_id": aid,
            "candidate_id": row["candidate_id"].strip(),
            "candidate_name": row["candidate_name"].strip(),
            "role_applied": row["role_applied"].strip(),
            "current_interview_date": row["interview_date"].strip(),
            "requested_interview_date": clean_slot,
            "reason": clean_reason,
            "requested_at": now_str,
            "approval_status": "pending",
            "reviewed_by": "",
            "reviewed_at": "",
        }
        requests_df = pd.concat([requests_df, pd.DataFrame([new_req])], ignore_index=True)
        created_requests.append(new_req)

        app_idx = apps_df.index[apps_df["application_id"].str.strip() == aid][0]
        apps_df.at[app_idx, "notes"] = append_note(
            apps_df.at[app_idx, "notes"],
            f"[{today_str}] Reschedule to {clean_slot} requested ({req_id}, pending admin confirmation): {clean_reason}",
        )

    if created_requests:
        save_csv(requests_df, RESCHEDULE_REQUESTS_PATH, RESCHEDULE_REQUESTS_COLUMNS)
        save_csv(apps_df, APPLICATIONS_PATH, APPLICATIONS_COLUMNS)

    return {
        "status": "pending_admin_approval",
        "created_requests": created_requests,
        "already_pending": already_pending,
        "message": "Interview reschedule request submitted. An admin user must confirm it before the slot changes.",
    }


def review_reschedule_request(request_id: str, approve: bool, admin_username: str) -> tuple[bool, str]:
    """Confirm or decline a pending interview reschedule request (admin users only)."""
    if not admin_username:
        return False, "Admin authentication is required."

    requests_df = load_csv(RESCHEDULE_REQUESTS_PATH, RESCHEDULE_REQUESTS_COLUMNS)
    req_mask = requests_df["request_id"].str.strip() == request_id.strip()
    if not req_mask.any():
        return False, f"Reschedule request {request_id} not found."

    req_idx = requests_df.index[req_mask][0]
    if requests_df.at[req_idx, "approval_status"].strip().lower() != "pending":
        return False, f"Reschedule request {request_id} has already been reviewed."

    aid = requests_df.at[req_idx, "application_id"].strip()
    requested_slot = requests_df.at[req_idx, "requested_interview_date"].strip()
    reason = requests_df.at[req_idx, "reason"].strip()
    now_str = datetime.now().isoformat(timespec="seconds")
    today_str = get_eval_today().strftime("%Y-%m-%d")

    apps_df = load_csv(APPLICATIONS_PATH, APPLICATIONS_COLUMNS)
    app_mask = apps_df["application_id"].str.strip() == aid
    if not app_mask.any():
        return False, f"Application {aid} not found."

    app_idx = apps_df.index[app_mask][0]
    cid = apps_df.at[app_idx, "candidate_id"].strip()
    cand_name = apps_df.at[app_idx, "candidate_name"].strip()
    role_applied = apps_df.at[app_idx, "role_applied"].strip()
    old_status = apps_df.at[app_idx, "status"].strip()
    old_slot = apps_df.at[app_idx, "interview_date"].strip()
    to_email = apps_df.at[app_idx, "email"].strip()
    if not to_email:
        cands_df = load_csv(CANDIDATES_PATH, CANDIDATES_COLUMNS)
        chit = cands_df[cands_df["candidate_id"].str.strip().str.lower() == cid.lower()]
        if not chit.empty:
            to_email = chit.iloc[0]["email"].strip()

    vac_df = load_csv(VACANCIES_PATH, VACANCIES_COLUMNS)
    vhit = vac_df[vac_df["role"].str.strip().str.lower() == role_applied.lower()]
    role_id = vhit.iloc[0]["role_id"].strip() if not vhit.empty and "role_id" in vhit.columns else "JOB-000"
    cand_payload = {"candidate_id": cid, "name": cand_name, "email": to_email}

    if approve:
        conflict = find_slot_conflict(apps_df, requested_slot, exclude_app_id=aid)
        if conflict:
            return (
                False,
                f"Cannot confirm `{request_id}`: slot **{requested_slot}** is now booked by "
                f"`{conflict['application_id']}` ({conflict['candidate_name']}).",
            )
        new_status = "interview_scheduled" if old_status.lower() == "shortlisted" else old_status
        apps_df.at[app_idx, "status"] = new_status
        apps_df.at[app_idx, "interview_date"] = requested_slot
        apps_df.at[app_idx, "notes"] = append_note(
            apps_df.at[app_idx, "notes"],
            f"[{today_str}] Reschedule {request_id} confirmed by {admin_username}: {old_slot or 'unscheduled'} -> {requested_slot}",
        )
        save_csv(apps_df, APPLICATIONS_PATH, APPLICATIONS_COLUMNS)

        log_candidate_status_change(
            candidate_id=cid,
            candidate_name=cand_name,
            application_id=aid,
            role_applied=role_applied,
            old_status=old_status,
            new_status=new_status,
            admin_username=admin_username,
            interview_date=requested_slot,
            source="reschedule_approval",
            details=f"Confirmed {request_id} ({old_slot or 'none'} -> {requested_slot}): {reason}",
        )

        requests_df.at[req_idx, "approval_status"] = "approved"
        requests_df.at[req_idx, "reviewed_by"] = admin_username
        requests_df.at[req_idx, "reviewed_at"] = now_str
        save_csv(requests_df, RESCHEDULE_REQUESTS_PATH, RESCHEDULE_REQUESTS_COLUMNS)

        _notify_hr_slack_if_configured(
            f":white_check_mark: Interview reschedule *{request_id}* for `{aid}` confirmed by `{admin_username}` -> `{requested_slot}`.",
            candidate_id=cid,
        )
        if to_email:
            send_applicant_email(
                application_id=aid,
                candidate_id=cid,
                candidate_name=cand_name,
                to_email=to_email,
                role_id=role_id,
                role_title=role_applied,
                match_pct=0.0,
                outcome_status="reschedule_approved",
                interview_slot=requested_slot,
                status_note=reason,
            )
        sent_to_slack = notify_candidate_task_completion(
            cand_payload,
            f"Interview Reschedule Confirmed: Request **{request_id}** for **{aid}** ({role_applied}) "
            f"was confirmed by admin (`{admin_username}`). Your new interview slot is **{requested_slot}**.",
            tool_names=["review_reschedule_request"],
            source="admin_review",
            prefix_task_completed=False,
        )
        channel_note = "email, Slack `#recruitment-desk`, and Portal" if sent_to_slack else "email and Portal"
        return (
            True,
            f"Confirmed reschedule **{request_id}** for **{aid}** -> **{requested_slot}** (candidate notified via {channel_note}).",
        )

    apps_df.at[app_idx, "notes"] = append_note(
        apps_df.at[app_idx, "notes"],
        f"[{today_str}] Reschedule request {request_id} ({requested_slot}) declined by {admin_username}; slot remains {old_slot}.",
    )
    save_csv(apps_df, APPLICATIONS_PATH, APPLICATIONS_COLUMNS)

    requests_df.at[req_idx, "approval_status"] = "rejected"
    requests_df.at[req_idx, "reviewed_by"] = admin_username
    requests_df.at[req_idx, "reviewed_at"] = now_str
    save_csv(requests_df, RESCHEDULE_REQUESTS_PATH, RESCHEDULE_REQUESTS_COLUMNS)

    _notify_hr_slack_if_configured(
        f":x: Interview reschedule *{request_id}* for `{aid}` ({requested_slot}) declined by `{admin_username}`.",
        candidate_id=cid,
    )
    log_candidate_status_change(
        candidate_id=cid,
        candidate_name=cand_name,
        application_id=aid,
        role_applied=role_applied,
        old_status=old_status,
        new_status=old_status,
        admin_username=admin_username,
        interview_date=old_slot,
        source="reschedule_rejection",
        details=f"Declined reschedule {request_id} ({requested_slot}); slot remained {old_slot}",
    )
    if to_email:
        send_applicant_email(
            application_id=aid,
            candidate_id=cid,
            candidate_name=cand_name,
            to_email=to_email,
            role_id=role_id,
            role_title=role_applied,
            match_pct=0.0,
            outcome_status="reschedule_rejected",
            interview_slot=old_slot,
        )
    sent_to_slack = notify_candidate_task_completion(
        cand_payload,
        f"Interview Reschedule Declined: Request **{request_id}** (`{requested_slot}`) for **{aid}** ({role_applied}) "
        f"was declined by admin (`{admin_username}`). Your existing slot remains **{old_slot or 'Unscheduled'}**.",
        tool_names=["review_reschedule_request"],
        source="admin_review",
        prefix_task_completed=False,
    )
    channel_note = "email, Slack `#recruitment-desk`, and Portal" if sent_to_slack else "email and Portal"
    return (
        True,
        f"Declined reschedule request **{request_id}**; **{aid}** remains at `{old_slot or 'Unscheduled'}` "
        f"(candidate notified via {channel_note}).",
    )


def _sync_candidate_skills_from_match(candidate_id: str, matched_terms: list[str]) -> None:
    """Populate candidate skills from CV matches if empty, or append new matched terms."""
    clean_terms = [t.strip() for t in (matched_terms or []) if t and t.strip()]
    if not candidate_id or not clean_terms:
        return
    cands_df = load_csv(CANDIDATES_PATH, CANDIDATES_COLUMNS)
    cmask = cands_df["candidate_id"].str.strip().str.lower() == candidate_id.strip().lower()
    if not cmask.any():
        return
    idx = cands_df.index[cmask][0]
    existing = [s.strip() for s in str(cands_df.at[idx, "skills"]).split(",") if s.strip()]
    existing_low = {s.lower() for s in existing}
    changed = False
    for term in clean_terms:
        if term.lower() not in existing_low:
            existing.append(term)
            existing_low.add(term.lower())
            changed = True
    if changed:
        cands_df.at[idx, "skills"] = ", ".join(existing)
        save_csv(cands_df, CANDIDATES_PATH, CANDIDATES_COLUMNS)


def _resolve_role_context(role_applied: str, eval_vacancies_df: pd.DataFrame) -> tuple[str, str, bool]:
    """Return (role_id, jd_text, is_open) for a role name."""
    clean_role = (role_applied or "").strip()
    matches = eval_vacancies_df[
        eval_vacancies_df["role_clean"].str.strip().str.lower() == clean_role.lower()
    ]
    if matches.empty:
        return "JOB-000", _default_jd_for_role(clean_role), False
    row = matches.iloc[0]
    return (
        row["role_id_clean"],
        row["description_clean"] or _default_jd_for_role(clean_role),
        row["computed_status"] == "open",
    )


def _load_stored_cv_text(cv_filename: str) -> tuple[bool, str]:
    """Read and validate a stored CV file in UPLOADED_CVS_DIR."""
    clean_cv = (cv_filename or "").strip()
    if not clean_cv:
        return False, ""
    cv_path = UPLOADED_CVS_DIR / clean_cv
    if not cv_path.exists() or not cv_path.is_file():
        return False, ""
    scan = scan_uploaded_cv_file(cv_path.name, cv_path.read_bytes())
    if not scan.get("ok"):
        return False, ""
    return True, scan.get("extracted_text", "")


def _log_stage_chain(
    candidate_id: str,
    candidate_name: str,
    application_id: str,
    role_applied: str,
    transitions: list[tuple[str, str]],
    actor: str,
    interview_date: str,
    source: str,
    details: str,
) -> None:
    """Record ordered automated transitions in candidate_status_logs.csv."""
    for old_st, new_st in transitions:
        if old_st == new_st:
            continue
        log_candidate_status_change(
            candidate_id=candidate_id,
            candidate_name=candidate_name,
            application_id=application_id,
            role_applied=role_applied,
            old_status=old_st,
            new_status=new_st,
            admin_username=actor,
            interview_date=interview_date if new_st in SLOT_HOLDING_STATUSES else "",
            source=source,
            details=details,
        )


def run_automated_recruitment_pipeline(
    eval_today: pd.Timestamp | None = None,
    actor: str = "auto_pipeline",
    include_without_cv: bool = False,
    finalize_due_interviews: bool = False,
    auto_schedule_shortlisted: bool = True,
    auto_close_expired_roles: bool = True,
) -> list[dict]:
    """End-to-end Auto-Pilot engine advancing submitted -> under_review -> shortlisted/rejected -> interview_scheduled -> hired/rejected."""
    eval_date = eval_today if eval_today is not None else get_eval_today()
    today_str = eval_date.strftime("%Y-%m-%d")

    vac_df = load_csv(VACANCIES_PATH, VACANCIES_COLUMNS)
    eval_vac = evaluate_vacancies(vac_df, eval_date)
    apps_df = load_csv(APPLICATIONS_PATH, APPLICATIONS_COLUMNS)
    cands_df = load_csv(CANDIDATES_PATH, CANDIDATES_COLUMNS)

    if apps_df.empty:
        return []

    cand_lookup: dict[str, dict] = {}
    for _, crow in cands_df.iterrows():
        cid_k = crow["candidate_id"].strip().lower()
        if cid_k:
            cand_lookup[cid_k] = {
                "candidate_id": crow["candidate_id"].strip(),
                "name": crow["name"].strip(),
                "email": crow["email"].strip(),
                "skills": crow["skills"].strip(),
                "years": crow["years"].strip(),
            }

    events: list[dict] = []
    dirty_apps = False

    for idx in apps_df.index:
        aid = apps_df.at[idx, "application_id"].strip()
        cid = apps_df.at[idx, "candidate_id"].strip()
        cname = apps_df.at[idx, "candidate_name"].strip()
        to_email = apps_df.at[idx, "email"].strip()
        role_applied = apps_df.at[idx, "role_applied"].strip()
        curr_status = apps_df.at[idx, "status"].strip().lower()
        curr_slot = apps_df.at[idx, "interview_date"].strip()
        cv_file = apps_df.at[idx, "cv_filename"].strip()
        curr_pct_str = apps_df.at[idx, "cv_match_pct"].strip()
        existing_notes = apps_df.at[idx, "notes"]

        cand_rec = cand_lookup.get(cid.lower(), {})
        if not to_email:
            to_email = cand_rec.get("email", "")
        role_id, jd_text, role_is_open = _resolve_role_context(role_applied, eval_vac)
        cand_payload = {"candidate_id": cid, "name": cname, "email": to_email}

        if curr_status in TERMINAL_STATUSES:
            continue

        # 1) Auto-close active pre-interview apps when vacancy closed/expired
        if auto_close_expired_roles and curr_status in {"submitted", "under_review"} and not role_is_open:
            transitions = []
            if curr_status == "submitted":
                transitions.append(("submitted", "under_review"))
                transitions.append(("under_review", "rejected"))
            else:
                transitions.append((curr_status, "rejected"))
            note_msg = f"[{today_str}] Auto-Pilot: Vacancy '{role_applied}' is closed/expired -> rejected"
            apps_df.at[idx, "status"] = "rejected"
            apps_df.at[idx, "interview_date"] = ""
            apps_df.at[idx, "notes"] = append_note(existing_notes, note_msg)
            dirty_apps = True

            _log_stage_chain(
                cid, cname, aid, role_applied, transitions, actor, "", "auto_closed_role", note_msg
            )
            if to_email:
                send_applicant_email(
                    application_id=aid,
                    candidate_id=cid,
                    candidate_name=cname,
                    to_email=to_email,
                    role_id=role_id,
                    role_title=role_applied,
                    match_pct=0.0,
                    outcome_status="rejected",
                    missing_terms=["Role vacancy closed/filled"],
                )
            notify_candidate_task_completion(
                cand_payload,
                f"Auto-Pilot Update: Application **{aid}** ({role_applied}) was closed (`rejected`) because the vacancy closed.",
                tool_names=["run_automated_recruitment_pipeline"],
                source="admin_review",
                prefix_task_completed=False,
            )
            events.append(
                {
                    "application_id": aid,
                    "candidate_id": cid,
                    "role": role_applied,
                    "from_status": curr_status,
                    "to_status": "rejected",
                    "score": curr_pct_str or "—",
                    "interview_date": "",
                    "reason": "Vacancy closed/expired",
                }
            )
            continue

        # 2) Auto-review submitted / under_review applications (with CV or profile fallback)
        if curr_status in {"submitted", "under_review"}:
            has_cv, cv_text = _load_stored_cv_text(cv_file)
            should_score_profile = (not has_cv) and include_without_cv
            if has_cv or should_score_profile:
                if has_cv:
                    score_res = score_cv_against_jd(cv_text, jd_text, role_applied)
                    eval_label = f"CV `{cv_file}`"
                    _sync_candidate_skills_from_match(cid, score_res.get("matched_terms", []))
                else:
                    score_res = score_profile_against_jd(
                        cand_rec.get("skills", ""),
                        cand_rec.get("years", "0"),
                        existing_notes,
                        jd_text,
                        role_applied,
                    )
                    eval_label = "Profile skills & experience"

                match_pct = float(score_res["match_pct"])
                match_pct_str = f"{match_pct:.1f}"
                transitions = []
                if curr_status == "submitted":
                    transitions.append(("submitted", "under_review"))

                if match_pct > CV_SHORTLIST_THRESHOLD:
                    transitions.append(("under_review", "shortlisted"))
                    if auto_schedule_shortlisted:
                        assigned_slot = curr_slot or find_next_available_slot(
                            apps_df, eval_date.date() + timedelta(days=1), exclude_app_id=aid
                        )
                        if curr_slot and find_slot_conflict(apps_df, curr_slot, exclude_app_id=aid):
                            assigned_slot = find_next_available_slot(
                                apps_df, eval_date.date() + timedelta(days=1), exclude_app_id=aid
                            )
                        final_status = "interview_scheduled"
                        transitions.append(("shortlisted", "interview_scheduled"))
                        email_outcome = "interview_scheduled"
                        note_msg = (
                            f"[{today_str}] Auto-Pilot reviewed {eval_label} ({match_pct_str}% > {CV_SHORTLIST_THRESHOLD:.0f}%) "
                            f"-> shortlisted -> interview_scheduled ({assigned_slot})"
                        )
                        portal_msg = (
                            f"Auto-Pilot Update: Application **{aid}** ({role_applied}) scored **{match_pct_str}%** — "
                            f"automatically **shortlisted** and interview scheduled for **{assigned_slot}**."
                        )
                    else:
                        assigned_slot = curr_slot or find_next_available_slot(
                            apps_df, eval_date.date() + timedelta(days=1), exclude_app_id=aid
                        )
                        final_status = "shortlisted"
                        email_outcome = "shortlisted"
                        note_msg = (
                            f"[{today_str}] Auto-Pilot reviewed {eval_label} ({match_pct_str}% > {CV_SHORTLIST_THRESHOLD:.0f}%) "
                            f"-> shortlisted (slot: {assigned_slot})"
                        )
                        portal_msg = (
                            f"Auto-Pilot Update: Application **{aid}** ({role_applied}) scored **{match_pct_str}%** — "
                            f"automatically **shortlisted** (slot: **{assigned_slot}**)."
                        )
                else:
                    final_status = "rejected"
                    assigned_slot = ""
                    transitions.append(("under_review", "rejected"))
                    email_outcome = "rejected"
                    note_msg = (
                        f"[{today_str}] Auto-Pilot reviewed {eval_label} ({match_pct_str}% <= {CV_SHORTLIST_THRESHOLD:.0f}%) "
                        "-> rejected"
                    )
                    portal_msg = (
                        f"Auto-Pilot Update: Application **{aid}** ({role_applied}) scored **{match_pct_str}%** "
                        f"(<= {CV_SHORTLIST_THRESHOLD:.0f}%) and was marked **rejected**."
                    )

                apps_df.at[idx, "status"] = final_status
                apps_df.at[idx, "interview_date"] = assigned_slot
                apps_df.at[idx, "cv_match_pct"] = match_pct_str
                apps_df.at[idx, "match_details"] = score_res["details"]
                apps_df.at[idx, "notes"] = append_note(existing_notes, note_msg)
                dirty_apps = True

                _log_stage_chain(
                    cid, cname, aid, role_applied, transitions, actor, assigned_slot, "auto_review", note_msg
                )
                if to_email:
                    send_applicant_email(
                        application_id=aid,
                        candidate_id=cid,
                        candidate_name=cname,
                        to_email=to_email,
                        role_id=role_id,
                        role_title=role_applied,
                        match_pct=match_pct,
                        outcome_status=email_outcome,
                        interview_slot=assigned_slot,
                        missing_terms=score_res.get("missing_terms", []),
                    )
                notify_candidate_task_completion(
                    cand_payload,
                    portal_msg,
                    tool_names=["run_automated_recruitment_pipeline"],
                    source="admin_review",
                    prefix_task_completed=False,
                )
                events.append(
                    {
                        "application_id": aid,
                        "candidate_id": cid,
                        "role": role_applied,
                        "from_status": curr_status,
                        "to_status": final_status,
                        "score": f"{match_pct_str}%",
                        "interview_date": assigned_slot,
                        "reason": f"Scored via {eval_label}",
                    }
                )
                continue

        # 3) Auto-schedule shortlisted applications into interview_scheduled
        if auto_schedule_shortlisted and curr_status == "shortlisted":
            assigned_slot = curr_slot
            if not assigned_slot or find_slot_conflict(apps_df, assigned_slot, exclude_app_id=aid):
                assigned_slot = find_next_available_slot(
                    apps_df, eval_date.date() + timedelta(days=1), exclude_app_id=aid
                )
            note_msg = f"[{today_str}] Auto-Pilot automatically scheduled shortlisted application -> {assigned_slot}"
            apps_df.at[idx, "status"] = "interview_scheduled"
            apps_df.at[idx, "interview_date"] = assigned_slot
            apps_df.at[idx, "notes"] = append_note(existing_notes, note_msg)
            dirty_apps = True

            _log_stage_chain(
                cid,
                cname,
                aid,
                role_applied,
                [("shortlisted", "interview_scheduled")],
                actor,
                assigned_slot,
                "auto_schedule",
                note_msg,
            )
            try:
                pct_val = float(curr_pct_str) if curr_pct_str else 0.0
            except ValueError:
                pct_val = 0.0
            if to_email:
                send_applicant_email(
                    application_id=aid,
                    candidate_id=cid,
                    candidate_name=cname,
                    to_email=to_email,
                    role_id=role_id,
                    role_title=role_applied,
                    match_pct=pct_val,
                    outcome_status="interview_scheduled",
                    interview_slot=assigned_slot,
                )
            notify_candidate_task_completion(
                cand_payload,
                f"Auto-Pilot Update: Shortlisted application **{aid}** ({role_applied}) now has confirmed interview slot **{assigned_slot}**.",
                tool_names=["run_automated_recruitment_pipeline"],
                source="admin_review",
                prefix_task_completed=False,
            )
            events.append(
                {
                    "application_id": aid,
                    "candidate_id": cid,
                    "role": role_applied,
                    "from_status": "shortlisted",
                    "to_status": "interview_scheduled",
                    "score": f"{curr_pct_str}%" if curr_pct_str else "—",
                    "interview_date": assigned_slot,
                    "reason": "Auto-scheduled interview slot",
                }
            )
            continue

        # 4) Auto-finalize past/due interviews -> hired / rejected
        if finalize_due_interviews and curr_status == "interview_scheduled" and curr_slot:
            slot_date, _ = parse_interview_slot(curr_slot, eval_date)
            if slot_date <= eval_date.date():
                missing_list: list[str] = []
                if curr_pct_str:
                    try:
                        final_score = float(curr_pct_str)
                    except ValueError:
                        final_score = 0.0
                else:
                    has_cv, cv_text = _load_stored_cv_text(cv_file)
                    if has_cv:
                        sres = score_cv_against_jd(cv_text, jd_text, role_applied)
                    else:
                        sres = score_profile_against_jd(
                            cand_rec.get("skills", ""),
                            cand_rec.get("years", "0"),
                            existing_notes,
                            jd_text,
                            role_applied,
                        )
                    final_score = float(sres["match_pct"])
                    missing_list = sres.get("missing_terms", [])
                    apps_df.at[idx, "cv_match_pct"] = f"{final_score:.1f}"
                    apps_df.at[idx, "match_details"] = sres["details"]

                if role_is_open and final_score > CV_SHORTLIST_THRESHOLD:
                    new_st = "hired"
                    outcome = "hired"
                    note_msg = (
                        f"[{today_str}] Auto-Pilot finalized completed interview ({curr_slot}) "
                        f"with fit {final_score:.1f}% (> {CV_SHORTLIST_THRESHOLD:.0f}%) -> hired"
                    )
                    portal_msg = (
                        f"Congratulations! Following your completed interview ({curr_slot}), "
                        f"application **{aid}** ({role_applied}) is automatically updated to **hired**."
                    )
                else:
                    new_st = "rejected"
                    outcome = "rejected"
                    reason_tag = "vacancy closed" if not role_is_open else f"fit {final_score:.1f}% <= {CV_SHORTLIST_THRESHOLD:.0f}%"
                    note_msg = f"[{today_str}] Auto-Pilot finalized completed interview ({curr_slot}) ({reason_tag}) -> rejected"
                    portal_msg = (
                        f"Auto-Pilot Update: Application **{aid}** ({role_applied}) was finalized as **rejected** "
                        f"after interview evaluation ({reason_tag})."
                    )

                apps_df.at[idx, "status"] = new_st
                apps_df.at[idx, "notes"] = append_note(existing_notes, note_msg)
                dirty_apps = True

                _log_stage_chain(
                    cid,
                    cname,
                    aid,
                    role_applied,
                    [("interview_scheduled", new_st)],
                    actor,
                    curr_slot,
                    "auto_interview_decision",
                    note_msg,
                )
                if to_email:
                    send_applicant_email(
                        application_id=aid,
                        candidate_id=cid,
                        candidate_name=cname,
                        to_email=to_email,
                        role_id=role_id,
                        role_title=role_applied,
                        match_pct=final_score,
                        outcome_status=outcome,
                        interview_slot=curr_slot,
                        missing_terms=missing_list,
                    )
                notify_candidate_task_completion(
                    cand_payload,
                    portal_msg,
                    tool_names=["run_automated_recruitment_pipeline"],
                    source="admin_review",
                    prefix_task_completed=False,
                )
                events.append(
                    {
                        "application_id": aid,
                        "candidate_id": cid,
                        "role": role_applied,
                        "from_status": "interview_scheduled",
                        "to_status": new_st,
                        "score": f"{final_score:.1f}%",
                        "interview_date": curr_slot,
                        "reason": "Due interview finalized",
                    }
                )

    if dirty_apps:
        save_csv(apps_df, APPLICATIONS_PATH, APPLICATIONS_COLUMNS)

    return events


# ---------------------------------------------------------------------------
# Candidate Portal AI Assistant (Connected to mcp_server.py via MCP Client)
# ---------------------------------------------------------------------------


def run_candidate_agent_turn(
    user_message: str,
    eval_today: pd.Timestamp,
    authenticated_candidate_id: str,
) -> tuple[str, list[dict]]:
    """Run up to 5 Gemini tool-calling turns scoped to authenticated_candidate_id via MCP."""
    history = list(st.session_state.get("chat_gemini_history", []))
    pending_state = st.session_state.setdefault("chat_pending_state", {})
    reply_text, tool_logs, updated_history = mcp_client_bridge.run_mcp_gemini_turn(
        user_message=user_message,
        history=history,
        eval_date_str=eval_today.strftime("%Y-%m-%d"),
        authenticated_candidate_id=authenticated_candidate_id,
        pending_state=pending_state,
    )
    st.session_state["chat_gemini_history"] = mcp_client_bridge._sanitized_history_tail(
        updated_history, max_items=16
    )
    return reply_text, tool_logs


# ---------------------------------------------------------------------------
# Slack Socket Mode Process & Notification Helpers
# ---------------------------------------------------------------------------
def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return True
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def get_slack_bot_status() -> tuple[bool, int | None]:
    """Return (is_running, pid) for the local Slack Socket Mode worker."""
    if not SLACK_PID_FILE.exists():
        return False, None
    try:
        pid = int(SLACK_PID_FILE.read_text(encoding="utf-8").strip())
    except Exception:
        return False, None
    if _pid_is_alive(pid):
        return True, pid
    try:
        SLACK_PID_FILE.unlink()
    except OSError:
        pass
    return False, None


def start_slack_socket_bot() -> tuple[bool, str]:
    """Start slack_bot.py in Socket Mode if Slack tokens are configured."""
    running, pid = get_slack_bot_status()
    if running:
        return True, f"Slack Socket Mode bot is already running (PID {pid})."

    load_dotenv(BASE_DIR / ".env")
    if not os.getenv("SLACK_BOT_TOKEN", "").strip() or not os.getenv("SLACK_APP_TOKEN", "").strip():
        return (
            False,
            "Cannot start Socket Mode: `SLACK_BOT_TOKEN` and `SLACK_APP_TOKEN` must be set in `.env`.",
        )

    creationflags = (
        (subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS)
        if os.name == "nt"
        else 0
    )
    proc = subprocess.Popen(
        [sys.executable, str(SLACK_BOT_PATH)],
        cwd=str(BASE_DIR),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )
    SLACK_PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    return True, f"Started Slack Socket Mode bot (PID {proc.pid})."


def stop_slack_socket_bot() -> tuple[bool, str]:
    """Stop the running Slack Socket Mode worker process."""
    running, pid = get_slack_bot_status()
    if not running or pid is None:
        return True, "Slack Socket Mode bot is already stopped."
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            os.kill(pid, 15)
    except Exception as exc:
        return False, f"Failed to stop Slack Socket Mode bot (PID {pid}): {exc}"
    if SLACK_PID_FILE.exists():
        try:
            SLACK_PID_FILE.unlink()
        except OSError:
            pass
    return True, f"Stopped Slack Socket Mode bot (PID {pid})."


def candidate_has_used_slack_chat(candidate_id: str) -> bool:
    """Return True only if the candidate has actually chatted with the agent via Slack."""
    cid_low = (candidate_id or "").strip().lower()
    if not cid_low or not SLACK_ACTIVITY_PATH.exists() or SLACK_ACTIVITY_PATH.stat().st_size == 0:
        return False
    df = pd.read_csv(SLACK_ACTIVITY_PATH, dtype=str, keep_default_na=False)
    for col in SLACK_ACTIVITY_COLUMNS:
        if col not in df.columns:
            df[col] = ""
    mask = (df["candidate_id"].str.strip().str.lower() == cid_low) & (
        df["event_type"].str.strip().str.lower().isin(SLACK_INBOUND_CHAT_EVENTS)
    )
    return bool(mask.any())


def _notify_hr_slack_if_configured(text: str, candidate_id: str = "") -> None:
    """Best-effort Slack HR channel alert via mcp_server.py (only when candidate used Slack chat)."""
    if candidate_id and not candidate_has_used_slack_chat(candidate_id):
        return
    load_dotenv(BASE_DIR / ".env")
    bot_token = os.getenv("SLACK_BOT_TOKEN", "").strip()
    hr_channel = os.getenv("SLACK_HR_CHANNEL_ID", "").strip()
    if not bot_token or not hr_channel:
        return
    try:
        mcp_client_bridge.call_mcp_tool("post_slack_message", {"channel": hr_channel, "text": text})
    except Exception:
        pass


def get_recruitment_desk_channel_id() -> str:
    """Resolve the #recruitment-desk channel ID from .env or Slack conversations.list."""
    load_dotenv(BASE_DIR / ".env")
    env_cid = os.getenv("SLACK_CHANNEL_ID", "").strip()
    if env_cid:
        return env_cid
    bot_token = os.getenv("SLACK_BOT_TOKEN", "").strip()
    if not bot_token:
        return ""
    target_name = os.getenv("SLACK_CHANNEL_NAME", "recruitment-desk").strip().lstrip("#").lower()
    try:
        from slack_sdk import WebClient

        client = WebClient(token=bot_token)
        resp = client.conversations_list(types="public_channel,private_channel", limit=200)
        for ch in resp.get("channels", []):
            if (ch.get("name") or "").strip().lower() == target_name:
                return ch.get("id", "")
    except Exception:
        pass
    return ""


def invite_candidate_to_recruitment_desk(email: str, candidate_id: str) -> dict:
    """Look up an applied candidate by email in Slack and invite them to #recruitment-desk."""
    load_dotenv(BASE_DIR / ".env")
    bot_token = os.getenv("SLACK_BOT_TOKEN", "").strip()
    if not bot_token:
        return {"email": email, "candidate_id": candidate_id, "status": "skipped (no SLACK_BOT_TOKEN)"}

    channel_id = get_recruitment_desk_channel_id()
    if not channel_id:
        return {"email": email, "candidate_id": candidate_id, "status": "skipped (#recruitment-desk not found)"}

    try:
        from slack_sdk import WebClient
        from slack_sdk.errors import SlackApiError

        client = WebClient(token=bot_token)
        try:
            lookup = client.users_lookupByEmail(email=email.strip())
            slack_uid = lookup.get("user", {}).get("id", "")
        except SlackApiError as exc:
            err_code = str(exc.response.get("error", exc))
            return {"email": email, "candidate_id": candidate_id, "status": f"lookup_skipped ({err_code})"}

        if not slack_uid:
            return {"email": email, "candidate_id": candidate_id, "status": "no_matching_slack_user"}

        try:
            client.conversations_invite(channel=channel_id, users=slack_uid)
            return {
                "email": email,
                "candidate_id": candidate_id,
                "slack_user_id": slack_uid,
                "status": "invited",
            }
        except SlackApiError as exc:
            err_code = str(exc.response.get("error", exc))
            if err_code == "already_in_channel":
                return {
                    "email": email,
                    "candidate_id": candidate_id,
                    "slack_user_id": slack_uid,
                    "status": "already_in_channel",
                }
            return {
                "email": email,
                "candidate_id": candidate_id,
                "slack_user_id": slack_uid,
                "status": f"invite_error ({err_code})",
            }
    except Exception as exc:
        return {"email": email, "candidate_id": candidate_id, "status": f"error ({exc})"}


def sync_applied_candidates_to_recruitment_desk() -> list[dict]:
    """Invite all candidates who have applied in applications.csv into #recruitment-desk."""
    apps_df = load_csv(APPLICATIONS_PATH, APPLICATIONS_COLUMNS)
    cands_df = load_csv(CANDIDATES_PATH, CANDIDATES_COLUMNS)
    applied_cids = {c.strip().lower() for c in apps_df["candidate_id"].tolist() if c.strip()}
    email_map: dict[str, str] = {}
    for _, crow in cands_df.iterrows():
        cid = crow["candidate_id"].strip()
        if cid.lower() in applied_cids and crow["email"].strip():
            email_map[cid] = crow["email"].strip()
    for _, arow in apps_df.iterrows():
        cid = arow["candidate_id"].strip()
        if cid not in email_map and arow["email"].strip():
            email_map[cid] = arow["email"].strip()

    results = []
    for cid, em in email_map.items():
        results.append(invite_candidate_to_recruitment_desk(em, cid))
    return results


def load_candidate_slack_history(candidate_id: str) -> list[dict]:
    """Read Slack messages & bot replies belonging to the authenticated candidate_id."""
    if not SLACK_ACTIVITY_PATH.exists() or SLACK_ACTIVITY_PATH.stat().st_size == 0:
        return []
    df = pd.read_csv(SLACK_ACTIVITY_PATH, dtype=str, keep_default_na=False)
    for col in SLACK_ACTIVITY_COLUMNS:
        if col not in df.columns:
            df[col] = ""
    cid_low = (candidate_id or "").strip().lower()
    if not cid_low:
        return []
    own = df[df["candidate_id"].str.strip().str.lower() == cid_low].copy()
    return own.to_dict(orient="records")


def _lookup_slack_user_id_for_candidate(candidate_id: str, email: str) -> str:
    """Resolve Slack user ID from slack_sessions.csv or Slack email lookup."""
    if SLACK_SESSIONS_PATH.exists() and SLACK_SESSIONS_PATH.stat().st_size > 0:
        sess_df = load_csv(SLACK_SESSIONS_PATH, SLACK_SESSIONS_COLUMNS)
        hit = sess_df[sess_df["candidate_id"].str.strip().str.lower() == candidate_id.strip().lower()]
        if not hit.empty and hit.iloc[0]["slack_user_id"].strip():
            return hit.iloc[0]["slack_user_id"].strip()

    load_dotenv(BASE_DIR / ".env")
    bot_token = os.getenv("SLACK_BOT_TOKEN", "").strip()
    if bot_token and (email or "").strip():
        try:
            from slack_sdk import WebClient

            client = WebClient(token=bot_token)
            lookup = client.users_lookupByEmail(email=email.strip())
            return (lookup.get("user", {}) or {}).get("id", "")
        except Exception:
            pass
    return ""


def _append_portal_chat_assistant_message(
    candidate_user: dict,
    text: str,
    tools: list[dict] | None = None,
) -> None:
    """Append a completion message to the Portal Chat Bot transcript so it is visible in Chat with Assistant."""
    my_cid = candidate_user["candidate_id"]
    my_name = candidate_user["name"]
    if "chat_messages" not in st.session_state:
        st.session_state["chat_messages"] = [
            {
                "role": "assistant",
                "text": (
                    f"Hi **{my_name}** (`{my_cid}`)! I'm your **Recruitment Desk Assistant**. I can help you:\n"
                    "- View **your** profile & applications (`get_candidate`)\n"
                    "- Check open roles, Role IDs, and Job Descriptions (`list_open_vacancies`, `check_vacancy`)\n"
                    "- Add a new skill to **your** profile & application (`update_skill`)\n"
                    "- Reschedule **your** shortlisted/scheduled interview (`reschedule_interview`)\n"
                    "- Submit a withdrawal request for **your** application (`withdraw_application`)"
                ),
                "tools": [],
            }
        ]
    st.session_state["chat_messages"].append(
        {"role": "assistant", "text": text, "tools": tools or []}
    )


def load_candidate_portal_notifications(candidate_id: str) -> list[dict]:
    """Load Portal-side notifications (e.g., admin withdrawal review outcomes) for candidate_id."""
    if not PORTAL_NOTIFICATIONS_PATH.exists() or PORTAL_NOTIFICATIONS_PATH.stat().st_size == 0:
        return []
    df = pd.read_csv(PORTAL_NOTIFICATIONS_PATH, dtype=str, keep_default_na=False)
    for col in PORTAL_NOTIFICATIONS_COLUMNS:
        if col not in df.columns:
            df[col] = ""
    cid_low = (candidate_id or "").strip().lower()
    if not cid_low:
        return []
    own = df[df["candidate_id"].str.strip().str.lower() == cid_low].copy()
    return own.to_dict(orient="records")


def _append_portal_notification(candidate_id: str, source: str, message: str, tools_label: str) -> None:
    try:
        write_header = not PORTAL_NOTIFICATIONS_PATH.exists() or PORTAL_NOTIFICATIONS_PATH.stat().st_size == 0
        with PORTAL_NOTIFICATIONS_PATH.open(mode="a", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=PORTAL_NOTIFICATIONS_COLUMNS)
            if write_header:
                writer.writeheader()
            writer.writerow(
                {
                    "timestamp": datetime.now().isoformat(timespec="seconds"),
                    "candidate_id": candidate_id,
                    "source": source,
                    "message": message,
                    "tools_used": tools_label,
                }
            )
    except Exception:
        pass


def notify_candidate_task_completion(
    candidate_user: dict,
    completion_message: str,
    tool_names: list[str] | None = None,
    source: str = "chatbot",
    prefix_task_completed: bool = True,
) -> bool:
    """Deliver completion/decision updates to Portal Chat Bot, and post to Slack ONLY if user used Slack chat."""
    my_cid = (candidate_user.get("candidate_id") or "").strip()
    my_name = (candidate_user.get("name") or "").strip()
    my_email = (candidate_user.get("email") or "").strip()
    clean_msg = (completion_message or "").strip()
    if not clean_msg or not my_cid:
        return False
    if prefix_task_completed and "task completed" not in clean_msg.lower():
        clean_msg = f"Task Completed: {clean_msg}"

    tools_label = ", ".join(tool_names) if tool_names else "portal_action"
    if source == "portal_form":
        _append_portal_chat_assistant_message(candidate_user, clean_msg)
    elif source == "admin_review":
        _append_portal_notification(my_cid, source, clean_msg, tools_label)

    # Strict rule: only post messages on Slack if this candidate has used Slack to chat with the agent
    if not candidate_has_used_slack_chat(my_cid):
        return False

    slack_uid = _lookup_slack_user_id_for_candidate(my_cid, my_email)
    mention_tag = f"<@{slack_uid}> " if slack_uid else ""
    channel_id = get_recruitment_desk_channel_id()
    slack_text = f"{mention_tag}*{my_name}* (`{my_cid}`) — {clean_msg}"

    posted_to_slack = False
    if channel_id:
        try:
            res = mcp_client_bridge.call_mcp_tool(
                "post_slack_message",
                {"channel": channel_id, "text": slack_text},
            )
            posted_to_slack = isinstance(res, dict) and res.get("status") == "sent"
        except Exception:
            posted_to_slack = False

    if posted_to_slack:
        try:
            if SLACK_ACTIVITY_PATH.exists() and SLACK_ACTIVITY_PATH.stat().st_size > 0:
                existing_df = pd.read_csv(SLACK_ACTIVITY_PATH, dtype=str, keep_default_na=False)
                if "candidate_id" not in existing_df.columns:
                    existing_df["candidate_id"] = ""
                    existing_df[SLACK_ACTIVITY_COLUMNS].to_csv(SLACK_ACTIVITY_PATH, index=False)
            write_header = not SLACK_ACTIVITY_PATH.exists() or SLACK_ACTIVITY_PATH.stat().st_size == 0
            with SLACK_ACTIVITY_PATH.open(mode="a", encoding="utf-8", newline="") as file:
                writer = csv.DictWriter(file, fieldnames=SLACK_ACTIVITY_COLUMNS)
                if write_header:
                    writer.writeheader()
                writer.writerow(
                    {
                        "timestamp": datetime.now().isoformat(timespec="seconds"),
                        "event_type": f"{source}_completion",
                        "channel": channel_id or "#recruitment-desk",
                        "user_id": slack_uid or my_cid,
                        "candidate_id": my_cid,
                        "user_message": f"[{source}] confirmed action",
                        "bot_reply": clean_msg,
                        "tools_used": tools_label,
                    }
                )
        except Exception:
            pass
    return posted_to_slack


# ---------------------------------------------------------------------------
# Flash Messaging Helper
# ---------------------------------------------------------------------------
def show_flash(key: str) -> None:
    """Display and clear a one-time status message stored across st.rerun()."""
    payload = st.session_state.pop(key, None)
    if not payload:
        return
    level, message = payload
    if level == "success":
        st.success(message)
    elif level == "warning":
        st.warning(message)
    elif level == "error":
        st.error(message)
    else:
        st.info(message)


# ---------------------------------------------------------------------------
# View 1: Candidate Portal
# ---------------------------------------------------------------------------
def _render_open_vacancies_tab(eval_vacancies_df: pd.DataFrame) -> None:
    """Render Tab 1: Clickable open vacancies expanding a detailed Job Description tab."""
    open_df = eval_vacancies_df[eval_vacancies_df["computed_status"] == "open"].copy()
    closed_df = eval_vacancies_df[eval_vacancies_df["computed_status"] == "closed"].copy()

    st.subheader("Currently Open Positions")
    st.caption("Click any role below to expand its detailed job description and required skills.")

    if open_df.empty:
        st.info("There are no open roles available at the moment.")
    else:
        for _, row in open_df.iterrows():
            rid = row["role_id_clean"]
            rtitle = row["role_clean"]
            closes = row["closes_clean"]
            reason = row["reason"]
            with st.container(border=True):
                c1, c2, c3 = st.columns([3, 2, 1.5])
                with c1:
                    st.markdown(f"**`{rid}` — {rtitle}**")
                    st.caption(reason)
                with c2:
                    st.write(f"Closes: **{closes}**")
                with c3:
                    if st.button("View Job Details", key=f"open_jd_{rid}", width="stretch"):
                        st.session_state["selected_open_role_id"] = rid

        selected_rid = st.session_state.get("selected_open_role_id")
        if selected_rid:
            sel_match = open_df[open_df["role_id_clean"] == selected_rid]
            if not sel_match.empty:
                sel = sel_match.iloc[0]
                st.divider()
                with st.expander(
                    f"📄 {sel['role_id_clean']} — {sel['role_clean']} (Detailed Job Description)",
                    expanded=True,
                ):
                    jd_tab_overview, jd_tab_skills = st.tabs(
                        ["Detailed Job Description", "Required Skills & Screening Threshold"]
                    )
                    with jd_tab_overview:
                        st.markdown(f"**Role ID:** `{sel['role_id_clean']}`  |  **Closes:** {sel['closes_clean']}")
                        for line in sel["description_clean"].splitlines():
                            st.write(line)
                    with jd_tab_skills:
                        req_skills = extract_jd_skills(sel["description_clean"], sel["role_clean"])
                        st.write("Skills evaluated when your uploaded CV is parsed:")
                        st.write(", ".join(f"`{s}`" for s in req_skills))
                        st.info(
                            f"CVs matching **> {CV_SHORTLIST_THRESHOLD:.0f}%** of the job description "
                            "are automatically shortlisted with an interview slot; otherwise rejected with email feedback."
                        )

                    b_apply, b_close = st.columns([2, 1])
                    with b_apply:
                        if st.button(
                            f"Select '{sel['role_clean']}' in Application Form",
                            type="primary",
                            key=f"preselect_role_{selected_rid}",
                        ):
                            st.session_state["preselected_apply_role"] = sel["role_clean"]
                            if st.session_state.get("candidate_user"):
                                st.session_state["pending_portal_tab"] = "Apply for a Role"
                            else:
                                st.session_state["pending_guest_tab"] = "Apply for a Role"
                            st.session_state["candidate_flash"] = (
                                "info",
                                f"Role **{sel['role_clean']}** (`{sel['role_id_clean']}`) pre-selected.",
                            )
                            st.rerun()
                    with b_close:
                        if st.button("Close Details", key="close_jd_panel"):
                            st.session_state.pop("selected_open_role_id", None)
                            st.rerun()

    with st.expander(f"Closed / Expired Roles ({len(closed_df)})"):
        if closed_df.empty:
            st.caption("No closed or expired roles.")
        else:
            display_closed = closed_df[
                ["role_id_clean", "role_clean", "status_clean", "closes_clean", "reason"]
            ].rename(
                columns={
                    "role_id_clean": "role_id",
                    "role_clean": "role",
                    "status_clean": "status",
                    "closes_clean": "closes",
                }
            )
            st.dataframe(display_closed, width="stretch", hide_index=True)


def _render_candidate_login_tab() -> None:
    """Render Candidate Sign-In page using Email as Login ID and generated password."""
    st.subheader("Candidate Sign In")
    st.caption(
        "Sign in with your email and the password generated after submitting your application "
        "to track/modify your application or chat with the assistant."
    )

    with st.form("candidate_login_form"):
        login_email = st.text_input("Email (Login ID) *", placeholder="you@example.com")
        login_password = st.text_input("Password *", type="password", placeholder="Enter your password")
        cand_login_btn = st.form_submit_button("Sign In", type="primary")

    if cand_login_btn:
        cand_info, err_reason = authenticate_candidate_with_reason(login_email, login_password)
        if cand_info:
            st.session_state["candidate_user"] = cand_info
            st.session_state.pop("chat_messages", None)
            st.session_state.pop("chat_gemini_history", None)
            st.session_state["candidate_flash"] = (
                "success",
                f"Signed in as **{cand_info['name']}** (`{cand_info['candidate_id']}`).",
            )
            st.rerun()
        else:
            st.error(err_reason)

    st.info(
        "New here? Switch to **Apply for a Role** to submit an application and set your password once. "
        "Forgot your password? Contact HR/Admin to send a password reset email from the Admin Dashboard."
    )


def _render_apply_tab(
    eval_vacancies_df: pd.DataFrame,
    eval_today: pd.Timestamp,
    logged_in_candidate: dict | None = None,
) -> None:
    """Render Apply for a Role with autofilled candidate_id, required email, optional CV, and one-time password setup."""
    today_str = eval_today.strftime("%Y-%m-%d")
    open_roles = get_open_roles(eval_vacancies_df)

    st.subheader("Submit an Application")
    st.caption(
        f"Your Candidate ID is autofilled automatically. New applicants create a password once during application. "
        f"Uploading a CV is optional—if attached, it is screened automatically (> {CV_SHORTLIST_THRESHOLD:.0f}% "
        f"**shortlisted** with interview slot; <= {CV_SHORTLIST_THRESHOLD:.0f}% **rejected**)."
    )

    new_creds = st.session_state.pop("new_candidate_credentials", None)
    if new_creds:
        with st.container(border=True):
            st.success("Your Candidate Account Is Ready — Save Your Credentials Below:")
            st.markdown(
                f"- **Candidate ID (Autofilled):** `{new_creds['candidate_id']}`\n"
                f"- **Email (Login ID):** `{new_creds['email']}`\n"
                f"- **Password:** `{new_creds['password']}`"
            )
            st.info(
                "Where your password is stored: It is saved securely as a cryptographic hash in `candidate_users.csv`. "
                "Sign in anytime under **Candidate Login** — and if you ever want to update it, use the **Account & Password** tab after logging in."
            )

    last_email = st.session_state.pop("last_email_preview", None)
    if last_email:
        with st.expander(f"Email Notification Dispatched ({last_email['delivery_status']})", expanded=True):
            st.markdown(f"**To:** `{last_email['to_email']}`  |  **Subject:** {last_email['subject']}")
            st.text(last_email["body"])

    if not open_roles:
        st.warning("Applications are currently paused because no roles have an open computed status.")
        return

    preselected = st.session_state.get("preselected_apply_role")
    default_role_idx = open_roles.index(preselected) if preselected in open_roles else 0

    if logged_in_candidate:
        st.info(
            f"Applying as **{logged_in_candidate['name']}** (`{logged_in_candidate['email']}`) — "
            f"Candidate ID `{logged_in_candidate['candidate_id']}` will be autofilled."
        )

    with st.form("candidate_apply_form", clear_on_submit=True):
        role_selected = st.selectbox("Select Open Role *", open_roles, index=default_role_idx)
        if logged_in_candidate:
            name_input = logged_in_candidate["name"]
            email_input = logged_in_candidate["email"]
            chosen_password = ""
            confirm_chosen_password = ""
        else:
            c1, c2 = st.columns(2)
            with c1:
                name_input = st.text_input("Full Name *", placeholder="Enter your full name")
            with c2:
                email_input = st.text_input("Email Address *", placeholder="you@example.com")
            p1, p2 = st.columns(2)
            with p1:
                chosen_password = st.text_input(
                    "Create Password *",
                    type="password",
                    placeholder="Minimum 6 characters (created once)",
                    help="Used to sign in to your Candidate Portal; you can change it anytime after login.",
                )
            with p2:
                confirm_chosen_password = st.text_input(
                    "Confirm Password *",
                    type="password",
                    placeholder="Re-enter your password",
                )

        uploaded_cv = st.file_uploader(
            "Upload CV (PDF, DOCX, or TXT — Optional; Scanned for Security & CV Authenticity)",
            type=["pdf", "docx", "txt", "md"],
            help="Optional at submission; scanned automatically for malware/scripts and verified as a genuine CV.",
        )
        c3, c4 = st.columns([2, 1])
        with c3:
            skills_input = st.text_input(
                "Skills Summary",
                placeholder="e.g., Python, SQL, React, HR Operations",
            )
        with c4:
            years_input = st.number_input(
                "Years of Experience",
                min_value=0,
                max_value=60,
                value=1,
                step=1,
            )
        notes_input = st.text_area(
            "Application Notes (optional)",
            placeholder="Briefly describe your availability or relevant highlights...",
        )
        submitted = st.form_submit_button("Submit Application", type="primary")

    if not submitted:
        return

    clean_name = name_input.strip()
    clean_email = email_input.strip()
    fresh_vacancies = evaluate_vacancies(load_csv(VACANCIES_PATH, VACANCIES_COLUMNS), eval_today)

    if not is_role_open(role_selected, fresh_vacancies):
        st.error(f"Role '{role_selected}' is currently closed and cannot accept applications.")
        return
    if not clean_name:
        st.error("Full Name is required.")
        return
    if not clean_email or not EMAIL_REGEX.match(clean_email):
        st.error("A valid Email Address is required (field is not optional).")
        return

    fresh_cand_users = load_csv(CANDIDATE_USERS_PATH, CANDIDATE_USERS_COLUMNS)
    if not logged_in_candidate:
        if not chosen_password or len(chosen_password) < 6:
            st.error("Please create a password of at least 6 characters.")
            return
        if chosen_password != confirm_chosen_password:
            st.error("Password and Confirm Password do not match.")
            return
        existing_acct = fresh_cand_users[
            fresh_cand_users["email"].str.strip().str.lower() == clean_email.lower()
        ]
        if not existing_acct.empty:
            st.error(
                f"An account for `{clean_email}` already exists. Please sign in on the **Candidate Login** "
                "tab first before submitting another application."
            )
            return

    role_row = fresh_vacancies[fresh_vacancies["role_clean"].str.lower() == role_selected.strip().lower()].iloc[0]
    role_id = role_row["role_id_clean"]
    jd_text = role_row["description_clean"]

    fresh_candidates = load_csv(CANDIDATES_PATH, CANDIDATES_COLUMNS)
    fresh_applications = load_csv(APPLICATIONS_PATH, APPLICATIONS_COLUMNS)
    auto_cfg = load_automation_config()

    if logged_in_candidate:
        final_cand_id = logged_in_candidate["candidate_id"]
        created_password = ""
    else:
        final_cand_id = next_candidate_id(fresh_candidates, fresh_applications)
        created_password = chosen_password

    final_app_id = next_application_id(fresh_applications)
    candidate_skills_val = skills_input.strip()
    auto_transitions: list[tuple[str, str]] = []
    auto_log_source = "auto_apply"

    if uploaded_cv is not None:
        cv_bytes = uploaded_cv.getvalue()
        scan_result = scan_uploaded_cv_file(uploaded_cv.name, cv_bytes)
        if not scan_result["ok"]:
            st.error(scan_result["reason"])
            return
        cv_text = scan_result["extracted_text"]

        match_result = score_cv_against_jd(cv_text, jd_text, role_selected)
        match_pct = match_result["match_pct"]
        match_pct_str = f"{match_pct:.1f}"
        match_details_str = match_result["details"]
        missing_terms = match_result["missing_terms"]
        if not candidate_skills_val and match_result.get("matched_terms"):
            candidate_skills_val = ", ".join(match_result["matched_terms"])

        UPLOADED_CVS_DIR.mkdir(parents=True, exist_ok=True)
        safe_cv_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", uploaded_cv.name)
        stored_cv_name = f"{final_cand_id}_{safe_cv_name}"
        (UPLOADED_CVS_DIR / stored_cv_name).write_bytes(cv_bytes)

        auto_transitions.append(("submitted", "under_review"))
        if match_pct > CV_SHORTLIST_THRESHOLD:
            assigned_slot = find_next_available_slot(
                fresh_applications, eval_today.date() + timedelta(days=1)
            )
            if auto_cfg.get("auto_schedule_shortlisted", True):
                final_status = "interview_scheduled"
                email_outcome = "interview_scheduled"
                auto_transitions.extend(
                    [("under_review", "shortlisted"), ("shortlisted", "interview_scheduled")]
                )
                pipeline_note = (
                    f"[{today_str}] Auto-Pipeline: submitted -> under_review -> CV match {match_pct:.1f}% "
                    f"(> {CV_SHORTLIST_THRESHOLD:.0f}%) -> shortlisted -> interview_scheduled ({assigned_slot})"
                )
            else:
                final_status = "shortlisted"
                email_outcome = "shortlisted"
                auto_transitions.append(("under_review", "shortlisted"))
                pipeline_note = (
                    f"[{today_str}] Auto-Pipeline: submitted -> under_review -> CV match {match_pct:.1f}% "
                    f"(> {CV_SHORTLIST_THRESHOLD:.0f}%) -> shortlisted (interview slot: {assigned_slot})"
                )
        else:
            final_status = "rejected"
            email_outcome = "rejected"
            assigned_slot = ""
            auto_transitions.append(("under_review", "rejected"))
            pipeline_note = (
                f"[{today_str}] Auto-Pipeline: submitted -> under_review -> CV match {match_pct:.1f}% "
                f"(<= {CV_SHORTLIST_THRESHOLD:.0f}%) -> rejected"
            )
    elif auto_cfg.get("auto_review_without_cv", False):
        stored_cv_name = ""
        auto_log_source = "auto_apply_profile"
        match_result = score_profile_against_jd(
            candidate_skills_val,
            str(int(years_input)),
            notes_input.strip(),
            jd_text,
            role_selected,
        )
        match_pct = match_result["match_pct"]
        match_pct_str = f"{match_pct:.1f}"
        match_details_str = f"Profile skills check: {match_result['details']}"
        missing_terms = match_result["missing_terms"]
        auto_transitions.append(("submitted", "under_review"))
        if match_pct > CV_SHORTLIST_THRESHOLD:
            assigned_slot = find_next_available_slot(
                fresh_applications, eval_today.date() + timedelta(days=1)
            )
            final_status = "interview_scheduled" if auto_cfg.get("auto_schedule_shortlisted", True) else "shortlisted"
            email_outcome = final_status
            auto_transitions.append(("under_review", "shortlisted"))
            if final_status == "interview_scheduled":
                auto_transitions.append(("shortlisted", "interview_scheduled"))
            pipeline_note = (
                f"[{today_str}] Auto-Pipeline (profile match {match_pct:.1f}%): "
                f"submitted -> under_review -> {final_status} ({assigned_slot})"
            )
        else:
            final_status = "rejected"
            email_outcome = "rejected"
            assigned_slot = ""
            auto_transitions.append(("under_review", "rejected"))
            pipeline_note = (
                f"[{today_str}] Auto-Pipeline (profile match {match_pct:.1f}% <= {CV_SHORTLIST_THRESHOLD:.0f}%): "
                "submitted -> under_review -> rejected"
            )
    else:
        stored_cv_name = ""
        match_pct = 0.0
        match_pct_str = ""
        match_details_str = "CV not uploaded yet (upload reminder email sent)"
        missing_terms = []
        final_status = "submitted"
        email_outcome = "cv_pending"
        assigned_slot = ""
        pipeline_note = f"[{today_str}] submitted without CV (email sent requesting CV upload)"

    combined_notes = append_note(notes_input.strip(), pipeline_note)

    if not logged_in_candidate:
        new_cand_row = pd.DataFrame(
            [
                {
                    "candidate_id": final_cand_id,
                    "name": clean_name,
                    "email": clean_email,
                    "skills": candidate_skills_val,
                    "years": str(int(years_input)),
                }
            ]
        )
        fresh_candidates = pd.concat([fresh_candidates, new_cand_row], ignore_index=True)
        save_csv(fresh_candidates, CANDIDATES_PATH, CANDIDATES_COLUMNS)

        new_cand_user = pd.DataFrame(
            [
                {
                    "candidate_id": final_cand_id,
                    "email": clean_email,
                    "name": clean_name,
                    "password_hash": hash_password(created_password),
                    "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                }
            ]
        )
        fresh_cand_users = pd.concat([fresh_cand_users, new_cand_user], ignore_index=True)
        save_csv(fresh_cand_users, CANDIDATE_USERS_PATH, CANDIDATE_USERS_COLUMNS)
        st.session_state["new_candidate_credentials"] = {
            "candidate_id": final_cand_id,
            "email": clean_email,
            "password": created_password,
        }
    elif uploaded_cv is not None and match_result.get("matched_terms"):
        _sync_candidate_skills_from_match(final_cand_id, match_result.get("matched_terms", []))

    new_app_row = pd.DataFrame(
        [
            {
                "application_id": final_app_id,
                "candidate_id": final_cand_id,
                "candidate_name": clean_name,
                "email": clean_email,
                "role_applied": role_selected,
                "applied_date": today_str,
                "status": final_status,
                "interview_date": assigned_slot,
                "cv_filename": stored_cv_name,
                "cv_match_pct": match_pct_str,
                "match_details": match_details_str,
                "notes": combined_notes,
            }
        ]
    )
    fresh_applications = pd.concat([fresh_applications, new_app_row], ignore_index=True)
    save_csv(fresh_applications, APPLICATIONS_PATH, APPLICATIONS_COLUMNS)

    if auto_transitions:
        _log_stage_chain(
            final_cand_id,
            clean_name,
            final_app_id,
            role_selected,
            auto_transitions,
            "auto_pipeline",
            assigned_slot,
            auto_log_source,
            pipeline_note,
        )

    email_record = send_applicant_email(
        application_id=final_app_id,
        candidate_id=final_cand_id,
        candidate_name=clean_name,
        to_email=clean_email,
        role_id=role_id,
        role_title=role_selected,
        match_pct=match_pct,
        outcome_status=email_outcome,
        interview_slot=assigned_slot,
        missing_terms=missing_terms,
        account_created=bool(created_password),
    )
    st.session_state["last_email_preview"] = email_record
    st.session_state.pop("preselected_apply_role", None)

    invite_candidate_to_recruitment_desk(clean_email, final_cand_id)

    if email_outcome == "cv_pending":
        st.session_state["candidate_flash"] = (
            "info",
            f"Application **{final_app_id}** (`{final_cand_id}`) submitted for **{role_selected}**! "
            f"No CV was attached — an email has been sent to `{clean_email}` requesting you to upload your CV.",
        )
    elif final_status == "interview_scheduled":
        st.session_state["candidate_flash"] = (
            "success",
            f"Application **{final_app_id}** (`{final_cand_id}`) automatically reviewed, **shortlisted**, "
            f"and scheduled for **{role_selected}** (match: **{match_pct:.1f}%**, interview slot: **{assigned_slot}**). "
            f"Confirmation emailed to `{clean_email}`.",
        )
    elif final_status == "shortlisted":
        st.session_state["candidate_flash"] = (
            "success",
            f"Application **{final_app_id}** (`{final_cand_id}`) **shortlisted** for **{role_selected}** "
            f"(CV match: **{match_pct:.1f}%**). Tentative interview slot: **{assigned_slot}**. "
            f"Confirmation emailed to `{clean_email}`.",
        )
    else:
        st.session_state["candidate_flash"] = (
            "warning",
            f"Application **{final_app_id}** (`{final_cand_id}`) scored **{match_pct:.1f}%** against the "
            f"**{role_selected}** job description (threshold > {CV_SHORTLIST_THRESHOLD:.0f}%) and was automatically marked **rejected**. "
            f"Feedback emailed to `{clean_email}`.",
        )
    st.rerun()


def _render_track_modify_tab(
    eval_vacancies_df: pd.DataFrame,
    applications_df: pd.DataFrame,
    eval_today: pd.Timestamp,
    candidate_user: dict,
) -> None:
    """Render Track / Modify Application scoped strictly to the logged-in candidate."""
    today_str = eval_today.strftime("%Y-%m-%d")
    open_roles = get_open_roles(eval_vacancies_df)
    my_cid = candidate_user["candidate_id"].strip()

    st.subheader("Your Applications")
    st.caption(f"Autofilled Candidate ID: `{my_cid}` • Showing only your own applications.")

    matches = applications_df[
        applications_df["candidate_id"].str.strip().str.lower() == my_cid.lower()
    ].copy()

    if matches.empty:
        st.info("You have not submitted any applications yet.")
        return

    st.dataframe(matches, width="stretch", hide_index=True)

    cand_status_logs = load_candidate_status_logs(my_cid)
    if not cand_status_logs.empty:
        with st.expander(f"Admin Status Change History ({len(cand_status_logs)})"):
            st.dataframe(
                cand_status_logs.iloc[::-1][
                    ["log_id", "timestamp", "application_id", "old_status", "new_status", "interview_date", "changed_by", "details"]
                ],
                width="stretch",
                hide_index=True,
            )

    st.markdown("#### Modify Application")
    app_options = matches["application_id"].tolist()
    selected_app_id = st.selectbox(
        "Select Your Application",
        app_options,
        format_func=lambda aid: (
            f"{aid} — {matches.loc[matches['application_id'] == aid, 'role_applied'].iloc[0]} "
            f"({matches.loc[matches['application_id'] == aid, 'status'].iloc[0]})"
        ),
        key="candidate_mod_app_id",
    )
    current_app = matches[matches["application_id"] == selected_app_id].iloc[0]
    current_role = current_app["role_applied"].strip()

    action = st.radio(
        "Select Action",
        ["Upload CV", "Update Skills", "Switch Applied Role", "Reschedule Interview", "Request Withdrawal"],
        horizontal=True,
        key="candidate_mod_action",
    )

    pending_mod = st.session_state.get("candidate_pending_mod")
    if pending_mod and (
        pending_mod.get("candidate_id") != my_cid
        or pending_mod.get("application_id") != selected_app_id
        or pending_mod.get("action") != action
    ):
        st.session_state.pop("candidate_pending_mod", None)
        pending_mod = None

    if action == "Request Withdrawal":
        st.info("Withdrawals require approval from an admin user before taking effect.")
    elif action == "Reschedule Interview":
        st.info("Interview reschedule requests require confirmation from an admin user before your slot updates.")

    with st.form("candidate_modify_form"):
        if action == "Upload CV":
            later_cv = st.file_uploader(
                "Upload CV (PDF, DOCX, or TXT — Scanned for Security & CV Authenticity) *",
                type=["pdf", "docx", "txt", "md"],
                key="track_upload_cv_file",
            )
            action_note = st.text_input(
                "Note (optional)",
                placeholder="Optional note about your uploaded CV",
            )
        elif action == "Update Skills":
            new_skill_input = st.text_input(
                "New Skill to Add *",
                placeholder="e.g., Docker, Kubernetes, GraphQL",
                key="track_new_skill_input",
            )
            action_note = st.text_input(
                "Note (optional)",
                placeholder="Optional context for adding this skill",
            )
        elif action == "Switch Applied Role":
            other_open_roles = [r for r in open_roles if r.lower() != current_role.lower()]
            if other_open_roles:
                target_role = st.selectbox("Switch to Open Role *", other_open_roles)
            else:
                target_role = None
                st.warning("No other open roles are currently available to switch into.")
            action_note = st.text_input(
                "Note for Role Switch (optional)",
                placeholder="Optional explanation for switching roles",
            )
        elif action == "Reschedule Interview":
            default_date, default_time = parse_interview_slot(current_app["interview_date"], eval_today)
            min_date = min(default_date, eval_today.date())
            c_d, c_t = st.columns(2)
            with c_d:
                new_idate = st.date_input(
                    "Preferred Interview Date *",
                    value=max(default_date, eval_today.date()),
                    min_value=min_date,
                )
            with c_t:
                time_idx = INTERVIEW_TIME_SLOTS.index(default_time) if default_time in INTERVIEW_TIME_SLOTS else 0
                new_itime = st.selectbox("Preferred Time Slot *", INTERVIEW_TIME_SLOTS, index=time_idx)
            action_note = st.text_input(
                "Reschedule Note *",
                placeholder="e.g., Requesting afternoon slot",
            )
        else:  # Request Withdrawal
            action_note = st.text_area(
                "Withdrawal Reason *",
                placeholder="Please share your reason for requesting withdrawal...",
            )

        submit_mod = st.form_submit_button("Review Action", type="primary")

    if submit_mod:
        fresh_apps = load_csv(APPLICATIONS_PATH, APPLICATIONS_COLUMNS)
        idx_mask = (
            (fresh_apps["application_id"].str.strip() == selected_app_id)
            & (fresh_apps["candidate_id"].str.strip().str.lower() == my_cid.lower())
        )
        if not idx_mask.any():
            st.error("Selected application could not be found for your account.")
            return

        row_idx = fresh_apps.index[idx_mask][0]
        fresh_status = fresh_apps.at[row_idx, "status"].strip().lower()

        if fresh_status in TERMINAL_STATUSES:
            st.error(f"Application {selected_app_id} is `{fresh_status}` and can no longer be modified.")
            return

        if action == "Upload CV":
            if later_cv is None:
                st.error("Please choose a CV file to upload.")
                return
            cv_bytes = later_cv.getvalue()
            scan_result = scan_uploaded_cv_file(later_cv.name, cv_bytes)
            if not scan_result["ok"]:
                st.error(scan_result["reason"])
                return
            cv_text = scan_result["extracted_text"]
            st.session_state["candidate_pending_mod"] = {
                "candidate_id": my_cid,
                "application_id": selected_app_id,
                "action": action,
                "question": (
                    f"Please confirm: upload CV **{later_cv.name}** and run CV screening for "
                    f"**{selected_app_id}** ({current_role})?"
                ),
                "payload": {
                    "cv_name": later_cv.name,
                    "cv_bytes": cv_bytes,
                    "cv_text": cv_text,
                    "action_note": action_note.strip(),
                },
            }
            st.rerun()

        elif action == "Update Skills":
            clean_skill = (new_skill_input or "").strip()
            if not clean_skill:
                st.error("Please enter a skill to add.")
                return
            st.session_state["candidate_pending_mod"] = {
                "candidate_id": my_cid,
                "application_id": selected_app_id,
                "action": action,
                "question": (
                    f"Please confirm: add skill **{clean_skill}** to your profile and application "
                    f"(**{my_cid}** / **{selected_app_id}**)?"
                ),
                "payload": {
                    "new_skill": clean_skill,
                    "action_note": action_note.strip(),
                },
            }
            st.rerun()

        elif action == "Switch Applied Role":
            if not target_role:
                st.error("No open target role available.")
                return
            fresh_vacancies = evaluate_vacancies(load_csv(VACANCIES_PATH, VACANCIES_COLUMNS), eval_today)
            if not is_role_open(target_role, fresh_vacancies):
                st.error(f"Role '{target_role}' is closed and cannot be selected.")
                return
            st.session_state["candidate_pending_mod"] = {
                "candidate_id": my_cid,
                "application_id": selected_app_id,
                "action": action,
                "question": (
                    f"Please confirm: switch **{selected_app_id}** from **{current_role}** to "
                    f"**{target_role}** and reset status to `submitted`?"
                ),
                "payload": {
                    "target_role": target_role,
                    "action_note": action_note.strip(),
                },
            }
            st.rerun()

        elif action == "Reschedule Interview":
            if fresh_status not in SLOT_HOLDING_STATUSES:
                st.error(
                    f"Only `shortlisted` or `interview_scheduled` applications can reschedule an interview "
                    f"(current stage: `{fresh_status}`)."
                )
                return
            if not action_note.strip():
                st.error("Please provide a brief reschedule note.")
                return
            slot_str = f"{new_idate.strftime('%Y-%m-%d')} {new_itime}"
            conflict = find_slot_conflict(fresh_apps, slot_str, exclude_app_id=selected_app_id)
            if conflict:
                st.error(
                    f"Time slot **{slot_str}** is already booked. Please choose another date or time."
                )
                return
            st.session_state["candidate_pending_mod"] = {
                "candidate_id": my_cid,
                "application_id": selected_app_id,
                "action": action,
                "question": (
                    f"Please confirm: submit a reschedule request for **{selected_app_id}** "
                    f"({current_role}) to **{slot_str}** (pending admin confirmation)?"
                ),
                "payload": {
                    "slot_str": slot_str,
                    "action_note": action_note.strip(),
                },
            }
            st.rerun()

        else:  # Request Withdrawal
            if not action_note.strip():
                st.error("Please provide a withdrawal reason.")
                return
            st.session_state["candidate_pending_mod"] = {
                "candidate_id": my_cid,
                "application_id": selected_app_id,
                "action": action,
                "question": (
                    f"Please confirm: submit a withdrawal request for **{selected_app_id}** "
                    f"({current_role}) with reason: _{action_note.strip()}_?"
                ),
                "payload": {
                    "reason": action_note.strip(),
                },
            }
            st.rerun()

    pending_mod = st.session_state.get("candidate_pending_mod")
    if (
        pending_mod
        and pending_mod.get("candidate_id") == my_cid
        and pending_mod.get("application_id") == selected_app_id
    ):
        st.warning(pending_mod["question"])
        c_yes, c_no = st.columns(2)
        with c_yes:
            confirm_exec = st.button("Yes, Confirm Action", type="primary", key="confirm_candidate_mod_btn")
        with c_no:
            cancel_exec = st.button("Cancel", key="cancel_candidate_mod_btn")

        if cancel_exec:
            st.session_state.pop("candidate_pending_mod", None)
            st.session_state["candidate_flash"] = ("info", "Action cancelled — no changes were made.")
            st.rerun()

        if confirm_exec:
            st.session_state.pop("candidate_pending_mod", None)
            mod_action = pending_mod["action"]
            payload = pending_mod["payload"]

            fresh_apps = load_csv(APPLICATIONS_PATH, APPLICATIONS_COLUMNS)
            idx_mask = (
                (fresh_apps["application_id"].str.strip() == selected_app_id)
                & (fresh_apps["candidate_id"].str.strip().str.lower() == my_cid.lower())
            )
            if not idx_mask.any():
                st.error("Selected application could not be found for your account.")
                return

            row_idx = fresh_apps.index[idx_mask][0]
            fresh_status = fresh_apps.at[row_idx, "status"].strip().lower()
            existing_notes = fresh_apps.at[row_idx, "notes"]

            if fresh_status in TERMINAL_STATUSES:
                st.error(f"Application {selected_app_id} is `{fresh_status}` and can no longer be modified.")
                return

            if mod_action == "Upload CV":
                cv_name = payload["cv_name"]
                cv_bytes = payload["cv_bytes"]
                cv_text = payload["cv_text"]
                action_note = payload.get("action_note", "")

                fresh_vacancies = evaluate_vacancies(load_csv(VACANCIES_PATH, VACANCIES_COLUMNS), eval_today)
                role_applied = fresh_apps.at[row_idx, "role_applied"].strip()
                role_id, jd_text, _ = _resolve_role_context(role_applied, fresh_vacancies)
                auto_cfg = load_automation_config()

                match_result = score_cv_against_jd(cv_text, jd_text, role_applied)
                match_pct = match_result["match_pct"]
                _sync_candidate_skills_from_match(my_cid, match_result.get("matched_terms", []))

                UPLOADED_CVS_DIR.mkdir(parents=True, exist_ok=True)
                safe_cv_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", cv_name)
                stored_cv_name = f"{my_cid}_{safe_cv_name}"
                (UPLOADED_CVS_DIR / stored_cv_name).write_bytes(cv_bytes)

                auto_transitions: list[tuple[str, str]] = []
                if fresh_status == "submitted":
                    auto_transitions.append(("submitted", "under_review"))

                if match_pct > CV_SHORTLIST_THRESHOLD:
                    slot_val = fresh_apps.at[row_idx, "interview_date"].strip() or find_next_available_slot(
                        fresh_apps, eval_today.date() + timedelta(days=1), exclude_app_id=selected_app_id
                    )
                    if auto_cfg.get("auto_schedule_shortlisted", True):
                        new_status = "interview_scheduled"
                        auto_transitions.extend(
                            [("under_review", "shortlisted"), ("shortlisted", "interview_scheduled")]
                        )
                        note_msg = (
                            f"[{today_str}] Auto-Pipeline: CV uploaded ({stored_cv_name}) -> under_review -> CV match {match_pct:.1f}% "
                            f"(> {CV_SHORTLIST_THRESHOLD:.0f}%) -> shortlisted -> interview_scheduled ({slot_val})"
                        )
                        flash_msg = (
                            f"Task Completed: CV uploaded for **{selected_app_id}** (**{match_pct:.1f}%** match) — "
                            f"automatically **shortlisted** & interview scheduled for **{slot_val}**!"
                        )
                    else:
                        new_status = "shortlisted"
                        auto_transitions.append(("under_review", "shortlisted"))
                        note_msg = (
                            f"[{today_str}] Auto-Pipeline: CV uploaded ({stored_cv_name}) -> under_review -> CV match {match_pct:.1f}% "
                            f"(> {CV_SHORTLIST_THRESHOLD:.0f}%) -> shortlisted (slot: {slot_val})"
                        )
                        flash_msg = (
                            f"Task Completed: CV uploaded for **{selected_app_id}** (**{match_pct:.1f}%** match) — "
                            f"**shortlisted** with interview slot **{slot_val}**!"
                        )
                else:
                    new_status = "rejected"
                    slot_val = ""
                    auto_transitions.append(("under_review", "rejected"))
                    note_msg = (
                        f"[{today_str}] Auto-Pipeline: CV uploaded ({stored_cv_name}) -> under_review -> CV match {match_pct:.1f}% "
                        f"(<= {CV_SHORTLIST_THRESHOLD:.0f}%) -> rejected"
                    )
                    flash_msg = (
                        f"Task Completed: CV uploaded for **{selected_app_id}** (**{match_pct:.1f}%** match <= "
                        f"{CV_SHORTLIST_THRESHOLD:.0f}%) — marked **rejected**; email notification sent."
                    )
                if action_note:
                    note_msg += f" ({action_note})"

                fresh_apps.at[row_idx, "status"] = new_status
                fresh_apps.at[row_idx, "interview_date"] = slot_val
                fresh_apps.at[row_idx, "cv_filename"] = stored_cv_name
                fresh_apps.at[row_idx, "cv_match_pct"] = f"{match_pct:.1f}"
                fresh_apps.at[row_idx, "match_details"] = match_result["details"]
                fresh_apps.at[row_idx, "notes"] = append_note(existing_notes, note_msg)
                save_csv(fresh_apps, APPLICATIONS_PATH, APPLICATIONS_COLUMNS)

                _log_stage_chain(
                    my_cid,
                    candidate_user["name"],
                    selected_app_id,
                    role_applied,
                    auto_transitions,
                    "auto_pipeline",
                    slot_val,
                    "auto_cv_upload",
                    note_msg,
                )

                to_email = fresh_apps.at[row_idx, "email"].strip() or candidate_user["email"]
                send_applicant_email(
                    application_id=selected_app_id,
                    candidate_id=my_cid,
                    candidate_name=candidate_user["name"],
                    to_email=to_email,
                    role_id=role_id,
                    role_title=role_applied,
                    match_pct=match_pct,
                    outcome_status=new_status,
                    interview_slot=slot_val,
                    missing_terms=match_result["missing_terms"],
                )
                notify_candidate_task_completion(
                    candidate_user, flash_msg, tool_names=["upload_cv"], source="portal_form"
                )

            elif mod_action == "Update Skills":
                clean_skill = payload["new_skill"]
                action_note = payload.get("action_note", "")
                skill_res = mcp_client_bridge.call_mcp_tool(
                    "update_skill",
                    {
                        "candidate_id": my_cid,
                        "new_skill": clean_skill,
                        "auth_candidate_id": my_cid,
                    },
                )
                if "error" in skill_res:
                    st.error(skill_res["error"])
                    return
                if action_note:
                    updated_apps = load_csv(APPLICATIONS_PATH, APPLICATIONS_COLUMNS)
                    m_idx = updated_apps.index[
                        updated_apps["application_id"].str.strip() == selected_app_id
                    ]
                    if len(m_idx) > 0:
                        r_i = m_idx[0]
                        updated_apps.at[r_i, "notes"] = append_note(
                            updated_apps.at[r_i, "notes"], f"Skill note: {action_note}"
                        )
                        save_csv(updated_apps, APPLICATIONS_PATH, APPLICATIONS_COLUMNS)
                flash_msg = (
                    f"Task Completed: Added skill **{clean_skill}** to your profile (`{my_cid}`) "
                    f"and applications."
                )
                notify_candidate_task_completion(
                    candidate_user, flash_msg, tool_names=["update_skill"], source="portal_form"
                )

            elif mod_action == "Switch Applied Role":
                target_role = payload["target_role"]
                action_note = payload.get("action_note", "")
                fresh_vacancies = evaluate_vacancies(load_csv(VACANCIES_PATH, VACANCIES_COLUMNS), eval_today)
                if not is_role_open(target_role, fresh_vacancies):
                    st.error(f"Role '{target_role}' is closed and cannot be selected.")
                    return
                old_role = fresh_apps.at[row_idx, "role_applied"]
                existing_cv_name = fresh_apps.at[row_idx, "cv_filename"].strip()
                has_stored_cv, stored_cv_text = _load_stored_cv_text(existing_cv_name)
                auto_cfg = load_automation_config()
                new_role_id, new_jd_text, _ = _resolve_role_context(target_role, fresh_vacancies)
                to_email = fresh_apps.at[row_idx, "email"].strip() or candidate_user["email"]

                fresh_apps.at[row_idx, "role_applied"] = target_role
                fresh_apps.at[row_idx, "status"] = "submitted"
                fresh_apps.at[row_idx, "interview_date"] = ""
                note_msg = f"[{today_str}] Role switched from {old_role} to {target_role}"
                if action_note:
                    note_msg += f" ({action_note})"

                if has_stored_cv:
                    mres = score_cv_against_jd(stored_cv_text, new_jd_text, target_role)
                    mpct = mres["match_pct"]
                    sw_transitions: list[tuple[str, str]] = [("submitted", "under_review")]
                    if mpct > CV_SHORTLIST_THRESHOLD:
                        sw_slot = find_next_available_slot(
                            fresh_apps, eval_today.date() + timedelta(days=1), exclude_app_id=selected_app_id
                        )
                        sw_status = (
                            "interview_scheduled" if auto_cfg.get("auto_schedule_shortlisted", True) else "shortlisted"
                        )
                        sw_transitions.append(("under_review", "shortlisted"))
                        if sw_status == "interview_scheduled":
                            sw_transitions.append(("shortlisted", "interview_scheduled"))
                        auto_note = (
                            f"[{today_str}] Auto-Pipeline re-evaluated stored CV ({existing_cv_name}) "
                            f"against {target_role} ({mpct:.1f}%) -> {sw_status} ({sw_slot})"
                        )
                        flash_msg = (
                            f"Task Completed: Switched **{selected_app_id}** to **{target_role}**; stored CV "
                            f"scored **{mpct:.1f}%** and was automatically advanced to `{sw_status}` ({sw_slot})."
                        )
                    else:
                        sw_slot = ""
                        sw_status = "rejected"
                        sw_transitions.append(("under_review", "rejected"))
                        auto_note = (
                            f"[{today_str}] Auto-Pipeline re-evaluated stored CV ({existing_cv_name}) "
                            f"against {target_role} ({mpct:.1f}% <= {CV_SHORTLIST_THRESHOLD:.0f}%) -> rejected"
                        )
                        flash_msg = (
                            f"Task Completed: Switched **{selected_app_id}** to **{target_role}**; stored CV "
                            f"scored **{mpct:.1f}%** (<= {CV_SHORTLIST_THRESHOLD:.0f}%) and was marked `rejected`."
                        )
                    combined_note = append_note(existing_notes, f"{note_msg} | {auto_note}")
                    fresh_apps.at[row_idx, "status"] = sw_status
                    fresh_apps.at[row_idx, "interview_date"] = sw_slot
                    fresh_apps.at[row_idx, "cv_match_pct"] = f"{mpct:.1f}"
                    fresh_apps.at[row_idx, "match_details"] = mres["details"]
                    fresh_apps.at[row_idx, "notes"] = combined_note
                    save_csv(fresh_apps, APPLICATIONS_PATH, APPLICATIONS_COLUMNS)

                    _log_stage_chain(
                        my_cid,
                        candidate_user["name"],
                        selected_app_id,
                        target_role,
                        sw_transitions,
                        "auto_pipeline",
                        sw_slot,
                        "auto_role_switch",
                        auto_note,
                    )
                    if to_email:
                        send_applicant_email(
                            application_id=selected_app_id,
                            candidate_id=my_cid,
                            candidate_name=candidate_user["name"],
                            to_email=to_email,
                            role_id=new_role_id,
                            role_title=target_role,
                            match_pct=mpct,
                            outcome_status=sw_status,
                            interview_slot=sw_slot,
                            missing_terms=mres.get("missing_terms", []),
                        )
                else:
                    fresh_apps.at[row_idx, "cv_match_pct"] = ""
                    fresh_apps.at[row_idx, "match_details"] = "CV not uploaded yet for new role"
                    fresh_apps.at[row_idx, "notes"] = append_note(existing_notes, note_msg)
                    save_csv(fresh_apps, APPLICATIONS_PATH, APPLICATIONS_COLUMNS)
                    flash_msg = (
                        f"Task Completed: Application **{selected_app_id}** switched to **{target_role}** "
                        f"and reset to `submitted`."
                    )
                notify_candidate_task_completion(
                    candidate_user, flash_msg, tool_names=["switch_role"], source="portal_form"
                )

            elif mod_action == "Reschedule Interview":
                slot_str = payload["slot_str"]
                action_note = payload.get("action_note", "")
                res = submit_reschedule_request(
                    candidate_id=my_cid,
                    requested_slot=slot_str,
                    reason=action_note,
                    application_id=selected_app_id,
                )
                if "error" in res:
                    st.error(res["error"])
                    return
                if res.get("already_pending"):
                    flash_msg = (
                        f"A reschedule request for **{selected_app_id}** is already pending admin confirmation."
                    )
                elif res.get("created_requests"):
                    req_id = res["created_requests"][0]["request_id"]
                    flash_msg = (
                        f"Task Completed: Reschedule request **{req_id}** submitted for **{selected_app_id}** "
                        f"to **{slot_str}**. An admin user must confirm it before your interview slot updates."
                    )
                    notify_candidate_task_completion(
                        candidate_user, flash_msg, tool_names=["reschedule_interview"], source="portal_form"
                    )
                else:
                    st.warning(res.get("message", "Could not submit reschedule request."))
                    return

            else:  # Request Withdrawal (admin approval required)
                result = submit_withdrawal_request(
                    candidate_id=my_cid,
                    reason=payload["reason"],
                    application_id=selected_app_id,
                )
                if "error" in result:
                    st.error(result["error"])
                    return
                if result.get("already_pending"):
                    flash_msg = (
                        f"A withdrawal request for **{selected_app_id}** is already pending admin approval."
                    )
                elif result.get("created_requests"):
                    req_id = result["created_requests"][0]["request_id"]
                    flash_msg = (
                        f"Task Completed: Withdrawal request **{req_id}** submitted for **{selected_app_id}**. "
                        "An admin user must approve it before the application is withdrawn."
                    )
                    notify_candidate_task_completion(
                        candidate_user, flash_msg, tool_names=["withdraw_application"], source="portal_form"
                    )
                else:
                    st.warning(result.get("message", "Could not submit withdrawal request."))
                    return

            st.session_state["candidate_flash"] = ("success", flash_msg)
            st.rerun()


def _render_chat_assistant_tab(eval_today: pd.Timestamp, candidate_user: dict) -> None:
    """Render Candidate AI Assistant chat box with Slack #recruitment-desk reply sync."""
    my_cid = candidate_user["candidate_id"]
    my_name = candidate_user["name"]

    if "chat_messages" not in st.session_state:
        st.session_state["chat_messages"] = [
            {
                "role": "assistant",
                "text": (
                    f"Hi **{my_name}** (`{my_cid}`)! I'm your **Recruitment Desk Assistant**. I can help you:\n"
                    "- View **your** profile & applications (`get_candidate`)\n"
                    "- Check open roles, Role IDs, and Job Descriptions (`list_open_vacancies`, `check_vacancy`)\n"
                    "- Add a new skill to **your** profile & application (`update_skill`)\n"
                    "- Reschedule **your** shortlisted/scheduled interview (`reschedule_interview`)\n"
                    "- Submit a withdrawal request for **your** application (`withdraw_application`)"
                ),
                "tools": [],
            }
        ]
    if "chat_gemini_history" not in st.session_state:
        st.session_state["chat_gemini_history"] = []

    h_col, b_ref, b_clr = st.columns([3.2, 1.1, 0.9])
    with h_col:
        st.subheader("Chat with Recruitment Assistant")
        st.caption(
            f"Signed in as `{my_cid}` (`{candidate_user['email']}`) • Connected via **MCP Server** (`mcp_server.py`) • "
            "Syncs your Slack `#recruitment-desk` replies from `slack_activity.csv`."
        )
    with b_ref:
        if st.button("Refresh Slack Replies", key="refresh_candidate_slack_chat"):
            st.rerun()
    with b_clr:
        if st.button("Clear Chat", key="clear_candidate_chat"):
            st.session_state.pop("chat_messages", None)
            st.session_state.pop("chat_gemini_history", None)
            st.session_state.pop("chat_pending_state", None)
            st.rerun()

    slack_rows = [
        r
        for r in load_candidate_slack_history(my_cid)
        if str(r.get("event_type", "")).strip().lower() in SLACK_INBOUND_CHAT_EVENTS
    ]
    portal_notifs = load_candidate_portal_notifications(my_cid)

    chat_box = st.container(height=420)
    with chat_box:
        for msg in st.session_state["chat_messages"]:
            with st.chat_message(msg["role"]):
                st.markdown(msg["text"])
                tools_used = msg.get("tools") or []
                if tools_used:
                    with st.expander(f"Tools used ({len(tools_used)})"):
                        for t in tools_used:
                            st.markdown(f"**`{t['name']}`** — args: `{json.dumps(t['args'])}`")
                            st.json(t["result"])

        if portal_notifs:
            st.divider()
            st.caption(f"Admin / Portal Notifications for `{my_cid}` ({len(portal_notifs)})")
            for pn in portal_notifs:
                with st.chat_message("assistant"):
                    st.caption(f"HR Update • {pn.get('timestamp', '')}")
                    st.markdown(pn.get("message", ""))

        if slack_rows:
            st.divider()
            st.caption(f"Synced Slack `#recruitment-desk` Conversations for `{my_cid}` ({len(slack_rows)})")
            for srow in slack_rows:
                ts_label = srow.get("timestamp", "")
                with st.chat_message("user"):
                    st.caption(f"Slack (`{srow.get('event_type', 'slack')}`) • {ts_label}")
                    st.markdown(srow.get("user_message", ""))
                with st.chat_message("assistant"):
                    tools_label = srow.get("tools_used", "none")
                    st.caption(f"Slack Bot Reply • Tools: `{tools_label}` • {ts_label}")
                    st.markdown(srow.get("bot_reply", ""))

    user_prompt = st.chat_input(
        "Ask about open roles, check your application, add a skill, reschedule, or request withdrawal...",
        key="candidate_chat_input",
    )
    if user_prompt:
        st.session_state["chat_messages"].append({"role": "user", "text": user_prompt, "tools": []})
        allowed, guardrail_msg = mcp_client_bridge.check_and_record_message_guardrail(
            user_key=my_cid,
            message_text=user_prompt,
            channel="chatbot",
        )
        if not allowed:
            st.session_state["chat_messages"].append(
                {"role": "assistant", "text": guardrail_msg, "tools": []}
            )
            st.rerun()
        try:
            with st.spinner("Assistant is thinking..."):
                reply_text, tools_used = run_candidate_agent_turn(
                    user_prompt, eval_today, authenticated_candidate_id=my_cid
                )
        except Exception as exc:
            reply_text = f"Sorry, I hit an error contacting the assistant: `{exc}`"
            tools_used = []
        st.session_state["chat_messages"].append(
            {"role": "assistant", "text": reply_text, "tools": tools_used}
        )
        completed_mutating_tools = [
            t["name"]
            for t in tools_used
            if t.get("name") in mcp_client_bridge.MUTATING_CANDIDATE_TOOLS
            and isinstance(t.get("result"), dict)
            and "error" not in t["result"]
        ]
        if completed_mutating_tools and "task completed" in (reply_text or "").lower():
            notify_candidate_task_completion(
                candidate_user,
                reply_text,
                tool_names=completed_mutating_tools,
                source="chatbot",
            )
        st.rerun()


def _render_account_password_tab(candidate_user: dict) -> None:
    """Allow authenticated candidates to update their account password."""
    st.subheader("Account & Change Password")
    st.markdown(
        f"- **Candidate ID:** `{candidate_user['candidate_id']}`\n"
        f"- **Full Name:** {candidate_user['name']}\n"
        f"- **Email (Login ID):** `{candidate_user['email']}`"
    )
    st.caption(
        "Your login password is stored securely as a PBKDF2-SHA256 hash in `candidate_users.csv`. "
        "Update your temporary generated password below."
    )

    with st.form("candidate_change_password_form", clear_on_submit=True):
        cur_pw = st.text_input("Current Password *", type="password", key="cand_cur_pw")
        new_pw = st.text_input(
            "New Password *",
            type="password",
            placeholder="Minimum 6 characters",
            key="cand_new_pw",
        )
        confirm_pw = st.text_input(
            "Confirm New Password *",
            type="password",
            placeholder="Re-enter new password",
            key="cand_confirm_pw",
        )
        save_pw_btn = st.form_submit_button("Update Password", type="primary")

    if save_pw_btn:
        if new_pw != confirm_pw:
            st.error("New password and confirmation do not match.")
        else:
            ok, msg = update_candidate_password(candidate_user["candidate_id"], cur_pw, new_pw)
            if ok:
                st.session_state["candidate_flash"] = ("success", msg)
                st.rerun()
            else:
                st.error(msg)


def render_candidate_portal(
    candidates_df: pd.DataFrame,
    eval_vacancies_df: pd.DataFrame,
    applications_df: pd.DataFrame,
    eval_today: pd.Timestamp,
) -> None:
    candidate_user = st.session_state.get("candidate_user")

    if candidate_user:
        h_col, out_col = st.columns([4, 1])
        with h_col:
            st.title("Candidate Portal")
            st.caption(
                f"Signed in as **{candidate_user['name']}** (`{candidate_user['email']}`) • "
                f"Candidate ID: `{candidate_user['candidate_id']}`"
            )
        with out_col:
            if st.button("Sign Out", key="candidate_logout_btn"):
                st.session_state.pop("candidate_user", None)
                st.session_state.pop("chat_messages", None)
                st.session_state.pop("chat_gemini_history", None)
                st.session_state.pop("chat_pending_state", None)
                st.session_state.pop("candidate_pending_mod", None)
                st.session_state.pop("candidate_portal_tab", None)
                st.session_state["candidate_flash"] = ("info", "Signed out of Candidate Portal.")
                st.rerun()

        show_flash("candidate_flash")

        portal_tabs = [
            "Open Vacancies",
            "Apply for a Role",
            "Track / Modify Application",
            "Chat with Assistant",
            "Account & Password",
        ]
        pending_tab = st.session_state.pop("pending_portal_tab", None)
        if pending_tab in portal_tabs:
            st.session_state["candidate_portal_tab"] = pending_tab
        if st.session_state.get("candidate_portal_tab") not in portal_tabs:
            st.session_state["candidate_portal_tab"] = portal_tabs[0]
        selected_portal_tab = st.radio(
            "Candidate Portal Navigation",
            portal_tabs,
            horizontal=True,
            label_visibility="collapsed",
            key="candidate_portal_tab",
        )
        st.divider()

        if selected_portal_tab == "Open Vacancies":
            _render_open_vacancies_tab(eval_vacancies_df)
        elif selected_portal_tab == "Apply for a Role":
            _render_apply_tab(eval_vacancies_df, eval_today, logged_in_candidate=candidate_user)
        elif selected_portal_tab == "Track / Modify Application":
            _render_track_modify_tab(eval_vacancies_df, applications_df, eval_today, candidate_user)
        elif selected_portal_tab == "Chat with Assistant":
            _render_chat_assistant_tab(eval_today, candidate_user)
        else:
            _render_account_password_tab(candidate_user)
    else:
        st.title("Candidate Portal")
        st.caption(
            "Sign in with your email and password, browse open positions, "
            "or apply for a role to set up your candidate account."
        )
        show_flash("candidate_flash")

        guest_tabs = ["Candidate Login", "Open Vacancies", "Apply for a Role"]
        pending_guest = st.session_state.pop("pending_guest_tab", None)
        if pending_guest in guest_tabs:
            st.session_state["guest_portal_tab"] = pending_guest
        if st.session_state.get("guest_portal_tab") not in guest_tabs:
            st.session_state["guest_portal_tab"] = guest_tabs[0]
        selected_guest_tab = st.radio(
            "Candidate Guest Navigation",
            guest_tabs,
            horizontal=True,
            label_visibility="collapsed",
            key="guest_portal_tab",
        )
        st.divider()

        if selected_guest_tab == "Candidate Login":
            _render_candidate_login_tab()
        elif selected_guest_tab == "Open Vacancies":
            _render_open_vacancies_tab(eval_vacancies_df)
        else:
            _render_apply_tab(eval_vacancies_df, eval_today, logged_in_candidate=None)


# ---------------------------------------------------------------------------
# View 2: Admin Dashboard (Authenticated)
# ---------------------------------------------------------------------------
def _render_admin_login() -> None:
    """Render login form for Admin Dashboard."""
    st.title("Admin Dashboard — Sign In")
    st.caption("Admin authentication is required to manage applications, approve withdrawals, and edit vacancies.")
    show_flash("admin_flash")

    with st.form("admin_login_form"):
        username = st.text_input("Username", placeholder="e.g., admin")
        password = st.text_input("Password", type="password", placeholder="Enter password")
        login_btn = st.form_submit_button("Sign In", type="primary")

    if login_btn:
        user_info, err_reason = authenticate_admin_with_reason(username, password)
        if user_info:
            st.session_state["admin_user"] = user_info
            st.session_state["admin_flash"] = (
                "success",
                f"Signed in as **{user_info['username']}** ({user_info['full_name']}).",
            )
            st.rerun()
        else:
            st.error(err_reason)


def render_admin_dashboard(
    candidates_df: pd.DataFrame,
    eval_vacancies_df: pd.DataFrame,
    applications_df: pd.DataFrame,
    eval_today: pd.Timestamp,
) -> None:
    admin_user = st.session_state.get("admin_user")
    if not admin_user:
        _render_admin_login()
        return

    header_col, user_col = st.columns([4, 1])
    with header_col:
        st.title("Admin Dashboard")
        st.caption(
            f"HR operations desk • Signed in as **{admin_user['username']}** ({admin_user['full_name']})"
        )
    with user_col:
        if st.button("Sign Out", key="admin_logout_btn"):
            st.session_state.pop("admin_user", None)
            st.session_state["admin_flash"] = ("info", "Signed out of Admin Dashboard.")
            st.rerun()

    show_flash("admin_flash")

    withdrawal_requests_df = load_csv(WITHDRAWAL_REQUESTS_PATH, WITHDRAWAL_REQUESTS_COLUMNS)
    pending_withdrawals_df = withdrawal_requests_df[
        withdrawal_requests_df["approval_status"].str.strip().str.lower() == "pending"
    ].copy()
    reschedule_requests_df = load_csv(RESCHEDULE_REQUESTS_PATH, RESCHEDULE_REQUESTS_COLUMNS)
    pending_reschedules_df = reschedule_requests_df[
        reschedule_requests_df["approval_status"].str.strip().str.lower() == "pending"
    ].copy()

    open_roles_count = int((eval_vacancies_df["computed_status"] == "open").sum())
    total_candidates_count = len(candidates_df)
    total_apps_count = len(applications_df)
    interviews_scheduled_count = int(
        (applications_df["status"].str.strip().str.lower() == "interview_scheduled").sum()
    )

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Open Roles", open_roles_count)
    k2.metric("Total Candidates", total_candidates_count)
    k3.metric("Total Applications", total_apps_count)
    k4.metric("Interviews Scheduled", interviews_scheduled_count)

    admin_tabs = [
        "Manage Applications",
        "Manage Vacancies",
        "Candidates Directory",
        "Admin Users",
        "Slack & MCP",
    ]
    if st.session_state.get("admin_dashboard_tab") not in admin_tabs:
        st.session_state["admin_dashboard_tab"] = admin_tabs[0]
    selected_admin_tab = st.radio(
        "Admin Dashboard Navigation",
        admin_tabs,
        horizontal=True,
        label_visibility="collapsed",
        key="admin_dashboard_tab",
    )
    st.divider()

    # --- Tab 1: Manage Applications ---
    if selected_admin_tab == "Manage Applications":
        st.subheader("Automated Recruitment Pipeline (Auto-Pilot)")
        auto_cfg = load_automation_config()
        awaiting_review_cnt = int(
            applications_df["status"].str.strip().str.lower().isin({"submitted", "under_review"}).sum()
        )
        shortlisted_cnt = int(
            (applications_df["status"].str.strip().str.lower() == "shortlisted").sum()
        )
        due_interviews_cnt = sum(
            1
            for _, arow in applications_df.iterrows()
            if arow["status"].strip().lower() == "interview_scheduled"
            and arow["interview_date"].strip()
            and parse_interview_slot(arow["interview_date"].strip(), eval_today)[0] <= eval_today.date()
        )
        ap1, ap2, ap3 = st.columns(3)
        ap1.metric("Pending Review / CV", awaiting_review_cnt)
        ap2.metric("Shortlisted Awaiting Slot", shortlisted_cnt)
        ap3.metric("Due / Past Interviews", due_interviews_cnt)

        with st.expander("Auto-Pilot Rules & One-Click Full Pipeline Execution", expanded=False):
            cfg_c1, cfg_c2 = st.columns(2)
            with cfg_c1:
                cfg_on_load = st.checkbox(
                    "Auto-Pilot on Startup / Page Load (CVs, closed roles, shortlisted slots)",
                    value=auto_cfg["auto_pilot_on_load"],
                    key="cfg_auto_pilot_on_load",
                )
                cfg_sched = st.checkbox(
                    "Auto-Schedule Shortlisted → Interview Scheduled",
                    value=auto_cfg["auto_schedule_shortlisted"],
                    key="cfg_auto_schedule_shortlisted",
                )
                cfg_closed = st.checkbox(
                    "Auto-Reject Applications for Closed / Expired Roles",
                    value=auto_cfg["auto_close_expired_role_apps"],
                    key="cfg_auto_close_expired_role_apps",
                )
            with cfg_c2:
                cfg_no_cv = st.checkbox(
                    "Auto-Review Profiles Without CV (Score Skills + Notes vs JD)",
                    value=auto_cfg["auto_review_without_cv"],
                    key="cfg_auto_review_without_cv",
                )
                cfg_finalize = st.checkbox(
                    "Auto-Finalize Past-Date Interviews (Hire if > 75%, Else Reject)",
                    value=auto_cfg["auto_finalize_due_interviews"],
                    key="cfg_auto_finalize_due_interviews",
                )

            b_save_cfg, b_run_now = st.columns(2)
            with b_save_cfg:
                if st.button("Save Auto-Pilot Rules", key="save_autopilot_cfg_btn"):
                    save_automation_config(
                        {
                            "auto_pilot_on_load": cfg_on_load,
                            "auto_schedule_shortlisted": cfg_sched,
                            "auto_close_expired_role_apps": cfg_closed,
                            "auto_review_without_cv": cfg_no_cv,
                            "auto_finalize_due_interviews": cfg_finalize,
                        }
                    )
                    st.session_state["admin_flash"] = ("success", "Auto-Pilot automation rules saved.")
                    st.rerun()
            with b_run_now:
                if st.button("Run Full End-to-End Auto-Pilot Now", type="primary", key="run_full_autopilot_btn"):
                    run_events = run_automated_recruitment_pipeline(
                        eval_today=eval_today,
                        actor=admin_user["username"],
                        include_without_cv=cfg_no_cv,
                        finalize_due_interviews=cfg_finalize,
                        auto_schedule_shortlisted=cfg_sched,
                        auto_close_expired_roles=cfg_closed,
                    )
                    st.session_state["last_autopilot_events"] = run_events
                    st.session_state["admin_flash"] = (
                        "success" if run_events else "info",
                        f"Auto-Pilot completed: **{len(run_events)}** application(s) automatically processed."
                        if run_events
                        else "Auto-Pilot checked all active applications — everything is already up to date.",
                    )
                    st.rerun()

        last_ap_events = st.session_state.pop("last_autopilot_events", None)
        if last_ap_events:
            st.markdown("##### Latest Auto-Pilot Transitions")
            st.dataframe(pd.DataFrame(last_ap_events), width="stretch", hide_index=True)

        st.divider()
        st.subheader(f"Pending Interview Reschedule Confirmations ({len(pending_reschedules_df)})")
        if pending_reschedules_df.empty:
            st.caption("No candidate interview reschedule requests awaiting admin confirmation.")
        else:
            for _, rreq in pending_reschedules_df.iterrows():
                r_req_id = rreq["request_id"].strip()
                with st.container(border=True):
                    rinfo_col, ract_col = st.columns([3, 1])
                    with rinfo_col:
                        st.markdown(
                            f"**{r_req_id}** — `{rreq['application_id']}` • "
                            f"**{rreq['candidate_name']}** (`{rreq['candidate_id']}`) for **{rreq['role_applied']}**"
                        )
                        st.caption(
                            f"Current Slot: `{rreq['current_interview_date'] or 'Unscheduled'}` → "
                            f"Requested Slot: **{rreq['requested_interview_date']}** | "
                            f"Reason: {rreq['reason']} | Requested: {rreq['requested_at']}"
                        )
                    with ract_col:
                        rb1, rb2 = st.columns(2)
                        with rb1:
                            if st.button("Confirm", type="primary", key=f"approve_rsc_{r_req_id}"):
                                ok, msg = review_reschedule_request(
                                    r_req_id, approve=True, admin_username=admin_user["username"]
                                )
                                st.session_state["admin_flash"] = ("success" if ok else "error", msg)
                                st.rerun()
                        with rb2:
                            if st.button("Decline", key=f"reject_rsc_{r_req_id}"):
                                ok, msg = review_reschedule_request(
                                    r_req_id, approve=False, admin_username=admin_user["username"]
                                )
                                st.session_state["admin_flash"] = ("info" if ok else "error", msg)
                                st.rerun()

        st.divider()
        st.subheader(f"Pending Withdrawal Approvals ({len(pending_withdrawals_df)})")
        if pending_withdrawals_df.empty:
            st.caption("No candidate withdrawal requests awaiting approval.")
        else:
            for _, req in pending_withdrawals_df.iterrows():
                req_id = req["request_id"].strip()
                with st.container(border=True):
                    info_col, act_col = st.columns([3, 1])
                    with info_col:
                        st.markdown(
                            f"**{req_id}** — `{req['application_id']}` • "
                            f"**{req['candidate_name']}** (`{req['candidate_id']}`) for **{req['role_applied']}**"
                        )
                        st.caption(f"Requested: {req['requested_at']} | Reason: {req['reason']}")
                    with act_col:
                        b1, b2 = st.columns(2)
                        with b1:
                            if st.button("Approve", type="primary", key=f"approve_wdr_{req_id}"):
                                ok, msg = review_withdrawal_request(
                                    req_id, approve=True, admin_username=admin_user["username"]
                                )
                                st.session_state["admin_flash"] = ("success" if ok else "error", msg)
                                st.rerun()
                        with b2:
                            if st.button("Reject", key=f"reject_wdr_{req_id}"):
                                ok, msg = review_withdrawal_request(
                                    req_id, approve=False, admin_username=admin_user["username"]
                                )
                                st.session_state["admin_flash"] = ("info" if ok else "error", msg)
                                st.rerun()

        st.divider()
        st.subheader("Applications Pipeline & CV Match Scores")
        st.caption(
            "Pipeline: `submitted` → `under_review` → `shortlisted` / `rejected` → "
            "`interview_scheduled` → `hired` / `rejected`"
        )

        f1, f2, f3 = st.columns(3)
        all_roles = sorted(
            {r.strip() for r in applications_df["role_applied"].tolist() if r.strip()}
        )
        existing_statuses = sorted(
            {s.strip() for s in applications_df["status"].tolist() if s.strip()}
        )
        status_options = list(dict.fromkeys(APPLICATION_STATUSES + existing_statuses))

        with f1:
            role_filter = st.selectbox("Filter by Role", ["All"] + all_roles, key="admin_role_filter")
        with f2:
            status_filter = st.selectbox("Filter by Status", ["All"] + status_options, key="admin_status_filter")
        with f3:
            search_cand = st.text_input(
                "Search Candidate Name or ID",
                placeholder="e.g., Ayesha or C-001",
                key="admin_app_search",
            ).strip()

        filtered_apps = applications_df.copy()
        if role_filter != "All":
            filtered_apps = filtered_apps[filtered_apps["role_applied"].str.strip() == role_filter]
        if status_filter != "All":
            filtered_apps = filtered_apps[filtered_apps["status"].str.strip() == status_filter]
        if search_cand:
            q = search_cand.lower()
            filtered_apps = filtered_apps[
                filtered_apps["candidate_name"].str.lower().str.contains(q, na=False)
                | filtered_apps["candidate_id"].str.lower().str.contains(q, na=False)
            ]

        display_apps = filtered_apps.copy()
        display_apps["cv_match_%"] = display_apps["cv_match_pct"].apply(
            lambda v: f"{v}%" if str(v).strip() else "—"
        )
        table_cols = [
            "application_id",
            "candidate_id",
            "candidate_name",
            "email",
            "role_applied",
            "applied_date",
            "status",
            "interview_date",
            "cv_match_%",
            "cv_filename",
            "notes",
        ]
        st.dataframe(display_apps[table_cols], width="stretch", hide_index=True)

        st.markdown("#### Advance Pipeline Stage & Schedule / Update Interview")
        if applications_df.empty:
            st.info("No applications available to update.")
        else:
            all_app_ids = applications_df["application_id"].tolist()
            selected_app_id = st.selectbox(
                "Select Application ID to Update",
                all_app_ids,
                format_func=lambda aid: (
                    f"{aid} — {applications_df.loc[applications_df['application_id'] == aid, 'candidate_name'].iloc[0]} "
                    f"({applications_df.loc[applications_df['application_id'] == aid, 'role_applied'].iloc[0]} • "
                    f"{applications_df.loc[applications_df['application_id'] == aid, 'status'].iloc[0]})"
                ),
                key="admin_select_app_id",
            )
            selected_row = applications_df[applications_df["application_id"] == selected_app_id].iloc[0]
            curr_status = selected_row["status"].strip().lower()
            allowed_statuses = get_allowed_next_statuses(curr_status)

            cv_pct_str = selected_row["cv_match_pct"].strip()
            cv_pct_display = f"**{cv_pct_str}%**" if cv_pct_str else "N/A (no CV uploaded)"
            st.caption(
                f"Current Stage: **`{curr_status}`** | Allowed Transitions: "
                + ", ".join(f"`{s}`" for s in allowed_statuses)
                + f" | CV Match: {cv_pct_display}"
            )
            if selected_row["match_details"].strip():
                st.caption(f"CV Breakdown (`{selected_row['cv_filename']}`): {selected_row['match_details']}")

            existing_slot = selected_row["interview_date"].strip()
            if existing_slot:
                default_date, default_time = parse_interview_slot(existing_slot, eval_today)
            else:
                next_free = find_next_available_slot(
                    applications_df,
                    eval_today.date() + timedelta(days=1),
                    exclude_app_id=selected_app_id,
                )
                default_date, default_time = parse_interview_slot(next_free, eval_today)
            min_date = min(default_date, eval_today.date())

            with st.form(f"admin_update_app_form_{selected_app_id}"):
                c1, c2, c3 = st.columns(3)
                with c1:
                    new_status = st.selectbox(
                        "Next Pipeline Status",
                        allowed_statuses,
                        index=0,
                    )
                with c2:
                    sched_date = st.date_input(
                        "Interview Date (shortlisted / interview_scheduled)",
                        value=default_date,
                        min_value=min_date,
                    )
                with c3:
                    t_idx = INTERVIEW_TIME_SLOTS.index(default_time) if default_time in INTERVIEW_TIME_SLOTS else 0
                    sched_time = st.selectbox(
                        "Interview Time Slot",
                        INTERVIEW_TIME_SLOTS,
                        index=t_idx,
                    )

                booked_on_date = get_booked_slots_for_date(
                    applications_df, sched_date.strftime("%Y-%m-%d"), exclude_app_id=selected_app_id
                )
                if booked_on_date:
                    booked_summary = ", ".join(
                        f"{b['time']} ({b['application_id']})" for b in booked_on_date
                    )
                    st.caption(f"Already booked on {sched_date.strftime('%Y-%m-%d')}: {booked_summary}")

                new_notes = st.text_area("Notes", value=selected_row["notes"])
                save_app_btn = st.form_submit_button("Save Application Changes", type="primary")

            if save_app_btn:
                fresh_apps = load_csv(APPLICATIONS_PATH, APPLICATIONS_COLUMNS)
                mask = fresh_apps["application_id"].str.strip() == selected_app_id
                if not mask.any():
                    st.error("Application no longer exists.")
                    st.stop()

                row_idx = fresh_apps.index[mask][0]
                latest_status = fresh_apps.at[row_idx, "status"].strip().lower()
                if not is_valid_status_transition(latest_status, new_status):
                    st.error(
                        f"Invalid transition from `{latest_status}` to `{new_status}`. "
                        "Follow: submitted → under_review → shortlisted / rejected → interview_scheduled → hired / rejected."
                    )
                    st.stop()

                old_interview_val = fresh_apps.at[row_idx, "interview_date"].strip()
                final_interview_val = old_interview_val
                if new_status in SLOT_HOLDING_STATUSES:
                    slot_str = f"{sched_date.strftime('%Y-%m-%d')} {sched_time}"
                    conflict = find_slot_conflict(fresh_apps, slot_str, exclude_app_id=selected_app_id)
                    if conflict:
                        st.error(
                            f"Slot **{slot_str}** is already booked for **{conflict['application_id']}** "
                            f"({conflict['candidate_name']}). Choose a different date or time slot."
                        )
                        st.stop()
                    final_interview_val = slot_str

                cid_changed = fresh_apps.at[row_idx, "candidate_id"].strip()
                cname_changed = fresh_apps.at[row_idx, "candidate_name"].strip()
                role_changed = fresh_apps.at[row_idx, "role_applied"].strip()
                to_email_changed = fresh_apps.at[row_idx, "email"].strip()
                cv_pct_raw = fresh_apps.at[row_idx, "cv_match_pct"].strip()
                try:
                    cv_pct_float = float(cv_pct_raw) if cv_pct_raw else 0.0
                except ValueError:
                    cv_pct_float = 0.0
                updated_notes_val = new_notes.strip()
                status_did_change = new_status.strip().lower() != latest_status
                slot_did_change = final_interview_val != old_interview_val

                if status_did_change or slot_did_change:
                    now_log_ts = datetime.now().strftime("%Y-%m-%d %H:%M")
                    slot_note = f" | slot: {final_interview_val}" if final_interview_val else ""
                    audit_entry = (
                        f"[{now_log_ts}] Admin ({admin_user['username']}) updated status: "
                        f"{latest_status} -> {new_status}{slot_note}"
                    )
                    updated_notes_val = append_note(updated_notes_val, audit_entry)

                fresh_apps.at[row_idx, "status"] = new_status
                fresh_apps.at[row_idx, "interview_date"] = final_interview_val
                fresh_apps.at[row_idx, "notes"] = updated_notes_val
                save_csv(fresh_apps, APPLICATIONS_PATH, APPLICATIONS_COLUMNS)

                if status_did_change or slot_did_change:
                    log_candidate_status_change(
                        candidate_id=cid_changed,
                        candidate_name=cname_changed,
                        application_id=selected_app_id,
                        role_applied=role_changed,
                        old_status=latest_status,
                        new_status=new_status,
                        admin_username=admin_user["username"],
                        interview_date=final_interview_val,
                        source="admin_pipeline",
                        details=updated_notes_val,
                    )
                    if status_did_change and new_status in {"shortlisted", "interview_scheduled", "hired", "rejected"}:
                        r_id, _, _ = _resolve_role_context(role_changed, eval_vacancies_df)
                        if to_email_changed:
                            send_applicant_email(
                                application_id=selected_app_id,
                                candidate_id=cid_changed,
                                candidate_name=cname_changed,
                                to_email=to_email_changed,
                                role_id=r_id,
                                role_title=role_changed,
                                match_pct=cv_pct_float,
                                outcome_status=new_status,
                                interview_slot=final_interview_val,
                            )
                        cand_note_payload = {
                            "candidate_id": cid_changed,
                            "name": cname_changed,
                            "email": to_email_changed,
                        }
                        slot_suffix = f" (interview slot: **{final_interview_val}**)" if final_interview_val else ""
                        notify_candidate_task_completion(
                            cand_note_payload,
                            f"Application Update: Your application **{selected_app_id}** ({role_changed}) "
                            f"status was updated to **{new_status}**{slot_suffix}.",
                            tool_names=["admin_update_application"],
                            source="admin_review",
                            prefix_task_completed=False,
                        )

                if new_status == "interview_scheduled":
                    _notify_hr_slack_if_configured(
                        f":calendar: Interview scheduled for *{selected_app_id}* "
                        f"({cname_changed}) at `{final_interview_val}` "
                        f"by `{admin_user['username']}`.",
                        candidate_id=cid_changed,
                    )
                st.session_state["admin_flash"] = (
                    "success",
                    f"Updated **{selected_app_id}** to `{new_status}`"
                    + (f" (interview slot: **{final_interview_val}**)." if new_status in SLOT_HOLDING_STATUSES else "."),
                )
                st.rerun()

        all_status_logs_df = load_candidate_status_logs()
        with st.expander(f"Candidate Status Change Audit Logs ({len(all_status_logs_df)})"):
            if all_status_logs_df.empty:
                st.caption("No admin status changes have been logged yet.")
            else:
                st.dataframe(all_status_logs_df.iloc[::-1], width="stretch", hide_index=True)

        email_logs_df = load_csv(EMAIL_LOGS_PATH, EMAIL_LOGS_COLUMNS)
        with st.expander(f"Sent Email Notifications Log ({len(email_logs_df)})"):
            if email_logs_df.empty:
                st.caption("No applicant emails have been dispatched yet.")
            else:
                st.dataframe(
                    email_logs_df[["email_id", "application_id", "to_email", "subject", "delivery_status", "sent_at"]],
                    width="stretch",
                    hide_index=True,
                )

    # --- Tab 2: Manage Vacancies (Separated Open & Closed) ---
    elif selected_admin_tab == "Manage Vacancies":
        open_vac_df = eval_vacancies_df[eval_vacancies_df["computed_status"] == "open"][
            ["role_id", "role", "status", "closes", "computed_status", "reason"]
        ].copy()
        closed_vac_df = eval_vacancies_df[eval_vacancies_df["computed_status"] == "closed"][
            ["role_id", "role", "status", "closes", "computed_status", "reason"]
        ].copy()

        st.subheader(f"Open Vacancies ({len(open_vac_df)})")
        if open_vac_df.empty:
            st.info("No currently open vacancies.")
        else:
            st.dataframe(open_vac_df, width="stretch", hide_index=True)

        st.subheader(f"Closed Vacancies ({len(closed_vac_df)})")
        if closed_vac_df.empty:
            st.info("No closed vacancies.")
        else:
            st.dataframe(closed_vac_df, width="stretch", hide_index=True)

        st.divider()
        col_edit, col_add = st.columns(2)

        with col_edit:
            st.markdown("#### Edit Existing Vacancy")
            if eval_vacancies_df.empty:
                st.info("No vacancies to edit.")
            else:
                role_id_choices = eval_vacancies_df["role_id_clean"].tolist()
                selected_role_id = st.selectbox(
                    "Select Vacancy Role",
                    role_id_choices,
                    format_func=lambda rid: (
                        f"{rid} — {eval_vacancies_df.loc[eval_vacancies_df['role_id_clean'] == rid, 'role_clean'].iloc[0]} "
                        f"[{eval_vacancies_df.loc[eval_vacancies_df['role_id_clean'] == rid, 'computed_status'].iloc[0]}]"
                    ),
                    key="admin_edit_vacancy_role",
                )
                vac_row = eval_vacancies_df[eval_vacancies_df["role_id_clean"] == selected_role_id].iloc[0]
                curr_vac_status = vac_row["status_clean"].lower()
                vac_status_choices = ["open", "available", "closed"]
                if curr_vac_status in {"open", "opened"}:
                    vac_status_idx = 0
                elif curr_vac_status in {"available", "active"}:
                    vac_status_idx = 1
                else:
                    vac_status_idx = 2

                st.caption(
                    f"Effective status for candidates: **`{vac_row['computed_status']}`** "
                    f"({vac_row['reason']})"
                )

                with st.form(f"admin_edit_vacancy_form_{selected_role_id}"):
                    st.caption(f"Role ID: `{selected_role_id}`")
                    updated_status = st.selectbox("Status", vac_status_choices, index=vac_status_idx)
                    updated_closes = st.text_input(
                        "Closes / Status Text",
                        value=vac_row["closes_clean"],
                        placeholder="e.g., 15 January 2027 or Open until filled",
                    )
                    updated_jd = st.text_area(
                        "Detailed Job Description",
                        value=vac_row["description_clean"],
                        height=150,
                    )
                    save_vac_btn = st.form_submit_button("Update Vacancy", type="primary")

                if save_vac_btn:
                    fresh_vac = load_csv(VACANCIES_PATH, VACANCIES_COLUMNS)
                    mask = fresh_vac["role_id"].str.strip() == selected_role_id
                    if mask.any():
                        row_idx = fresh_vac.index[mask][0]
                        role_clean_name = fresh_vac.at[row_idx, "role"].strip()
                        orig_closes = vac_row["closes_clean"]
                        final_closes = updated_closes.strip()
                        auto_extended_msg = ""

                        # If admin sets status to open/available but left a past deadline or 'filled' text,
                        # automatically advance closing text so candidates immediately see the vacancy as open.
                        if updated_status.lower() in OPEN_VACANCY_STATUSES:
                            parsed_new_close = _parse_vacancy_closing_date(final_closes, eval_today)
                            is_expired_date = pd.notna(parsed_new_close) and parsed_new_close < eval_today
                            looks_filled = "filled" in final_closes.lower()
                            if (is_expired_date and final_closes == orig_closes) or looks_filled:
                                final_closes = (eval_today + timedelta(days=14)).strftime("%d %B %Y")
                                auto_extended_msg = (
                                    f" Closing date automatically updated to **{final_closes}** so candidates can apply."
                                )

                        fresh_vac.at[row_idx, "role"] = role_clean_name
                        fresh_vac.at[row_idx, "status"] = updated_status.strip().lower()
                        fresh_vac.at[row_idx, "closes"] = final_closes
                        fresh_vac.at[row_idx, "description"] = (
                            updated_jd.strip() or _default_jd_for_role(role_clean_name)
                        )
                        save_csv(fresh_vac, VACANCIES_PATH, VACANCIES_COLUMNS)
                        st.session_state["admin_flash"] = (
                            "success",
                            f"Vacancy **{role_clean_name}** (`{selected_role_id}`) updated to `{updated_status}`.{auto_extended_msg}",
                        )
                        st.rerun()

        with col_add:
            st.markdown("#### Add New Vacancy")
            with st.form("admin_add_vacancy_form", clear_on_submit=True):
                new_role = st.text_input("Role Title *", placeholder="e.g., Backend Engineer")
                new_vac_status = st.selectbox("Initial Status", ["open", "available", "closed"])
                new_closes = st.text_input(
                    "Closes / Reason Text *",
                    placeholder="e.g., 15 January 2027",
                )
                new_jd = st.text_area(
                    "Detailed Job Description",
                    placeholder="Role Overview: ...\nKey Responsibilities: ...\nRequired Skills: Python, SQL, REST APIs",
                    height=150,
                )
                add_vac_btn = st.form_submit_button("Add Vacancy", type="primary")

            if add_vac_btn:
                cleaned_role = new_role.strip()
                cleaned_closes = new_closes.strip()
                if not cleaned_role:
                    st.error("Role Title is required.")
                else:
                    fresh_vac = load_csv(VACANCIES_PATH, VACANCIES_COLUMNS)
                    existing_roles_lower = {r.strip().lower() for r in fresh_vac["role"]}
                    if cleaned_role.lower() in existing_roles_lower:
                        st.error(f"Role '{cleaned_role}' already exists.")
                    else:
                        assigned_role_id = next_role_id(fresh_vac)
                        new_row = pd.DataFrame(
                            [
                                {
                                    "role_id": assigned_role_id,
                                    "role": cleaned_role,
                                    "status": new_vac_status,
                                    "closes": cleaned_closes,
                                    "description": new_jd.strip() or _default_jd_for_role(cleaned_role),
                                }
                            ]
                        )
                        fresh_vac = pd.concat([fresh_vac, new_row], ignore_index=True)
                        save_csv(fresh_vac, VACANCIES_PATH, VACANCIES_COLUMNS)
                        st.session_state["admin_flash"] = (
                            "success",
                            f"Added new vacancy **{cleaned_role}** (`{assigned_role_id}`).",
                        )
                        st.rerun()

    # --- Tab 3: Candidates Directory ---
    elif selected_admin_tab == "Candidates Directory":
        st.subheader("Candidates Directory")
        cand_query = st.text_input(
            "Search by Candidate Name or Skills",
            placeholder="e.g., Ayesha, React, SQL...",
            key="admin_cand_directory_search",
        ).strip()

        app_counts = (
            applications_df.assign(_cid=applications_df["candidate_id"].str.strip().str.lower())
            .groupby("_cid")["application_id"]
            .count()
            .to_dict()
        )
        best_match_map: dict[str, str] = {}
        for _, arow in applications_df.iterrows():
            cid_key = arow["candidate_id"].strip().lower()
            pct_text = arow["cv_match_pct"].strip()
            if pct_text:
                try:
                    val = float(pct_text)
                    prev = float(best_match_map[cid_key].rstrip("%")) if cid_key in best_match_map else -1.0
                    if val > prev:
                        best_match_map[cid_key] = f"{val:.1f}%"
                except ValueError:
                    pass

        dir_df = candidates_df.copy()
        dir_df["applications_count"] = (
            dir_df["candidate_id"].str.strip().str.lower().map(app_counts).fillna(0).astype(int)
        )
        dir_df["best_cv_match"] = [
            best_match_map.get(cid.strip().lower(), "—") for cid in dir_df["candidate_id"]
        ]

        if cand_query:
            q = cand_query.lower()
            dir_df = dir_df[
                dir_df["name"].str.lower().str.contains(q, na=False)
                | dir_df["skills"].str.lower().str.contains(q, na=False)
            ]

        st.dataframe(dir_df, width="stretch", hide_index=True)

        all_cand_logs = load_candidate_status_logs()
        with st.expander(f"Status Change Logs by Candidate ({len(all_cand_logs)})"):
            if all_cand_logs.empty:
                st.caption("No admin status change logs recorded yet.")
            else:
                filter_log_cid = st.selectbox(
                    "Filter Logs by Candidate",
                    ["All"] + sorted(all_cand_logs["candidate_id"].unique().tolist()),
                    key="admin_dir_status_log_cid",
                )
                shown_logs = (
                    all_cand_logs
                    if filter_log_cid == "All"
                    else all_cand_logs[all_cand_logs["candidate_id"] == filter_log_cid]
                )
                st.dataframe(shown_logs.iloc[::-1], width="stretch", hide_index=True)

        st.divider()
        st.markdown("#### Forgot Password — Reset & Email Candidate")
        st.caption(
            "If a candidate forgot their password, generate a temporary password and email it to them "
            "(dispatched via SMTP when configured and logged in `email_logs.csv`)."
        )
        reset_preview = st.session_state.pop("admin_pw_reset_preview", None)
        if reset_preview:
            er = reset_preview["email_record"]
            with st.expander(
                f"Password Reset Email ({er['delivery_status']}) — Temporary Password: {reset_preview['temp_password']}",
                expanded=True,
            ):
                st.markdown(
                    f"- **Candidate ID:** `{reset_preview['candidate_id']}`\n"
                    f"- **To:** `{er['to_email']}`\n"
                    f"- **Temporary Password:** `{reset_preview['temp_password']}`"
                )
                st.text(er["body"])

        if not candidates_df.empty:
            cand_id_choices = candidates_df["candidate_id"].tolist()
            sel_reset_cid = st.selectbox(
                "Select Candidate for Password Reset",
                cand_id_choices,
                format_func=lambda cid: (
                    f"{cid} — {candidates_df.loc[candidates_df['candidate_id'] == cid, 'name'].iloc[0]} "
                    f"({candidates_df.loc[candidates_df['candidate_id'] == cid, 'email'].iloc[0]})"
                ),
                key="admin_reset_pw_cid",
            )
            default_reset_email = candidates_df.loc[
                candidates_df["candidate_id"] == sel_reset_cid, "email"
            ].iloc[0]
            with st.form("admin_reset_cand_pw_form"):
                reset_email_input = st.text_input(
                    "Recipient Email *",
                    value=default_reset_email,
                    key=f"admin_reset_pw_email_{sel_reset_cid}",
                )
                send_reset_btn = st.form_submit_button("Generate Temporary Password & Send Email", type="primary")

            if send_reset_btn:
                ok_r, msg_r, payload_r = admin_reset_candidate_password(
                    sel_reset_cid, admin_user["username"], override_email=reset_email_input
                )
                if ok_r:
                    st.session_state["admin_pw_reset_preview"] = payload_r
                    st.session_state["admin_flash"] = ("success", msg_r)
                    st.rerun()
                else:
                    st.error(msg_r)

    # --- Tab 4: Admin Users Management ---
    elif selected_admin_tab == "Admin Users":
        st.subheader("Admin Users")
        users_df = load_csv(ADMIN_USERS_PATH, ADMIN_USERS_COLUMNS)
        st.dataframe(
            users_df[["username", "full_name", "created_at"]],
            width="stretch",
            hide_index=True,
        )

        st.markdown("#### Add New Admin User")
        with st.form("add_admin_user_form", clear_on_submit=True):
            new_username = st.text_input("Username *", placeholder="e.g., hr_lead")
            new_full_name = st.text_input("Full Name *", placeholder="e.g., Sara Khan")
            new_password = st.text_input("Password *", type="password", placeholder="Minimum 6 characters")
            confirm_password = st.text_input("Confirm Password *", type="password")
            create_user_btn = st.form_submit_button("Add Admin User", type="primary")

        if create_user_btn:
            clean_u = new_username.strip()
            clean_fn = new_full_name.strip()
            if not clean_u or not clean_fn or not new_password:
                st.error("Username, Full Name, and Password are required.")
            elif len(new_password) < 6:
                st.error("Password must be at least 6 characters.")
            elif new_password != confirm_password:
                st.error("Passwords do not match.")
            else:
                fresh_users = load_csv(ADMIN_USERS_PATH, ADMIN_USERS_COLUMNS)
                existing_usernames = {u.strip().lower() for u in fresh_users["username"]}
                if clean_u.lower() in existing_usernames:
                    st.error(f"Username '{clean_u}' already exists.")
                else:
                    new_user_row = pd.DataFrame(
                        [
                            {
                                "username": clean_u,
                                "full_name": clean_fn,
                                "password_hash": hash_password(new_password),
                                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            }
                        ]
                    )
                    fresh_users = pd.concat([fresh_users, new_user_row], ignore_index=True)
                    save_csv(fresh_users, ADMIN_USERS_PATH, ADMIN_USERS_COLUMNS)
                    st.session_state["admin_flash"] = (
                        "success",
                        f"Admin user **{clean_u}** created and saved to `admin_users.csv`.",
                    )
                    st.rerun()

    # --- Tab 5: Slack & MCP Integration ---
    else:
        st.subheader("Slack Socket Mode & MCP Server Integration")
        st.caption(
            "Both this app's chatbot and the Slack Socket Mode bot (`slack_bot.py`) execute tools "
            "through `mcp_server.py` over MCP stdio."
        )

        load_dotenv(BASE_DIR / ".env")
        has_gemini = bool(os.getenv("GEMINI_API_KEY", "").strip())
        has_bot_tok = bool(os.getenv("SLACK_BOT_TOKEN", "").strip())
        has_app_tok = bool(os.getenv("SLACK_APP_TOKEN", "").strip())
        hr_channel_id = os.getenv("SLACK_HR_CHANNEL_ID", "").strip()
        bot_running, bot_pid = get_slack_bot_status()

        c_env1, c_env2, c_env3, c_env4 = st.columns(4)
        c_env1.metric("GEMINI_API_KEY", "Set" if has_gemini else "Missing")
        c_env2.metric("SLACK_BOT_TOKEN", "Set" if has_bot_tok else "Missing")
        c_env3.metric("SLACK_APP_TOKEN", "Set" if has_app_tok else "Missing")
        c_env4.metric("Socket Mode Bot", f"Running ({bot_pid})" if bot_running else "Stopped")

        if not (has_bot_tok and has_app_tok):
            st.warning(
                "Add `SLACK_BOT_TOKEN` (`xoxb-...`) and `SLACK_APP_TOKEN` (`xapp-...`) to `.env` "
                "using `.env.example`, then click **Start Socket Mode Bot**. See `MCP_README.md` for details."
            )

        b_start, b_stop, b_tools = st.columns(3)
        with b_start:
            if st.button("Start Socket Mode Bot", type="primary", key="start_slack_bot_btn"):
                ok, msg = start_slack_socket_bot()
                st.session_state["admin_flash"] = ("success" if ok else "error", msg)
                st.rerun()
        with b_stop:
            if st.button("Stop Socket Mode Bot", key="stop_slack_bot_btn"):
                ok, msg = stop_slack_socket_bot()
                st.session_state["admin_flash"] = ("info" if ok else "error", msg)
                st.rerun()
        with b_tools:
            if st.button("Inspect MCP Server Tools", key="inspect_mcp_tools_btn"):
                try:
                    st.session_state["mcp_tools_snapshot"] = mcp_client_bridge.list_mcp_tools()
                except Exception as exc:
                    st.error(f"Failed to query mcp_server.py: {exc}")

        tools_snapshot = st.session_state.get("mcp_tools_snapshot")
        if tools_snapshot:
            st.markdown("#### Live MCP Server Tools (`mcp_server.py`)")
            st.dataframe(
                pd.DataFrame(
                    [{"tool": t["name"], "description": t["description"]} for t in tools_snapshot]
                ),
                width="stretch",
                hide_index=True,
            )

        st.divider()
        default_rd_channel = get_recruitment_desk_channel_id() or hr_channel_id
        st.markdown("#### `#recruitment-desk` Applied Candidates Channel")
        st.caption(
            f"Primary Slack conversation channel ID: `{default_rd_channel or 'Not resolved'}` "
            "(only applied candidates are invited and authorized to manage their own applications)."
        )
        if st.button("Sync Applied Candidates to #recruitment-desk", key="sync_slack_candidates_btn"):
            st.session_state["slack_invite_sync_results"] = sync_applied_candidates_to_recruitment_desk()

        sync_results = st.session_state.get("slack_invite_sync_results")
        if sync_results:
            st.dataframe(pd.DataFrame(sync_results), width="stretch", hide_index=True)

        st.divider()
        col_msg, col_ch = st.columns([2, 1])
        with col_msg:
            st.markdown("#### Send Message to Slack via MCP")
            with st.form("admin_send_slack_form", clear_on_submit=True):
                target_channel = st.text_input(
                    "Slack Channel ID *",
                    value=default_rd_channel,
                    placeholder="e.g., C0CB4M44A8L",
                )
                slack_text = st.text_area(
                    "Message *",
                    placeholder="Announcement from Recruitment Desk Admin...",
                )
                send_slack_btn = st.form_submit_button("Send via MCP `post_slack_message`", type="primary")

            if send_slack_btn:
                res = mcp_client_bridge.call_mcp_tool(
                    "post_slack_message", {"channel": target_channel, "text": slack_text}
                )
                if "error" in res:
                    st.error(res["error"])
                else:
                    st.success(f"Sent message to `{res.get('channel')}` (ts: `{res.get('ts')}`).")

        with col_ch:
            st.markdown("#### Slack Channels")
            if st.button("List Slack Channels via MCP", key="list_slack_channels_btn"):
                ch_res = mcp_client_bridge.call_mcp_tool("list_slack_channels", {})
                if "error" in ch_res:
                    st.error(ch_res["error"])
                else:
                    st.session_state["slack_channels_cache"] = ch_res.get("channels", [])
            if st.session_state.get("slack_channels_cache"):
                st.dataframe(
                    pd.DataFrame(st.session_state["slack_channels_cache"]),
                    width="stretch",
                    hide_index=True,
                )

        st.markdown("#### Recent Slack Bot Conversations (`slack_activity.csv`)")
        if SLACK_ACTIVITY_PATH.exists() and SLACK_ACTIVITY_PATH.stat().st_size > 0:
            act_df = pd.read_csv(SLACK_ACTIVITY_PATH, dtype=str, keep_default_na=False)
            st.dataframe(act_df.tail(25).iloc[::-1], width="stretch", hide_index=True)
        else:
            st.caption("No Slack bot conversations logged yet.")

        if SLACK_LOG_FILE.exists():
            with st.expander("Slack Socket Mode Worker Log (`slack_bot.log`)"):
                lines = SLACK_LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-30:]
                st.code("\n".join(lines) if lines else "(empty)")


# ---------------------------------------------------------------------------
# Main Application Entrypoint
# ---------------------------------------------------------------------------
def main() -> None:
    st.set_page_config(
        page_title="Recruitment Desk",
        page_icon="💼",
        layout="wide",
    )

    _sync_streamlit_secrets_to_env()
    ensure_csv_files()
    eval_today = get_eval_today()

    auto_cfg = load_automation_config()
    if auto_cfg.get("auto_pilot_on_load", True):
        run_automated_recruitment_pipeline(
            eval_today=eval_today,
            actor="auto_pipeline",
            include_without_cv=auto_cfg.get("auto_review_without_cv", False),
            finalize_due_interviews=auto_cfg.get("auto_finalize_due_interviews", False),
            auto_schedule_shortlisted=auto_cfg.get("auto_schedule_shortlisted", True),
            auto_close_expired_roles=auto_cfg.get("auto_close_expired_role_apps", True),
        )

    candidates_df = load_csv(CANDIDATES_PATH, CANDIDATES_COLUMNS)
    vacancies_df = load_csv(VACANCIES_PATH, VACANCIES_COLUMNS)
    applications_df = load_csv(APPLICATIONS_PATH, APPLICATIONS_COLUMNS)
    eval_vacancies_df = evaluate_vacancies(vacancies_df, eval_today)

    open_roles_count = int((eval_vacancies_df["computed_status"] == "open").sum())
    active_apps_count = int(
        applications_df["status"].str.strip().str.lower().isin(ACTIVE_STATUSES).sum()
    )

    with st.sidebar:
        st.header("Recruitment Desk")
        view_choice = st.sidebar.radio(
            "Select View",
            ["Candidate Portal", "Admin Dashboard"],
        )
        st.divider()
        st.caption(f"**Evaluation Date:** {eval_today.strftime('%Y-%m-%d')}")
        s1, s2 = st.columns(2)
        s1.metric("Open Roles", open_roles_count)
        s2.metric("Active Apps", active_apps_count)
        st.caption("Active Apps: submitted, under review, shortlisted, or interview scheduled.")

        bot_running, _ = get_slack_bot_status()
        st.caption(f"Slack Socket Mode: **{'Running' if bot_running else 'Stopped'}**")
        st.caption("MCP Server: `mcp_server.py` (stdio)")

        if st.session_state.get("candidate_user"):
            st.divider()
            st.caption(f"Candidate: **{st.session_state['candidate_user']['candidate_id']}**")

        if st.session_state.get("admin_user"):
            st.divider()
            st.caption(f"Admin: **{st.session_state['admin_user']['username']}**")

    if view_choice == "Candidate Portal":
        render_candidate_portal(candidates_df, eval_vacancies_df, applications_df, eval_today)
    else:
        render_admin_dashboard(candidates_df, eval_vacancies_df, applications_df, eval_today)


if __name__ == "__main__":
    main()
