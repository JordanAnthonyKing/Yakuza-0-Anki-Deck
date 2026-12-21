"""Split a dialogue line into teachable units: the one place that decides what a word IS.

Shared by build_deck (new chapters), reconcile (existing locked decks) and the regression
cases (tests/cases.json), so a rule fixed here carries forward everywhere.

analyze(text, know) -> [unit], unit = {
    start, end      character span in the line
    surface         the text as written
    word            dictionary form in the GAME'S spelling (いっぱし, 恰好, ガン, くらう)
    kanji           the usual kanji spelling when `word` differs from it (一端, 格好, 食らう) or ""
    reading         dictionary reading (hiragana)
    pos             learner-facing part of speech (noun, verb, ..., noise)
    kind            word | phrase | compound | name | term | noise
    candidates      ["(pos[, headword]) gloss; gloss", ...] for the polish stage
    meaning         fixed meaning for curated units (names, terms, compounds), else ""
    known           True if the learner already knows it (base vocab or taught earlier)
    why             short trace of the rule that produced it (for review lists)
}

Rules, in order (each one is a reported deck error, see tests/cases.json):
 1. Curated spans first: names (data/names_curated.json major, data/minor_names.json minor),
    yakuza terms (data/yakuza_terms.json), compounds (data/compounds.json); longest wins.
    Before them, kanji with a bracketed reading are one unit: 埠頭（ふとう） is 埠頭, and
    拳銃（チャカ） teaches チャカ, the word actually said.
 2. Katakana re-parse: accented speech writes grammar in katakana (払いマセン, ないカ,
    タダシ). Each katakana stretch is re-parsed in hiragana; where that reads as grammar, a
    known word, or turns a "name"/noun into a conjunction/pronoun, the hiragana reading wins.
 3. Token repairs: 信ずる->信じる when the text says じ; Kansai とる (= ている) misread as a
    〜取る verb (寝とれ, 見とる); verbs cut at a small っ (くらった, ビビった); っと adverbs
    (ビシっと); katakana words the tokenizer split (ウィー|ビング, スラッ|パー) are one word
    or a fragment, never two.
 4. Phrases and compounds: adjacent tokens that JMdict knows as one word (一度, 事務所,
    格闘家, サマになる, 腹(を)割って話す, すまん, 親っさん). Known whole -> the parts are
    known. Unknown whole containing a new part -> teach the whole. All parts known but the
    whole unknown -> left alone (transparent; curate in compounds.json if it should teach).
 5. Dictionary entry by spelling AND reading AND part of speech (ガン=gun not 癌, 一端 read
    いっぱし, 度 read ど, ワシ=儂, フッ the interjection not the prefix 吹っ).
 6. Noises (フッ, チッ, おうおう): kept as cards (user's choice), marked kind=noise so the
    polish stage writes a sound gloss.
"""
import os, re, json
import fugashi
from lexicon import lexicon, hira, norm_reading, has_reading, pos_fits, candidates, gloss_pos

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
CONTENT = {"名詞", "動詞", "形容詞", "形状詞", "副詞", "代名詞", "接続詞", "連体詞"}
SKIP_POS2 = {"固有名詞", "数詞", "非自立可能"}
STOPLEMMA = set("そう こう ああ どう よう もの こと の ん さん ちゃん くん さ ため 方 事 物 訳 為".split())
FUNC = {"助詞", "助動詞", "接尾辞", "補助記号", "記号", "空白"}
KATA_RE = re.compile(r"^[ァ-ヶー・ッ]+$")
KANA_RE = re.compile(r"^[ぁ-んァ-ヶーッっ～〜]+$")
PRIORITY = {"代名詞": "pn", "接続詞": "conj", "感動詞": "int", "副詞": "adv", "動詞": "v",
            "形容詞": "adj-i", "形状詞": "adj-na", "連体詞": "adj-pn"}

_tagger = None
def tagger():
    global _tagger
    if _tagger is None:
        _tagger = fugashi.Tagger()
    return _tagger

def _load(name, default):
    p = os.path.join(DATA, name)
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else default

