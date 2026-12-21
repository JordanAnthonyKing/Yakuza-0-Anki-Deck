"""Re-derive every story card from the current rules, without breaking the learner's deck.

The card files data/cards_ch{N}_{N}.json are LOCKS: the released decks, never edited again.
Each run replays them in learning order (Ch1 -> Ch17) through analyze.py with the
learner's growing knowledge, and decides per card:

  keep      the rules agree with the card (meaning/highlight may still improve)
  repoint   same line, but the rules find a different word there (癌 -> ガン, 格闘 -> 格闘家,
            様 -> サマになる); the card keeps its id, so its Anki note and progress survive
  retire    the card teaches something that isn't a new word in that spot: a misread word
            the learner already knows (帰ん read as 返る), grammar (マセン), a name fragment,
            a word an earlier card or the Ch0 deck already teaches. Retired notes stay in the
            import tagged yakuza::retired so the learner can delete them with one search.
Cards whose word is read correctly but is in the learner's base vocabulary are KEPT and
flagged (user's earlier call: 守る etc. stay), unless card_overrides.json retires the word.
Ch0 terms flagged sense-divergent are kept and flagged for the sense check.

Then (second pass) words that are new under the rules and taught by no card anywhere are
inserted at their first line where they are the only new word -- ids from
data/new_card_ids.json, an append-only register, so the same card always gets the same id
and Anki note.

Decisions no rule can make: data/card_overrides.json
  {"<ch>:<order>": {"action": "keep"|"retire", "meaning": "...", "note": "..."},
   "_by_word": {"<word>": "retire"|"keep"}}

Output: data/final/cards_ch{N}.json (derived, what build_final renders) and
        data/final/reconcile_report.json (+ a printed summary).

Usage: python reconcile.py            run, write outputs
       python reconcile.py --report   run, print summary only
"""
import os, sys, re, json, glob, collections
from analyze import Knowledge, analyze, norm_reading, hira, hidden_homophones
from build_deck import strip_orphan_brackets
from cardkey import line_key

sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "data")
FINAL = os.path.join(DATA, "final")
REPORT = "--report" in sys.argv
plain = lambda s: re.sub(r"<[^>]+>", "", s)

def load(name, default):
    p = os.path.join(DATA, name)
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else default

def chapters():
    return sorted(int(re.search(r"cards_ch(\d+)_", p).group(1))
                  for p in glob.glob(os.path.join(DATA, "cards_ch*_*.json")) if "cards_ch0_" not in p)

def ukey(u):
    return (hira(u["word"]), norm_reading(u["reading"]))     # フッ and ふっ are one word

def bold_span(sentence):
    m = re.search(r"<b>(.*?)</b>", sentence)
    a = len(plain(sentence[:m.start()]))
    return a, a + len(m.group(1))

def with_bold(text, a, b):
    return f"{text[:a]}<b>{text[a:b]}</b>{text[b:]}"

def ch0_terms():
    """Words the Ch0 and minigame term decks teach (from the classify outputs they are built
    from), with reading and whether the classifier called them sense-divergent."""
    cand = {c["word"]: c for c in load("candidates_ch0.json", [])}
    out = {}
    for p in sorted(glob.glob(os.path.join(DATA, "classify_ch0_part*.json"))):
        for w, v in json.load(open(p, encoding="utf-8")).items():
            if (v.get("bucket") or "").upper() in ("CORE", "MINIGAME"):
                rd = cand.get(w, {}).get("reading", "")
                if w == "長押":
                    rd = "ながおし"
                out[w] = {"reading": rd, "meaning": v.get("meaning", ""),
                          "divergent": bool(v.get("sense_divergent"))}
    return out

