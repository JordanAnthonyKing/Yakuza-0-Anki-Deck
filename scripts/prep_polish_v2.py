"""Batch the cards that need a fresh meaning (reconcile.py's needs_gloss) for the polish
subagents (standing prompt: scripts/polish_v2_prompt.txt).

A card needs one when its word changed (repoint), it is new, or it is a noise. Cards already
answered in data/polish_v2/ch{N}.json for their current word are skipped, so this is safe to
rerun after a rule change; parts/ are kept until combined.

Usage: python prep_polish_v2.py <ch> [<ch> ...]     batches -> data/work/polish_v2/
       python prep_polish_v2.py combine <ch> ...     parts -> data/polish_v2/ch{N}.json
"""
import os, sys, json, glob, re

sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "data")
WORK = os.path.join(DATA, "work", "polish_v2")
OUT = os.path.join(DATA, "polish_v2")
SIZE = 40

def load(p, default):
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else default

def prep(ch):
    cards = load(os.path.join(DATA, "final", f"cards_ch{ch}.json"), [])
    done = load(os.path.join(OUT, f"ch{ch}.json"), {})
    trans = {}
    for p in sorted(glob.glob(os.path.join(DATA, "translate", f"ch{ch}", "*.json"))):
        trans.update(load(p, {}))
    by_line = {}
    for c in cards:
        t = trans.get(str(c["order"]))
        if t:
            by_line.setdefault((c["uid"], re.sub("<[^>]+>", "", c["sentence"])), t.get("literal", ""))
    items = [{"id": c["id"], "word": c["word"], "kanji": c.get("kanji", ""), "reading": c["reading"],
              "kind": c.get("unit_kind", "word"), "sentence": c["sentence"],
              "english": (trans.get(str(c["order"])) or {}).get("literal", "")
                         or by_line.get((c["uid"], re.sub("<[^>]+>", "", c["sentence"])), ""),
              "old_meaning": c.get("old_meaning_shown", c.get("meaning", "")) if c["status"] != "new" else "",
              "candidates": c.get("candidates", [])}
             for c in cards if c.get("needs_gloss") and c["status"] != "retire"
             and (done.get(c["id"]) or {}).get("word") != c["word"]]     # answered for THIS word
    os.makedirs(WORK, exist_ok=True)
    for old in glob.glob(os.path.join(WORK, f"ch{ch}_part*.json")):
        os.remove(old)
    paths = []
    for k in range(0, len(items), SIZE):
        p = os.path.join(WORK, f"ch{ch}_part{k // SIZE + 1}.json")
        json.dump(items[k:k + SIZE], open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        paths.append((p, len(items[k:k + SIZE])))
    print(f"ch{ch}: {len(items)} cards need a meaning -> {len(paths)} batches")
    for p, n in paths:
        print(f"  {n:3}  {os.path.relpath(p, os.path.join(HERE, '..'))}  ->  "
              f"{os.path.relpath(p.replace(WORK, os.path.join(OUT, 'parts')), os.path.join(HERE, '..'))}")

def combine(ch):
    path = os.path.join(OUT, f"ch{ch}.json")
    # {card id: {"word", "gloss"}}: a gloss only applies while the card teaches that word
    merged, flags = load(path, {}), load(os.path.join(OUT, f"ch{ch}_flags.json"), {})
    for p in sorted(glob.glob(os.path.join(OUT, "parts", f"ch{ch}_part*.json"))):
        part = load(p, {})
        words = {it["id"]: it["word"] for it in load(p.replace(os.path.join(OUT, "parts"), WORK), [])}
        flags.update(part.pop("__flags__", {}))
        merged.update({k: {"word": words.get(k, ""), "gloss": v.strip()}
                       for k, v in part.items() if isinstance(v, str) and v.strip() and words.get(k)})
        done = os.path.join(OUT, "parts", "done")       # merged: out of the way of the next batch
        os.makedirs(done, exist_ok=True)
        os.replace(p, os.path.join(done, os.path.basename(p)))
    json.dump(merged, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    json.dump(flags, open(os.path.join(OUT, f"ch{ch}_flags.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print(f"ch{ch}: {len(merged)} meanings, {len(flags)} flagged")
    for k, v in flags.items():
        print(f"  FLAG {k}: {v}")

if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "combine":
        for ch in args[1:]:
            combine(int(ch))
    else:
        for ch in args:
            prep(int(ch))