# ---------------------------------------------------------------- knowledge
class Knowledge:
    """What the learner knows: base vocab (known_words.json pairs/words/readings),
    pretaught Ch0/minigame terms, blocked fragments, and words taught by earlier cards."""
    def __init__(self, base=True, pretaught=True):
        k = _load("known_words.json", {"words": [], "readings": [], "pairs": []}) if base else \
            {"words": [], "readings": [], "pairs": []}
        self.words = set(k["words"])
        self.readings = {norm_reading(r) for r in k["readings"]}
        self.pairs = {(w, norm_reading(r)) for w, r in k.get("pairs", [])}
        if pretaught:
            pre = _load("pretaught_words.json", {"words": [], "readings": []})
            for w in pre["words"]:
                self.words.add(w)
            self.pre_readings = {norm_reading(r) for r in pre["readings"]}
        else:
            self.pre_readings = set()
        # basics the N5/N4 decks never list on their own (この, その): known from the start
        self.words.update(w for w in _load("basic_known.json", {}).get("words", []))
        self.block = set()
        for e in _load("name_block.json", []):
            if e.get("surface"):
                self.block.add(e["surface"])
        self.taught = {}                      # (word, reading) -> card id that taught it

    def copy(self):
        k = Knowledge.__new__(Knowledge)
        k.__dict__ = {a: (set(v) if isinstance(v, set) else dict(v) if isinstance(v, dict) else v)
                      for a, v in self.__dict__.items()}
        return k

    def learn(self, unit, by):
        self.taught[(unit["word"], norm_reading(unit["reading"]))] = by
        self.taught[(hira(unit["word"]), norm_reading(unit["reading"]))] = by    # フッ = ふっ
        if unit.get("kanji"):
            self.taught[(unit["kanji"], norm_reading(unit["reading"]))] = by

    def knows(self, forms, reading, kana_written=False, entry_forms=()):
        r = norm_reading(reading) if reading else ""
        for f in forms:
            if not f:
                continue
            if f in self.block or (f, r) in self.pairs or (f, r) in self.taught                     or (hira(f), r) in self.taught:
                return True
            if f in self.words:
                return True
        for f in entry_forms:                 # other spellings of the SAME word: need the reading
            if (f, r) in self.pairs or (f, r) in self.taught:
                return True
        # a kana-written word matched by reading alone (やる for 遣る) -- only when the dictionary
        # entry is unknown: with the entry in hand, すむ (済む) must not pass as 住む
        if kana_written and r and not entry_forms and (r in self.readings or r in self.pre_readings):
            return True
        if kana_written and r and entry_forms and r in self.pre_readings and \
                any(f in self.words for f in entry_forms):
            return True
        return False

# ---------------------------------------------------------------- curated spans
_CURATED = None
def curated():
    """[(surface, unit-template)] longest first: names, minor names, terms, compounds."""
    global _CURATED
    if _CURATED is None:
        out = []
        for n in _load("names_curated.json", []):
            for s in [n["word"]] + n.get("aliases", []):
                out.append((s, {"word": n["word"], "reading": n["reading"], "kind": "name",
                                "pos": "name", "meaning": n.get("meaning", ""), "known": True,
                                "why": "names deck"}))
        for n in _load("minor_names.json", []):
            for s in n.get("match", [n["word"]]):
                out.append((s, {"word": n["word"], "reading": n["reading"], "kind": "name",
                                "pos": "name", "meaning": n["meaning"], "known": False,
                                "why": "minor name"}))
        for w, e in _load("yakuza_terms.json", {}).items():
            for s in e.get("match", [w]):
                out.append((s, {"word": w, "reading": e["reading"], "kind": "term",
                                "pos": e.get("pos", "noun"), "meaning": e["meaning"],
                                "known": False, "why": "yakuza term"}))
        for s in _load("noises.json", {}).get("spans", []):           # フ～ン: several tokens
            out.append((s, {"word": s, "reading": hira(s), "kind": "noise", "pos": "noise",
                            "meaning": "", "known": False, "counts": False, "why": "noises.json"}))
        for w, e in _load("compounds.json", {}).items():
            canon = e.get("alias", w)
            for s in e.get("match", [w]):
                out.append((s, {"word": canon, "reading": e.get("reading", ""), "kind": "compound",
                                "pos": e.get("pos", "noun"), "meaning": e.get("meaning", ""),
                                "known": False, "why": "compounds.json",
                                "skip_lines": e.get("skip_lines", [])}))
        out.sort(key=lambda x: -len(x[0]))
        _CURATED = out
    return _CURATED

def phrase_rules():
    return _load("phrase_rules.json", {"reject": [], "accept": []})

_HIDDEN = None
def hidden_homophones():
    """{(word, reading)} the loose known test must not pass (欲 よく is not よく 'well')."""
    global _HIDDEN
    if _HIDDEN is None:
        _HIDDEN = {(w, norm_reading(r)) for w, r in _load("hidden_homophones.json", {}).get("words", {}).items()}
    return _HIDDEN

# kanji with what's said written after them in brackets: furigana (禍（わざわい）, 埠頭（ふとう）)
# or, when the bracket isn't a reading of the kanji, the spoken word itself, the kanji glossing
# it (拳銃（チャカ）, 小指（エンコ）, 標的（マト）)
BRACKET = re.compile(r"([一-龯々]+)（([ぁ-んァ-ヶー]+)）")

