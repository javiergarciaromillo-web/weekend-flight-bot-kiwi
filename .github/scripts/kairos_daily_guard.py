"""KAIROS workflow guard: track SMTP acceptance and web publication separately."""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

AMS = ZoneInfo("Europe/Amsterdam")
ACTIVE = {"in_progress", "waiting", "pending", "queued", "requested"}
UNSTARTED = ACTIVE - {"in_progress"}


def when(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(AMS)


def inspect(runs, fetch_jobs, own, current_attempt, today, phase="smtp"):
    step_name = {"collect": "Collect fares and prepare report", "smtp": "Run bot", "web": "Publish current report to Puente"}[phase]
    verdict = "run"
    found_previous = current_attempt == 1
    for run in runs:
        rid, latest = run["id"], run["run_attempt"]
        # A terminal run last updated before local midnight cannot have sent today.
        if rid != own and run["status"] == "completed" and run.get("updated_at"):
            if when(run["updated_at"]).date() < today:
                continue
        if rid == own:
            found_previous = latest == current_attempt
            if not found_previous:
                continue
            latest = current_attempt - 1
        for attempt in range(1, latest + 1):
            # Future queued runs cannot have sent in their current attempt, but
            # their earlier attempts still matter. Do not deadlock on pending.
            if rid != own and attempt == latest and run["status"] in UNSTARTED:
                continue
            jobs = fetch_jobs(rid, attempt)
            if not jobs:
                # Cancelled plus no jobs is not proof of no send for a same-day
                # run. API jobs can lag; keep checking other matching attempts.
                verdict = "retry"
                continue
            bot = [job for job in jobs if job["name"] == "run-bot"]
            if not bot:
                # A guard that completed successfully without publishing the
                # corresponding skipped/scheduled job may still be propagating.
                if not any(j["name"] == "daily-guard" and j.get("conclusion") in
                           {"failure", "cancelled", "timed_out"} for j in jobs):
                    verdict = "retry"
                continue
            for job in bot:
                step = next((s for s in (job.get("steps") or [])
                             if s["name"] == step_name), None)
                if job.get("conclusion") == "skipped" or (step and step.get("conclusion") == "skipped"):
                    continue
                if step and step.get("started_at"):
                    # src.main sets the report date at start. The step start
                    # approximates it; a midnight crossing is inherently ambiguous.
                    local_start = when(step["started_at"])
                    if (local_start.date() == today - timedelta(days=1)
                        and local_start.hour == 23 and local_start.minute == 59):
                        verdict = "retry"
                        continue
                    if local_start.date() != today:
                        continue
                    if phase == "collect" or step.get("conclusion") == "success":
                        return "skip"
                    # Never risk repeating an uncertain email send. A terminal
                    # web failure can be retried: publication replaces a dated
                    # snapshot and is independent of SMTP.
                    if phase == "smtp" or job.get("status") != "completed":
                        verdict = "retry"
                elif job.get("status") != "completed" or (not job.get("completed_at") or when(job["completed_at"]).date() >= today):
                    verdict = "retry"
    if not found_previous or not any(r["id"] == own for r in runs):
        return "retry"
    return verdict


def pages(path, key, *filters):
    data = json.loads(subprocess.check_output(
        ["gh", "api", "--method", "GET", "--paginate", "--slurp", path,
         "-F", "per_page=100", *filters], text=True, timeout=30
    ))
    if not data:
        raise ValueError(f"No API pages for {key}")
    return [entry for page in data for entry in page[key]]


def main():
    phase = os.environ.get("KAIROS_GUARD_PHASE", "smtp")
    if phase not in {"smtp", "web", "collect"}:
        raise ValueError(f"Unknown daily guard phase: {phase}")
    if phase == "smtp" and os.environ.get("FORCE_REPORT") == "true":
        verdict = "run"
    else:
        repo, branch = os.environ["REPO"], os.environ["BRANCH"]
        own, attempt = int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"])
        since = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        base = f"repos/{repo}/actions"
        def jobs(rid, n):
            return pages(f"{base}/runs/{rid}/attempts/{n}/jobs", "jobs")
        # Require the API to show this run before treating the listing as current.
        # Require two clean snapshots; bounded waits fail closed, not open.
        clean = 0
        for i in range(5):
            today = datetime.now(AMS).date()
            try:
                runs = pages(f"{base}/workflows/daily_report.yml/runs", "workflow_runs",
                             "-f", f"branch={branch}", "-f", f"created=>={since}")
                verdict = inspect(runs, jobs, own, attempt, today, phase)
            except (subprocess.SubprocessError, ValueError, KeyError, TypeError) as error:
                print(f"GitHub report status indeterminate: {type(error).__name__}", file=sys.stderr)
                verdict = "retry"
            clean = clean + 1 if verdict == "run" else 0
            if verdict == "skip" or clean >= 2:
                break
            if i < 4:
                time.sleep(10)
        else:
            raise SystemExit("Daily report state indeterminate; verify mailbox before recovery.")
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        print(f"run={'true' if verdict == 'run' else 'false'}", file=out)


if __name__ == "__main__":
    main()
