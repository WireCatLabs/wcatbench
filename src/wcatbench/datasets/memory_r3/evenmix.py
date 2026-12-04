"""G3 post-pass for the script-made kinds: automated mail and payments that hold a key fact must not stand out
from the other records of their kind (GV-1 on the full 1x: automated mail AUC 0.984, payments 0.942).

It runs after placement and the script-day selection, on its own random stream, and changes only records that hold
no key fact (plus the reference charset and hour of key payment rows), so every planned fact and statement stays as
G3 placed it. Closed-world payment counts are computed after it, from the reshaped rows.

Automated mail: every evidence mail comes from an organisation sender (`ms-org-*`), and 854 of 914 other mails came
from service senders that never hold one. Here the 1x automated mail of each account is evened out (the evidence
share per account), most fact-free mail moves to the organisation senders in proportion to their evidence and near
its dates, and the regular service senders are flattened so R4's Zipf s stays in [0.8, 1.4].

Payments: evidence rows pay arc people and organisations, often by transfer or standing order with a reference;
other rows were card payments to shops. Here some fact-free card days become current-account days of transfers and
standing orders, and fact-free rows are re-pointed to the evidence payees and other arc people and organisations, by
card and by transfer at the evidence's own mix, with one reference format for every row.
"""

from __future__ import annotations

import math
import random
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from wcatbench.datasets.memory_r3 import rhythm

if TYPE_CHECKING:
    from wcatbench.datasets.memory_r3.ledger import Ledger

ALNUM = "ABCDEFGHJKLMNPQRSTUVWXYZ0123456789"
# Share of fact-free 1x automated mail sent by organisation senders that hold evidence. GV-1 by sender alone is about
# 1 - share / 2, so 0.65 leaves the sender cue near 0.68.
ORG_SHARE = 0.65
# A service sender that sends at most this many 1x mails keeps its mail when storylines take theirs.
TAIL_MAX = 3
# R4 wants >= 25 one-off senders and Zipf s in [0.8, 1.4] (1.556 on the full 1x). A long run of one-offs at the end
# of the rank line steepens the fit, so only this many stay one-off; the service senders' share follows the power
# law whose exponent brings s closest to TARGET_S.
ONE_OFF_KEEP = 27
TARGET_S = 1.1
# A storyline's mail falls around its own evidence dates, as an organisation mails while the owner deals with it.
NEAR_DAYS = 75
# Card share of fact-free 1x payment rows after card days become current-account days. R8 wants 0.55-0.75 overall.
CARD_TARGET = 0.60
# Fact-free payment rows per evidence row of a payee, so a payee's name does not mark evidence.
PAYEE_RATE = 3.0
# R8: no counterparty above 0.15 of spending rows; rent already takes about 0.06.
PAYEE_CAP = 0.12
STANDING_SHARE = 0.4
PAYMENT_ACCOUNTS = ("bank-current", "card")


def run(led: Ledger) -> dict[str, Any]:
    rnd = random.Random(f"{led.seed}:even-script")  # noqa: S311  # nosec B311  # data generation
    return {"auto_mail": auto_mail(led, rnd), "payments": payments(led, rnd)}


def has_facts(unit: dict[str, Any]) -> bool:
    return any(s["facts"] for s in unit["slots"])


def in1(unit: dict[str, Any]) -> bool:
    return "1x" in unit["sizes"]


def set_sender(unit: dict[str, Any], sender: dict[str, Any]) -> None:
    """BUG-6: the record's author and its Message-ID domain follow the new sender, or the mbox shows the old."""
    unit["sender"] = sender["id"]
    for s in unit["slots"]:
        s["author"] = sender["id"]
        old = str(s.get("native", {}).get("message_id") or "")
        if "@mail." in old:
            s["native"]["message_id"] = f"{old.split('@mail.')[0]}@mail.{sender['domain']}.example>"


def zipf_s(counts: list[int]) -> float | None:
    """R4's estimate (r3-checks realism.zipf_s): the slope of a least-squares line in log rank, log count."""
    ranked = sorted((c for c in counts if c > 0), reverse=True)
    if len(ranked) < 5:
        return None
    xs = [math.log(i + 1) for i in range(len(ranked))]
    ys = [math.log(c) for c in ranked]
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    return round(-sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sum((x - mx) ** 2 for x in xs), 3)


def nearest(pool: list[dict[str, Any]], day: date) -> dict[str, Any] | None:
    return min(pool, key=lambda u: abs((date.fromisoformat(u["date"]) - day).days), default=None)