def _bracketed(text, toks, know):
    """Rule 1a: each kanji（reading） is one unit, the bracket included. The word is the
    bracket's: a yakuza term, else JMdict's noun (names like 飛虎（フェイフウ） are left alone)."""
    lex, out = lexicon(), []
    for m in BRACKET.finditer(text):
        k, r = m.groups()
        if not any(t["s"] == m.start() for t in toks):
            continue
        span = dict(start=m.start(), end=m.end(), surface=m.group(0), counts=True, why="bracketed reading")
        term = next((tmpl for s, tmpl in curated() if s == r and tmpl["kind"] == "term"), None)
        if term:
            out.append(dict(term, **span, kanji=k, candidates=[],
                            known=know.knows([term["word"]], term["reading"])))
            continue
        es = [e for e in lex.forms(k) if any(norm_reading(x) == norm_reading(r) for x in e["kana"])]
        word, kanji = k, ""
        if not es:
            es = [e for e in lex.forms(r) or lex.forms(hira(r))
                  if any(p == "n" for s in e["senses"] for p in s["pos"])]
            word, kanji = r, k
        if not es:
            continue
        e0 = es[0]
        reading = r if _is_kata(r) and _is_kata(e0["kana"][0]) else hira(r)
        out.append(dict(span, word=word, kanji=kanji, reading=reading, kind="word",
                        pos=gloss_pos([p for s in e0["senses"] for p in s["pos"]]),
                        candidates=candidates(es), meaning="", forms=e0["kanji"] + e0["kana"] + [k],
                        lemma=word, readings=list(e0["kana"]),
                        known=know.knows([word, k], reading, kana_written=bool(KANA_RE.match(word)),
                                         entry_forms=e0["kanji"] + e0["kana"])))
    return out

# ---------------------------------------------------------------- tokens
def _tokens(text):
    out, pos = [], 0
    for t in tagger()(text):
        s = text.find(t.surface, pos)
        if s < 0:
            s = pos
        f = t.feature
        out.append({"s": s, "e": s + len(t.surface), "surf": t.surface,
                    "lemma": re.sub(r"-.*$", "", f.lemma or t.surface),
                    "orth": f.orthBase or t.surface, "kana": hira(f.kana or ""),
                    "lform": hira(f.lForm or ""), "p1": f.pos1, "p2": f.pos2, "p3": f.pos3,
                    "ctype": f.cType or "", "cform": f.cForm or "", "why": []})
        pos = s + len(t.surface)
    return out

def _is_kata(s):
    return bool(KATA_RE.match(s))

def _katakana_reparse(text, toks, know):
    """Rule 2: re-read katakana stretches in hiragana where that is clearly right."""
    if not any(_is_kata(t["surf"]) for t in toks):
        return toks
    htoks = _tokens(hira(text))
    out, i = [], 0
    while i < len(toks):
        t = toks[i]
        if not _is_kata(t["surf"]):
            out.append(t); i += 1; continue
        # smallest stretch [a, b) on which both parses have token boundaries
        a, b = t["s"], t["e"]
        while True:
            hs = [h for h in htoks if h["s"] < b and a < h["e"]]
            os_ = [o for o in toks if o["s"] < b and a < o["e"]]
            na, nb = min([a] + [h["s"] for h in hs] + [o["s"] for o in os_]), \
                     max([b] + [h["e"] for h in hs] + [o["e"] for o in os_])
            if (na, nb) == (a, b):
                break
            a, b = na, nb
        span_o = [o for o in toks if a <= o["s"] and o["e"] <= b]
        span_h = [h for h in htoks if a <= h["s"] and h["e"] <= b]
        while out and out[-1]["e"] > a:       # the stretch can reach back over tokens already kept
            out.pop()
        nxt_i = next((k for k, o in enumerate(toks) if o["s"] >= b), len(toks))
        if any(not _is_kata(o["surf"]) and o["p1"] not in FUNC for o in span_o):
            out.extend(span_o); i = nxt_i; continue            # mixed with other words: leave it
        same_cut = [(o["s"], o["e"]) for o in span_o] == [(h["s"], h["e"]) for h in span_h]
        # a genuine katakana word (チャンス, ノー, ムショ, チャラ) keeps its katakana reading
        loan = any(len(o["surf"]) > 1 and _kata_word(o["surf"]) for o in span_o if o["p1"] not in FUNC)
        use = False
        if loan and not (same_cut and len(span_h) == 1 and (
                span_o[0]["p2"] == "固有名詞" or span_h[0]["p1"] in ("代名詞", "接続詞"))):
            pass
        elif all(h["p1"] in FUNC for h in span_h) and not all(o["p1"] in FUNC for o in span_o)                 and all(len(o["surf"]) <= 3 for o in span_o):
            use, why = True, "katakana grammar"                # マセン, カ
        elif same_cut and len(span_h) == 1:
            o, h = span_o[0], span_h[0]
            if o["p2"] == "固有名詞" and h["p1"] in CONTENT | {"感動詞"} and h["p2"] != "固有名詞" \
                    and lexicon().forms(h["lemma"]) and not o["surf"] in _name_surfaces():
                use, why = True, "katakana 'name' is a word"   # タダシ = ただし
            elif o["p1"] == "名詞" and h["p1"] in ("代名詞", "接続詞", "感動詞"):
                use, why = True, "katakana pronoun"            # ワシ = わし
        elif not same_cut and all(h["p1"] in FUNC or know.knows(
                [h["orth"], h["lemma"]], h["lform"], kana_written=True) for h in span_h if h["p1"] not in FUNC) \
                and any(o["p1"] in CONTENT for o in span_o):
            use, why = True, "katakana re-cut"
        if use:
            for h in span_h:
                h = dict(h, surf=text[h["s"]:h["e"]], why=h["why"] + [why])
                out.append(h)
        else:
            out.extend(span_o)
        i = nxt_i
    return out

