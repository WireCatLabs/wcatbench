"""Bank and card statements, one file per account and day unit: a UK bank's CSV (Date, Type, Description, Paid out,
Paid in, Balance) for the ceiling, and the same rows in WireCat's `transaction` template for
`wcat records import --type transaction`. The account itself is a `wallet` record imported first.

DEV-B: wcat files money as proposals awaiting the owner's review. The balance column runs over the rows of this size
only, so it differs between 1x and 10x; it is not an id and N6 does not compare it.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Any

from wcatbench.datasets.memory_r3.export.calls import table
from wcatbench.datasets.memory_r3.export.common import Entry, Inputs, local, meta, native, rel, write_text

RAW = ["Date", "Type", "Description", "Paid out", "Paid in", "Balance"]
TEMPLATE = [
    "external_id",
    "direction",
    "amount",
    "currency",
    "date",
    "description",
    "counterparty_name",
    "reference",
    "wallet",
]
WALLETS = {
    "bank-current": ("Current Account", "bank", "4471", Decimal("2450.00")),
    "card": ("Credit Card", "card", "9038", Decimal("0.00")),
}


def build(inputs: Inputs) -> list[Entry]:
    entries: list[Entry] = []
    by_account: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in inputs.of("payment"):
        by_account[str(record.get("sub") or "bank-current")].append(record)
    if not by_account:
        return []
    wallets = [["external_id", "name", "kind", "currency", "institution", "number_hint"]]
    for sub in sorted(by_account):
        name, kind, hint, _ = WALLETS.get(sub, (sub.title(), "bank", "0000", Decimal(0)))
        bank = str((inputs.world.accounts.get(by_account[sub][0].get("account") or "") or {}).get("institution") or "")
        wallets.append([sub, name, kind, "GBP", bank, hint])
    first = min(r["timestamp"] for rs in by_account.values() for r in rs)
    setup = write_text(inputs.out / "setup" / "wallets.csv", table(wallets[0], wallets[1:]), first)
    entries.append(
        Entry(
            "setup",
            "bank",
            None,
            rel(inputs.out, setup),
            [],
            ["wcat", "records", "import", "{path}", "--type", "wallet", "--account", "import:bank"],
        )
    )
    for sub, records in sorted(by_account.items()):
        records.sort(key=lambda r: (r["timestamp"], str(native(r).get("external_id"))))
        balance = WALLETS.get(sub, ("", "", "", Decimal(0)))[3]
        days: dict[str, list[list[Any]]] = defaultdict(list)
        template: dict[str, list[list[Any]]] = defaultdict(list)
        ids: dict[str, list[str]] = defaultdict(list)
        for record in records:
            info, nat = meta(record), native(record)
            day = local(record["timestamp"]).strftime("%Y-%m-%d")
            amount = Decimal(str(info["amount"])).copy_abs()
            outgoing = str(info.get("direction") or "out") == "out"
            balance += -amount if outgoing else amount
            description = str(record.get("text") or info.get("counterparty") or "").replace("\n", " ")
            days[day].append(
                [
                    local(record["timestamp"]).strftime("%d/%m/%Y"),
                    nat.get("type") or ("DEB" if outgoing else "FPI"),
                    description,
                    f"{amount:.2f}" if outgoing else "",
                    "" if outgoing else f"{amount:.2f}",
                    f"{balance:.2f}",
                ]
            )
            template[day].append(
                [
                    nat["external_id"],
                    "out" if outgoing else "in",
                    f"{amount:.2f}",
                    info.get("currency") or "GBP",
                    day,
                    description,
                    info.get("counterparty") or "",
                    info.get("reference") or "",
                    sub,
                ]
            )
            ids[day].append(record["id"])
        account = str(records[0].get("account") or sub)
        for day in sorted(days):
            stamp = max(r["timestamp"] for r in records if r["id"] in ids[day])
            raw = write_text(
                inputs.out / "bank" / sub / "statements" / f"{sub}_{day}.csv", table(RAW, days[day]), stamp
            )
            path = write_text(
                inputs.out / "bank" / sub / "transactions" / f"{day}.csv", table(TEMPLATE, template[day]), stamp
            )
            entries += [
                Entry(
                    "payment",
                    account,
                    None,
                    rel(inputs.out, path),
                    ids[day],
                    ["wcat", "records", "import", "{path}", "--type", "transaction", "--account", "import:bank"],
                ),
                Entry("bank-statement", account, None, rel(inputs.out, raw), ids[day], None),
            ]
    return entries
