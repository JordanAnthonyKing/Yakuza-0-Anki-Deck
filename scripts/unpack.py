"""Clean sentence spans + textbook ("unpacked") Japanese for story cards.

A card's line is one sub-line of a text box, and often a fragment: it starts mid-sentence or
runs on into the next sub-line (or box). This stage gives each card a clean span: the whole
sentence its word is in, joined across sub-lines and boxes, or, when that sentence would bring
in a word the deck hasn't taught yet (or is unwieldy), the cleanest whole clause around the word
(user's rule, 2026-12-20). With the span, an LLM pass (scripts/unpack_prompt.txt) writes its
literal English, its official English (assembled from the gated per-line officials, never new
English), and the span in textbook Japanese: the rough-speech grammar the user chose to
unpack (data/unpack_rules.json, rendered into the prompt as data/unpack/prompt.txt), slang
and word choice kept.

  prep <ch> [n] [size]   write the next n batches of boxes without a current output
                         (data/unpack/in/ch<ch>_b<k>.json, ~size cards each; default 1, 40)
  merge <ch>             validate agent outputs (data/unpack/out/) into data/unpack/ch<ch>.json
  status                 per chapter: cards with a current output / cards
  offprep / offmerge <ch> official-only pass for outputs that lost the game's English
                         (data/unpack/off/; agent instructions scripts/official_prompt.txt)

Each output carries a hash of what the agent saw (box texts, target, word): a card whose box
or word changes is stale and goes back into prep. build_final.py uses an output only when its
hash is current, else the card's original line.
"""
import os, re, sys, json, glob, hashlib
from analyze import Knowledge, analyze, norm_reading, hira
from cardkey import norm_text
from furigana import widen_bold

R = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
DATA = os.path.join(R, "data")
U = os.path.join(DATA, "unpack")
plain = lambda s: re.sub(r"<[^>]+>", "", s)

def load(p, default):
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else default

_VM = None
def boxes(uid):
    """The text boxes of one .msg file, in order (raw, sub-lines joined by \\r\\n)."""
    global _VM
    if _VM is None:
        _VM = load(os.path.join(DATA, "audio", "vmap2.json"), {})
    return [t for t, _ in _VM.get(uid, [])]

def box_view(raw):
    """(text, idx, monologue): the box as one string -- sub-lines joined with no gap (they are
    just wraps), a monologue's indents and outer （ ） dropped, a blank line kept as \\n --
    with idx[i] = the raw offset of text[i]."""
    mono = raw.strip().startswith("（") and raw.strip().endswith("）")
    text, idx, pos = "", [], 0
    lines = raw.split("\r\n")
    for li, line in enumerate(lines):
        a, b = 0, len(line)
        while a < b and line[a] in " 　" or (mono and li == 0 and a < b and line[a] == "（"):
            a += 1
        while b > a and line[b - 1] in " 　" or (mono and li == len(lines) - 1 and b > a and line[b - 1] == "）"):
            b -= 1
        if a == b and text and not text.endswith("\n"):
            text += "\n"; idx.append(pos)
        for k in range(a, b):
            text += line[k]; idx.append(pos + k)
        pos += len(line) + 2
    return text.strip("\n"), idx, mono

def locate(card):
    """(box index, offset of the target in that box's text, target text) or None."""
    line = plain(card["sentence"])
    m = re.search(r"<b>(.*?)</b>", widen_bold(card["sentence"], card["pos"]))
    lead = len(line) - len(line.lstrip(" 　（"))
    s = line.strip(" 　（）")
    a = len(plain(widen_bold(card["sentence"], card["pos"])[:m.start()])) - lead
    for bi, raw in enumerate(boxes(card.get("uid", ""))):
        text = box_view(raw)[0]
        k = text.find(s)
        if s and k >= 0:
            return bi, k + a, plain(m.group(1))
    return None

