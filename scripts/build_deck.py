"""Build an i+1 Yakuza-0 vocab Anki deck for a chapter range.

Pipeline: ordered dialogue -> fugashi tokens -> drop known/function words ->
JMdict gloss -> i+1 selection (introduce each new word in a sentence whose only
unknown is that word) -> genanki .apkg. Target word(s) go in a separate field.

Words are decided by analyze.py (the same rules reconcile.py applies to released chapters).
A released chapter's card file is a lock: this refuses to overwrite it.

Usage: python build_deck.py 18           # a new chapter / range (e.g. substories)
       python build_deck.py 18 20        # chapters 18..20
       python build_deck.py 5 --dry      # preview only, writes nothing
       python build_deck.py 0 0 system_by_chapter.json   # alt source (e.g. system/UI terms)
"""
import os, re, json, glob, sys, pickle
import fugashi, genanki

REPO = r"C:\Users\jordan\repos\yakuza"
DATA = os.path.join(REPO, "data")

# ---------- helpers ----------
KATA = {chr(c): chr(c - 0x60) for c in range(0x30A1, 0x30F7)}
def kata2hira(s): return "".join(KATA.get(ch, ch) for ch in s)

# In-game monologue is wrapped in fullwidth brackets that span multiple display
# sub-lines; sub-line splitting orphans a bracket at a fragment edge. Strip a bracket
# ONLY when it's unbalanced at the very start/end -- balanced pairs inside are kept.
_CLOSE2OPEN = {"）": "（", "」": "「", "』": "『", "】": "【", "》": "《", "〉": "〈", ")": "(", "]": "["}
_OPEN2CLOSE = {v: k for k, v in _CLOSE2OPEN.items()}
def strip_orphan_brackets(s):
    s = s.strip("　 ").strip()
    prev = None
    while s and s != prev:
        prev = s
        if s[-1] in _CLOSE2OPEN and s.count(_CLOSE2OPEN[s[-1]]) < s.count(s[-1]):
            s = s[:-1].strip("　 ").strip(); continue
        if s[0] in _OPEN2CLOSE and s.count(_OPEN2CLOSE[s[0]]) < s.count(s[0]):
            s = s[1:].strip("　 ").strip(); continue
    return s

CONTENT_POS = {"名詞", "動詞", "形容詞", "形状詞", "副詞"}
SKIP_POS2   = {"固有名詞", "数詞", "代名詞", "非自立可能"}
STOPLEMMA   = set("そう こう ああ どう よう もの こと の ん さん ちゃん くん さ ため 方 事 物 訳 為".split())
# Person-descriptor speaker labels: unnamed characters the game tags by description
# (e.g. 小太りの男 "chubby man", 謎の男 "mysterious man"). Their distinguishing words only
# appear in the speaker tag, never in a spoken line, so normal mining never teaches them.
# Phase 3 mines these into the chapter deck. Menu-choice speakers (諦める, 大丈夫だ, ...) are
# excluded because they don't end in a person-descriptor head noun. Widened 2026-10-17 once
# speakers became per-line (msg_speakers.py) and labels like 髭のホームレス / 今時の青年 /
# 守衛の組員 surfaced; tutorial/menu headings (〜について, 店舗の獲得) still don't match.
DESC_HEAD = re.compile(r"(男|女|声|者|老人|仲間|店員|店主|住人|子分|マフィア|ヤクザ|極道|医者|坊主|野郎|客|女将"
                       r"|組員|若衆|弟分|部下|ホームレス|ヤンキー|チンピラ|青年|少年|外国人|学生|ボーイ"
                       r"|マスター|店長|社長|部長|部員|運転手|受付|警察官|職人さん|彼氏|酔っ払い|おばちゃん"
                       r"|電話番|リングアナ)$")
# (label, lemma) misparses Phase 3 must not teach: fragments of names/loanwords
LABEL_SKIP = {("鬼仁会組員", "鬼"), ("リングアナ", "リング")}

# ---------- JMdict index (cached) ----------
def load_jmdict():
    cache = os.path.join(DATA, "jmdict_index.pkl")
    if os.path.exists(cache):
        return pickle.load(open(cache, "rb"))
    jf = [x for x in glob.glob(os.path.join(DATA, "jmdict-eng*.json")) if not x.endswith("zip")][0]
    d = json.load(open(jf, encoding="utf-8"))
    idx = {}
    for w in d["words"]:
        kanji = [k["text"] for k in w.get("kanji", [])]
        kana  = [k["text"] for k in w.get("kana", [])]
        senses = []
        for s in w["sense"][:6]:
            gl = [g["text"] for g in s.get("gloss", []) if g.get("lang") == "eng"]
            if gl:
                senses.append({"pos": s.get("partOfSpeech", []), "glosses": gl[:4]})
        if not senses:
            continue
        reading = kana[0] if kana else ""
        entry = {"reading": reading, "senses": senses,
                 "common": any(k.get("common") for k in w.get("kanji", []) + w.get("kana", []))}
        for key in kanji + kana:
            if key not in idx or (entry["common"] and not idx[key]["common"]):
                idx[key] = entry
    pickle.dump(idx, open(cache, "wb"))
    return idx