def _kata_word(s):
    """JMdict spells some word exactly like this katakana (as one of its kana forms)."""
    return any(s in e["kana"] for e in lexicon().forms(s))

_NAMES = None
def _name_surfaces():
    global _NAMES
    if _NAMES is None:
        _NAMES = {s for s, u in curated() if u["kind"] == "name"}
    return _NAMES

VERB_ENDS = {"る": ("v5r", "v1"), "う": ("v5u",), "つ": ("v5t",)}

def _repair(text, toks, know):
    """Rule 3: token-level repairs."""
    lex = lexicon()
    out = []
    i = 0
    while i < len(toks):
        t = dict(toks[i]); nxt = toks[i + 1] if i + 1 < len(toks) else None
        # Kansai とる (= ている) read as a 〜取る compound: 寝とれ, 見とる, (転々と)しとった
        if t["p1"] == "動詞" and t["lemma"].endswith("取る") and "取" not in t["surf"] \
                and "と" in t["surf"][1:]:
            k = t["surf"].rindex("と")
            stem = t["surf"][:k]
            sub = [x for x in _tokens(stem + "て")][:-1]
            # Kansai ている on an ichidan/する/来る stem (見|とる, 寝|とれ, し|とった); a godan
            # stem would be 買う|とる, so 買いとる is the real verb 買い取る
            if sub and sub[-1]["p1"] == "動詞" and sub[-1]["ctype"].startswith(
                    ("上一段", "下一段", "サ行変格", "カ行変格")):
                for x in sub:
                    out.append(dict(x, s=t["s"] + x["s"], e=t["s"] + x["e"], why=["Kansai とる split"]))
                out.append({"s": t["s"] + k, "e": t["e"], "surf": t["surf"][k:], "lemma": "とる",
                            "orth": "とる", "kana": hira(t["surf"][k:]), "lform": "とる",
                            "p1": "助動詞", "p2": "*", "p3": "*", "ctype": "", "cform": "",
                            "why": ["Kansai とる = ている"]})
                i += 1; continue
        # verb cut at a small っ: くらっ|た, ビビっ|た (a token the tagger made an adverb/noun;
        # never grammar like ちゃっ|た, やがっ|た, だっ|た)
        if t["surf"][-1:] in "っッ" and len(t["surf"]) >= 2 and nxt and nxt["surf"][:1] in "たてだで" \
                and t["p1"] in ("副詞", "名詞", "形状詞", "感動詞") and KANA_RE.match(t["surf"]):
            stem = hira(t["surf"][:-1])
            for end, tags in VERB_ENDS.items():
                es = [e for e in lex.forms(stem + end)
                      if any(p.startswith(tags) for s in e["senses"] for p in s["pos"])]
                if es:
                    head = es[0]["kanji"][0] if es[0]["kanji"] else es[0]["kana"][0]
                    written = (t["surf"][:-1] + end) if not _is_kata(t["surf"]) else t["surf"][:-1] + end
                    t.update(p1="動詞", p2="一般", lemma=head, orth=written, kana=stem + end,
                             lform=stem + end, why=t["why"] + ["verb cut at っ"])
                    break
        # っと adverbs: ビシっ|と, パーっ|と
        if t["surf"][-1:] in "っッ" and nxt and nxt["surf"] == "と" and t["p1"] in ("副詞", "名詞", "感動詞"):
            form = t["surf"] + "と"
            es = [e for e in lex.forms(form) if any("adv" in p for s in e["senses"] for p in s["pos"])]
            if es:
                t.update(e=nxt["e"], surf=form, lemma=form, orth=form, kana=hira(form),
                         lform=hira(form), p1="副詞", p2="*", why=t["why"] + ["っと adverb"])
                out.append(t); i += 2; continue
        out.append(t); i += 1
    # katakana words split by the tokenizer: merge if JMdict knows the whole (オッ|サン,
    # ブルー|シート), else fragments (ウィー|ビング, スラッ|パー); a curated name splits the run
    # (バッカス|ストップ)
    names = _name_surfaces()
    res, i = [], 0
    while i < len(out):
        j = i
        while j + 1 < len(out) and _is_kata(out[j]["surf"]) and _is_kata(out[j + 1]["surf"]) \
                and out[j]["e"] == out[j + 1]["s"] and out[j]["p1"] not in FUNC - {"接尾辞"} \
                and out[j + 1]["p1"] not in FUNC - {"接尾辞"} \
                and out[j]["surf"] not in names and out[j + 1]["surf"] not in names:
            j += 1
        if j > i and all(x["p1"] in FUNC for x in out[i + 1:j + 1]) and \
                not lexicon().forms("".join(x["surf"] for x in out[i:j + 1])):
            j = i                              # word + katakana suffix that isn't one word
        if j > i and out[i]["p1"] in FUNC:
            j = i
        if j == i:
            res.append(out[i]); i += 1; continue
        run = out[i:j + 1]
        whole = "".join(x["surf"] for x in run)
        if lex.forms(whole):
            res.append(dict(run[0], e=run[-1]["e"], surf=whole, lemma=whole, orth=whole,
                            kana=hira(whole), lform=hira(whole), p1="名詞", p2="普通名詞",
                            why=["katakana word rejoined"]))
        elif any(x["p2"] == "固有名詞" for x in run) or any(x["surf"][-1] in "ッ" for x in run[:-1]):
            for x in run:
                res.append(dict(x, p2="fragment", why=x["why"] + [f"fragment of {whole}"]))
        else:
            res.extend(run)
        i = j + 1
    for t in res:
        # 信じ(たい): unidic files every 〜じる verb under the literary 〜ずる
        if t["p1"] == "動詞" and t["orth"].endswith("ずる") and "じ" in t["surf"]:
            t["orth"] = t["orth"][:-2] + "じる"
            t["lform"] = t["lform"][:-2] + "じる" if t["lform"].endswith("ずる") else t["lform"]
            t["lemma"] = t["orth"]; t["why"] = t["why"] + ["ずる->じる"]
    return res

