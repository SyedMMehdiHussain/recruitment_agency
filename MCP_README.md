# Recruitment Desk MCP Server & Slack Socket Mode Integration

This workspace provides a Model Context Protocol (MCP) server (`mcp_server.py`), a shared MCP stdio client bridge (`mcp_client_bridge.py`), and a Slack Socket Mode chatbot (`slack_bot.py`) connected to the Recruitment Desk Streamlit app (`streamlit_app.py`).

> **Note:** `agent.py` is left completely untouched.

---

## Architecture

```
+---------------------------+        +---------------------------+
|   Streamlit App           |        |   Slack Workspace         |
|   (streamlit_app.py)      |        |   #recruitment-desk       |
|  - Candidate Chat Tab     |        |   (Socket Mode WebSocket) |
|  - Synced Slack Replies   |        +-------------+-------------+
|  - Admin Slack & MCP Tab  |                      |
+-------------+-------------+                      v
              |                      +---------------------------+
              |                      |   Slack Socket Mode Bot   |
              |                      |   (slack_bot.py)          |
              |                      +-------------+-------------+
              |                                    |
              +----------------+-------------------+
                               |
                               v
                 +---------------------------+
                 |   MCP Client Bridge       |
                 |   (mcp_client_bridge.py)  |
                 |   Gemini + MCP stdio      |
                 +-------------+-------------+
                               |
                               v  MCP (stdio / SSE / Streamable HTTP)
                 +---------------------------+
                 |   Recruitment MCP Server  |
                 |   (mcp_server.py)         |
                 +-------------+-------------+
                               |
                               v
        CSV Data Store (candidates.csv, vacancies.csv, applications.csv,
        candidate_users.csv, slack_sessions.csv, slack_activity.csv) & Slack API
```

---

## Files

| File | Purpose |
| --- | --- |
| `mcp_server.py` | MCP server (`MCPServer("recruitment-desk")`) exposing all 5 recruitment tools plus Slack messaging tools. |
| `mcp_client_bridge.py` | Shared MCP `stdio` client + Gemini tool-calling loop used by both `slack_bot.py` and `streamlit_app.py`. |
| `slack_bot.py` | Slack Socket Mode listener (`slack_bolt`) handling all candidate conversations in `#recruitment-desk` (`channel_message` / `channel_mention`), enforcing candidate `login <email> <password>` authentication, redirecting Apps DMs to `#recruitment-desk`, and logging `candidate_id` + `bot_reply` to `slack_activity.csv`. |
| `streamlit_app.py` | Candidate Portal (Application with optional CV & reminder email, Track/Upload CV, Chat with Assistant including synced Slack `#recruitment-desk` replies) and Admin Dashboard (**Slack & MCP** bot controls + `Sync Applied Candidates to #recruitment-desk`). |
| `.env.example` | Environment variable template for Gemini, Slack Socket Mode, and optional SMTP settings. |

---

## Exposed MCP Tools (`mcp_server.py`)

### Recruitment Desk Tools (matching `agent.py`)

1. **`get_candidate(candidate_id: str)`**
   - Reads candidate details from `candidates.csv` (with `hr_candidates.csv` fallback) and matching applications from `applications.csv`.
2. **`check_vacancy(role: str)`**
   - Evaluates `vacancies.csv` by role title or unique `role_id` (e.g., `HR officer` or `JOB-003`) against today's date (`computed_status`, `reason`, `closes`, `description`).
3. **`update_skill(candidate_id: str, new_skill: str)`**
   - Appends `Skill added: <skill> (<timestamp>)` to `applications.csv` `notes` and syncs `candidates.csv`.
4. **`withdraw_application(candidate_id: str, reason: str)`**
   - Queues a `pending` request in `withdrawal_requests.csv` for **Admin Dashboard approval** (and posts an optional HR alert to `SLACK_HR_CHANNEL_ID` if configured).
5. **`reschedule_interview(candidate_id: str, interview_date: str, interview_time: str)`**
   - Reschedules `shortlisted` or `interview_scheduled` applications in `applications.csv` (`YYYY-MM-DD HH:MM`) while preventing double-booking across candidates.

### Slack MCP Tools

6. **`post_slack_message(channel: str, text: str)`**
   - Posts a message to a Slack channel using `SLACK_BOT_TOKEN`.
7. **`list_slack_channels()`**
   - Lists public and private Slack channels accessible to the bot.

---

## Slack App & Socket Mode Setup

