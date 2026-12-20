"""Build a story chapter deck: cards + polished glosses + gated English translations + audio.

Cards come from data/final/cards_ch{N}.json (reconcile.py's output: the locked released cards
re-derived under the current rules, plus re-taught words), falling back to the locked
data/cards_ch{N}_{N}.json for a chapter not reconciled yet. Meanings: data/polish_v2/ch{N}.json
(fresh glosses for changed/new cards, by card id) > the card's own meaning. Translations and
sentence audio are keyed by card order; a new card on an already-translated line uses that
line's. Retired cards keep their released content and get the tag yakuza::retired, so the
learner can delete them all with one search (Anki import never deletes notes).

Usage: python build_final.py <ch>          # full deck for chapter <ch> (untranslated cards keep blank fields)
       python build_final.py <ch> subset   # only cards that have a translation (pilot review)
"""
import os, re, json, glob, sys
import genanki
from build_deck import DATA, strip_orphan_brackets
from cardkey import note_guid, line_key
from furigana import furigana, sentence_ruby, widen_bold
from audio_policy import word_clip
from analyze import norm_reading
from unpack import current, span_view

lo = hi = next((int(a) for a in sys.argv[1:] if a.isdigit()), 1)
subset = "subset" in sys.argv

final_p = os.path.join(DATA, "final", f"cards_ch{lo}.json")
reconciled = os.path.exists(final_p)
cards = json.load(open(final_p if reconciled else os.path.join(DATA, f"cards_ch{lo}_{hi}.json"),
                       encoding="utf-8"))
polish = json.load(open(os.path.join(DATA, f"gloss_polish_ch{lo}.json"), encoding="utf-8"))
_pv = os.path.join(DATA, "polish_v2", f"ch{lo}.json")
polish_v2 = json.load(open(_pv, encoding="utf-8")) if os.path.exists(_pv) else {}
trans = {}                                   # canonical per-chapter range files
for p in sorted(glob.glob(os.path.join(DATA, "translate", f"ch{lo}", "*.json"))):
    trans.update(json.load(open(p, encoding="utf-8")))
print(f"cards {len(cards)}, polished {len(polish)}+{len(polish_v2)}, translations {len(trans)}")

# audio layer (scripts/audio/): full text box + game voice clip per card, JPod101 word audio
AUD = os.path.join(DATA, "audio")
_sp = os.path.join(AUD, f"sentence_ch{lo}.json")
sent_audio = json.load(open(_sp, encoding="utf-8")) if os.path.exists(_sp) else {}
media = set()

# a card added onto a line another card already covers reuses that line's translation/audio
by_line_t, by_line_a = {}, {}
for c in cards:
    if str(c["order"]) in trans:
        by_line_t.setdefault(line_key(c), trans[str(c["order"])])
    if str(c["order"]) in sent_audio:
        by_line_a.setdefault(line_key(c), sent_audio[str(c["order"])])

