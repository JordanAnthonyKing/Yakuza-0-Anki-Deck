"""Extract the 'known' vocabulary set from the JLPT N5/N4 .apkg decks.
Field [4] = headword (strip trailing [n]); field [5] furigana; field [8] meaning.
Only the N5 and N4 decks count -- the repo root also holds N3-N1 and unrelated decks.

Headwords can list alternatives (有る・在る) or be phrases (電話を掛ける, 頭がいい): each
alternative is added, and a phrase also adds its final word after を/が/に (掛ける, いい).

The decks also teach many words only inside a longer headword: 男 in 男の人, 客 in お客さん,
自分 in 自分で. Those parts are derived too -- split at の, the polite お/ご/御 and さん/様
stripped, a trailing で/に/も/は dropped -- but only when JMdict has the part WITH the reading
the deck's furigana gives it: お客さん -> 客 きゃく is kept, お腹 -> 腹 is not (腹 is はら, お腹
is おなか), 御飯 -> 飯 is not (めし is a different word to learn).

Save data/known_words.json = {"words": [...], "readings": [...],
                              "pairs": [[word, reading], ...]}   # pairs: exact identity
Usage: python build_known.py [out.json]
"""
import zipfile, sqlite3, tempfile, os, glob, re, json, sys
import zstandard as zstd
from lexicon import lexicon, has_reading, hira

REPO = r"C:\Users\jordan\repos\yakuza"
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(REPO, "data", "known_words.json")
KNOWN_DECKS = ["*JLPT Tango N5*.apkg", "*JLPT Tango N4*.apkg"]
PHRASE = re.compile(r"^.+[をがに](.+)$")
PAREN = re.compile(r"[（(＜<][^）)＞>]*[）)＞>]")
WORDLIKE = re.compile(r"[ぁ-んァ-ヶー一-龯々]{2,}|[一-龯々]")   # drops fragments like "]" or "る"
KANA = re.compile(r"[ぁ-んァ-ヶー]")
PREFIX, SUFFIX, PARTICLE = ("お", "ご", "御"), ("さん", "様", "さま"), ("で", "に", "も", "は")

def notes(apkg):
    with zipfile.ZipFile(apkg) as z:
        raw = z.read("collection.anki21b")
    data = zstd.ZstdDecompressor().decompress(raw, max_output_size=300_000_000)
    tf = tempfile.NamedTemporaryFile(suffix=".db", delete=False); tf.write(data); tf.close()
    con = sqlite3.connect(tf.name)
    rows = [f for (f,) in con.execute("select flds from notes")]
    con.close(); os.unlink(tf.name)
    return rows

def segments(furigana):
    """'お 客[きゃく]さん' -> [('お','お'), ('客','きゃく'), ('さん','さん')]: (written, reading)
    pieces. In Anki furigana a [reading] covers the text since the previous space."""
    out = []
    for chunk in PAREN.sub("", furigana).split():
        m = re.fullmatch(r"([^\[]*)\[([^\]]*)\](.*)", chunk)
        if not m:
            out.append((chunk, chunk)); continue
        pre, rd, tail = m.groups()
        k = len(re.match(r"[ぁ-んァ-ヶー]*", pre).group(0))
        if 0 < k < len(pre):                    # kana before the kanji run reads as itself,
            if hira(rd).startswith(hira(pre[:k])):   # unless the bracket covers it: お茶[おちゃ]
                rd = rd[k:]
            out.append((pre[:k], pre[:k])); pre = pre[k:]
        out.append((pre, rd))
        if tail:
            out.append((tail, tail))
    return out

def reading_of(segs):
    return "".join(KANA.findall("".join(r for _, r in segs)))

def derived(segs):
    """(part, reading) pairs taught inside a longer headword, before JMdict validation."""
    out = []
    w = [s for s, _ in segs]
    # split at の (男の人 -> 男, 人)
    if "の" in w[1:-1]:
        cur = []
        for s, r in segs + [("の", "の")]:
            if s == "の":
                if cur:
                    out.append(cur)
                cur = []
            else:
                cur.append((s, r))
    core = list(segs)
    if core and core[0][0] in PREFIX:                  # お客さん -> 客
        core = core[1:]
    if core and core[-1][0] in SUFFIX:
        core = core[:-1]
    if core and core != segs:
        out.append(core)
    if len(segs) > 1 and segs[-1][0] in PARTICLE:       # 自分で -> 自分
        out.append(segs[:-1])
    return [("".join(s for s, _ in p), reading_of(p)) for p in out if p]

def main():
    lex = lexicon()
    words, readings, pairs = set(), set(), set()
    for f in sorted(p for pat in KNOWN_DECKS for p in glob.glob(os.path.join(REPO, pat))):
        n = 0
        for flds in notes(f):
            parts = flds.split("\x1f")
            if len(parts) < 6:
                continue
            hw = re.sub(r"<[^>]+>", "", parts[4])
            hw = re.sub(r"\[[0-9]+\]$|\[×[^\]]*\]", "", hw).strip().lstrip("～〜~")   # [2], [×どちら]
            segs = segments(parts[5])
            rd = reading_of(segs)
            if hw:
                words.add(hw)
            alts = [a.strip() for a in re.split(r"[・、/]", PAREN.sub("", hw)) if a.strip()]
            for alt in alts:
                m = PHRASE.match(alt)
                for w in (alt, m.group(1) if m else ""):
                    if WORDLIKE.fullmatch(w):
                        words.add(w)
                if rd:
                    pairs.add((alt, rd))
            if rd:
                readings.add(rd)
            for alt in re.split(r"[・、/]", PAREN.sub("", parts[5])):   # alternative readings
                k = reading_of(segments(alt))
                if len(k) >= 2:
                    readings.add(k)
            if "".join(s for s, _ in segs) in alts:      # furigana spells this headword
                for part, r in derived(segs):
                    if WORDLIKE.fullmatch(part) and r and any(
                            has_reading(e, r) for e in lex.forms(part)):
                        words.add(part); pairs.add((part, r)); readings.add(hira(r))
            n += 1
        print(f"{os.path.basename(f)}: {n} notes")
    json.dump({"words": sorted(words), "readings": sorted(readings),
               "pairs": sorted([w, r] for w, r in pairs)},
              open(OUT, "w", encoding="utf-8"), ensure_ascii=False)
    print(f"known surfaces: {len(words)}, known readings: {len(readings)}, pairs: {len(pairs)}")

if __name__ == "__main__":
    main()
