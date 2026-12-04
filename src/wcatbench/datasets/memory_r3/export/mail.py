"""Gmail as Google Takeout writes it: one mbox per account (`Takeout/Mail/All mail Including Spam and Trash.mbox`),
each message opened by `From <gmail id>@xxx <date>` and carrying `X-GM-THRID` and `X-Gmail-Labels`.

Human mail is text/plain, and a reply quotes the message before it about half the time (fixed by its Message-ID).
Automated mail is multipart/alternative with an HTML part. Attachments (a PDF invoice, an `.ics` invite) are their own
parts; their text is not in the record's text, so whether wcat indexes it is a pilot question (PL-7).
"""

from __future__ import annotations

import hashlib
import html
from collections import defaultdict
from datetime import UTC
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime, formataddr
from typing import Any

from wcatbench.datasets.memory_r3.export import render
from wcatbench.datasets.memory_r3.export.common import Entry, Inputs, at, local, meta, native, rel, set_mtime

MBOX = "Takeout/Mail/All mail Including Spam and Trash.mbox"
POLICY = SMTP.clone(linesep="\n", max_line_length=998)


def gmail_decimal(value: str) -> str:
    """Takeout's `From ` line and X-GM-THRID hold Gmail's 64-bit ids in decimal; the spec holds them in hex."""
    text = str(value)
    return str(int(text, 16)) if any(c in "abcdef" for c in text.lower()) or len(text) == 16 else text


def quotes(message_id: str) -> bool:
    return hashlib.sha256(message_id.encode()).digest()[0] % 2 == 0


def html_of(text: str, subject: str) -> str:
    paragraphs = "".join(f"<p>{html.escape(p).replace(chr(10), '<br>')}</p>" for p in text.split("\n\n") if p.strip())
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8"><title>'
        f'{html.escape(subject)}</title></head><body style="font-family:Arial,sans-serif">'
        f'<table width="600" align="center"><tr><td>{paragraphs}</td></tr></table></body></html>'
    )


def ics_of(attachment: dict[str, Any], record: dict[str, Any]) -> str:
    text = str(attachment.get("text") or "")
    if text.lstrip().startswith("BEGIN:VCALENDAR"):
        return text
    when = local(record["timestamp"])
    return "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "PRODID:-//Google Inc//Google Calendar 70.9054//EN",
            "VERSION:2.0",
            "METHOD:REQUEST",
            "BEGIN:VEVENT",
            f"DTSTAMP:{when.astimezone(UTC).strftime('%Y%m%dT%H%M%SZ')}",
            f"UID:{hashlib.sha256(str(native(record).get('message_id')).encode()).hexdigest()[:26]}@google.com",
            f"SUMMARY:{meta(record).get('subject') or 'Invitation'}",
            "DESCRIPTION:" + text.replace("\\", "\\\\").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;"),
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )


def message(record: dict[str, Any], previous: dict[str, Any] | None, owner_address: str) -> EmailMessage:
    nat, info = native(record), meta(record)
    when = local(record["timestamp"])
    sender = nat.get("from_address") or owner_address
    mail = EmailMessage(policy=POLICY)
    mail["X-GM-THRID"] = gmail_decimal(nat["thrid"])
    mail["X-Gmail-Labels"] = ",".join(info.get("labels") or ["Inbox"])
    if sender != owner_address:
        mail["Delivered-To"] = owner_address
    mail["Message-ID"] = nat["message_id"]
    mail["Date"] = format_datetime(when)
    mail["From"] = formataddr((str(record.get("author") or ""), sender))
    mail["To"] = ", ".join(info.get("to") or [owner_address])
    if info.get("cc"):
        mail["Cc"] = ", ".join(info["cc"])
    mail["Subject"] = info.get("subject") or ""
    if nat.get("in_reply_to"):
        mail["In-Reply-To"] = nat["in_reply_to"]
        mail["References"] = " ".join(nat.get("references") or [nat["in_reply_to"]])
    body = str(record.get("text") or "")
    if previous is not None and info.get("mail_type") != "auto" and quotes(nat["message_id"]):
        then = local(previous["timestamp"])
        who = formataddr((str(previous.get("author") or ""), native(previous).get("from_address") or owner_address))
        quoted = "\n".join(f"> {line}" if line else ">" for line in str(previous.get("text") or "").splitlines())
        body += f"\n\nOn {then:%a, %-d %b %Y} at {then:%H:%M}, {who} wrote:\n{quoted}\n"
    mail.set_content(body)
    if info.get("mail_type") == "auto":
        mail.add_alternative(nat.get("html") or html_of(body, str(info.get("subject") or "")), subtype="html")
    for attachment in nat.get("attachments") or []:
        name = str(attachment.get("filename") or "attachment")
        if (attachment.get("format") or name.rsplit(".", 1)[-1]) == "ics":
            mail.add_attachment(ics_of(attachment, record).encode(), maintype="text", subtype="calendar", filename=name)
        else:
            data = render.pdf(str(attachment.get("text") or ""), name, str(record.get("author") or ""), when)
            mail.add_attachment(data, maintype="application", subtype="pdf", filename=name)
    return mail


def mbox_block(record: dict[str, Any], mail: EmailMessage) -> str:
    when = at(record["timestamp"]).astimezone(UTC)
    first = f"From {gmail_decimal(native(record)['gmail_id'])}@xxx {when:%a %b %d %H:%M:%S %z %Y}"
    text = mail.as_string()
    # mboxrd: a body line starting with "From " gets a ">" so the reader does not take it for a new message.
    lines = [(">" + line if line.lstrip(">").startswith("From ") else line) for line in text.split("\n")]
    return first + "\n" + "\n".join(lines).rstrip("\n") + "\n\n"


def build(inputs: Inputs) -> list[Entry]:
    entries: list[Entry] = []
    by_account: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in inputs.of("mail"):
        by_account[str(record.get("account") or record.get("sub"))].append(record)
    for account, records in sorted(by_account.items()):
        records.sort(key=lambda r: (r["timestamp"], native(r)["gmail_id"]))
        info = inputs.world.accounts.get(account) or {}
        sub = str(records[0].get("sub") or "work")
        owner_address = str(info.get("address") or inputs.world.email(inputs.world.owner, sub))
        thread_last: dict[str, dict[str, Any]] = {}
        blocks = []
        for record in records:
            thrid = str(native(record)["thrid"])
            blocks.append(mbox_block(record, message(record, thread_last.get(thrid), owner_address)))
            thread_last[thrid] = record
        path = inputs.out / "mail" / sub / MBOX
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(blocks), encoding="utf-8")
        set_mtime(path, records[-1]["timestamp"])
        profile = f"mail-{sub}"
        entries += [
            Entry(
                "setup", account, profile, None, [], ["mail", "{profile}", "config", "set", "address", owner_address]
            ),
            Entry(
                "setup",
                account,
                profile,
                None,
                [],
                ["mail", "{profile}", "config", "set", "imap_host", "imap.gmail.com"],
            ),
            Entry(
                "mail",
                account,
                profile,
                rel(inputs.out, path),
                [r["id"] for r in records],
                ["mail", "{profile}", "messages", "import", "{path}"],
                repeat_until={"complete": True, "remaining": 0},
                max_runs=1000,
            ),
        ]
    return entries