# ---------------------------------------------------------------- units
def _content(t, before):
    """Is this token a word of its own? Some are words but never COUNT as a line's new word
    (t["nocount"]): a card that already teaches one keeps it, but none is ever inserted."""
    if t["p1"] not in CONTENT or t["p2"] == "fragment":
        return False
    if re.search(r"[0-9０-９]", t["surf"]):
        return False
    if t["p2"] == "助動詞語幹":
        t["nocount"] = "grammar stem"                                # みたい, よう(だ)
    if before and before["p2"] == "数詞":
        t["nocount"] = "counter"                                     # 一|坪, ８|割
    if _is_kata(t["surf"]) and t.get("next_surf") in ("さん", "ちゃん", "君", "くん", "様"):
        t["nocount"] = "a name (+さん)"                              # サク|さん
    if t["p2"] in SKIP_POS2:
        if t["p2"] != "非自立可能":
            return False
        # a verb that can also be a helper counts unless it follows a verb/te-form/aux
        if t["p1"] != "動詞" or (before and (before["p1"] in ("動詞", "助動詞", "形容詞", "接頭辞")
                                            or before["surf"] in ("て", "で"))):
            return False
    if t["lemma"] in STOPLEMMA:
        return False
    return True

def _rank(entries, written, pos1):
    pri = PRIORITY.get(pos1)
    def key(e):
        first_kana = e["kana"][0] if e["kana"] else ""
        return (
            0 if (_is_kata(written) and first_kana == written) or written in e["kanji"] else 1,
            0 if pri and any(p.startswith(pri) for s in e["senses"] for p in s["pos"]) else 1,
            0 if written in e["kana"] or written in e["kanji"] else 1,
            0 if e["common"] else 1)
    return sorted(entries, key=key)

def _entries(t):
    """Rule 5: the JMdict entries this token can be, best first, and the spelling that found
    them (the written form, or the lemma when JMdict lacks it: 打て -> 打つ, not 打てる)."""
    lex = lexicon()
    written, reading = t["orth"], t["lform"] or t["kana"]
    for forms in ([written], [t["lemma"]], [hira(written)] if KANA_RE.match(written) else []):
        es = []
        for f in forms:
            es += [e for e in lex.forms(f) if e not in es]
        if reading:
            es = [e for e in es if has_reading(e, reading) or has_reading(e, t["kana"])]
        if es:
            fit = [e for e in es if pos_fits(e, t["p1"])]
            t["found_by"] = forms[0]
            return _rank(fit or es, forms[0], t["p1"]), bool(fit)
    return [], False

def _noise(t):
    s = t["surf"]
    if (hira(s) in _noises() or s in _noises()) and (
            t["p1"] in ("感動詞", "副詞") or t.get("next_p1") in (None, "補助記号", "空白")):
        return True                            # not ちっ|た inside ちったあ
    # a short sound standing on its own (フッ、 チッ…… うぉっ！), not a word running on (コワー|い)
    return t["p1"] in ("副詞", "名詞", "感動詞") and KANA_RE.match(s) and len(s) <= 3 \
        and not (len(s) > 1 and _kata_word(s)) \
        and s[-1] in "っッー～〜" and t.get("next_p1") in (None, "補助記号", "空白") \
        and not lexicon().forms(s[:-1] + "と")

_NOISES = None
def _noises():
    global _NOISES
    if _NOISES is None:
        _NOISES = set(_load("noises.json", {}).get("noises", []))
    return _NOISES