MODEL = genanki.Model(
    1607392320, "Yakuza0 i+1 (translated)",
    fields=[{"name": n} for n in ["Sentence", "Word", "Reading", "Meaning",
                                   "English", "Official", "POS", "Chapter", "Speaker", "UID",
                                   "FullLine", "WordAudio", "SentenceAudio", "Furigana",
                                   "SentenceFurigana", "Retired", "Unpacked"]],
    templates=[{
        "name": "Recognition",
        # a retired note says so on the card itself: an import updates fields and tags but
        # never an existing card's scheduling, so it can't suspend a card you already study
        "qfmt": '{{#Retired}}<div class="retired">{{Retired}}</div>{{/Retired}}'
                '<div class="sent">{{Sentence}}</div><div class="spk">{{Speaker}} · Ch.{{Chapter}}</div>',
        # back repeats the sentence with ruby that shows per word on hover (tap on mobile),
        # the same sentence in textbook Japanese when the rough speech differs, its
        # translations directly beneath it (user's layout, 2026-11-21), then the word
        "afmt": '{{#Retired}}<div class="retired">{{Retired}}</div>{{/Retired}}'
                '<div class="sent rb">{{SentenceFurigana}}</div>'
                '{{#Unpacked}}<div class="unpacked rb"><span class="lbl">textbook</span>{{Unpacked}}</div>{{/Unpacked}}'
                '<div class="eng">{{English}}</div>'
                '{{#Official}}<div class="official">official: {{Official}}</div>{{/Official}}'
                '<div class="spk">{{Speaker}} · Ch.{{Chapter}}</div>'
                '<hr id="answer"><div class="word">{{furigana:Furigana}}</div>'
                '{{WordAudio}}<div class="mean">{{Meaning}}</div>'
                '<div class="pos">{{POS}}</div>'
                '{{#SentenceAudio}}<div class="full">{{FullLine}}</div>{{SentenceAudio}}{{/SentenceAudio}}',
    }],
    css=".card{font-family:'Meiryo','Yu Gothic',sans-serif;font-size:22px;text-align:center;color:#111;background:#fff}"
        ".sent{font-size:26px;margin:14px;line-height:2.2}"
        ".rb rt{font-size:13px;color:#0a7;visibility:hidden}.rb ruby:hover rt{visibility:visible}"
        ".rb ruby:hover{background:#eef8f3;border-radius:3px}.nightMode .rb ruby:hover{background:#1f3a30}"
        ".spk{color:#888;font-size:14px}"
        ".unpacked{font-size:19px;margin:-6px 14px 10px;line-height:2;color:#567}"
        ".unpacked .lbl{font-size:11px;color:#999;border:1px solid #ccc;border-radius:3px;padding:0 4px;"
        "margin-right:8px;vertical-align:middle}.nightMode .unpacked{color:#9ab}"
        ".word{font-size:34px;font-weight:700;margin-top:12px}.word rt{font-size:15px;font-weight:400;color:#0a7}.read{color:#0a7;font-size:20px}"
        ".word .alt{font-size:20px;font-weight:400;color:#888}"
        ".mean{margin:8px;font-size:20px}.pos{color:#999;font-size:14px} b{color:#c00}"
        ".eng{margin-top:14px;font-size:19px;color:#234}"
        ".official{margin-top:8px;font-size:16px;color:#888;font-style:italic}"
        ".full{margin:18px auto 6px;padding:10px 14px;max-width:34em;font-size:20px;line-height:1.6;"
        "border-top:1px solid #ddd;color:#444}"
        ".full .hl{background:#fff1a8;color:#111}.full .hl b{background:#ffc94d;color:#111;font-weight:700}"
        ".nightMode .full{color:#bbb;border-color:#444}.nightMode .full .hl{background:#5a4d12;color:#eee}"
        ".nightMode .full .hl b{background:#a0700a;color:#fff}"
        ".retired{margin:0 auto 12px;padding:8px 12px;max-width:30em;font-size:16px;color:#7a1010;"
        "background:#fde2e2;border:1px solid #e0a0a0;border-radius:6px}"
        ".nightMode .retired{color:#ffd0d0;background:#4a1414;border-color:#8a3a3a}",
)

out = os.path.join(DATA, "decks"); os.makedirs(out, exist_ok=True)
path = os.path.join(out, f"yakuza0_ch{lo}" + ("_pilot" if subset else "") + ".apkg")

RETIRED = ("Retired: this card is no longer part of the deck. Suspend or delete it "
           "(Browse: tag:yakuza::retired selects every retired card).")

def full_line(full, sent):
    """The whole text box with the card's sub-line highlighted. The cached box from
    sentence_audio.py carries the bold of the card as it was when the audio was built, so
    the highlight is redone from this build's sentence (same word, same widened span)."""
    box = re.sub(r'<span class="hl">(.*?)</span>', lambda m: re.sub(r"<[^>]*>", "", m.group(1)), full)
    s = re.sub(r"<[^>]*>", "", sent).strip()
    i = box.find(s) if s else -1
    if i < 0:
        return ""
    return box[:i] + '<span class="hl">' + sent.strip() + "</span>" + box[i + len(s):]

