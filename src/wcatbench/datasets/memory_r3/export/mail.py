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
from wcatbench.datasets.memory_r3.export.common import (
    Entry,
    Inputs,
    World,
    at,
    file_safe,
    local,
    meta,
    native,
    rel,
    set_mtime,
)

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


PROMOTIONS = frozenset({"newsletter", "subscription"})


def sender_of(record: dict[str, Any], world: World, sub: str, owner_address: str) -> str:
    given = native(record).get("from_address")
    if given:
        return str(given)
    who = str(record.get("author_id") or meta(record).get("sender") or "")
    if not who or who in (world.owner.get("id"), world.owner.get("key")):
        return owner_address
    return world.address(who, sub)


def labels_of(record: dict[str, Any], world: World, outgoing: bool) -> list[str]:
    """Gmail's labels as Takeout lists them: Sent for the owner's mail, a category tab for automated mail."""
    given = meta(record).get("labels")
    if given:
        return [str(x) for x in given]
    if outgoing:
        return ["Sent", "Opened"]
    if meta(record).get("mail_type") == "auto":
        sender = world.senders.get(str(record.get("author_id") or meta(record).get("sender") or "")) or {}
        tab = "Category Promotions" if sender.get("category") in PROMOTIONS else "Category Updates"
        return ["Inbox", tab, "Opened"]
    return ["Inbox", "Important", "Opened"]


def attachments_of(record: dict[str, Any]) -> list[dict[str, Any]]:
    """The spec's attachment (format, file name) with the writer's title and text for it."""
    given = native(record).get("attachments")
    if given:
        return list(given)
    info = meta(record)
    spec = info.get("attachment")
    if not isinstance(spec, dict):
        return []
    fmt = str(spec.get("format") or "pdf")
    title = str(info.get("attachment_title") or "attachment").strip() or "attachment"
    name = spec.get("filename") or (f"{file_safe(title, 80)}.{fmt}" if fmt != "ics" else "invite.ics")
    return [{"filename": name, "format": fmt, "text": info.get("attachment_text") or title}]


def message(
    record: dict[str, Any], previous: dict[str, Any] | None, owner_address: str, world: World, sub: str
) -> EmailMessage:
    nat, info = native(record), meta(record)
    when = local(record["timestamp"])
    sender = sender_of(record, world, sub, owner_address)
    mail = EmailMessage(policy=POLICY)
    mail["X-GM-THRID"] = gmail_decimal(nat["thrid"])
    mail["X-Gmail-Labels"] = ",".join(labels_of(record, world, sender == owner_address))
    if sender != owner_address:
        mail["Delivered-To"] = owner_address
    mail["Message-ID"] = nat["message_id"]
    mail["Date"] = format_datetime(when)
    mail["From"] = formataddr((str(record.get("author") or ""), sender))
    to = [world.address(str(x), sub) for x in info.get("to") or []] or [owner_address]
    named = [x if x == owner_address or world.name(x) == x else formataddr((world.name(x), x)) for x in to]
    mail["To"] = ", ".join(named)
    if info.get("cc"):
        mail["Cc"] = ", ".join(world.address(str(x), sub) for x in info["cc"])
    mail["Subject"] = info.get("subject") or ""
    if nat.get("in_reply_to"):
        mail["In-Reply-To"] = nat["in_reply_to"]
        mail["References"] = " ".join(nat.get("references") or [nat["in_reply_to"]])
    body = str(record.get("text") or "")
    if previous is not None and info.get("mail_type") != "auto" and quotes(nat["message_id"]):
        then = local(previous["timestamp"])
        who = formataddr((str(previous.get("author") or ""), sender_of(previous, world, sub, owner_address)))
        quoted = "\n".join(f"> {line}" if line else ">" for line in str(previous.get("text") or "").splitlines())
        body += f"\n\nOn {then:%a, %-d %b %Y} at {then:%H:%M}, {who} wrote:\n{quoted}\n"
    mail.set_content(body)
    if info.get("mail_type") == "auto":
        mail.add_alternative(nat.get("html") or html_of(body, str(info.get("subject") or "")), subtype="html")
    for attachment in attachments_of(record):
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
    # One mbox per mailbox (sub): the file path is per sub, so records are grouped the same way.
    by_box: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in inputs.of("mail"):
        by_box[str(record.get("sub") or "work")].append(record)
    for sub, records in sorted(by_box.items()):
        records.sort(key=lambda r: (r["timestamp"], native(r)["gmail_id"]))
        account = str(records[0].get("account") or sub)
        info = inputs.world.accounts.get(account) or {}
        owner_address = str(info.get("address") or inputs.world.email(inputs.world.owner, sub))
        thread_last: dict[str, dict[str, Any]] = {}
        blocks = []
        for record in records:
            thrid = str(native(record)["thrid"])
            mail = message(record, thread_last.get(thrid), owner_address, inputs.world, sub)
            blocks.append(mbox_block(record, mail))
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