def gloss_pos(tags):
    if any(t.startswith("v") for t in tags): return "verb"
    if any(t.startswith("adj-i") for t in tags): return "i-adjective"
    if any(t.startswith("adj-na") or t == "adj-na" for t in tags): return "na-adjective"
    if any(t == "adv" for t in tags): return "adverb"
    if any(t.startswith("n") for t in tags): return "noun"
    return tags[0] if tags else ""

def standalone_aux_verb(t, before):
    """unidic tags verbs that can ALSO be auxiliaries 非自立可能 (抜ける as in 走り抜ける,
    しまう as in 食べてしまう). Skipping them all dropped real words (組を抜ける, 迷惑を掛ける)
    from every deck, so such a verb counts unless it follows a verb, te-form, auxiliary or
    adjective (its helper use) or the honorific prefix お/御 (お願い)."""
    if t.feature.pos1 != "動詞" or t.feature.pos2 != "非自立可能":
        return False
    if before is None:
        return True
    return not (before.feature.pos1 in ("動詞", "助動詞", "形容詞", "接頭辞")
                or before.surface in ("て", "で"))

def content_tokens(line, tagger, known_w, known_r, jm):
    """Yield the minable content tokens of a line: content POS, not a stoplemma, not
    known/suppressed, and glossable in JMdict. Shared by build_deck and the divergence gate
    so both see the exact same token stream."""
    prev = None
    for t in tagger(line):
        p1 = t.feature.pos1; p2 = t.feature.pos2
        before, prev = prev, t
        if p1 not in CONTENT_POS or (p2 in SKIP_POS2 and not standalone_aux_verb(t, before)):
            continue
        lemma = t.feature.lemma or t.surface
        lemma = re.sub(r"-.*$", "", lemma)          # strip unidic lemma suffixes
        reading = kata2hira(t.feature.kana or "")
        if lemma in STOPLEMMA:
            continue
        base = kata2hira(t.feature.lForm or "")     # dictionary-form reading: やっ -> やる
        if lemma in known_w or reading in known_r or base in known_r:
            continue
        if lemma not in jm:                          # need a gloss
            continue
        yield {"lemma": lemma, "surface": t.surface, "reading": reading, "base_reading": base}

# ---------- main ----------
def knowledge_for(ch_lo, dia_file):
    """What the learner knows before chapter ch_lo: N5/N4 + Ch0/minigame terms + blocked
    fragments (analyze.Knowledge) + every word taught by an earlier chapter (the ledger),
    except the words the sense-divergence gate reteaches in this chapter."""
    from analyze import Knowledge, norm_reading
    know = Knowledge(pretaught=dia_file == "dialogue_by_chapter.json")
    if dia_file == "dialogue_by_chapter.json":
        from taught_ledger import load_ledger, load_divergent
        divergent = load_divergent(ch_lo)
        for w, e in load_ledger()["entries"].items():
            if e["chapter"] < ch_lo and w not in divergent:
                know.taught[(w, norm_reading(e.get("reading", "")))] = f"ch{e['chapter']}"
                know.words.add(w)
    return know