_RULES = None
def _rules():
    global _RULES
    if _RULES is None:
        _RULES = load(os.path.join(DATA, "unpack_rules.json"), {"patterns": {}})["patterns"]
    return _RULES

_PROMPT = None
def prompt():
    """scripts/unpack_prompt.txt with the user's pattern decisions (data/unpack_rules.json)
    written in, one line per pattern."""
    global _PROMPT
    if _PROMPT is None:
        rules = load(os.path.join(DATA, "unpack_rules.json"), {"patterns": {}})["patterns"]
        lines = []
        for choice in ("unpack", "leave"):
            for r in rules.values():
                if r["choice"] == choice:
                    eg = f"  e.g. {r['e.g.']}" if r.get("e.g.") else ""
                    forms = f"  forms seen: {' '.join(r['forms'])}" if r.get("forms") else ""
                    lines.append(f"   - UNPACK {r['pattern']} → {r['textbook']}.{eg}{forms}" if choice == "unpack"
                                 else f"   - LEAVE {r['pattern']} as written (textbook: {r['textbook']}).{eg}")
        tpl = open(os.path.join(R, "scripts", "unpack_prompt.txt"), encoding="utf-8").read()
        _PROMPT = tpl.replace("{{RULES}}", "\n".join(lines))
    return _PROMPT

def card_key(card, loc):
    """What the agent sees for this card: the three boxes, the target, the word, and the user's
    pattern decisions (a changed decision makes every output stale; prompt wording doesn't)."""
    bi, at, target = loc
    bx = boxes(card["uid"])
    ctx = [box_view(bx[i])[0] for i in (bi - 1, bi, bi + 1) if 0 <= i < len(bx)]
    return hashlib.sha1(json.dumps([ctx, at, target, card["word"], _rules()], ensure_ascii=False).encode()).hexdigest()[:12]

def chapters():
    return sorted(int(re.search(r"cards_ch(\d+)\.json", p).group(1))
                  for p in glob.glob(os.path.join(DATA, "final", "cards_ch*.json")))

def final(ch):
    return load(os.path.join(DATA, "final", f"cards_ch{ch}.json"), [])

def translations():
    """(uid, line text) -> {literal, official}: every line a card (live or retired) sits on."""
    out = {}
    for ch in chapters():
        t = {}
        for p in sorted(glob.glob(os.path.join(DATA, "translate", f"ch{ch}", "*.json"))):
            t.update(load(p, {}))
        for c in final(ch):
            e = t.get(str(c["order"]))
            if e:
                out.setdefault((c["uid"], norm_text(plain(c["sentence"]))), {
                    "literal": (e.get("literal") or "").strip(),
                    "official": (e.get("official") or "").strip() if e.get("official_ok") else None})
    return out

def current(ch):
    """{card id: output} for the chapter's cards whose output matches what they show now."""
    done = load(os.path.join(U, f"ch{ch}.json"), {})
    out = {}
    for c in final(ch):
        o = done.get(c["id"])
        loc = o and locate(c)
        if loc and o["key"] == card_key(c, loc):
            out[c["id"]] = dict(o, box=loc[0])
    # two cards on one sentence (欲 and かたまり) share its official English
    off = {o["span"]: o["official"] for o in out.values() if o.get("official")}
    for o in out.values():
        o["official"] = o.get("official") or off.get(o["span"])
    return out

