import csv
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

# Folder where this script and the CSV files live
DATA_DIR = Path(__file__).resolve().parent


def get_candidate(candidate_id):
    """Look up a candidate profile and their applications by candidate ID."""
    try:
        if not isinstance(candidate_id, str) or not candidate_id.strip():
            return {"error": "candidate_id must be a non-empty string"}

        target_id = candidate_id.strip().lower()
        candidates_path = DATA_DIR / "hr_candidates.csv"
        applications_path = DATA_DIR / "applications.csv"

        candidate = None
        with candidates_path.open(mode="r", encoding="utf-8", newline="") as file:
            for row in csv.DictReader(file):
                if row["candidate_id"].strip().lower() == target_id:
                    candidate = {k: v.strip() for k, v in row.items()}
                    break

        if candidate is None:
            return {"error": f"Candidate {candidate_id.strip()} not found"}

        # Attach matching applications from applications.csv if present
        apps = []
        if applications_path.exists():
            with applications_path.open(mode="r", encoding="utf-8", newline="") as file:
                for row in csv.DictReader(file):
                    if row["candidate_id"].strip().lower() == target_id:
                        apps.append({k: v.strip() for k, v in row.items()})
        candidate["applications"] = apps
        return candidate
    except Exception as exc:
        return {"error": str(exc)}


def check_vacancy(role):
    """Check whether a job role is open or closed, or return an error."""
    try:
        if not isinstance(role, str) or not role.strip():
            return {"error": "role must be a non-empty string"}

        csv_path = DATA_DIR / "hr_vacancies.csv"
        target_role = role.strip().lower()

        # Open the vacancies CSV and search for the matching role name
        with csv_path.open(mode="r", encoding="utf-8", newline="") as file:
            for row in csv.DictReader(file):
                if row["role"].strip().lower() == target_role:
                    return {
                        "role": row["role"].strip(),
                        "status": row["status"].strip(),
                        "closes": row["closes"].strip(),
                    }

        return {"error": f"Role '{role.strip()}' not found"}
    except Exception as exc:
        return {"error": str(exc)}


