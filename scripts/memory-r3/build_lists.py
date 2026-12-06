"""Build the PII lists for memory-r3 (DESIGN §8 PII-1, PII-3) from Wikidata (CC0) and a hand list.

Two steps, so the parser never runs where the download lands:

    uv run python scripts/memory-r3/build_lists.py download
    python -I scripts/memory-r3/build_lists.py parse

`download` writes each query's JSON reply into its own new folder under `RAW`; `parse` reads them and writes
`famous-people.json` and `brands.json` into `LISTS`. The queries ask QLever's Wikidata endpoint, because the
Wikidata Query Service times out on "every human with 30 or more sitelinks".
"""

from __future__ import annotations

import json
import sys
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

LISTS = Path("/home/leemour/.cache/wcat-bench2/data/v3-lists")
RAW = LISTS / "raw"
HAND = Path(__file__).resolve().parents[2] / "configs" / "rounds" / "memory-r3-brands-hand.json"
ENDPOINT = "https://qlever.dev/api/wikidata"
MIN_SITELINKS = 30
PREFIXES = (
    "PREFIX wd: <http://www.wikidata.org/entity/> PREFIX wdt: <http://www.wikidata.org/prop/direct/> "
    "PREFIX wikibase: <http://wikiba.se/ontology#> PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> "
)
# Business, brand, government agency, public body. "Organization" (65k items) is left out: universities, clubs and
# bands would flood the match without naming a brand.
ORG_CLASSES = ("Q4830453", "Q431289", "Q327333", "Q2659904")
# Towns and counties are public bodies in Wikidata ("London", "Kent"); a UK persona names places all the time.
PLACE_CLASSES = ("Q56061", "Q486972", "Q6256")
QUERIES = {
    "wikidata-humans": (
        "SELECT DISTINCT ?item ?label WHERE { ?item wdt:P31 wd:Q5 . ?item wikibase:sitelinks ?s . "
        f'FILTER(?s >= {MIN_SITELINKS}) ?item rdfs:label ?label . FILTER(LANG(?label) = "en") }}'
    ),
    "wikidata-orgs": (
        "SELECT DISTINCT ?item ?label WHERE { VALUES ?class { "
        + " ".join(f"wd:{c}" for c in ORG_CLASSES)
        + " } ?item wdt:P31/wdt:P279* ?class . ?item wikibase:sitelinks ?s . "
        f"FILTER(?s >= {MIN_SITELINKS}) "
        + " ".join(f"MINUS {{ ?item wdt:P31/wdt:P279* wd:{c} }}" for c in PLACE_CLASSES)
        + ' ?item rdfs:label ?label . FILTER(LANG(?label) = "en") }'
    ),
}


def download() -> None:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    for name, query in QUERIES.items():
        folder = RAW / f"{name}-{stamp}"
        folder.mkdir(parents=True)
        url = ENDPOINT + "?" + urllib.parse.urlencode({"query": PREFIXES + query})
        request = urllib.request.Request(  # noqa: S310  # fixed https endpoint
            url, headers={"Accept": "application/sparql-results+json", "User-Agent": "wcatbench-lists/0.1"}
        )
        with urllib.request.urlopen(request, timeout=300) as reply:  # noqa: S310  # nosec B310
            (folder / "reply.json").write_bytes(reply.read())
        (folder / "query.sparql").write_text(PREFIXES + query + "\n")
        print(f"{name}: {folder}")


def labels(path: Path) -> list[str]:
    rows = json.loads(path.read_text())["results"]["bindings"]
    return sorted({row["label"]["value"].strip() for row in rows if row.get("label")})


def newest(prefix: str) -> Path:
    found = sorted(RAW.glob(f"{prefix}-*/reply.json"))
    if not found:
        raise SystemExit(f"no download for {prefix}: run the download step first")
    return found[-1]


def parse() -> None:
    humans_file, orgs_file = newest("wikidata-humans"), newest("wikidata-orgs")
    # A full name is two or more words; a one-word label ("Madonna") would match ordinary text and is kept apart.
    people = [n for n in labels(humans_file) if len(n.split()) >= 2 and not any(c.isdigit() for c in n)]
    hand = json.loads(HAND.read_text())
    brands = sorted(({n for n in labels(orgs_file) if len(n) >= 3} | set(hand["brands"])) - set(hand["allowed"]))
    source = {"endpoint": ENDPOINT, "min_sitelinks": MIN_SITELINKS, "licence": "CC0 (Wikidata)"}
    (LISTS / "famous-people.json").write_text(
        json.dumps({"source": source | {"file": str(humans_file)}, "names": people}, ensure_ascii=False, indent=0)
    )
    (LISTS / "brands.json").write_text(
        json.dumps(
            {
                "source": source | {"file": str(orgs_file), "classes": ORG_CLASSES, "hand": str(HAND)},
                "names": brands,
                "common_word": sorted(set(hand["common_word"])),
            },
            ensure_ascii=False,
            indent=0,
        )
    )
    print(f"famous people {len(people)}, brands {len(brands)}, common-word brands {len(hand['common_word'])}")


if __name__ == "__main__":
    {"download": download, "parse": parse}[sys.argv[1]]()