def main():
    """Build a NEW chapter's cards with the shared rules in analyze.py (the released story
    chapters are locked: see reconcile.py). i+1 first (iterated to convergence), then lines
    with 2-3 new words back to back, 4+ as standalone cards, then speaker-label words."""
    from analyze import analyze, norm_reading
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    ch_lo = int(args[0]); ch_hi = int(args[1]) if len(args) > 1 else ch_lo
    dia_file = args[2] if len(args) > 2 else "dialogue_by_chapter.json"
    out_p = os.path.join(DATA, f"cards_ch{ch_lo}_{ch_hi}.json")
    dry = "--dry" in sys.argv
    if os.path.exists(out_p) and not dry and "--force" not in sys.argv:
        sys.exit(f"{out_p} exists: a released chapter's cards are a LOCK (reconcile.py re-derives "
                 f"them). Use --dry to preview, --force only for an unreleased chapter.")
    know = knowledge_for(ch_lo, dia_file)
    dia = json.load(open(os.path.join(DATA, dia_file), encoding="utf-8"))
    key = lambda u: (u["word"], norm_reading(u["reading"]))
    lines = []
    for ch in range(ch_lo, ch_hi + 1):
        for row in dia.get(str(ch), []):
            text = strip_orphan_brackets(row["line"])
            units = [u for u in analyze(text, know) if not u["known_loose"] and u["counts"]]
            lines.append({**row, "chapter": ch, "text": text, "units": units})

    introduced, order = {}, 0
    changed = True
    while changed:                       # Phase 1 - i+1
        changed = False
        for ln in lines:
            new = {key(u): u for u in ln["units"] if key(u) not in introduced}
            if len(new) == 1:
                u = next(iter(new.values()))
                introduced[key(u)] = make_card(ln, u, order, "i+1"); order += 1; changed = True
    for ln in lines:                     # Phase 2 - leftovers back to back / standalone
        new = list({key(u): u for u in ln["units"] if key(u) not in introduced}.values())
        if new:
            kind = f"grp{len(new)}" if len(new) <= 3 else "solo"
            for u in new:
                introduced[key(u)] = make_card(ln, u, order, kind, standalone=kind == "solo"); order += 1
    if dia_file == "dialogue_by_chapter.json":   # Phase 3 - speaker-descriptor labels
        for ch in range(ch_lo, ch_hi + 1):
            seen_lab = set()
            for row in dia.get(str(ch), []):
                s = (row.get("speaker") or "").strip()
                if not s or s in seen_lab or re.search(r"[0-9０-９]", s) or not DESC_HEAD.search(s):
                    continue
                seen_lab.add(s)
                pseudo = {"text": s, "uid": f"label-ch{ch}", "speaker": "〔人物呼称〕", "chapter": ch}
                for u in analyze(s, know):
                    if not u["known_loose"] and u["counts"] and key(u) not in introduced                             and (s, u["word"]) not in LABEL_SKIP:
                        introduced[key(u)] = make_card(pseudo, u, order, "label", standalone=True); order += 1

    cards = sorted(introduced.values(), key=lambda c: c["order"])
    kinds = {k: sum(1 for c in cards if c["kind"].startswith(k)) for k in ("i+1", "grp", "solo", "label")}
    print(f"chapters {ch_lo}-{ch_hi}: {len(lines)} lines -> {len(cards)} new words {kinds}")
    if dry:
        for c in cards[:15]:
            print(f"  [{c['kind']:5}] {c['word']} ({c['reading']}) {c['unit_kind']} | {re.sub('<[^>]+>', '', c['sentence'])[:40]}")
        return
    json.dump(cards, open(out_p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    build_apkg(cards, ch_lo, ch_hi)

def make_card(ln, u, order, kind, standalone=False):
    """A card from an analyze.py unit: the word in the game's spelling, the usual kanji
    spelling when different, the dictionary reading, and every candidate sense (first one as
    the default meaning until the polish stage picks)."""
    text = ln["text"]
    cand = u["candidates"]
    meaning = u.get("meaning") or (re.sub(r"^\([^)]*\)\s*", "", cand[0]) if cand else "")
    return {
        "order": order, "kind": kind, "standalone": standalone,
        "sentence": f"{text[:u['start']]}<b>{text[u['start']:u['end']]}</b>{text[u['end']:]}",
        "word": u["word"], "kanji": u.get("kanji", ""), "reading": u["reading"],
        "meaning": meaning, "pos": u["pos"], "unit_kind": u["kind"],
        "chapter": ln["chapter"], "speaker": ln.get("speaker") or "", "uid": ln["uid"],
        "candidates": cand,
    }

MODEL = genanki.Model(
    1607392319, "Yakuza0 i+1",
    fields=[{"name": n} for n in ["Sentence", "Word", "Reading", "Meaning", "POS", "Chapter", "Speaker", "UID"]],
    templates=[{
        "name": "Recognition",
        "qfmt": '<div class="sent">{{Sentence}}</div><div class="spk">{{Speaker}} · Ch.{{Chapter}}</div>',
        "afmt": '{{FrontSide}}<hr id="answer"><div class="word">{{Word}}</div>'
                '<div class="read">{{Reading}}</div><div class="mean">{{Meaning}}</div>'
                '<div class="pos">{{POS}}</div>',
    }],
    css=".card{font-family:'Meiryo','Yu Gothic',sans-serif;font-size:22px;text-align:center;color:#111;background:#fff}"
        ".sent{font-size:26px;margin:14px}.spk{color:#888;font-size:14px}"
        ".word{font-size:34px;font-weight:700;margin-top:12px}.read{color:#0a7;font-size:20px}"
        ".mean{margin:10px;font-size:20px}.pos{color:#999;font-size:14px} b{color:#c00}",
)

def build_apkg(cards, lo, hi):
    from keep_guids import old_guids, guid
    from deck_names import chapter as chapter_deck
    name = chapter_deck(lo) + (f"-{hi}" if hi != lo else "")
    out = os.path.join(DATA, "decks"); os.makedirs(out, exist_ok=True)
    path = os.path.join(out, f"yakuza0_ch{lo}" + (f"_{hi}" if hi != lo else "") + ".apkg")
    old = old_guids(path)                    # key (Sentence, Word) -> guid already in Anki
    deck = genanki.Deck(2059400110 + lo, name)
    for c in cards:
        fields = [c["sentence"], c["word"], c["reading"], c["meaning"], c["pos"],
                  str(c["chapter"]), c["speaker"], c["uid"]]
        deck.add_note(genanki.Note(model=MODEL, fields=fields, guid=guid(old, fields)))
    genanki.Package(deck).write_to_file(path)
    print("wrote", path)

if __name__ == "__main__":
    main()