def span_view(card, o):
    """(sentence, full, clips) for a card with a current output: the span with its target in
    <b>; the boxes the span covers (always the card's own) with the span highlighted and the
    target bold, sub-lines as <br>; and those boxes' voice clips that exist, in order."""
    from audio.sentence_audio import clip_name, CLIPS
    sp, (b0, b1) = o["span"], o["bold"]
    sent = f"{sp[:b0]}<b>{sp[b0:b1]}</b>{sp[b1:]}"
    bi, s = o["box"], o["start"]
    vm = _VM[card["uid"]]
    views = {i: box_view(vm[bi + i][0]) for i in (-1, 0, 1) if 0 <= bi + i < len(vm)}
    origin = {0: 0, -1: -len(views[-1][0]) if -1 in views else 0, 1: len(views[0][0])}
    full, clips = [], []
    for i in sorted(views):
        text, idx, _ = views[i]
        raw, o0 = vm[bi + i][0], origin[i]
        opens, closes = {}, {}
        def mark(a, b, tag):                   # [a, b) in joined coordinates -> raw offsets
            a, b = max(a, o0), min(b, o0 + len(text))
            if a < b:
                opens.setdefault(idx[a - o0], []).append(f"<{tag}>")
                closes.setdefault(idx[b - 1 - o0] + 1, []).insert(0, f"</{tag.split()[0]}>")
            return a < b
        if not mark(s, s + len(sp), 'span class="hl"') and i != 0:
            continue
        mark(s + b0, s + b1, "b")
        html = "".join("".join(closes.get(k, [])) + "".join(opens.get(k, [])) + ch
                       for k, ch in enumerate(raw)) + "".join(closes.get(len(raw), []))
        full.append(html.replace("\r\n", "<br>"))
        v = vm[bi + i][1]
        if v and v.get("cue") and os.path.exists(os.path.join(CLIPS, clip_name(v))):
            clips.append(clip_name(v))
    return sent, "<br>".join(full), clips

# ---------------------------------------------------------------- prep
def items(want_ch):
    """One item per box with cards in chapter want_ch lacking a current output. Walks the whole
    deck in order so `untaught` is what the learner doesn't know yet at each card."""
    from reconcile import ch0_terms
    know = Knowledge()
    for w, t in ch0_terms().items():
        know.taught[(w, norm_reading(t["reading"]))] = "ch0"; know.words.add(w)
    done = load(os.path.join(U, f"ch{want_ch}.json"), {})
    trans, out = translations(), {}
    order, first = [], {}                      # deck position of every live card; where each word is first taught
    for ch in chapters():
        for c in final(ch):
            if c["status"] != "retire":
                for w in (c["word"], c.get("kanji")):
                    if w:
                        first.setdefault((hira(w), norm_reading(c["reading"])), len(order))
                order.append(c["id"])
    pos = {cid: i for i, cid in enumerate(order)}
    for ch in chapters():
        if ch > want_ch:
            break
        for c in final(ch):
            if c["status"] == "retire":
                continue
            loc = locate(c) if ch == want_ch else None
            if loc and done.get(c["id"], {}).get("key") != card_key(c, loc):
                bi, at, target = loc
                bx = boxes(c["uid"])
                untaught = {}
                for i in (bi - 1, bi, bi + 1):
                    if 0 <= i < len(bx):
                        for u in analyze(box_view(bx[i])[0], know):
                            if u["known_loose"] or not u["counts"] or u["kind"] == "noise":   # reconcile's new-word test
                                continue
                            if i == bi and u["start"] < at + len(target) and at < u["end"]:
                                continue                # the card's own word
                            if hira(u["word"]) == hira(c["word"]):
                                continue
                            if u["surface"] in plain(c["sentence"]):
                                continue                # already on the card's line: keeping it adds nothing
                            n = first.get((hira(u["word"]), norm_reading(u["reading"])))
                            untaught[u["surface"]] = n - pos[c["id"]] if n is not None and n > pos[c["id"]] else None
                it = out.setdefault(f"{c['uid']}#{bi}", {"box": f"{c['uid']}#{bi}", "context": [
                    {"pos": i - bi, "text": box_view(bx[i])[0], "monologue": box_view(bx[i])[2],
                     "lines": [dict(line=l.strip(" 　"), **(trans.get((c["uid"], norm_text(l))) or {}))
                               for l in bx[i].split("\r\n") if l.strip(" 　")]}
                    for i in (bi - 1, bi, bi + 1) if 0 <= i < len(bx)], "cards": []})
                it["cards"].append({"id": c["id"], "word": c["word"], "reading": c["reading"],
                                    "line": plain(c["sentence"]), "target": target,
                                    "untaught": sorted(untaught),
                                    "taught_in": {w: n for w, n in sorted(untaught.items())},   # cards until taught; null = never
                                    "key": card_key(c, loc)})
            know.learn({"word": c["word"], "reading": c["reading"], "kanji": c.get("kanji", "")}, c["id"])
    return list(out.values())