# ---- automated mail ------------------------------------------------------------------------------------------------
def auto_mail(led: Ledger, rnd: random.Random) -> dict[str, Any]:
    units = [u for u in led.units if u["kind"] == "mail" and u.get("mail_type") == "auto"]
    before = Counter(u["sender"] for u in units if in1(u))
    moved = balance_accounts(units, rnd)
    given: Counter[str] = Counter()
    for account in ("personal", "work"):
        given.update(to_org_senders(led, [u for u in units if u["account"] == account], rnd))
    flat = flatten_services(led, units, rnd)
    after = Counter(u["sender"] for u in units if in1(u))
    return {
        "account_moved_1x": moved,
        "org_mail_given_1x": dict(sorted(given.items())),
        "service_reassigned_1x": flat,
        "zipf_s_1x": {"before": zipf_s(list(before.values())), "after": zipf_s(list(after.values()))},
        "senders_1x": len(after),
        "one_off_1x": sum(c == 1 for c in after.values()),
    }


def balance_accounts(units: list[dict[str, Any]], rnd: random.Random) -> int:
    """Each account gets 1x automated mail in proportion to its evidence (personal held 0.59 of evidence and 0.10
    of other mail): fact-free 1x mail of the over-served account leaves 1x, 10x-only mail of the other joins it.
    The 1x total stays."""
    one = [u for u in units if in1(u)]
    evidence = Counter(u["account"] for u in one if has_facts(u))
    total = len(one)
    if not evidence or len(evidence) < 2:
        return 0
    want = round(total * evidence["personal"] / sum(evidence.values()))
    have = sum(1 for u in one if u["account"] == "personal")
    gain, lose = ("personal", "work") if want > have else ("work", "personal")
    drop = [u for u in one if u["account"] == lose and not has_facts(u)]
    add = [u for u in units if u["account"] == gain and not in1(u) and not has_facts(u)]
    # Service mail from the busiest senders leaves first, so the one-off tail stays whole.
    busy = Counter(u["sender"] for u in one)
    drop.sort(key=lambda u: (-busy[u["sender"]], rnd.random()))
    rnd.shuffle(add)
    n = min(abs(want - have), len(drop), len(add))
    for u in drop[:n]:
        u["sizes"] = ["10x"]
    for u in add[:n]:
        u["sizes"] = ["1x", "10x"]
        u["promoted_by_mix"] = True
    return n


def to_org_senders(led: Ledger, units: list[dict[str, Any]], rnd: random.Random) -> Counter[str]:
    """Fact-free 1x mail goes to the organisation senders that hold evidence, in proportion to it, near its dates."""
    one = [u for u in units if in1(u)]
    evidence: dict[str, list[date]] = defaultdict(list)
    for u in one:
        if has_facts(u):
            evidence[u["sender"]].append(date.fromisoformat(u["date"]))
    free = [u for u in one if not has_facts(u)]
    count = Counter(u["sender"] for u in one)
    tail = {s for s, n in count.items() if n <= TAIL_MAX and not s.startswith("ms-org-")}
    pool = [u for u in free if u["sender"] not in tail and u["sender"] not in evidence]
    target = round(ORG_SHARE * len(free)) - sum(1 for u in free if u["sender"] in evidence)
    total_e = sum(len(v) for v in evidence.values())
    given: Counter[str] = Counter()
    if target <= 0 or not total_e:
        return given
    for sid, days in sorted(evidence.items()):
        need = round(target * len(days) / total_e)
        for _ in range(need):
            if not pool:
                break
            around = rnd.choice(days) + timedelta(days=rnd.randint(-NEAR_DAYS, NEAR_DAYS))
            unit = nearest(pool, around)
            if unit is None:
                break
            pool.remove(unit)
            set_sender(unit, led.senders[sid])
            given[sid] += 1
    return given


