"""memory-r3 native exports (design §3) on a hand-made fixture: the files parse as their real apps write them, ids
come from the spec and hold at 10x, mtimes are spec times, and (with the pinned CLIs installed) every file imports
offline with its records, text and times intact."""

from __future__ import annotations

import io
import json
import mailbox
import zipfile
from pathlib import Path

import pytest

from tests import memory_r3_fixture as fixture
from wcatbench.datasets.memory_r3 import ingest
from wcatbench.datasets.memory_r3.export import build
from wcatbench.datasets.memory_r3.export.common import Inputs, at
from wcatbench.datasets.memory_r3.runner import CLIS, TOOLS


@pytest.fixture(scope="module")
def data(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = fixture.write(tmp_path_factory.mktemp("r3"))
    build(root, "1x")
    build(root, "10x")
    return root


def imports(data: Path, size: str = "1x") -> list[dict[str, object]]:
    return json.loads((data / "native" / size / "imports.json").read_text())  # type: ignore[no-any-return]


def mails(path: Path) -> list[mailbox.mboxMessage]:
    box = mailbox.mbox(path, create=False)
    try:
        return list(box)
    finally:
        box.close()


def describe_export() -> None:
    def it_covers_every_record_with_a_runnable_command(data: Path) -> None:
        entries = imports(data)
        covered = {rid for e in entries if e["command"] for rid in e["records"]}  # type: ignore[attr-defined]
        assert covered == {r["id"] for r in fixture.records() + fixture.generator_shaped()[0]}
        assert all(e["command"][0] in CLIS for e in entries if e["command"])  # type: ignore[index]

    def it_writes_telegram_ids_and_replies_from_the_spec(data: Path) -> None:
        export = json.loads((data / "native/1x/telegram/DataExport/result.json").read_text())
        assert export["personal_information"]["user_id"] == 7041
        messages = {m["id"]: m for m in export["chats"]["list"][0]["messages"]}
        assert messages[312]["reply_to_message_id"] == 311
        assert messages[312]["edited_unixtime"]
        assert messages[313]["file_name"] == "route-map.pdf"
        assert messages[311]["text_entities"][1]["type"] == "link"

    def it_writes_takeout_mbox_with_gmail_headers_and_attachments(data: Path) -> None:
        path = data / "native/1x/mail/personal/Takeout/Mail/All mail Including Spam and Trash.mbox"
        message, forward = mails(path)
        assert message["X-GM-THRID"] == str(int("18f3c5e7a9b1d2f4", 16))
        assert "Category Updates" in message["X-Gmail-Labels"]
        parts = [p.get_content_type() for p in message.walk()]
        assert {"text/plain", "text/html", "application/pdf"} <= set(parts)
        work = mails(data / "native/1x/mail/work/Takeout/Mail/All mail Including Spam and Trash.mbox")
        assert work[1]["In-Reply-To"] == "<k3J9x2@mail.corvane.example>"
        assert work[1]["Cc"] == "ops-leads@corvane.example"
        assert forward["From"] == "Priya Nair <priya.n@mailbox.example>"
        assert forward["To"] == "hannah.doyle@mailbox.example"
        assert forward["Cc"] == "sam.reed@corvane.example"
        assert forward["X-Gmail-Labels"] == "Inbox,Important,Opened"
        assert [p.get_filename() for p in forward.walk() if p.get_filename()] == ["Summer timetable.pdf"]

    def it_never_writes_a_cue_time_zoom_refuses() -> None:
        from wcatbench.datasets.memory_r3.export.transcripts import clock

        assert clock(299.9996) == "00:05:00.000"

    def it_reads_the_details_the_spec_slot_holds(data: Path) -> None:
        family = (data / "native/1x/calendar/Family.ics").read_text()
        series = family.split("UID:k2m4p6r8t0v2x4z6b8d0f2h4j6@gcal.example")
        assert "DTEND;TZID=Europe/London:20260108T180000" in series[0]
        assert "RRULE:FREQ=WEEKLY;BYDAY=TH" in series[0]
        assert "EXDATE;TZID=Europe/London:20260212T171500" in series[0]
        assert "RRULE" not in series[1].split("END:VEVENT")[0]
        assert "mailto:priya.n@mailbox.example" in family
        house = sorted(p.name for p in (data / "native/1x/documents/local/Documents/House").iterdir())
        assert house == ["Kitchen quotes draft.docx", "Kitchen quotes v2.docx"]
        task = (data / "native/1x/tasks/OPS-1207.md").read_text()
        assert 'status: In Review\nassignee: "Sam Reed"' in task
        assert "Sam Reed, 01 Jun 2026 09:00:\nFix is in review." in task

    def it_writes_google_calendar_series_overrides_and_cancellations(data: Path) -> None:
        text = (data / "native/1x/calendar/Hannah Doyle.ics").read_text()
        assert "RRULE:FREQ=WEEKLY;BYDAY=TH" in text
        assert "EXDATE;TZID=Europe/London:20260402T093000" in text
        assert "RECURRENCE-ID;TZID=Europe/London:20260409T093000" in text
        assert "STATUS:CANCELLED" in text
        assert "DTSTART;VALUE=DATE:20260329" in (data / "native/1x/calendar/Family.ics").read_text()

    def it_writes_every_whatsapp_chat_as_one_iphone_would(data: Path) -> None:
        assert sorted(p.name for p in (data / "native/1x/whatsapp").iterdir()) == [
            "WhatsApp Chat - Priya.zip",
            "WhatsApp Chat - School parents.zip",
        ]
        chat = zipfile.ZipFile(data / "native/1x/whatsapp/WhatsApp Chat - Priya.zip").read("_chat.txt").decode()
        assert chat.splitlines()[1] == "[29/03/2026, 08:15:00] Priya: Kids are with their dad this weekend"
        archive = zipfile.ZipFile(data / "native/1x/whatsapp/WhatsApp Chat - School parents.zip")
        assert "[26/10/2025, 01:30:00] Priya: Swim lessons" in archive.read("_chat.txt").decode()

    def it_flags_an_android_export_beside_iphone_ones(data: Path) -> None:
        inputs = Inputs.load(data, "1x")
        android = inputs.out / "whatsapp" / "WhatsApp Chat with Sam.txt"
        android.write_text("29/03/2026, 08:15 - Sam: IMG-20260329-WA0007.jpg (file attached)\n")
        try:
            problems = ingest.t2(inputs)["problems"]
        finally:
            android.unlink()
        assert {"path": "whatsapp/WhatsApp Chat with Sam.txt", "id": ".txt", "where": "whatsapp.platform"} in problems

    def it_renders_documents_with_their_text_and_mtime(data: Path) -> None:
        from docx import Document

        path = data / "native/1x/documents/drive/Projects/Vendor migration plan.docx"
        text = "\n".join(p.text for p in Document(io.BytesIO(path.read_bytes())).paragraphs)
        assert "Wave one: billing queue" in text
        assert path.stat().st_mtime == at("2026-06-01T14:00:00+01:00").timestamp()
        chain = sorted(p.name for p in (data / "native/1x/documents/drive/Finance/Budgets").iterdir())
        assert chain[0] == "Budget FY26 FINAL (1).xlsx"

    def it_names_zoom_files_by_start_and_keeps_vault_and_tasks(data: Path) -> None:
        assert (data / "native/1x/meetings/zoom/2026-03-26_1400_Migration check-in.vtt").exists()
        assert (data / "native/1x/notes/Vault/.obsidian/daily-notes.json").exists()
        daily = (data / "native/1x/notes/Vault/Daily/2026-03-29.md").read_text()
        assert daily.startswith("---\ndate: 2026-03-29T21:00:00+01:00")
        assert "status: In Progress" in (data / "native/1x/tasks/OPS-142.md").read_text()

    def it_converts_calls_and_payments_to_wcat_templates(data: Path) -> None:
        calls = (data / "native/1x/calls/events/calls_2026-03-29.csv").read_text().splitlines()
        assert calls[0] == "external_id,kind,direction,phone,name,started_at,duration"
        assert ",missed," in calls[2]
        statement = (data / "native/1x/bank/bank-current/statements/bank-current_2026-03-30.csv").read_text()
        assert "30/03/2026,DD,BRIGHTWAVE ENERGY DD,32.40,,2417.60" in statement


def describe_review_2() -> None:
    def it_mints_an_automated_message_id_on_the_visible_senders_domain() -> None:
        from wcatbench.datasets.memory_r3.export.mail import own_message_id

        record = {
            "metadata": {
                "mail_type": "auto",
                "native": {"message_id": "<g7x0bs@mail.pebblemobile.example>"},
            }
        }
        assert own_message_id(record, "appointments@southgatephysio.example") == "<g7x0bs@mail.southgatephysio.example>"
        assert own_message_id(record, "news@pebblemobile.example") == "<g7x0bs@mail.pebblemobile.example>"

    def it_flags_an_automated_mail_with_another_senders_message_id(data: Path) -> None:
        inputs = Inputs.load(data, "1x")
        path = inputs.out / "mail/personal/Takeout/Mail/All mail Including Spam and Trash.mbox"
        original = path.read_text()
        path.write_text(original.replace("<inv-q7W2@mail.brightwave.example>", "<inv-q7W2@mail.corvane.example>"))
        try:
            problems = ingest.t2(inputs)["problems"]
        finally:
            path.write_text(original)
        assert [p["where"] for p in problems] == ["header.Message-ID"]

    def it_sets_office_properties_as_office_saves_them() -> None:
        from datetime import datetime

        from wcatbench.datasets.memory_r3.export import render

        first = datetime.fromisoformat("2026-06-01T11:33:00+01:00")
        this = datetime.fromisoformat("2026-06-09T16:05:00+01:00")
        data = render.render("docx", "# Plan\n\nOne two three four.", "Plan", "Hannah Doyle", this, first)
        archive = zipfile.ZipFile(io.BytesIO(data))
        core, app = archive.read("docProps/core.xml").decode(), archive.read("docProps/app.xml").decode()
        assert 'W3CDTF">2026-06-01T10:33:00Z</dcterms:created>' in core
        assert 'W3CDTF">2026-06-09T15:05:00Z</dcterms:modified>' in core
        assert "<cp:lastModifiedBy>Hannah Doyle</cp:lastModifiedBy>" in core
        assert "<Application>Microsoft Office Word</Application>" in app
        assert "<Words>5</Words>" in app
        assert {i.date_time for i in archive.infolist()} == {(1980, 1, 1, 0, 0, 0)}

    def it_never_repeats_a_sheet_name_in_any_case() -> None:
        from datetime import datetime

        from wcatbench.datasets.memory_r3.export import render

        markdown = "| a |\n|---|\n| 1 |\n\nNOTES\n\n| b |\n|---|\n| 2 |\n\nnotes\n\n| c |\n|---|\n| 3 |\n\nNotes"
        data = render.render(
            "xlsx", markdown, "Plan", "Hannah Doyle", datetime.fromisoformat("2026-06-01T11:33:00+01:00")
        )
        workbook = zipfile.ZipFile(io.BytesIO(data)).read("xl/workbook.xml").decode()
        assert workbook.count("<sheet ") == 4

    def it_names_iphone_media_as_the_iphone_export_does(data: Path) -> None:
        from datetime import datetime

        from wcatbench.datasets.memory_r3.export.whatsapp import iphone_media_name

        when = datetime(2023, 5, 14, 21, 7, 2)
        assert iphone_media_name({"type": "photo", "file_name": "IMG_6896.jpg"}, when, 12) == (
            "00000012-PHOTO-2023-05-14-21-07-02.jpg"
        )
        assert iphone_media_name({"type": "voice_message"}, when, 15) == "00000015-AUDIO-2023-05-14-21-07-02.opus"

    def it_dates_the_slack_zip_and_ics_stamps_from_the_export_not_the_clock(data: Path) -> None:
        zipped = next((data / "native/1x/slack").rglob("*.zip"))
        assert {i.date_time[:3] for i in zipfile.ZipFile(zipped).infolist()} == {(2026, 11, 30)}
        for ics in (data / "native/1x/calendar").glob("*.ics"):
            text = ics.read_text()
            for event in text.split("BEGIN:VEVENT")[1:]:
                fields = dict(line.split(":", 1) for line in event.splitlines() if ":" in line and ";" not in line[:8])
                start = next(line for line in event.splitlines() if line.startswith("DTSTART"))
                digits = start.rsplit(":", 1)[-1][:8]
                assert fields["CREATED"][:8] <= digits
                assert fields["DTSTAMP"].startswith("20261130T")


def slack_message(rid: str, author: str, uid: str, ts: str) -> dict[str, object]:
    native = {"ts": ts, "channel_id": "C1", "channel_name": "general", "channel_type": "channel", "user_id": uid}
    return {
        "id": rid,
        "author": author,
        "text": rid,
        "timestamp": "2025-01-10T08:00:00+00:00",
        "metadata": {"native": native},
    }


def describe_slack_sender_ids() -> None:
    def it_names_each_message_by_its_corpus_author() -> None:
        from wcatbench.datasets.memory_r3.export.slack import sender_ids, slack_export

        # The owner writes first under Louise's id, then Louise writes twice under it, Terrance once.
        records = [
            slack_message("r1", "Hannah Doyle", "U_LOU", "1.0"),
            slack_message("r2", "Louise Metcalfe", "U_LOU", "2.0"),
            slack_message("r3", "Louise Metcalfe", "U_LOU", "3.0"),
            slack_message("r4", "Terrance Bond", "U_LOU", "4.0"),
            slack_message("r5", "Terrance Bond", "U_TER", "5.0"),
        ]
        given = {r["id"]: r["metadata"]["native"]["user_id"] for r in records}  # type: ignore[index]
        uids = sender_ids(records, given, "Hannah Doyle", "U_OWN")
        assert uids == {"r1": "U_OWN", "r2": "U_LOU", "r3": "U_LOU", "r4": "U_TER", "r5": "U_TER"}
        people = [{"id": "U_LOU", "name": "Louise Metcalfe"}, {"id": "U_TER", "name": "Terrance Bond"}]
        seed = {"people": people, "members": {}}
        zipped = zipfile.ZipFile(io.BytesIO(slack_export(records, seed, "Hannah Doyle", "U_OWN", uids=uids)))
        names = {u["id"]: u["real_name"] for u in json.loads(zipped.read("users.json"))}
        day = json.loads(zipped.read("general/2025-01-10.json"))
        assert {m["text"]: names[m["user"]] for m in day} == {
            "r1": "Hannah Doyle",
            "r2": "Louise Metcalfe",
            "r3": "Louise Metcalfe",
            "r4": "Terrance Bond",
            "r5": "Terrance Bond",
        }


def describe_checks() -> None:
    def it_finds_no_generator_ids_in_native_files(data: Path) -> None:
        assert ingest.t2(Inputs.load(data, "1x"))["pass"]

    def it_keeps_1x_ids_and_file_names_at_10x(data: Path) -> None:
        assert ingest.n6(data)["pass"]
        house = sorted(p.name for p in (data / "native/10x/documents/local/Documents/House").iterdir())
        assert house == ["Kitchen quotes draft (1).docx", "Kitchen quotes draft.docx", "Kitchen quotes v2.docx"]

    def it_flags_a_record_id_in_a_file_name(data: Path, tmp_path: Path) -> None:
        inputs = Inputs.load(data, "1x")
        leaked = inputs.out / "documents" / "local" / "a1b2c3d4e5 notes.md"
        leaked.write_text("x")
        try:
            assert not ingest.t2(inputs)["pass"]
        finally:
            leaked.unlink()

    def it_flags_a_person_id_standing_in_for_a_slack_user(data: Path) -> None:
        inputs = Inputs.load(data, "1x")
        seed = inputs.out / "slack" / "work" / "seed.json"
        original = seed.read_text()
        seed.write_text(original.replace('"U07SR0002"', '"p-priya"', 1))
        try:
            problems = ingest.t2(inputs)["problems"]
        finally:
            seed.write_text(original)
        assert {"path": "slack/work/seed.json", "id": "p-priya", "where": "content"} in problems

    def it_flags_a_library_default_author_in_office_metadata(data: Path, tmp_path: Path) -> None:
        from pptx import Presentation

        inputs = Inputs.load(data, "1x")
        leaked = inputs.out / "documents" / "local" / "Deck.pptx"
        Presentation().save(str(leaked))
        try:
            problems = ingest.t2(inputs)["problems"]
        finally:
            leaked.unlink()
        assert {
            "path": "documents/local/Deck.pptx",
            "id": "Steve Canny",
            "where": "metadata.cp:lastModifiedBy",
        } in problems


@pytest.mark.slow
@pytest.mark.skipif(not (TOOLS / "node_modules/.bin/wcat-wirecat").exists(), reason="pinned WireCat CLIs not installed")
def test_every_native_file_imports_offline_with_its_records_text_and_times(data: Path) -> None:
    results = ingest.run_all(data, "1x")
    by_kind = results["I1"]["value"]["by_kind"]
    assert results["I1"]["pass"], results["I1"]["problems"]
    assert results["T1"]["pass"], results["T1"]["problems"]
    assert by_kind["calendar/work"]["expected_missing"] == (1 if TOOLS.name == "wcat-3.10.21" else 0)
    assert by_kind["document/drive"]["found"] == 7


def test_the_import_verdicts_pass_a_clean_store_and_name_each_kind_of_failure() -> None:
    ok = {"id": "m1", "kind": "message", "sub": "tg", "found": True, "time_ok": True, "words": 10, "words_found": 10}
    clean_log = [{"file": "a.json", "exit": 0, "failed": [], "warnings": [], "skipped": []}]
    assert ingest.i1([ok], clean_log, [{"ok": True}])["pass"]
    assert ingest.t1([ok])["pass"]

    tag_refusal = {"file": "notes.md", "exit": 1, "failed": [ingest.TAG_REVIEW], "warnings": [], "skipped": []}
    crash = {"file": "b.json", "exit": 2, "failed": ["x"], "warnings": [], "skipped": []}
    lost = {"id": "m2", "kind": "message", "sub": "tg", "found": False, "words": 4, "words_found": 0}
    dropped = {"id": "e1", "kind": "event", "sub": "work", "found": False, "expected": "calendar-all-day"}
    late = ok | {"id": "m3", "time_ok": False, "delta_s": 61}
    stub = ok | {"id": "m4", "stored_empty": True}
    lines = [ok, lost, dropped, late, stub]
    verdict = ingest.i1(lines, [*clean_log, tag_refusal, crash], [{"ok": False, "account": "tg"}])
    assert not verdict["pass"]
    assert tag_refusal["expected"] == "notes-tag-review"
    whys = [p.get("why") for p in verdict["problems"]]
    assert crash in verdict["problems"]
    assert "stored rows differ from records" in whys
    assert "not in store" in whys
    assert any(str(w).startswith("text ratio") for w in whys)
    kinds = verdict["value"]["by_kind"]
    assert kinds["event/work"] == {
        "records": 1,
        "found": 0,
        "expected_missing": 1,
        "time_ok": 0,
        "words": 0,
        "words_found": 0,
        "text_ratio": None,
    }
    times = ingest.t1(lines)
    assert not times["pass"]
    assert times["value"] == {"time_ok": 2, "stubs": 1}


def test_the_import_helpers_read_counts_domains_and_words() -> None:
    assert ingest.reported_count({"created": 3}) == 3
    assert ingest.reported_count({"messages": {"new": 5}}) == 5
    assert ingest.reported_count({"added": {"messages": 2}}) == 2
    assert ingest.reported_count({"messages": []}) is None
    assert ingest.on_domain("mail.kestrel.example", "kestrel.example")
    assert not ingest.on_domain("kestrelexample.com", "kestrel.example")
    assert ingest.domain_of("Jo Bloggs <Jo@Kestrel.Example>") == "kestrel.example"
    found, total = ingest.word_recall("the deposit was paid", "deposit paid today")
    assert total >= found >= 2
