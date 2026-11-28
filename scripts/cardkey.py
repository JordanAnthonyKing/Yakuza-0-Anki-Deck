"""Stable identities for story cards and the lines they sit on.

card id   "<chapter>:<order>"  -- permanent; an order is never reused, so a card keeps its id
                                 (and its Anki note, via data/guids.json) through any change to
                                 its word, reading, meaning, highlight or deck position.
line key  "<uid>|<text>"       -- the game line a card sits on, with tags, brackets and
                                 whitespace dropped; translations and sentence audio belong
                                 to the line, so a card moved or added onto a line finds them.
"""
import os, re, json
import genanki

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
_GUIDS = None

def card_id(ch, card):
    return f"{ch}:{card['order']}"

def norm_text(s):
    return re.sub(r"<[^>]+>|[（）()「」『』\s　]", "", s)

def line_key(card_or_uid, text=None):
    if text is None:
        card_or_uid, text = card_or_uid["uid"], card_or_uid["sentence"]
    return f"{card_or_uid}|{norm_text(text)}"

def guids():
    global _GUIDS
    if _GUIDS is None:
        p = os.path.join(DATA, "guids.json")
        _GUIDS = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
    return _GUIDS

def note_guid(ch, card):
    """The released note's GUID for this card, or a deterministic new one for a new card."""
    cid = card_id(ch, card)
    return guids().get(cid) or genanki.guid_for("yakuza0-story", cid)
