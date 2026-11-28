"""Compare two .apkg files (or two directories of them) note by note, keyed by GUID.

Reports notes added, notes removed (a learner's note orphaned), and per-field changes,
so a rebuild can be checked against the released decks before anything ships.

Usage: python deck_diff.py OLD NEW [--fields] [--limit N]
         OLD/NEW: .apkg files, or directories (pairs files by name)
         --fields  list every changed field (default: counts per field + a few examples)
"""
import os, sys, zipfile, sqlite3, tempfile, collections

sys.stdout.reconfigure(encoding="utf-8")

def notes(apkg):
    """{guid: (model field names, fields, tags)} for every note in the package."""
    import json
    with tempfile.TemporaryDirectory() as d:
        zipfile.ZipFile(apkg).extract("collection.anki2", d)
        con = sqlite3.connect(os.path.join(d, "collection.anki2"))
        models = json.loads(con.execute("select models from col").fetchone()[0])
        rows = con.execute("select guid, mid, flds, tags from notes").fetchall()
        con.close()
    names = {int(k): [f["name"] for f in m["flds"]] for k, m in models.items()}
    return {g: (names[mid], f.split("\x1f"), t.split()) for g, mid, f, t in rows}

def diff(old_p, new_p, show_fields=False, limit=5):
    old, new = notes(old_p), notes(new_p)
    added = [g for g in new if g not in old]
    removed = [g for g in old if g not in new]
    changed = collections.defaultdict(list)
    tagged = []
    for g in old.keys() & new.keys():
        on, of, ot = old[g]; nn, nf, nt = new[g]
        for i, name in enumerate(nn):
            a = of[on.index(name)] if name in on else None
            if a != nf[i]:
                changed[name].append((g, a, nf[i], nf[0]))
        if set(ot) != set(nt):
            tagged.append((g, ot, nt))
    print(f"{os.path.basename(new_p)}: {len(old)} -> {len(new)} notes; "
          f"+{len(added)} new, -{len(removed)} orphaned, "
          f"{sum(1 for _ in set(x[0] for v in changed.values() for x in v))} changed")
    for g in removed[:limit]:
        print(f"  ORPHANED {g}: {old[g][1][:2]}")
    for g in added[:limit]:
        print(f"  new      {g}: {new[g][1][:2]}")
    for name, rows in sorted(changed.items()):
        print(f"  field {name}: {len(rows)} changed")
        for g, a, b, s in rows[: (len(rows) if show_fields else limit)]:
            print(f"     {g}  {a!r:.60}  ->  {b!r:.60}")
    if tagged:
        print(f"  tags changed on {len(tagged)} notes")
    return len(removed)

def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    show = "--fields" in sys.argv
    limit = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else 5
    a, b = args[:2]
    if os.path.isdir(a):
        orphans = 0
        for f in sorted(os.listdir(b)):
            if f.endswith(".apkg") and os.path.exists(os.path.join(a, f)):
                orphans += diff(os.path.join(a, f), os.path.join(b, f), show, limit)
        print(f"TOTAL orphaned notes: {orphans}")
    else:
        diff(a, b, show, limit)

if __name__ == "__main__":
    main()
