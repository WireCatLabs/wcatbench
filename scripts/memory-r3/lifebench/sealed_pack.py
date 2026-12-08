"""Pack the sealed collision flags for the checks role: each flagged held-out or unanswerable question (text, key
answers, answerable) with the text of its flagged LifeBench records, into <root>/sealed-checks/read-pack.json (mode
600). Prints counts only.

  python3 -I sealed_pack.py <v3-rw> <v3-lb10 data root>
"""

import json
import pathlib
import sys

v3, root = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
flags = json.loads((root / "sealed-checks" / "collide-sealed.json").read_text())
sets = {
    "heldout-1": "sealed/heldout-1/keys-latest.json",
    "heldout-2": "sealed/heldout-2/keys-latest.json",
    "heldout-3": "sealed/heldout-3/keys-latest.json",
    "unans-1": "sealed/unans-1/keys.json",
}
keys = {f"{name}:{q['id']}": q for name, rel in sets.items() for q in json.loads((v3 / rel).read_text())}
lb = {}
for line in (root / "lifebench" / "records.jsonl").read_text().splitlines():
    r = json.loads(line)
    lb[r["id"]] = r
pack = []
for qid, ids in flags.items():
    q = keys[qid]
    pack.append(
        {
            "question": qid,
            "text": q.get("text"),
            "answerable": q.get("answerable"),
            "key": {k: q.get(k) for k in ("answers", "value_forms", "required", "v3_type") if q.get(k) is not None},
            "flagged": [
                {
                    "lb_id": i,
                    "kind": lb[i]["kind"],
                    "date": lb[i]["timestamp"][:10],
                    "source": lb[i]["source"],
                    "author": lb[i]["author"],
                    "text": lb[i]["text"][:3000],
                }
                for i in ids
            ],
        }
    )
path = root / "sealed-checks" / "read-pack.json"
path.write_text(json.dumps(pack, ensure_ascii=False, indent=1) + "\n")
path.chmod(0o600)
print(json.dumps({"questions": len(pack), "records": sum(len(p["flagged"]) for p in pack), "file": str(path)}))
