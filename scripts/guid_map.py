"""Record every story card's Anki note GUID under a stable card ID.

Until now a note's GUID was recovered at build time by matching (Sentence, Word) against
the previously built .apkg, so any change to a card's word or sentence orphaned the
learner's note unless someone hand-copied the GUID into the card (c["guid"]). From now on
data/guids.json is the source of truth: {"<chapter>:<order>": guid}. A card's order is
fixed for life (new cards always get max+1, orders are never reused), so the ID survives
any later change to the word, reading, meaning, highlight or deck position.

Cards that are new (no released note yet) get a deterministic GUID from cardkey.new_guid.

Usage: python guid_map.py            harvest from the released decks, report, write
       python guid_map.py --check    report only
"""
import os, sys, json, glob, re
from build_deck import DATA, strip_orphan_brackets
from keep_guids import old_guids, _key

sys.stdout.reconfigure(encoding="utf-8")
OUT = os.path.join(DATA, "guids.json")
CHECK = "--check" in sys.argv

def story_chapters():
    return sorted(int(re.search(r"cards_ch(\d+)_", p).group(1))
                  for p in glob.glob(os.path.join(DATA, "cards_ch*_*.json")) if "cards_ch0_" not in p)

def main():
    have = json.load(open(OUT, encoding="utf-8")) if os.path.exists(OUT) else {}
    out, missing, n = dict(have), [], 0
    for ch in story_chapters():
        cards = json.load(open(os.path.join(DATA, f"cards_ch{ch}_{ch}.json"), encoding="utf-8"))
        old = old_guids(os.path.join(DATA, "decks", f"yakuza0_ch{ch}.apkg"))
        used = set()
        for c in cards:
            cid = f"{ch}:{c['order']}"
            g = c.get("guid") or old.get(_key([strip_orphan_brackets(c["sentence"]), c["word"]], 2))
            if not g:
                missing.append((cid, c["word"], re.sub("<[^>]+>", "", c["sentence"])[:40]))
                continue
            if g in used:
                raise SystemExit(f"GUID {g} claimed twice in ch{ch} (at {cid})")
            used.add(g)
            if cid in have and have[cid] != g:
                raise SystemExit(f"{cid}: recorded GUID {have[cid]} != released {g}")
            out[cid] = g; n += 1
        stale = set(old.values()) - used
        if stale:
            print(f"ch{ch}: {len(stale)} released notes with no card (already dropped earlier)")
    print(f"{n} cards mapped, {len(missing)} without a released note")
    for m in missing:
        print("  no released note:", *m)
    if not CHECK:
        json.dump(dict(sorted(out.items(), key=lambda kv: tuple(map(int, kv[0].split(":"))))),
                  open(OUT, "w", encoding="utf-8"), indent=0)
        print("wrote", OUT)

if __name__ == "__main__":
    main()