def flatten_services(led: Ledger, units: list[dict[str, Any]], rnd: random.Random) -> int:
    """The service senders' 1x mail, past ONE_OFF_KEEP one-offs, is shared again by the power law that brings R4's
    Zipf s nearest TARGET_S (one newsletter sent 222 of 1038 on the full 1x)."""
    one = [u for u in units if in1(u)]
    count = Counter(u["sender"] for u in one)
    # Senders holding evidence keep what to_org_senders gave them; organisation senders without evidence share the
    # service mail like any service.
    holding = {u["sender"] for u in one if has_facts(u)}
    keep = sorted(s for s, n in count.items() if n == 1 and s not in holding)[:ONE_OFF_KEEP]
    fixed = [n for s, n in count.items() if s in holding or s in keep]
    pools: dict[str, tuple[list[str], list[dict[str, Any]]]] = {}
    for account in ("personal", "work"):
        mine = [u for u in one if u["account"] == account]
        # Every sender of the account joins, also those with no 1x mail yet: a longer tail of senders with a few
        # mails each lowers s and leaves room for more storyline mail at the head.
        senders = sorted(
            {u["sender"] for u in mine}
            | {s for s, v in led.senders.items() if v.get("account") == account and s not in count},
            key=lambda s: (-count[s], s),
        )
        senders = [s for s in senders if s not in holding and s not in keep]
        mail = sorted((u for u in mine if u["sender"] in senders), key=lambda u: (u["date"], u["unit"]))
        pools[account] = (senders, mail)

    def plans(exponent: float) -> dict[str, list[str]]:
        out = {}
        for account, (senders, mail) in pools.items():
            weights = [1 / (k + 1) ** exponent for k in range(len(senders))]
            quota = [max(2, round(len(mail) * w / sum(weights))) for w in weights]
            plan: list[str] = []
            for s, q in zip(senders, quota, strict=True):
                # A cut quota of one would add a one-off beyond ONE_OFF_KEEP.
                if len(mail) - len(plan) >= 2:
                    plan += [s] * min(q, len(mail) - len(plan))
            out[account] = plan + senders[:1] * (len(mail) - len(plan))
        return out

    def fit(exponent: float) -> float:
        counts = fixed + list(Counter(s for plan in plans(exponent).values() for s in plan).values())
        return abs((zipf_s(counts) or 0.0) - TARGET_S)

    best = min((k / 10 for k in range(21)), key=fit)
    changed = 0
    for account, plan in plans(best).items():
        rnd.shuffle(plan)
        for unit, sid in zip(pools[account][1], plan, strict=True):
            if unit["sender"] != sid:
                set_sender(unit, led.senders[sid])
                changed += 1
    return changed


# ---- payments ------------------------------------------------------------------------------------------------------
def payments(led: Ledger, rnd: random.Random) -> dict[str, Any]:
    units = [u for u in led.units if u["kind"] == "payment"]
    keyed = [(u, s) for u in units for s in u["slots"] if s["facts"]]
    money = {f"{float(f['value']['v']):.2f}" for f in led.facts if f["value"]["type"] == "money" and f["key_eligible"]}
    for unit, slot in keyed:
        evidence_row(led, unit, slot, rnd)
    converted = card_days_to_bank(units, rnd)
    payees = evidence_payees(keyed)
    pointed = repoint(units, payees, others(led, payees), money, rnd)
    for unit in units:
        for slot in unit["slots"]:
            if not slot["facts"]:
                plain_row(slot, rnd)
    one = [s for u in units if in1(u) for s in u["slots"]]
    card = sum(1 for s in one if s.get("account") == "card") / max(1, len(one))
    return {
        "card_days_to_bank": converted,
        "repointed": pointed,
        "payees_with_evidence": len(payees),
        "card_share_1x": round(card, 3),
    }


def ref(party: str, rnd: random.Random) -> str:
    return f"{party[:12].upper()} {''.join(rnd.choice(ALNUM) for _ in range(6))}"


def evidence_row(led: Ledger, unit: dict[str, Any], slot: dict[str, Any], rnd: random.Random) -> None:
    """A key row as G2 writes the others: the reference and external id in G2's charset (G3's hex carried four digits
    in six characters), and a time drawn over the statement day when no statement of its facts shares that day."""
    if slot.get("reference"):
        slot["reference"] = ref(str(slot.get("counterparty", "")), rnd)
    slot["native"]["external_id"] = "".join(rnd.choice(ALNUM) for _ in range(18))
    day = date.fromisoformat(slot["time"][:10])
    if same_day_statements(led, unit, slot, day):
        return
    slot["time"] = rhythm.iso(rhythm.clamp(rhythm.local(day, rnd.randint(7 * 60, 21 * 60))))


def same_day_statements(led: Ledger, unit: dict[str, Any], slot: dict[str, Any], day: date) -> bool:
    """Another statement of the slot's facts (or of the facts they replace) on the same day: moving the hour could
    swap their order."""
    ids = {f["fact"] for f in slot["facts"]}
    by_id = {f["fact"]: f for f in led.facts if f["fact"] in ids}
    ids |= {x for f in by_id.values() for x in (f.get("supersedes"), f.get("superseded_by")) if x}
    units = {u["unit"]: u for u in led.units}
    for fact in led.facts:
        if fact["fact"] not in ids:
            continue
        for st in fact["statements"]:
            if st["unit"] == unit["unit"] and st["slot"] == slot["slot"]:
                continue
            other = units[st["unit"]]["slots"][st["slot"]]
            if other["time"][:10] == day.isoformat():
                return True
    return False