def update_skill(candidate_id, new_skill):
    """Record a new skill and timestamp for a candidate in applications.csv."""
    try:
        if not isinstance(candidate_id, str) or not candidate_id.strip():
            return {"error": "candidate_id must be a non-empty string"}
        if not isinstance(new_skill, str) or not new_skill.strip():
            return {"error": "new_skill must be a non-empty string"}

        target_id = candidate_id.strip().lower()
        clean_skill = new_skill.strip()
        timestamp = datetime.now().isoformat(timespec="seconds")
        applications_path = DATA_DIR / "applications.csv"

        with applications_path.open(mode="r", encoding="utf-8", newline="") as file:
            reader = csv.DictReader(file)
            fieldnames = reader.fieldnames
            rows = list(reader)

        updated_ids = []
        matched_id = None
        for row in rows:
            if row["candidate_id"].strip().lower() == target_id:
                matched_id = row["candidate_id"].strip()
                existing_note = row.get("notes", "").strip()
                entry = f"Skill added: {clean_skill} ({timestamp})"
                row["notes"] = f"{existing_note}; {entry}" if existing_note else entry
                updated_ids.append(row["application_id"].strip())

        if not updated_ids:
            return {"error": f"No application found for candidate_id {candidate_id.strip()}"}

        with applications_path.open(mode="w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)

        # Keep hr_candidates.csv skills in sync if the candidate is listed there
        candidates_path = DATA_DIR / "hr_candidates.csv"
        if candidates_path.exists():
            with candidates_path.open(mode="r", encoding="utf-8", newline="") as file:
                c_reader = csv.DictReader(file)
                c_fields = c_reader.fieldnames
                c_rows = list(c_reader)
            for row in c_rows:
                if row["candidate_id"].strip().lower() == target_id:
                    skills = [s.strip() for s in row.get("skills", "").split(",") if s.strip()]
                    if clean_skill.lower() not in [s.lower() for s in skills]:
                        skills.append(clean_skill)
                        row["skills"] = ", ".join(skills)
            with candidates_path.open(mode="w", encoding="utf-8", newline="") as file:
                writer = csv.DictWriter(file, fieldnames=c_fields)
                writer.writeheader()
                writer.writerows(c_rows)

        return {
            "status": "updated",
            "candidate_id": matched_id,
            "new_skill": clean_skill,
            "time": timestamp,
            "updated_applications": updated_ids,
        }
    except Exception as exc:
        return {"error": str(exc)}


def withdraw_application(candidate_id, reason):
    """Withdraw a candidate's application only after explicit human approval."""
    try:
        if not isinstance(candidate_id, str) or not candidate_id.strip():
            return {"error": "candidate_id must be a non-empty string"}

        target_id = candidate_id.strip().lower()
        clean_reason = reason.strip() if isinstance(reason, str) and reason.strip() else "Not provided"
        applications_path = DATA_DIR / "applications.csv"

        with applications_path.open(mode="r", encoding="utf-8", newline="") as file:
            reader = csv.DictReader(file)
            fieldnames = reader.fieldnames
            rows = list(reader)

        matching_rows = [
            row for row in rows if row["candidate_id"].strip().lower() == target_id
        ]
        if not matching_rows:
            return {"error": f"No application found for candidate_id {candidate_id.strip()}"}

        # Print application, candidate, and reason before doing any write
        print("  --- Withdrawal Approval Required ---")
        for row in matching_rows:
            print(
                f"  Application: {row['application_id'].strip()} "
                f"({row['role_applied'].strip()}, status={row['status'].strip()})"
            )
            print(
                f"  Candidate:   {row['candidate_id'].strip()} - "
                f"{row['candidate_name'].strip()}"
            )
        print(f"  Reason:      {clean_reason}")

        # Enforce human-in-the-loop approval in Python code
        try:
            answer = input("  Approve this withdrawal? (y/n): ")
        except (EOFError, KeyboardInterrupt):
            print()
            answer = ""

        if answer.strip().lower() != "y":
            return {"status": "banned by staff"}

        # Approved: update applications.csv and log to withdrawals.csv
        for row in matching_rows:
            row["status"] = "withdrawn"

        with applications_path.open(mode="w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)

        withdrawals_path = DATA_DIR / "withdrawals.csv"
        write_header = not withdrawals_path.exists() or withdrawals_path.stat().st_size == 0
        timestamp = datetime.now().isoformat(timespec="seconds")
        with withdrawals_path.open(mode="a", encoding="utf-8", newline="") as file:
            w_fields = [
                "application_id",
                "candidate_id",
                "candidate_name",
                "role_applied",
                "reason",
                "time",
            ]
            writer = csv.DictWriter(file, fieldnames=w_fields)
            if write_header:
                writer.writeheader()
            for row in matching_rows:
                writer.writerow(
                    {
                        "application_id": row["application_id"].strip(),
                        "candidate_id": row["candidate_id"].strip(),
                        "candidate_name": row["candidate_name"].strip(),
                        "role_applied": row["role_applied"].strip(),
                        "reason": clean_reason,
                        "time": timestamp,
                    }
                )

        return {"status": "withdrawn"}
    except Exception as exc:
        return {"error": str(exc)}


def reschedule_interview(candidate_id, interview_date, interview_time):
    """Reschedule a candidate's interview date and time in applications.csv without overbooking."""
    try:
        if not isinstance(candidate_id, str) or not candidate_id.strip():
            return {"error": "candidate_id must be a non-empty string"}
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

        target_id = candidate_id.strip().lower()
        timestamp = datetime.now().isoformat(timespec="seconds")
        applications_path = DATA_DIR / "applications.csv"

        with applications_path.open(mode="r", encoding="utf-8", newline="") as file:
            reader = csv.DictReader(file)
            fieldnames = reader.fieldnames
            rows = list(reader)

        # Check for slot conflicts against other candidates already scheduled at this date & time
        for row in rows:
            if (
                row["candidate_id"].strip().lower() != target_id
                and row["status"].strip().lower() == "interview_scheduled"
                and row.get("interview_date", "").strip() == new_slot
            ):
                return {
                    "error": (
                        f"Slot {new_slot} is already booked by {row['application_id'].strip()} "
                        f"({row['candidate_name'].strip()}). Please choose another date or time."
                    )
                }

        matching_rows = [
            row for row in rows if row["candidate_id"].strip().lower() == target_id
        ]
        if not matching_rows:
            return {"error": f"No application found for candidate_id {candidate_id.strip()}"}

        scheduled_rows = [
            row for row in matching_rows if row["status"].strip().lower() == "interview_scheduled"
        ]
        target_rows = scheduled_rows or [
            row
            for row in matching_rows
            if row["status"].strip().lower() not in {"withdrawn", "rejected", "hired"}
        ]
        if not target_rows:
            return {
                "error": f"Candidate {candidate_id.strip()} has no active application eligible for rescheduling."
            }

        updated_ids = []
        matched_id = None
        for row in target_rows:
            matched_id = row["candidate_id"].strip()
            row["status"] = "interview_scheduled"
            row["interview_date"] = new_slot
            existing_note = row.get("notes", "").strip()
            entry = f"Interview rescheduled to {new_slot} ({timestamp})"
            row["notes"] = f"{existing_note}; {entry}" if existing_note else entry
            updated_ids.append(row["application_id"].strip())

        with applications_path.open(mode="w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)

        return {
            "status": "rescheduled",
            "candidate_id": matched_id,
            "interview_date": new_date_str,
            "interview_time": new_time_str,
            "new_interview_datetime": new_slot,
            "updated_applications": updated_ids,
        }
    except Exception as exc:
        return {"error": str(exc)}


# Describe all 5 tools with clear contracts for Gemini
get_candidate_declaration = types.FunctionDeclaration(
    name="get_candidate",
    description=(
        "Reads a candidate's profile from hr_candidates.csv and their applications from applications.csv. "
        "USE WHEN: the user asks about a candidate's name, skills, experience, or application status by candidate ID. "
        "DO NOT USE WHEN: checking general job openings (use check_vacancy) or changing any data (use update_skill or withdraw_application). "
        "RETURNS: a dictionary with candidate_id, name, skills, years, and applications list, or an error dictionary."
    ),
    parameters_json_schema={
        "type": "object",
        "properties": {
            "candidate_id": {
                "type": "string",
                "description": "The candidate ID formatted like 'C-001'.",
            },
        },
        "required": ["candidate_id"],
    },
)

check_vacancy_declaration = types.FunctionDeclaration(
    name="check_vacancy",
    description=(
        "Reads hr_vacancies.csv to check whether a job role is open or closed and its closing info. "
        "USE WHEN: the user asks if a job position is open, closed, or when it closes. "
        "DO NOT USE WHEN: looking up a specific candidate or application (use get_candidate) or modifying any records. "
        "RETURNS: a dictionary with role, status, and closes, or an error dictionary."
    ),
    parameters_json_schema={
        "type": "object",
        "properties": {
            "role": {
                "type": "string",
                "description": "The job role title, such as 'React developer', 'Data analyst', 'HR officer', or 'CEO'.",
            },
        },
        "required": ["role"],
    },
)

update_skill_declaration = types.FunctionDeclaration(
    name="update_skill",
    description=(
        "Updates a candidate's row in applications.csv with a new skill and current timestamp (and syncs hr_candidates.csv). "
        "USE WHEN: the user explicitly asks to add or update a skill for a candidate. "
        "DO NOT USE WHEN: only reading candidate skills (use get_candidate) or withdrawing an application (use withdraw_application). "
        "RETURNS: a confirmation dictionary with status, candidate_id, new_skill, time, and updated_applications, or an error dictionary."
    ),
    parameters_json_schema={
        "type": "object",
        "properties": {
            "candidate_id": {
                "type": "string",
                "description": "The candidate ID formatted like 'C-001'.",
            },
            "new_skill": {
                "type": "string",
                "description": "The new skill name to add, such as 'Docker' or 'GraphQL'.",
            },
        },
        "required": ["candidate_id", "new_skill"],
    },
)

withdraw_application_declaration = types.FunctionDeclaration(
    name="withdraw_application",
    description=(
        "Asks a human staff member in the terminal to approve withdrawing a candidate's application, then updates applications.csv and logs to withdrawals.csv only if approved. "
        "USE WHEN: the user explicitly asks to withdraw a candidate's application. "
        "DO NOT USE WHEN: only checking application status (use get_candidate), updating skills (use update_skill), or without an explicit withdrawal request. "
        "RETURNS: {'status': 'withdrawn'} if approved, {'status': 'banned by staff'} if denied or unanswered, or an error dictionary."
    ),
    parameters_json_schema={
        "type": "object",
        "properties": {
            "candidate_id": {
                "type": "string",
                "description": "The candidate ID whose application is being withdrawn, such as 'C-001'.",
            },
            "reason": {
                "type": "string",
                "description": "Short reason for the withdrawal, such as 'Accepted another offer' or 'User requested withdrawal'.",
            },
        },
        "required": ["candidate_id", "reason"],
    },
)

reschedule_interview_declaration = types.FunctionDeclaration(
    name="reschedule_interview",
    description=(
        "Reschedules a candidate's interview date and time in applications.csv without double-booking an occupied slot. "
        "USE WHEN: the user explicitly asks to reschedule or set an interview date and time for a candidate. "
        "DO NOT USE WHEN: only checking application status (use get_candidate) or withdrawing an application (use withdraw_application). "
        "RETURNS: a dictionary with status, candidate_id, interview_date, interview_time, new_interview_datetime, and updated_applications, or an error dictionary."
    ),
    parameters_json_schema={
        "type": "object",
        "properties": {
            "candidate_id": {
                "type": "string",
                "description": "The candidate number/ID formatted like 'C-003' or 'CAND-011'.",
            },
            "interview_date": {
                "type": "string",
                "description": "The new interview date in YYYY-MM-DD format, such as '2026-12-10'.",
            },
            "interview_time": {
                "type": "string",
                "description": "The new interview time, such as '14:30' or '2:30 PM'.",
            },
        },
        "required": ["candidate_id", "interview_date", "interview_time"],
    },
)

hr_tools = types.Tool(
    function_declarations=[
        get_candidate_declaration,
        check_vacancy_declaration,
        update_skill_declaration,
        withdraw_application_declaration,
        reschedule_interview_declaration,
    ]
)


# Map tool names to the real Python functions
TOOLS = {
    "get_candidate": get_candidate,
    "check_vacancy": check_vacancy,
    "update_skill": update_skill,
    "withdraw_application": withdraw_application,
    "reschedule_interview": reschedule_interview,
}


if __name__ == "__main__":
    # Read the customer's question from the command line
    if len(sys.argv) < 2:
        print('Usage: uv run agent.py "<customer message>"')
        sys.exit(1)

    customer_message = " ".join(sys.argv[1:])

    # Load GEMINI_API_KEY from the .env file without printing it
    load_dotenv()
    client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

    # Start the conversation history with the customer's message
    conversation = [
        types.Content(
            role="user",
            parts=[types.Part.from_text(text=customer_message)],
        )
    ]

    max_turns = 5
    total_tokens = 0
    final_reply = None
    turns_taken = 0

    # Run the agent loop manually for up to 5 turns
    for turn in range(1, max_turns + 1):
        turns_taken = turn

        # 1. Send the conversation and tool descriptions to Gemini
        response = client.models.generate_content(
            model="gemini-3.1-flash-lite",
            contents=conversation,
            config=types.GenerateContentConfig(tools=[hr_tools]),
        )

        # Track tokens used in this turn
        usage = response.usage_metadata
        sent_tokens = (usage.prompt_token_count or 0) if usage else 0
        turn_total = (usage.total_token_count or 0) if usage else 0
        total_tokens += turn_total

        print(f"TURN {turn}  (sent {sent_tokens} tokens)")

        # 4. Stop when Gemini answers in plain text instead of asking for a tool
        if not response.function_calls:
            final_reply = response.text or ""
            print("  Gemini answers in plain text.")
            break

        # Keep Gemini's tool request in the conversation history
        conversation.append(response.candidates[0].content)

        # 2. Run each requested Python function and collect its result
        tool_parts = []
        for call in response.function_calls:
            args = dict(call.args) if call.args else {}
            args_text = ", ".join(f"{k}={json.dumps(v)}" for k, v in args.items())
            print(f"  Gemini asks: {call.name}({args_text})")

            if call.name in TOOLS:
                try:
                    result = TOOLS[call.name](**args)
                except Exception as exc:
                    result = {"error": str(exc)}
            else:
                result = {"error": f"Unknown tool: {call.name}"}

            print(f"  Tool returns: {result}")
            tool_parts.append(
                types.Part.from_function_response(name=call.name, response=result)
            )

        # 3. Add all tool results back into the conversation for the next turn
        conversation.append(types.Content(role="tool", parts=tool_parts))

    print()
    if final_reply is not None:
        print(f"Final reply: {final_reply}")
    else:
        print(f"Stopped after {max_turns} turns without a final plain-text reply.")
    print(f"Turns: {turns_taken}")
    print(f"Total tokens: {total_tokens}")