from deck_names import chapter as chapter_deck
deck = genanki.Deck(2059400110 + lo, chapter_deck(lo) + (" (pilot)" if subset else ""))
n_eng = n_off = added = n_span = 0
spans = current(lo)                          # clean spans + unpacked Japanese (unpack.py)
# a retired card ships in ONE release (tag + banner, so people can delete it); after that it
# is left out, or every later import would re-add the notes people deleted
_rs = os.path.join(DATA, "retired_shipped.json")
shipped = {i for k, v in (json.load(open(_rs, encoding="utf-8")) if os.path.exists(_rs) else {}).items()
           if not k.startswith("_") for i in v}
for c in cards:
    key = str(c["order"])
    retired = c.get("status") == "retire"
    if retired and (c.get("id") or f"{lo}:{key}") in shipped:
        continue
    if reconciled:
        cid = c.get("id") or f"{lo}:{key}"
        pv = polish_v2.get(cid) or {}
        meaning = (pv["gloss"] if pv.get("word") == c["word"] else c["meaning"]).strip()
    else:
        g = polish.get(c["word"])
        meaning = g.strip() if g and g.strip() else c["meaning"]
    t = trans.get(key) or by_line_t.get(line_key(c))
    if subset and not t:
        continue
    english = official = ""
    if t:
        english = (t.get("literal") or "").strip(); n_eng += bool(english)
        if t.get("official_ok"):
            official = (t.get("official") or "").strip(); n_off += bool(official)
    sa = sent_audio.get(key) or by_line_a.get(line_key(c)) or {}
    wa = word_clip(c["word"], c["reading"])
    if not wa and c.get("status") in ("keep", "retire") and c.get("old_word") \
            and norm_reading(c["old_reading"]) == norm_reading(c["reading"]):
        wa = word_clip(c["old_word"], c["old_reading"])   # same word, respelled: same clip
        # (a changed reading means the old clip voiced the misread: 一端 いったん for いっぱし)
    for m in (sa.get("clip"), wa):
        if m:
            media.add(m)
    sent = strip_orphan_brackets(c["sentence"]) if retired else         widen_bold(strip_orphan_brackets(c["sentence"]), c["pos"])
    full, clips, unpacked = full_line(sa.get("full", ""), sent), [sa["clip"]] if sa.get("clip") else [], ""
    o = None if retired else spans.get(c.get("id") or f"{lo}:{key}")
    if o:                                    # a clean whole sentence/clause (unpack.py)
        sent, full, clips = span_view(c, o)
        english, official = o["literal"] or english, o["official"] or ""
        unpacked = sentence_ruby(o["unpacked"]) if o["unpacked"] else ""
        n_span += 1
        media.update(clips)
    word_html = furigana(c["word"], c["reading"])
    if c.get("kanji"):                       # the usual spelling, when the game uses another
        word_html += f'<span class="alt">（{c["kanji"]}）</span>'
    fields = [sent, c["word"], c["reading"], meaning, english, official,
              c["pos"], str(c["chapter"]), c.get("speaker", ""), c["uid"],
              full, f"[sound:{wa}]" if wa else "",
              "".join(f"[sound:{m}]" for m in clips), word_html,
              sentence_ruby(sent, c["word"], c["reading"]), RETIRED if retired else "", unpacked]
    # data/guids.json pins every released card's note by its permanent chapter:order id
    note = genanki.Note(model=MODEL, fields=fields, guid=note_guid(lo, c),
                        tags=["yakuza::retired"] if retired else [])
    for card in note.cards:                  # kept only by an import WITH learning progress;
        card.suspend = retired               # otherwise the Retired banner + tag do the job
    deck.add_note(note)
    added += 1

genanki.Package(deck, media_files=sorted(
    os.path.join(AUD, "clips" if m.startswith("y0v_") else "words", m) for m in media)).write_to_file(path)
print(f"wrote {path}: {added} cards, {n_eng} with literal EN, {n_off} with official EN, "
      f"{n_span} with a clean span, {len(media)} audio files")
