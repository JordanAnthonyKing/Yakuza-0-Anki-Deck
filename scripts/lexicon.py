"""JMdict with every entry kept, indexed by every spelling and reading.

The old index (build_deck.load_jmdict) kept ONE entry per spelling, so 一端 always meant
いったん (never いっぱし), 度 always たび, ふっ always the prefix 吹っ-. Here a spelling maps
to all its entries, and lookup() narrows them by reading and part of speech.

Entry: {"id", "kanji": [..], "kana": [..], "common": bool, "uk": bool (usually kana),
        "senses": [{"pos": [..], "misc": [..], "glosses": [..]}]}
"""
import os, re, json, glob, pickle

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
CACHE = os.path.join(DATA, "lexicon.pkl")
VERSION = 3

_KATA = {chr(c): chr(c - 0x60) for c in range(0x30A1, 0x30F7)}
def hira(s):
    return "".join(_KATA.get(ch, ch) for ch in s)

_VOWEL = {}
for row in ("あかさたなはまやらわがざだばぱぁゃ", "いきしちにひみりぎじぢびぴぃ", "うくすつぬふむゆるぐずづぶぷぅゅ",
            "えけせてねへめれげぜでべぺぇ", "おこそとのほもよろをごぞどぼぽぉょ"):
    for ch in row:
        _VOWEL[ch] = row[0]
def norm_reading(s):
    """Reading compare key: hiragana, long-vowel mark spelled out, うう/おう merged
    (ショーコ = しょうこ, かっこ ~ かっこう is NOT merged: different length)."""
    s = hira(s)
    out = ""
    for ch in s:
        if ch == "ー" and out:
            v = _VOWEL.get(out[-1], "")
            ch = {"あ": "あ", "い": "い", "う": "う", "え": "い", "お": "う"}.get(v, "")
        out += ch
    return out

# particles colloquial speech drops inside set phrases (腹を割る -> 腹割って)
_DROP = re.compile(r"(?<=[一-龯々ぁ-んァ-ヶ])[をがに](?=[一-龯々ぁ-んァ-ヶ])")

class Lexicon:
    def __init__(self, entries):
        self.entries = entries
        self.by_form, self.by_kana, self.by_dropped = {}, {}, {}
        for i, e in enumerate(entries):
            for f in e["kanji"] + e["kana"]:
                self.by_form.setdefault(f, []).append(i)
                d = _DROP.sub("", f)
                if d != f:
                    self.by_dropped.setdefault(d, []).append(i)
            for k in e["kana"]:
                self.by_kana.setdefault(norm_reading(k), []).append(i)

    def forms(self, form, dropped=False):
        """Entries spelled exactly `form` (or its hiragana form; optionally with a dropped
        を/が/に), most common first."""
        ids = list(self.by_form.get(form, []))
        h = hira(form)
        if h != form:
            ids += [i for i in self.by_form.get(h, []) if i not in ids]
        if dropped:
            for f in (form, h):
                ids += [i for i in self.by_dropped.get(f, []) if i not in ids]
        return sorted((self.entries[i] for i in ids), key=lambda e: not e["common"])

    def kana(self, reading):
        return [self.entries[i] for i in self.by_kana.get(norm_reading(reading), [])]

def has_reading(entry, reading):
    r = norm_reading(reading)
    return any(norm_reading(k) == r for k in entry["kana"])

POS_OK = {   # unidic pos1 -> JMdict pos tag prefixes a standalone token can be
    "名詞": ("n", "adj-no", "adj-na", "vs", "exp", "pn", "adv", "int", "suf", "ctr"),
    "代名詞": ("pn", "n"),
    "動詞": ("v", "exp", "aux-v"),
    "形容詞": ("adj-i", "adj-ix", "exp"),
    "形状詞": ("adj-na", "adj-t", "adj-no", "adj-f", "n", "adv", "adv-to"),
    "副詞": ("adv", "adv-to", "int", "adj-na", "adj-no", "n", "exp", "adj-t"),
    "接続詞": ("conj", "exp", "adv"),
    "感動詞": ("int", "exp"),
    "連体詞": ("adj-pn", "pn", "exp"),
}

def pos_fits(entry, pos1):
    ok = POS_OK.get(pos1)
    if not ok:
        return True
    return any(t.startswith(ok) and t not in ("n-pref", "n-suf") for s in entry["senses"] for t in s["pos"])

def gloss_pos(tags):
    if any(t.startswith("v") for t in tags): return "verb"
    if any(t.startswith("adj-i") for t in tags): return "i-adjective"
    if any(t.startswith("adj-na") for t in tags): return "na-adjective"
    if any(t in ("adv", "adv-to") for t in tags): return "adverb"
    if "pn" in tags: return "pronoun"
    if "conj" in tags: return "conjunction"
    if "int" in tags: return "interjection"
    if "adj-pn" in tags: return "adnominal"
    if "exp" in tags: return "expression"
    if any(t.startswith("n") for t in tags): return "noun"
    return tags[0] if tags else ""

def candidates(entries, pos1=None):
    """Candidate sense strings, prefixed with part of speech (and the headword when several
    entries compete, so the polish stage can pick the right word)."""
    out = []
    many = len(entries) > 1
    for e in entries:
        head = f"{e['kanji'][0]}・{e['kana'][0]}" if e["kanji"] and e["kana"] else (e["kanji"] or e["kana"])[0]
        for s in e["senses"][:6]:
            if pos1 and POS_OK.get(pos1) and not any(t.startswith(POS_OK[pos1]) for t in s["pos"]):
                continue
            tag = gloss_pos(s["pos"])
            out.append(f"({tag}{', ' + head if many else ''}) " + "; ".join(s["glosses"][:4]))
    return out

def _build():
    jf = [x for x in glob.glob(os.path.join(DATA, "jmdict-eng*.json")) if not x.endswith("zip")][0]
    d = json.load(open(jf, encoding="utf-8"))
    entries = []
    for w in d["words"]:
        senses = []
        last_pos = []
        for s in w["sense"]:
            gl = [g["text"] for g in s.get("gloss", []) if g.get("lang", "eng") == "eng"]
            pos = s.get("partOfSpeech") or last_pos      # JMdict omits a repeated pos
            last_pos = pos
            if gl:
                senses.append({"pos": pos, "misc": s.get("misc", []), "glosses": gl})
        if not senses:
            continue
        kanji = [k["text"] for k in w.get("kanji", []) if "sK" not in k.get("tags", [])]
        kana = [k["text"] for k in w.get("kana", []) if "sk" not in k.get("tags", [])]
        entries.append({
            "id": w["id"], "kanji": kanji, "kana": kana,
            "common": any(k.get("common") for k in w.get("kanji", []) + w.get("kana", [])),
            "uk": bool(senses) and "uk" in senses[0]["misc"],
            "senses": senses})
    return entries

_LEX = None
def lexicon():
    global _LEX
    if _LEX is None:
        if os.path.exists(CACHE):
            v, entries = pickle.load(open(CACHE, "rb"))
            if v != VERSION:
                entries = None
        else:
            entries = None
        if entries is None:
            entries = _build()
            pickle.dump((VERSION, entries), open(CACHE, "wb"))
        _LEX = Lexicon(entries)
    return _LEX