def _unit(t, entries, kind, why, know, start=None, end=None, surface=None, text=None):
    e0 = entries[0] if entries else None
    written = t["orth"] if t["p1"] in ("動詞", "形容詞") else t["surf"]
    if t["p1"] in ("動詞", "形容詞") and t.get("found_by") == t["lemma"] != t["orth"] \
            and e0 and t["lemma"] in e0["kanji"] + e0["kana"]:
        written = t["lemma"]                   # potential form 打てる -> the verb 打つ
    reading = ""
    if e0:
        rs = [k for k in e0["kana"] if norm_reading(k) in (norm_reading(t["lform"]), norm_reading(t["kana"]))]
        reading = rs[0] if rs else e0["kana"][0]
        # a loanword keeps its katakana reading (オープン, not おーぷん); a native word written in
        # katakana for effect reads in hiragana (ワシ わし) -- JMdict's primary kana tells them apart
        loan = _is_kata(e0["kana"][0]) if e0["kana"] else False
        reading = (written if written in e0["kana"] else reading) if loan and _is_kata(written) \
            else hira(reading)
        if re.fullmatch(r"[ぁ-んー]+", written) and written in map(hira, e0["kana"]) \
                and t["p1"] not in ("動詞", "形容詞"):
            reading = written                  # a hiragana word reads as written: そっち, not 其方's そちら
    reading = reading or t["lform"] or t["kana"]
    kanji = ""
    if e0 and e0["kanji"] and written not in e0["kanji"]:
        kanji = e0["kanji"][0]
    elif e0 and not e0["kanji"] and t["lemma"] != written and re.search(r"[一-龯]", t["lemma"]) \
            and t["lemma"] not in [k for x in entries for k in x["kanji"]]:
        kanji = ""
    if kind == "noise":                        # a sound is just itself: no 往々 beside おうおう,
        kanji, reading = "", written           # no チェッ reading on チッ
    forms = [written, t["orth"], t["lemma"]] if kind != "noise" else [written]
    known = know.knows(forms, reading, kana_written=bool(KANA_RE.match(written)),
                       entry_forms=(e0["kanji"] + e0["kana"]) if e0 else ())
    return {"start": t["s"] if start is None else start, "end": t["e"] if end is None else end,
            "surface": surface or t["surf"], "word": written, "kanji": kanji, "reading": reading,
            "pos": "noise" if kind == "noise" else (gloss_pos([p for s in e0["senses"] for p in s["pos"]]) if e0 else ""),
            "kind": kind, "candidates": candidates(entries, t["p1"] if kind != "noise" else None),
            "meaning": "", "known": known, "why": "; ".join(t["why"] + ([why] if why else [])),
            "forms": (e0["kanji"] + e0["kana"]) if e0 else [], "lemma": t["lemma"],
            "readings": list(e0["kana"]) if e0 else []}

def _phrase(text, atoms, i, know, content_new):
    """Rule 4: the longest JMdict word starting at atom i, as (j, entries, form, kind)."""
    lex = lexicon()
    rules = phrase_rules()
    for j in range(min(len(atoms), i + 6), i + 1, -1):
        span = atoms[i:j]
        if any(a["p1"] in ("補助記号", "空白") for a in span):
            continue
        first, last = span[0], span[-1]
        if first["p1"] in FUNC:
            continue
        tail = span[1:]
        surf = text[first["s"]:last["e"]]
        accepted = surf in rules["accept"]
        # a word plus particles (真っ先|に, 勝手|に, 助け|て, よせ|よ) or plus its own endings
        # (モテ|ない, ふざけ|んな) is that word, not a phrase -- unless listed in phrase_rules
        if not accepted and all(a["p1"] in ("助詞", "助動詞") for a in tail) and (
                len(tail) == 1 or first["p1"] == "動詞" or all(a["p1"] == "助詞" for a in tail)):
            continue                                  # (a noun + particle + negative is fine: しょうがない)
        base = text[first["s"]:last["s"]] + last["orth"] if last["p1"] in ("動詞", "形容詞", "助動詞") else surf
        kana = "".join(a["kana"] for a in span)
        found = None
        # a span ending in a verb matches in dictionary form only: 真似し(やがる) is 真似+する,
        # not 真似し "copycat"; ナンパし(放題) is not 軟派師
        tries = ((base, False), (base, True)) if last["p1"] == "動詞" and base != surf else \
            ((surf, False), (base, False), (surf, True), (base, True))
        for form, dropped in tries:
            es = lex.forms(form, dropped=dropped)
            if es and re.search(r"[ァ-ヶ]", form) and form not in sum((e["kanji"] + e["kana"] for e in es), []):
                es = [e for e in es if not e["kanji"]]    # matched only via hiragana: kana words only
            if es:
                found = (es, form, not dropped); break
        if not found:
            # a contracted word + suffix that only JMdict's kana knows: 親っ|さん = おやっさん
            if len(span) == 2 and span[1]["p1"] == "接尾辞" and first["kana"] != first["lform"]:
                es = [e for e in lex.kana(kana) if not e["kanji"]]
                if es:
                    found = (es, base, True)
        if not found:
            continue
        es, form, as_written = found
        if form in rules["reject"] or surf in rules["reject"]:
            continue
        if all(a["p1"] in FUNC for a in span[1:]) and span[-1]["p1"] != "接尾辞" and form != surf \
                and not (len(span) == 2 and span[1]["p1"] == "助動詞"):
            continue                                  # a word + its own endings, not a phrase
        if any(set(p for s in e["senses"] for p in s["pos"]) <= {"exp", "prt", "aux", "aux-v", "cop"}
               and all(a["p1"] in FUNC | {"動詞"} and a["p2"] == "非自立可能" or a["p1"] in FUNC for a in span[1:])
               and first["p1"] in ("動詞",) for e in es) and len(span) > 2:
            continue
        return j, es, form, as_written
    return None

