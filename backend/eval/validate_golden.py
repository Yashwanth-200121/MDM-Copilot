import re, sys, glob, os
from collections import Counter
import yaml

golden_path, truth_dir = sys.argv[1], sys.argv[2]
data = yaml.safe_load(open(golden_path, encoding="utf-8"))
items = data["items"]
errors = []

def collect_sections(secs, out):
    for s in secs or []:
        out.add(str(s["num"]))
        collect_sections(s.get("sections"), out)

def collect_tables(node, out):
    if isinstance(node, dict):
        if "table" in node and isinstance(node["table"], dict):
            out.add(str(node["table"].get("id")))
        for v in node.values():
            collect_tables(v, out)
    elif isinstance(node, list):
        for v in node:
            collect_tables(v, out)

docs = {}
for f in glob.glob(os.path.join(truth_dir, "*.yaml")):
    stem = os.path.splitext(os.path.basename(f))[0]
    d = yaml.safe_load(open(f, encoding="utf-8"))
    secs = set()
    collect_sections(d.get("sections"), secs)
    collect_sections(d.get("annexures"), secs)
    tabs = set()
    collect_tables(d, tabs)
    docs[stem] = (secs, tabs)

assert len(items) == 100, f"expected 100 items, got {len(items)}"
ids = [it["id"] for it in items]
if sorted(ids) != [f"G{i:03d}" for i in range(1, 101)]:
    errors.append(f"ids not exactly G001..G100: dupes={[k for k,v in Counter(ids).items() if v>1]}")

req = ["id", "role", "category", "difficulty", "question", "expected_answer", "must_include", "must_not_include", "sources"]
cats = {"lookup", "table", "numeric", "procedure", "multi_hop", "version", "negative", "out_of_scope"}
qs = Counter()
for it in items:
    iid = it.get("id")
    for k in req:
        if k not in it:
            errors.append(f"{iid}: missing {k}")
    if it["role"] not in {"requester", "approver", "mdm_team"}: errors.append(f"{iid}: bad role")
    if it["category"] not in cats: errors.append(f"{iid}: bad category")
    if it["difficulty"] not in {"easy", "medium", "hard"}: errors.append(f"{iid}: bad difficulty")
    qs[it["question"].strip().lower()] += 1
    if not (1 <= len(it["must_include"]) <= 4): errors.append(f"{iid}: must_include count {len(it['must_include'])}")
    for pat in it["must_include"]:
        try:
            if not re.search(pat, it["expected_answer"], re.I):
                errors.append(f"{iid}: must_include {pat!r} does not match its own expected_answer")
        except re.error as e:
            errors.append(f"{iid}: bad regex {pat!r}: {e}")
    for pat in it["must_not_include"]:
        try:
            if re.search(pat, it["expected_answer"], re.I):
                errors.append(f"{iid}: must_not_include {pat!r} matches its own expected_answer")
        except re.error as e:
            errors.append(f"{iid}: bad regex {pat!r}: {e}")
    if it["category"] == "version" and not it["must_not_include"]:
        errors.append(f"{iid}: version item without must_not_include")
    if it["category"] == "out_of_scope":
        if it["sources"]: errors.append(f"{iid}: oos with sources")
    elif not it["sources"]:
        errors.append(f"{iid}: no sources")
    for s in it["sources"]:
        doc = s["doc_id"]
        if doc not in docs:
            errors.append(f"{iid}: unknown doc {doc}"); continue
        secs, tabs = docs[doc]
        if str(s.get("section")) not in secs:
            errors.append(f"{iid}: {doc} has no section {s.get('section')}")
        if "table" in s and str(s["table"]) not in tabs:
            errors.append(f"{iid}: {doc} has no table {s['table']}")
for q, n in qs.items():
    if n > 1: errors.append(f"duplicate question: {q}")

print("categories:", dict(Counter(i["category"] for i in items)))
print("roles:", dict(Counter(i["role"] for i in items)))
print("difficulty:", dict(Counter(i["difficulty"] for i in items)))
per_doc = Counter()
for i in items:
    for d in {s["doc_id"] for s in i["sources"]}:
        per_doc[d] += 1
print("items per doc:", dict(sorted(per_doc.items())))
for d in docs:
    if per_doc[d] < 4: errors.append(f"doc {d} cited only {per_doc[d]} times")
if errors:
    print("ERRORS:"); [print(" ", e) for e in errors]; sys.exit(1)
print("OK")