### Option A: One-Click Manifest Import (Recommended)
1. Go to [https://api.slack.com/apps](https://api.slack.com/apps) and click **Create New App** → **From a manifest** (or open an existing app → **Features → App Manifest** to update).
2. Pick your Slack workspace, switch the manifest tab to **JSON**, and paste the contents of `slack_app_manifest.json`.
3. Click **Create** / **Save Changes**, then **Install App** (or **Reinstall to Workspace** whenever scopes change).

### Option B: Manual Setup
1. Go to [https://api.slack.com/apps](https://api.slack.com/apps) and click **Create New App** → **From scratch**.
2. **Enable Socket Mode**:
   - Open **Settings → Socket Mode** and toggle **Enable Socket Mode** on.
   - Generate an **App-Level Token** with the `connections:write` scope.
   - Copy the token starting with `xapp-...` into `.env` as `SLACK_APP_TOKEN`.
3. **Configure Bot Token Scopes**:
   - Open **Features → OAuth & Permissions → Scopes → Bot Token Scopes** and add:
     - `app_mentions:read`
     - `channels:history` (required for reading channel messages in `#recruitment-desk`)
     - `channels:manage` (required for inviting applied candidates into `#recruitment-desk`)
     - `channels:read`
     - `chat:write`
     - `groups:read` (optional, for private channels)
     - `im:history`
     - `im:read`
     - `users:read` (required for looking up candidate emails in Slack)
     - `users:read.email` (required for matching applied candidate emails to Slack users)
4. **Enable Event Subscriptions**:
   - Open **Features → Event Subscriptions** and toggle **Enable Events** on.
   - Under **Subscribe to bot events**, add:
     - `app_mention`
     - `message.channels`
     - `message.im`
   - Under **Features → App Home**, disable the **Messages Tab** (`messages_tab_enabled: false`, `messages_tab_read_only_enabled: true`) so candidates use `#recruitment-desk` rather than the Recruitment Desk Apps DM.
5. **Install App & Copy Tokens**:
   - Open **Settings → Install App** and install/reinstall to your workspace.
   - Copy the **Bot User OAuth Token** (`xoxb-...`) into `.env` as `SLACK_BOT_TOKEN`.
   - Create or verify `#recruitment-desk` in Slack and `/invite @Recruitment Desk` into `#recruitment-desk`.
   - *(Optional)* Set `SLACK_CHANNEL_ID` (defaults to resolving `SLACK_CHANNEL_NAME=recruitment-desk`) and `SLACK_HR_CHANNEL_ID` in `.env`.

Example `.env` (see `.env.example`):

```env
GEMINI_API_KEY=your-gemini-api-key
SLACK_BOT_TOKEN=xoxb-your-bot-token
SLACK_APP_TOKEN=xapp-your-app-level-token
SLACK_CHANNEL_NAME=recruitment-desk
SLACK_CHANNEL_ID=
SLACK_HR_CHANNEL_ID=C0123456789
```

---

## Candidate Auth & `#recruitment-desk` Workflow

1. **Candidate Registration & Login**:
   - Candidates apply in **Candidate Portal → Submit Application** (`cv_filename` is optional; omitting a CV logs a reminder email asking the candidate to upload it in **Track & Modify Application**).
   - Submitting generates a random password shown once (and included in email logs), persisted to `candidate_users.csv` (`candidate_id`, `email`, `name`, `password_hash`).
   - Failed logins in Streamlit or Slack remain on the same screen/thread and show the specific failure reason (missing credentials, unknown email, incorrect password, or no submitted application).
2. **Channel Membership Sync**:
   - In **Admin Dashboard → Slack & MCP**, click **Sync Applied Candidates to #recruitment-desk** to match applied candidate emails against Slack workspace users (`users:read` + `users:read.email`) and invite them to `#recruitment-desk` (`channels:manage`).
3. **Slack Auto-Authentication & Usage in `#recruitment-desk`**:
   - When a Slack user sends a message or `@Recruitment Desk` mention in `#recruitment-desk`, `slack_bot.py` looks up their Slack profile email via `users.info` (`users:read` + `users:read.email`) and matches it against `candidates.csv`.
   - If their email exists in `candidates.csv`, they are automatically signed in (`slack_sessions.csv`) and scoped strictly to their own `candidate_id` — no manual password command needed.
   - If their email does not exist in `candidates.csv`, the bot replies that they are **not authorised** (`You are not authorised to access #recruitment-desk`).
   - `whoami` — shows the auto-authenticated candidate account (`candidate_id`, `name`, `email`).
   - `logout` — clears the active thread conversation state.
   - Mutating actions (`update_skill`, `reschedule_interview`, `withdraw_application`) prompt the candidate for explicit confirmation (`yes` / `confirm`) before executing.
   - **Synced Portal History**: Signed-in candidates see their `#recruitment-desk` messages and `bot_reply` responses directly inside **Candidate Portal → Chat with Assistant** (with a **Refresh Slack Replies** button).

---

## Running the System

### 1. Install Dependencies
```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Run the Streamlit App (includes MCP Chatbot & Slack Control Panel)
```powershell
.\.venv\Scripts\streamlit.exe run streamlit_app.py
```
- **Candidate Portal → Chat with Assistant**: Chats directly through `mcp_server.py` over MCP `stdio` (scoped to the signed-in candidate) and displays synced `#recruitment-desk` Slack replies from `slack_activity.csv`.
- **Admin Dashboard → Slack & MCP**: Start/stop the Slack Socket Mode listener (`slack_bot.py`), sync applied candidates to `#recruitment-desk`, inspect live MCP tools, list/post to Slack channels, and view `slack_activity.csv`.

### 3. Run the Slack Socket Mode Bot Standalone (Optional)
```powershell
.\.venv\Scripts\python.exe slack_bot.py
```

### 4. Run the MCP Server Standalone
- **stdio** (for MCP clients like Claude Desktop / Cursor / Antigravity):
  ```powershell
  .\.venv\Scripts\python.exe mcp_server.py --transport stdio
  ```
- **Streamable HTTP / SSE**:
  ```powershell
  .\.venv\Scripts\python.exe mcp_server.py --transport streamable-http
  ```

---

## External MCP Client Configuration Example

To connect Claude Desktop, Cursor, or another MCP host to this server:

```json
{
  "mcpServers": {
    "recruitment-desk": {
      "command": "C:\\Users\\lenovo\\Downloads\\Agent AI edversity\\roundrock_agent\\.venv\\Scripts\\python.exe",
      "args": [
        "C:\\Users\\lenovo\\Downloads\\Agent AI edversity\\roundrock_agent\\mcp_server.py",
        "--transport",
        "stdio"
      ]
    }
  }
}
```