_STOP = set("the a an to of in on at for and or be is are as by with one's someone something "
             "oneself (e.g. etc. it that this from into up out".split())

def _stems(glosses):
    words = re.findall(r"[a-z]+", " ".join(glosses).lower())
    return {w[:5] for w in words if len(w) >= 4 and w not in _STOP}

def _transparent(entries, new_parts, span):
    """A phrase whose meaning shows in its new word's own meanings (覚悟を決める "to be
    resolved" ~ 覚悟 "resolution") is learned as that word; an idiom (サマになる, シラを切る,
    水に流す) shares nothing with its parts and is taught whole. Compounds (prefix/suffix,
    格闘家) are always taught whole -- the user's compound rule."""
    if all(a["p1"] in ("名詞", "接頭辞", "接尾辞") for a in span):
        return False
    phrase = _stems(g for e in entries[:1] for s in e["senses"] for g in s["glosses"])
    # a part matching several dictionary entries (しょう: 商, 性, 賞 ...) is a misread, not a
    # word whose meaning the phrase repeats
    if any("," in (re.match(r"^\(([^)]*)\)", c) or [None, ""])[1] for u in new_parts for c in u["candidates"]):
        return False
    part = _stems(re.sub(r"^\([^)]*\)\s*", "", c) for u in new_parts for c in u["candidates"])
    return bool(phrase & part)

