"""Rebuild data/taught_words.json from scratch: every word the decks teach, first chapter wins.

The ledger used to be patched chapter by chapter (update_taught.py), so a wrong card left a
wrong entry behind (癌, 鷲, 返る ...) that kept suppressing the real word in later chapters.
Now it is derived: the Ch0 + minigame term decks (chapter 0), then every non-retired card of
data/final/cards_ch{N}.json in learning order, plus the polish_v2 glosses. A word retaught in
a later chapter (sense-divergent) appends its extra gloss, as before.

Same shape as before (taught_ledger.py):
  {"built_chapters": [...], "entries": {word: {reading, chapter, multi_sense, glosses[], candidates[]}}}

Usage: python rebuild_ledger.py
"""
import os, json, glob, re, sys
from taught_ledger import DATA, save_ledger
from reconcile import ch0_terms

sys.stdout.reconfigure(encoding="utf-8")

def main():
    entries, built = {}, []
    for w, t in ch0_terms().items():
        entries[w] = {"reading": t["reading"], "chapter": 0, "multi_sense": t["divergent"],
                      "glosses": [t["meaning"]] if t["meaning"] else [], "candidates": []}
    finals = sorted(glob.glob(os.path.join(DATA, "final", "cards_ch*.json")),
                    key=lambda p: int(re.search(r"cards_ch(\d+)", p).group(1)))
    for p in finals:
        ch = int(re.search(r"cards_ch(\d+)", p).group(1))
        pv = os.path.join(DATA, "polish_v2", f"ch{ch}.json")
        polish = json.load(open(pv, encoding="utf-8")) if os.path.exists(pv) else {}
        for c in json.load(open(p, encoding="utf-8")):
            if c.get("status") == "retire":
                continue
            pv = polish.get(c["id"]) or {}
            gloss = (pv["gloss"] if pv.get("word") == c["word"] else c.get("meaning") or "").strip()
            for w in filter(None, (c["word"], c.get("kanji"))):
                if w not in entries:
                    entries[w] = {"reading": c["reading"], "chapter": ch,
                                  "multi_sense": len(c.get("candidates", [])) > 1,
                                  "glosses": [gloss] if gloss else [],
                                  "candidates": c.get("candidates", [])}
                elif gloss and gloss not in entries[w]["glosses"]:
                    entries[w]["glosses"].append(gloss)
        built.append(ch)
    save_ledger({"built_chapters": built, "entries": entries})
    print(f"ledger: {len(entries)} words from Ch0/minigame + chapters {built}")

if __name__ == "__main__":
    main()
