"""Publish and deliver the latest KAIROS report as independent workflow phases."""

from __future__ import annotations

import argparse
import json
import os
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

from src.emailer import send_email_html


REPORT_PATH = Path("data/report/report.json")
AMSTERDAM = ZoneInfo("Europe/Amsterdam")
USABLE_QUERY = frozenset({"ok", "filtered_empty"})


def today_in_amsterdam() -> date:
    return datetime.now(AMSTERDAM).date()


def email_window_open(at: datetime) -> bool:
    """Allow SMTP attempts from 13:00 up to, but not including, 17:00 local."""
    if at.utcoffset() is None:
        raise ValueError("Email window requires a timezone-aware time")
    return 13 <= at.astimezone(AMSTERDAM).hour < 17


def stage_email(path: Path, run_date: date, html: str) -> None:
    """Stage private HTML atomically in the caller's runner temp directory."""
    if not path.is_absolute() or path.resolve().is_relative_to(Path.cwd().resolve()):
        raise ValueError("Private email path must be absolute, outside checkout")
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            json.dump({"run_date": run_date.isoformat(), "html": html}, handle, ensure_ascii=False)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def load_current_report(path: Path, current_date: date) -> dict:
    report = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(report, dict) or report.get("schema_version") != 3:
        raise ValueError("Missing or incompatible report schema")
    if report.get("run_date") != current_date.isoformat():
        raise ValueError("Report is not today's Amsterdam cycle")
    for field in ("pairs", "flights", "decisions", "queries"):
        if not isinstance(report.get(field), list):
            raise ValueError(f"Invalid report field: {field}")
    if not all(isinstance(q, dict) and isinstance(q.get("status"), str)
               for q in report["queries"]):
        raise ValueError("Missing query diagnostics")
    return report


def publish_current(report: dict) -> bool:
    if not os.environ.get("PUENTE_SITE_TOKEN"):
        print("[INFO] Web publication not configured; no upload attempted.")
        return False
    # If the whole scheduled sample failed, let the web retain its previous
    # timestamped snapshot and visibly fail the publication step. Empty plans
    # are valid; a report with legitimately filtered results may also publish.
    if report["pairs"] and not any(q["status"] in USABLE_QUERY for q in report["queries"]):
        raise ValueError("No verified query results; previous web snapshot retained")
    from src.puente import publish_report

    publish_report(report)
    return True


def deliver_current(report: dict, private_path: Path) -> None:
    if not private_path.is_absolute() or private_path.resolve().is_relative_to(Path.cwd().resolve()):
        raise ValueError("Invalid private email path")
    payload = json.loads(private_path.read_text(encoding="utf-8"))
    if (not isinstance(payload, dict) or payload.get("run_date") != report["run_date"]
            or not isinstance(payload.get("html"), str) or not payload["html"].strip()):
        raise ValueError("Private email does not match the current report")
    send_email_html(
        subject=f"Weekend Flight Report {report['run_date']}",
        html_body=payload["html"],
    )
    print("[INFO] SMTP accepted report; mailbox delivery not verified.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("publish", "send", "window"))
    parser.add_argument("--require-publication", action="store_true")
    args = parser.parse_args()
    if args.phase == "window":
        print("run=true" if email_window_open(datetime.now(AMSTERDAM)) else "run=false")
        return
    if args.phase == "send" and not email_window_open(datetime.now(AMSTERDAM)):
        raise SystemExit("SMTP not attempted: outside the 13:00–17:00 Amsterdam window")
    report = load_current_report(REPORT_PATH, today_in_amsterdam())
    if args.phase == "publish":
        published = publish_current(report)
        if args.require_publication and not published:
            raise SystemExit("Required web publication did not take place")
    else:
        deliver_current(report, Path(os.environ["KAIROS_PRIVATE_EMAIL_PATH"]))


if __name__ == "__main__":
    main()