def analyze(text, know=None, keep_known=True):
    """All units of a line, in order (known ones included, flagged known=True)."""
    know = know or Knowledge()
    toks = _tokens(text)
    toks = _katakana_reparse(text, toks, know)
    toks = _repair(text, toks, know)

    # rule 1: bracketed readings, then curated spans
    brk = _bracketed(text, toks, know)
    fixed = [(u["start"], u["end"], None) for u in brk]
    for s, tmpl in curated():
        if any(x in text for x in tmpl.get("skip_lines", [])):
            continue
        for m in re.finditer(re.escape(s), text):
            if any(a < m.end() and m.start() < b for a, b, _ in fixed):
                continue
            # don't split a token: the span must sit on token boundaries
            if not any(t["s"] == m.start() for t in toks) or not any(t["e"] == m.end() for t in toks):
                continue
            fixed.append((m.start(), m.end(), tmpl))
    units = list(brk)
    for a, b, tmpl in fixed:
        if tmpl is None:
            continue
        u = {k: v for k, v in tmpl.items() if k != "skip_lines"}
        known = tmpl["known"] or know.knows([u["word"]], u["reading"])
        units.append(dict(u, start=a, end=b, surface=text[a:b], kanji="", candidates=[],
                          known=known))
    for k, t in enumerate(toks):
        nx = toks[k + 1] if k + 1 < len(toks) else None
        t["next_surf"], t["next_p1"] = (nx["surf"], nx["p1"]) if nx else (None, None)
    in_fixed = lambda t: any(a <= t["s"] < b or a < t["e"] <= b for a, b, _ in fixed)
    atoms = [t for t in toks if not in_fixed(t)]

    # per-atom "is this a new content word on its own?"
    is_content, prev = [], None
    for t in atoms:
        is_content.append(_content(t, prev)); prev = t

    i = 0
    while i < len(atoms):
        t = atoms[i]
        ph = _phrase(text, atoms, i, know, is_content) if t["p1"] not in FUNC else None
        if ph:
            j, es, form, as_written = ph
            span = atoms[i:j]
            whole_known = know.knows([form, text[span[0]["s"]:span[-1]["e"]]],
                                     es[0]["kana"][0] if es[0]["kana"] else "",
                                     entry_forms=es[0]["kanji"] + es[0]["kana"]) or \
                any(know.knows([f], k) for e in es[:1] for f in e["kanji"] + e["kana"] for k in e["kana"][:1])
            parts = []
            for k in range(i, j):
                if is_content[k]:
                    es_k, _ = _entries(atoms[k])
                    u = _unit(atoms[k], es_k, "word", "", know)
                    if atoms[k].get("nocount"):
                        u["counts"] = False
                    parts.append(u)
            new_parts = [u for u in parts if not u["known"] and u["candidates"] and u.get("counts", True)]
            if whole_known:
                units.append({"start": span[0]["s"], "end": span[-1]["e"],
                              "surface": text[span[0]["s"]:span[-1]["e"]], "word": form,
                              "kanji": "", "reading": hira(es[0]["kana"][0]) if es[0]["kana"] else "",
                              "pos": gloss_pos([p for s in es[0]["senses"] for p in s["pos"]]),
                              "kind": "compound", "candidates": candidates(es[:1]), "meaning": "",
                              "known": True, "why": f"known as {form}"})
                i = j; continue
            numeric = any(a["p2"] == "数詞" for a in span)    # 一度 may be known; ナンバー２ isn't taught
            if span[0]["p1"] == "接頭辞" and span[0]["surf"] in ("お", "ご", "御"):
                numeric = True                  # お小遣い, お気に: the word is 小遣い, 気
            accepted = form in phrase_rules()["accept"]
            if not numeric and new_parts and not accepted and _transparent(es, new_parts, span):
                new_parts = []                  # 覚悟を決める: learn 覚悟, the phrase is obvious
            if not numeric and (new_parts or accepted):
                e0 = es[0]
                # the game's spelling in dictionary form (サマになる, 親っさん); a phrase that
                # dropped a particle shows the full dictionary form (腹を割って話す)
                written = text[span[0]["s"]:span[-1]["e"]]
                opts = [f for e in es[:1] for f in e["kanji"] + e["kana"]]
                def close(f):
                    return (sum(ch in written for ch in f) / max(len(f), 1), -abs(len(f) - len(written)))
                word = form if as_written else (max(opts, key=close) if opts else form)
                reading = hira(e0["kana"][0]) if e0["kana"] else ""
                tags = [p for s in e0["senses"] for p in s["pos"]]
                kind = "phrase" if ("exp" in tags or any(a["p1"] in FUNC for a in span[1:-1])
                                    or span[-1]["p1"] in ("動詞", "形容詞", "助動詞")) else "compound"
                if all(a["p1"] in FUNC for a in span[1:]) and span[-1]["p1"] == "接尾辞":
                    kind = "compound"
                kanji = ""
                if e0["kanji"] and word not in e0["kanji"]:
                    kanji = e0["kanji"][0]
                units.append({"start": span[0]["s"], "end": span[-1]["e"], "surface": written,
                              "word": word, "kanji": kanji, "reading": reading,
                              "pos": "expression" if kind == "phrase" else gloss_pos(tags),
                              "kind": kind, "candidates": candidates(es),
                              "meaning": "", "known": know.knows([word], reading),
                              "why": f"{kind} {form} covers {', '.join(u['word'] for u in new_parts) or 'curated'}",
                              # pronoun + plural (あいつら, 俺ら) never counts: the pronoun itself is taught
                              "counts": not any(a["p1"] == "代名詞" for a in span)})
                i = j; continue
        if is_content[i]:
            es, fits = _entries(t)
            kind = "noise" if _noise(t) else "word"
            if kind == "noise":
                es = [e for e in es if any(p in ("int", "adv-to", "adv") for s in e["senses"] for p in s["pos"])
                      and (t["surf"] in e["kana"] or hira(t["surf"]) in e["kana"])]
            u = _unit(t, es, kind, "" if fits or not es else "pos mismatch", know)
            if t.get("nocount"):
                u["counts"], u["why"] = False, (u["why"] + "; " if u["why"] else "") + t["nocount"]
            if not es and kind != "noise":
                u["counts"], u["why"] = False, "not in JMdict"   # ＣＰ: keep a card, never insert
            units.append(u)
        elif t["p1"] == "感動詞" and t["p2"] != "フィラー" and KANA_RE.match(t["surf"]):
            # interjections never counted as a line's new word (they still don't), but a card
            # already teaching one (チッ) is a noise card, not a mistake
            es = [e for e in lexicon().forms(t["surf"]) if any("int" in s["pos"] for s in e["senses"])]
            u = _unit(t, es, "noise", "interjection", know)
            u["counts"] = False
            units.append(u)
        i += 1
    for u in units:
        u.setdefault("counts", True)
        u.setdefault("forms", [u["word"]] + ([u["kanji"]] if u.get("kanji") else []))
        u.setdefault("lemma", u["word"])
        # the old builder's looser test (any matching reading): used for COUNTING new words, so
        # basic words it treated as known (気, 時, 者) don't suddenly flood the decks
        u["known_loose"] = u["known"] or (u["kind"] in ("word", "noise") and (
            norm_reading(u["reading"]) in know.readings or norm_reading(u["reading"]) in know.pre_readings
            or u.get("lemma") in know.words)
            and not {(u["word"], norm_reading(u["reading"])), (u.get("kanji"), norm_reading(u["reading"]))}
                    & hidden_homophones())
    units.sort(key=lambda u: u["start"])
    return units if keep_known else [u for u in units if not u["known"]]

def new_units(text, know):
    """The units a learner with `know` doesn't know yet (what i+1 counts)."""
    seen, out = set(), []
    for u in analyze(text, know):
        if u["known"] or not u["counts"]:
            continue
        key = (u["word"], norm_reading(u["reading"]))
        if key not in seen:
            seen.add(key); out.append(u)
    return out