def prep(ch, n=1, size=40):
    os.makedirs(os.path.join(U, "in"), exist_ok=True); os.makedirs(os.path.join(U, "out"), exist_ok=True)
    open(os.path.join(U, "prompt.txt"), "w", encoding="utf-8").write(prompt())   # what the agents read
    print(f"agent instructions: {os.path.join(U, 'prompt.txt')}")
    pending = {cid for p in glob.glob(os.path.join(U, "in", f"ch{ch}_b*.json"))
               if not os.path.exists(p.replace(os.sep + "in" + os.sep, os.sep + "out" + os.sep))
               for it in load(p, []) for cid in (c["id"] for c in it["cards"])}
    todo = [it for it in items(ch) if not any(c["id"] in pending for c in it["cards"])]
    k = max([int(re.search(r"_b(\d+)", p).group(1)) for p in glob.glob(os.path.join(U, "in", f"ch{ch}_b*.json"))] + [0])
    for _ in range(n):
        batch = []
        while todo and sum(len(it["cards"]) for it in batch) < size:
            batch.append(todo.pop(0))
        if not batch:
            break
        k += 1
        p = os.path.join(U, "in", f"ch{ch}_b{k}.json")
        json.dump(batch, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(f"{p} -> {p.replace(os.sep + 'in' + os.sep, os.sep + 'out' + os.sep)}  "
              f"({len(batch)} boxes, {sum(len(it['cards']) for it in batch)} cards)")
    print(f"left after these: {sum(len(it['cards']) for it in todo)} cards")

# ---------------------------------------------------------------- merge
def merge(ch):
    p_out = os.path.join(U, f"ch{ch}.json")
    done = load(p_out, {})
    cards = {c["id"]: c for c in final(ch)}
    def live_key(cid):
        c = cards.get(cid)
        loc = c and locate(c)
        return loc and card_key(c, loc)
    n_ok, n_stale, bad = 0, 0, []
    for p_in in sorted(glob.glob(os.path.join(U, "in", f"ch{ch}_b*.json"))):
        p = p_in.replace(os.sep + "in" + os.sep, os.sep + "out" + os.sep)
        if not os.path.exists(p):
            continue
        got = {o["id"]: o for o in load(p, [])}
        for it in load(p_in, []):
            ctx = it["context"]
            joined = "".join(b["text"] for b in ctx)
            base = sum(len(b["text"]) for b in ctx if b["pos"] < 0)
            for c in it["cards"]:
                if c["key"] != live_key(c["id"]):
                    n_stale += 1; continue             # made under old rules or an old card
                o = got.get(c["id"])
                if not o:
                    bad.append((c["id"], "no output")); continue
                span = (o.get("span") or "").strip(" 　")
                card_box = next(b["text"] for b in ctx if b["pos"] == 0)
                k0 = card_box.find(c["target"])     # the target's place in the joined boxes
                # (several occurrences: the one on the card's own line)
                lk = card_box.find(c["line"].strip(" 　（）"))
                if lk >= 0 and c["target"] in card_box[lk:]:
                    k0 = card_box.index(c["target"], lk)
                t0 = base + k0
                hits = [m.start() for m in re.finditer(re.escape(span), joined)] if span else []
                at = next((h for h in hits if h <= t0 and t0 + len(c["target"]) <= h + len(span)), None)
                if at is None or "\n" in span:
                    bad.append((c["id"], f"span not in context around target: {span}")); continue
                flags = [w for w in c["untaught"] if w in span and w not in c["line"]]   # added by the span
                done[c["id"]] = {"key": c["key"], "span": span, "start": at - base,   # from the card's box start
                                 "bold": [t0 - at, t0 - at + len(c["target"])],
                                 "literal": (o.get("literal") or "").strip(),
                                 "official": (o.get("official") or "").strip() or None,
                                 "unpacked": (o.get("unpacked") or "").strip(),
                                 "untaught_in_span": flags}
                n_ok += 1
    json.dump(done, open(p_out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"ch{ch}: merged {n_ok}, rejected {len(bad)}, skipped {n_stale} stale, total {len(done)} -> {p_out}")
    for b in bad:
        print("  REJECT", *b)
    if os.path.exists(os.path.join(U, "off", f"out_ch{ch}.json")):
        offmerge(ch)                            # the official-only pass sits on top of the batches

# ---------------------------------------------------------------- official-only pass
# For cards whose output has no official though the game's English for their lines exists
# (outputs made before the prompt allowed one line's official to render a whole span).
def offprep(ch):
    done = load(os.path.join(U, f"ch{ch}.json"), {})
    t = {}
    for p in glob.glob(os.path.join(DATA, "translate", f"ch{ch}", "*.json")):
        t.update(load(p, {}))
    cards = {c["id"]: c for c in final(ch)}
    ctx = {}
    for p in glob.glob(os.path.join(U, "in", f"ch{ch}_b*.json")):
        for it in load(p, []):
            for c in it["cards"]:
                ctx[c["id"]] = [l for b in it["context"] for l in b["lines"]]
    out = []
    for cid, o in done.items():
        if o["official"] or cid not in cards:
            continue
        cand = [l["official"] for l in ctx.get(cid, []) if l.get("official")
                and (l["line"].strip("（）　 ") in o["span"] or o["span"] in l["line"])]
        e = t.get(str(cards[cid]["order"]), {})
        if e.get("official_ok") and e.get("official"):
            cand.append(e["official"].strip())
        cand = list(dict.fromkeys(c.strip() for c in cand))
        if cand:
            out.append({"id": cid, "span": o["span"], "literal": o["literal"], "candidates": cand})
    os.makedirs(os.path.join(U, "off"), exist_ok=True)
    p = os.path.join(U, "off", f"in_ch{ch}.json")
    json.dump(out, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"{p} -> {p.replace('in_', 'out_')}  ({len(out)} cards)")

def offmerge(ch):
    p_out = os.path.join(U, f"ch{ch}.json")
    done = load(p_out, {})
    cand = {x["id"]: x["candidates"] for x in load(os.path.join(U, "off", f"in_ch{ch}.json"), [])}
    n, bad = 0, []
    for x in load(os.path.join(U, "off", f"out_ch{ch}.json"), []):
        off = (x.get("official") or "").strip()
        if not off or x["id"] not in done:
            continue
        pieces = cand.get(x["id"], [])
        rest = off
        for c in sorted(pieces, key=len, reverse=True):
            rest = rest.replace(c, "")
        if rest.strip(" ."):                    # not built only from the game's own lines
            bad.append((x["id"], off)); continue
        done[x["id"]]["official"] = off; n += 1
    json.dump(done, open(p_out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"ch{ch}: {n} officials restored, {len(bad)} rejected (not verbatim game English)")
    for b in bad:
        print("  REJECT", *b)

def status():
    for ch in chapters():
        done = load(os.path.join(U, f"ch{ch}.json"), {})
        live = [c for c in final(ch) if c["status"] != "retire"]
        cur = 0
        for c in live:
            loc = locate(c)
            cur += bool(loc and done.get(c["id"], {}).get("key") == card_key(c, loc))
        print(f"ch{ch}: {cur}/{len(live)}")

if __name__ == "__main__":
    cmd, args = sys.argv[1], [int(a) for a in sys.argv[2:]]
    {"prep": prep, "merge": merge, "status": status, "offprep": offprep, "offmerge": offmerge}[cmd](*args)