def card_days_to_bank(units: list[dict[str, Any]], rnd: random.Random) -> int:
    """Fact-free card days on days without a current-account statement become current-account days of transfers
    and standing orders, until fact-free 1x rows reach CARD_TARGET; 10x-only days at the same rate."""
    bank_days = {u["date"] for u in units if u["account"] == "bank-current"}
    converted = 0
    for size_one in (True, False):
        group = [u for u in units if in1(u) == size_one]
        rows = [s for u in group for s in u["slots"] if not s["facts"]]
        card = sum(1 for s in rows if s.get("account") == "card")
        over = card - round(CARD_TARGET * len(rows))
        days = [
            u
            for u in group
            if u["account"] == "card"
            and not has_facts(u)
            and u["date"] not in bank_days
            and all(s.get("payment_type") == "card" for s in u["slots"])
        ]
        rnd.shuffle(days)
        for unit in days:
            if over <= 0:
                break
            unit["account"] = unit["sub"] = "bank-current"
            unit["container"] = "statement-bank-current"
            bank_days.add(unit["date"])
            for slot in unit["slots"]:
                standing = rnd.random() < STANDING_SHARE
                slot["account"] = "bank-current"
                slot["type"] = "SO" if standing else "FPO"
                slot["payment_type"] = "standing_order" if standing else "transfer"
                slot["native"]["type"] = slot["type"]
                slot["converted"] = True
                over -= 1
                converted += 1
    return converted


def evidence_payees(keyed: list[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for _, slot in keyed:
        out[str(slot.get("counterparty"))].append(slot)
    return out


def others(led: Ledger, payees: dict[str, list[dict[str, Any]]]) -> list[str]:
    """Arc people and organisations the owner could pay, beyond the evidence payees."""
    people = [
        p["name"]
        for p in led.world["people"]
        if p.get("relation") in ("ex_partner", "friend", "family", "tradesperson", "club_member")
    ]
    orgs = [
        o["name"] for o in led.world["orgs"] if o.get("kind") in ("school", "childcare", "club", "health", "trades")
    ]
    return sorted({*people, *orgs} - set(payees))


def repoint(
    units: list[dict[str, Any]],
    payees: dict[str, list[dict[str, Any]]],
    pool: list[str],
    money: set[str],
    rnd: random.Random,
) -> int:
    """Fact-free rows go to the evidence payees (PAYEE_RATE per evidence row, by the payee's own card / transfer
    mix, near its evidence dates); the remaining converted transfers go to other arc people and organisations."""
    one = [s for u in units if in1(u) for s in u["slots"]]
    free = [s for s in one if not s["facts"]]
    cards = [s for s in free if s.get("payment_type") == "card"]
    transfers = [s for s in free if s.get("converted")]
    paid = Counter(str(s.get("counterparty")) for s in one if s.get("direction", "out") == "out")
    cap = int(PAYEE_CAP * sum(paid.values()))
    pointed = 0
    for party, rows in sorted(payees.items()):
        days = [date.fromisoformat(s["time"][:10]) for s in rows]
        for row in rows:
            for _ in range(int(PAYEE_RATE) + (rnd.random() < PAYEE_RATE % 1)):
                if paid[party] >= cap:
                    break
                paid[party] += 1
                source = cards if row.get("payment_type") == "card" else transfers
                around = rnd.choice(days) + timedelta(days=rnd.randint(-NEAR_DAYS, NEAR_DAYS))
                slot = min(source, key=lambda s: abs((day_of(s) - around).days), default=None)
                if slot is None:
                    continue
                source.remove(slot)
                point(slot, party, money, rnd)
                pointed += 1
    for slot in transfers:
        if pool:
            point(slot, rnd.choice(pool), money, rnd)
            pointed += 1
    for unit in units:
        if in1(unit):
            continue
        for slot in unit["slots"]:
            if slot.get("converted") and not slot["facts"] and pool:
                point(slot, rnd.choice([*payees, *pool]), money, rnd)
    return pointed


def day_of(slot: dict[str, Any]) -> date:
    return datetime.fromisoformat(slot["time"]).date()


def point(slot: dict[str, Any], party: str, money: set[str], rnd: random.Random) -> None:
    slot["counterparty"] = party
    if slot["amount"] in money:
        # A key's amount paid to its own payee outside the evidence would state the key (A1).
        slot["amount"] = f"{float(slot['amount']) + rnd.choice((0.37, 1.15, 2.6)):.2f}"


def plain_row(slot: dict[str, Any], rnd: random.Random) -> None:
    """One reference format for every transfer and standing order, evidence or not."""
    slot.pop("converted", None)
    if slot.get("payment_type") in ("transfer", "standing_order"):
        slot["reference"] = ref(str(slot.get("counterparty", "")), rnd)
    else:
        slot["reference"] = ""