class Ids:
    """Append-only register of ids for inserted cards: same (chapter, line, word) -> same id."""
    def __init__(self):
        self.path = os.path.join(DATA, "new_card_ids.json")
        self.ids = load("new_card_ids.json", {})
    def get(self, ch, lk, word, floor):
        k = f"{ch}|{lk}|{word}"
        if k not in self.ids:
            used = [int(v.split(":")[1]) for v in self.ids.values() if v.startswith(f"{ch}:")]
            self.ids[k] = f"{ch}:{max([floor] + [u + 1 for u in used])}"
        return int(self.ids[k].split(":")[1])
    def save(self):
        json.dump(self.ids, open(self.path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

def story_spine(line_idx):
    """Deck positions of the longest run of cards in story order (non-decreasing line index).
    The deck isn't story-ordered throughout -- grouped cards sit at the end and some earlier
    fixes inserted cards out of place -- so new cards are placed against this spine."""
    import bisect
    tails, tail_pos, prev = [], [], [-1] * len(line_idx)
    for k, li in enumerate(line_idx):
        if li >= 10 ** 9:
            continue
        j = bisect.bisect_right(tails, li)
        if j == len(tails):
            tails.append(li); tail_pos.append(k)
        else:
            tails[j] = li; tail_pos[j] = k
        prev[k] = tail_pos[j - 1] if j else -1
    out, k = [], tail_pos[-1] if tail_pos else -1
    while k >= 0:
        out.append(k); k = prev[k]
    return out[::-1]

def same_word(c, u):
    """The locked card already teaches this unit (possibly in another spelling)."""
    forms = set(u.get("forms", [])) | {u["word"], u.get("kanji", "")}
    return c["word"] in forms

def run(insert, skip_keys, ids, terms, overrides, insert_words=()):
    know = Knowledge()
    for w, t in terms.items():                 # the Ch0 and minigame decks come first
        know.taught[(w, norm_reading(t["reading"]))] = "ch0"
        know.taught[(hira(w), norm_reading(t["reading"]))] = "ch0"
        know.words.add(w)
    by_word = overrides.get("_by_word", {})
    dia = load("dialogue_by_chapter.json", {})
    report, decks, taught_keys, taught_words, displaced = {}, {}, set(), set(), set()
    insert_only = set(overrides.get("_insert", []))        # matched on word or kanji (但し)
    insert_only |= {w for w, _ in hidden_homophones()}     # 欲: the loose known test hid them
    wanted = insert_only | set(insert_words)                # displaced: written word only
    for ch in chapters():
        locked = json.load(open(os.path.join(DATA, f"cards_ch{ch}_{ch}.json"), encoding="utf-8"))
        know_start = know.copy()
        polish = load(f"gloss_polish_ch{ch}.json", {})
        divergent = set(load(f"sense_divergent_ch{ch}.json", []))
        out, rows, taught_here, spans_here = [], [], {}, {}
        for c in locked:
            cid = f"{ch}:{c['order']}"
            ov = overrides.get(cid, {})
            text = plain(c["sentence"])
            a, b = bold_span(c["sentence"])
            units = analyze(text, know)
            hit = [u for u in units if u["start"] < b and a < u["end"]]
            u = next((x for x in hit if not x["known"]), None) or (hit[0] if hit else None)
            others = [x for x in units if not x["known_loose"] and x["counts"] and x is not u
                      and (u is None or ukey(x) != ukey(u))]
            row = {"id": cid, "old": c["word"], "old_reading": c["reading"], "line": text, "kind": c["kind"]}
            status, why, flag = "keep", "", ""
            if u is None:
                status, why = "retire", "no word here under the rules"
            elif (text, u["start"], u["end"]) in spans_here:
                status, why = "retire", f"same word as {spans_here[(text, u['start'], u['end'])]} on this line"
            elif u["known"] or ukey(u) in taught_here:
                r_ = norm_reading(u["reading"])
                # every KANJI spelling of the word (喰らう = 食らう); kana spellings are homophones
                spellings = [u["word"], hira(u["word"]), u.get("kanji")] +                     [f for f in u.get("forms", []) if re.search(r"[一-龯々]", f)]
                prior = next((know.taught[(f, r_)] for f in spellings if (f, r_) in know.taught), None)                     or taught_here.get(ukey(u))
                word0 = next((w for w in (u["word"], u.get("kanji"), c["word"]) if w in terms), None)
                if c["word"] in divergent or u["word"] in divergent:
                    status, why = "keep", "sense-divergent reteach"
                elif prior == "ch0" and word0 and terms[word0]["divergent"]:
                    status, why, flag = "keep", "Ch0 term; story sense to be checked", "sense_check"
                elif prior:
                    status, why = "retire", f"already taught ({prior})"
                elif u["kind"] == "name":
                    status, why = "retire", "a name"
                elif {c["word"], u["word"]} & know.block:
                    status, why = "retire", "name fragment or known misparse (name_block.json)"
                elif same_word(c, u):
                    status, why, flag = "keep", "known word; kept if its line has no other card", "known_kept"
                else:
                    status, why = "retire", f"misread: really {u['word']}, which is known"
            for w in (c["word"], u["word"] if u else None):
                if w in by_word:
                    status, why = by_word[w], f"word override ({w})"
            if ov.get("action") in ("keep", "retire"):
                status, why = ov["action"], "override: " + ov.get("note", "")
            if ov.get("word"):                 # a hand-read one-off: the override IS the unit
                k = text.find(ov.get("bold", ov["word"]))
                u = {"word": ov["word"], "reading": ov.get("reading", ""), "kanji": ov.get("kanji", ""),
                     "meaning": ov.get("meaning", ""), "pos": ov.get("pos", ""), "kind": "word",
                     "candidates": [], "forms": [ov["word"]], "start": k,
                     "end": k + len(ov.get("bold", ov["word"])), "known": False, "counts": True}
                status, why = "keep", "override: " + ov.get("note", "")
            if u is not None and status == "keep" and not (same_word(c, u) and (u["start"], u["end"]) == (a, b)):
                status = "repoint"
            card = dict(c, id=cid, status=status, why=why, old_word=c["word"], old_reading=c["reading"])
            if u is not None and status == "keep" and same_word(c, u) and u["kind"] != "noise":
                # an unchanged word keeps its released reading when that is the dictionary's
                # primary one (the tokenizer sometimes picks a rarer reading: 手札 しゅさつ);
                # a secondary reading there was the misread (吐け つく -> はく, 先に さっき -> さき)
                rs = u.get("readings") or []
                if rs and norm_reading(c["reading"]) == norm_reading(rs[0]):
                    u = dict(u, reading=c["reading"])
                u = dict(u, pos=c["pos"])
            if u is not None and (ov.get("reading") or re.fullmatch(r"[Ａ-Ｚａ-ｚA-Za-z]+", c["word"])):
                u = dict(u, reading=ov.get("reading") or c["reading"])   # hand-checked / acronym
            if u is not None and status in ("keep", "repoint"):
                own = polish.get(c["word"]) if same_word(c, u) else ""
                meaning = ov.get("meaning") or u.get("meaning") or own or ""
                card.update(sentence=with_bold(text, u["start"], u["end"]), word=u["word"],
                            kanji=u.get("kanji", ""), reading=u["reading"] or c["reading"],
                            unit_kind=u["kind"], pos=u["pos"] or c["pos"],
                            candidates=u["candidates"] or c.get("candidates", []),
                            meaning=meaning or c.get("meaning", ""),
                            # a card whose word changed, or a noise, gets a fresh gloss from the
                            # polish stage; an unchanged card keeps its (polished or only) meaning
                            needs_gloss=not (ov.get("meaning") or u.get("meaning")) and (
                                not same_word(c, u) or u["kind"] == "noise"),
                            extra_new=[x["word"] for x in others])
                know.learn(u, cid); taught_here[ukey(u)] = cid; taught_keys.add(ukey(u))
                spans_here[(text, u["start"], u["end"])] = cid
                taught_words.update(w for w in (u["word"], u.get("kanji")) if w)
            if status == "retire" or (u is not None and status == "repoint" and not same_word(c, u)):
                displaced.add(c["word"])
                if others and c["kind"] == "i+1":
                    row["i+2"] = [x["word"] for x in others]
            row.update(status=status, why=why, flag=flag,
                       new=card.get("word") if status != "retire" else "",
                       new_reading=card.get("reading") if status != "retire" else "",
                       unit_kind=card.get("unit_kind", ""))
            out.append(card); rows.append(row)

        if insert:
            # Re-teach displaced words. Replay the deck: a line can host word w once every OTHER
            # new word on it has been taught by an earlier card (deck order is not script order:
            # the original builder put grouped cards after all i+1 cards), so w goes right after
            # the last of those cards, on the line where that comes earliest.
            pos_of = {}
            for k, c2 in enumerate(out):
                if c2["status"] in ("keep", "repoint"):
                    pos_of.setdefault(ukey(c2), k)     # same key as the words on a line (ペーパー -> ぺーぱー)
                    if c2.get("kanji"):
                        pos_of.setdefault((c2["kanji"], norm_reading(c2["reading"])), k)
            line_idx = {}
            for idx, r in enumerate(dia.get(str(ch), [])):
                line_idx.setdefault(line_key(r["uid"], strip_orphan_brackets(r["line"])), idx)
            card_line = [line_idx.get(line_key(c2["uid"], plain(c2["sentence"])), 10 ** 9) for c2 in out]
            carded = {plain(c2["sentence"]) for c2 in out}
            spine = story_spine(card_line)
            cands = []                              # (line, text, story slot, new words)
            for idx, r in enumerate(dia.get(str(ch), [])):
                text = strip_orphan_brackets(r["line"])
                if not text or re.search(r"[#~_]|置換", text):
                    continue                    # script placeholders (#出し, ~（, _Caution_)
                # story order too: not before the cards of earlier lines
                p_script = next((k for k in spine if card_line[k] > idx), len(out))
                news = [x for x in analyze(text, know_start) if not x["known_loose"] and x["counts"]]
                if news:
                    cands.append((r, text, p_script, news))
            # in rounds: a word whose line also holds another word being (re)taught waits for
            # that word's new card and goes after it (身 on a line with 俺, once 俺 has a card)
            placed, inserts, rnd = {}, [], 0         # word key -> (slot, round) of its new card
            # a word inserted before stays on its line (its note is in someone's Anki), even when
            # a rule change gives that line another new word to wait for
            pinned = collections.defaultdict(set)
            for k in ids.ids:                         # "<ch>|<line key>|<word>"
                c_, rest = k.split("|", 1)
                if c_ == str(ch):
                    lk_, w_ = rest.rsplit("|", 1)
                    pinned[w_].add(lk_)
            lines_with = collections.defaultdict(set)
            for r, text, p_script, news in cands:
                for u in news:
                    lines_with[u["word"]].add(line_key(r["uid"], text))
            while True:
                best = {}
                for r, text, p_script, news in cands:
                    for u in news:
                        if ukey(u) in skip_keys or not (u["word"] in wanted or u.get("kanji") in insert_only):
                            continue
                        if pinned[u["word"]] & lines_with[u["word"]] and \
                                line_key(r["uid"], text) not in pinned[u["word"]]:
                            continue
                        if text in carded and u.get("kanji") not in insert_only and u["word"] not in insert_only:
                            continue            # don't stack a re-teach onto a line that has a card
                        # one card per word, whatever the spelling (大した / たいした)
                        k = (u.get("kanji") or hira(u["word"]), norm_reading(u["reading"]))
                        if k in placed:
                            continue
                        others = {ukey(x) for x in news} - {ukey(u)}
                        if line_key(r["uid"], text) in pinned[u["word"]]:   # released before the list
                            others -= {ukey(x) for x in news
                                       if {x["word"], x.get("kanji")} & {w for w, _ in hidden_homophones()}}
                        if not all(o in pos_of or o in placed for o in others):
                            continue
                        p = max([pos_of[o] + 1 if o in pos_of else placed[o][0] for o in others] + [p_script])
                        if k not in best or p < best[k][0]:
                            best[k] = (p, r, text, u)
                if not best:
                    break
                for key, (p, r, text, u) in best.items():
                    r_ = norm_reading(u["reading"])
                    for k in (key, ukey(u), (hira(u["reading"]), r_)):
                        placed.setdefault(k, (p, rnd))
                    lk = line_key(r["uid"], text)
                    order = ids.get(ch, lk, u["word"], max(c["order"] for c in locked) + 1000)
                    if f"{ch}:{order}" in overrides.get("_skip_insert", {}):
                        continue
                    card = {"order": order, "kind": "i+1", "standalone": False,
                            "sentence": with_bold(text, u["start"], u["end"]), "word": u["word"],
                            "kanji": u.get("kanji", ""), "reading": u["reading"], "meaning": u.get("meaning", ""),
                            "pos": u["pos"], "chapter": ch, "speaker": r.get("speaker") or "",
                            "uid": r["uid"], "candidates": u["candidates"], "id": f"{ch}:{order}",
                            "status": "new", "why": u["why"], "unit_kind": u["kind"],
                            "needs_gloss": not u.get("meaning")}
                    inserts.append((p, rnd, card))
                    know.learn(u, card["id"]); taught_keys.add(ukey(u))
                    rows.append({"id": card["id"], "status": "new", "new": u["word"], "new_reading": u["reading"],
                                 "line": text, "unit_kind": u["kind"], "why": u["why"], "after": p})
                rnd += 1
            # same slot: earlier rounds first (out.insert puts the later call in front)
            for p, _, card in sorted(inserts, key=lambda x: (-x[0], -x[1], x[2]["order"])):
                out.insert(p, card)
        # a card teaching an already-known word stays only when it is its line's sole card (a
        # little extra sentence coverage); otherwise the line is covered and it retires
        live = collections.Counter(line_key(c2["uid"], plain(c2["sentence"]))
                                   for c2 in out if c2["status"] != "retire")
        row_of = {r["id"]: r for r in rows}
        for c2 in out:
            lk = line_key(c2["uid"], plain(c2["sentence"]))
            if row_of[c2["id"]].get("flag") == "known_kept" and live[lk] > 1:
                c2["status"], c2["why"] = "retire", "known word; its line has another card"
                row_of[c2["id"]].update(status="retire", why=c2["why"], new="", new_reading="")
                live[lk] -= 1
        report[ch] = rows
        decks[ch] = out
    return decks, report, taught_keys, displaced - taught_words

def main():
    overrides = load("card_overrides.json", {})
    terms = ch0_terms()
    ids = Ids()
    # pass 1: what the existing cards teach, and which old card words no card teaches any more
    _, _, locked_keys, displaced = run(False, set(), ids, terms, overrides)
    # pass 2: re-teach those displaced words where they are a line's only new word
    decks, report, _, _ = run(True, locked_keys, ids, terms, overrides, displaced)
    print(f"displaced words to re-teach: {len(displaced)}")
    total = collections.Counter()
    for ch, rows in report.items():
        c = collections.Counter(r["status"] for r in rows)
        f = collections.Counter(r.get("flag") for r in rows)
        total.update(c)
        print(f"ch{ch:<2} keep {c['keep']:4}  repoint {c['repoint']:3}  retire {c['retire']:3}  new {c['new']:3}"
              f"  | flagged known {f['known_kept']:3} sense {f['sense_check']:2}"
              f"  i+2 {sum(1 for r in rows if r.get('i+2')):3}")
    print("TOTAL", dict(total))
    for ch, out in decks.items():            # a built card must never vanish: its note is in someone's Anki
        prev = os.path.join(FINAL, f"cards_ch{ch}.json")
        if os.path.exists(prev):
            gone = {c["id"] for c in json.load(open(prev, encoding="utf-8"))} - {c["id"] for c in out}
            if gone:
                print(f"WARNING ch{ch}: cards from the previous build are gone: {sorted(gone)}")
    if not REPORT:
        os.makedirs(FINAL, exist_ok=True)
        for ch, out in decks.items():
            json.dump(out, open(os.path.join(FINAL, f"cards_ch{ch}.json"), "w", encoding="utf-8"),
                      ensure_ascii=False, indent=1)
        json.dump({str(k): v for k, v in report.items()},
                  open(os.path.join(FINAL, "reconcile_report.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        ids.save()

if __name__ == "__main__":
    main()
