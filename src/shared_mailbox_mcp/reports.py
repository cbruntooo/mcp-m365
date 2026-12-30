"""Read-only report schema and spreadsheet-safe CSV output."""
import csv
import io
from .core import MailboxError, PERMISSIONS


def validate_review(value, mailbox, source):
    if (not isinstance(value, dict) or value.get("mailbox") != mailbox or value.get("source") != source
            or not isinstance(value.get("mailbox_id"), str) or not value["mailbox_id"]
            or not isinstance(value.get("entries"), list) or len(value["entries"]) > 10000):
        raise MailboxError("Invalid or oversized mailbox review; no complete report is available.")
    entries = []
    for row in value["entries"]:
        if (not isinstance(row, dict) or not isinstance(row.get("trustee"), str) or not row["trustee"]
                or len(row["trustee"]) > 512 or row.get("permission") not in PERMISSIONS
                or row.get("access_type") not in {"Allow", "Deny"}):
            raise MailboxError("Incomplete permission entry; no complete report is available.")
        entries.append({k: row[k] for k in ("trustee", "permission", "access_type")})
    return {"mailbox": mailbox, "mailbox_id": value["mailbox_id"], "source": source, "entries": entries}


def csv_report(report):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["mailbox", "trustee", "permission", "access_type", "checked_at", "scope"])
    def cell(value):
        value = str(value)
        return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")) else value
    for mailbox in report["mailboxes"]:
        rows = mailbox["entries"] or [{"trustee": "", "permission": "", "access_type": "No direct entries"}]
        for row in rows:
            writer.writerow([cell(mailbox["mailbox"]), cell(row["trustee"]), row["permission"],
                             row["access_type"], report["checked_at"], report["scope"]])
    return output.getvalue()
