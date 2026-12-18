# Recruitment Desk AI — Streamlit, MCP Server & Slack Integration

An interactive HR Recruitment Desk portal built with **Streamlit**, **Google Gemini**, a **Model Context Protocol (MCP)** server (`mcp_server.py`), and a **Slack Socket Mode** bot (`slack_bot.py`) for `#recruitment-desk`.

---

## Features

- **Candidate Portal (`streamlit_app.py`)**
  - Browse clickable **Open Vacancies** with unique Role IDs (`JOB-001`, etc.) and expanded job descriptions.
  - Submit applications with auto-assigned `CAND-###` IDs, optional CV upload (`.pdf`, `.docx`, `.txt`, `.md`), automated CV-vs-JD match scoring (`> 75%` auto-shortlists & schedules an interview slot; `<= 75%` rejects with email notification; omitting CV sends an upload reminder email), and auto-generated candidate login credentials.
  - Authenticated candidates can track applications, upload CVs later, switch open roles, update skills, reschedule interviews, or request withdrawals—with an explicit **confirmation step** before any modification and **Task Completed** updates delivered in both the portal Chat Bot and Slack `#recruitment-desk`.
  - **Chat with Assistant** connects to `mcp_server.py` over MCP `stdio` and syncs `#recruitment-desk` replies.
- **Admin Dashboard (`streamlit_app.py`)**
  - Review applicants, CV match percentages, pipeline stages (`submitted` → `under_review` → `shortlisted` / `rejected` → `interview_scheduled` → `hired` / `rejected`), withdrawal approvals, vacancy management, email logs, and Slack & MCP controls.
- **MCP Server & Slack Socket Mode (`mcp_server.py`, `mcp_client_bridge.py`, `slack_bot.py`)**
  - See [MCP_README.md](MCP_README.md) for full MCP tool and Slack Socket Mode setup details.

---

## Security Hygiene (Secrets & Data Excluded from Git)

`.gitignore` excludes all sensitive/runtime files so they are **never** pushed to GitHub:
- `.env`, `.env.*` (only `.env.example` template is committed), `.streamlit/secrets.toml`
- `admin_users.csv`, `candidate_users.csv`, `candidates.csv`, `applications.csv`, `vacancies.csv`, `email_logs.csv`, `withdrawal_requests.csv`, `withdrawals.csv`, `slack_activity.csv`, `slack_sessions.csv`
- `slack_bot.log`, `.slack_bot.pid`, `uploaded_cvs/`, `.venv/`

On startup, `streamlit_app.py` (`ensure_csv_files()`) automatically initializes clean seed data in memory/local disk if CSV files are absent.

---

## Local Setup

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env
# Edit .env with GEMINI_API_KEY, SLACK_BOT_TOKEN, SLACK_APP_TOKEN
.\.venv\Scripts\streamlit.exe run streamlit_app.py
```

*(Optional standalone Slack Socket Mode listener: `.\.venv\Scripts\python.exe slack_bot.py`)*

---

## Deploying to Streamlit Community Cloud

1. Push this repository to GitHub (verify `.env` and `*.csv` do not appear in git).
2. Open [https://share.streamlit.io](https://share.streamlit.io) → **New app**.
3. Select your GitHub repository, branch (`main`), and main file path: `streamlit_app.py`.
4. Open **Advanced settings → Secrets** and add your keys in TOML format:

```toml
GEMINI_API_KEY = "your-gemini-api-key"
SLACK_BOT_TOKEN = "xoxb-your-bot-token"
SLACK_APP_TOKEN = "xapp-your-app-level-token"
SLACK_CHANNEL_NAME = "recruitment-desk"
SLACK_CHANNEL_ID = ""
SLACK_HR_CHANNEL_ID = ""
```

5. Click **Deploy**.
   - **Note on Slack Socket Mode**: Streamlit Cloud runs `streamlit_app.py` (including the MCP Chat Assistant and outbound Slack notifications). Because Streamlit Cloud containers sleep when idle, run `slack_bot.py` locally or on a persistent worker (e.g. Render/Railway/VPS) if you need 24/7 inbound listening in `#recruitment-desk`.
