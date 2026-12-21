"""Run the regression cases in tests/cases.json (see its _doc).

Usage: python check_cases.py          exit 1 if any case fails
       python check_cases.py -v       also print passing cases
"""
import os, sys, json

sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
CASES = json.load(open(os.path.join(HERE, "..", "tests", "cases.json"), encoding="utf-8"))
VERBOSE = "-v" in sys.argv

def unit_covering(units, text, sub):
    """The analysis unit overlapping the first occurrence of `sub` in `text`."""
    a = text.find(sub)
    if a < 0:
        raise ValueError(f"{sub!r} not in line")
    b = a + len(sub)
    return next((u for u in units if u["start"] < b and a < u["end"]), None)

def check_analyze(case, analyze):
    units = analyze.analyze(case["text"])
    u = unit_covering([x for x in units if not x["known"] or "known" in case["expect"]],
                      case["text"], case["unit"])
    exp, bad = case["expect"], []
    if exp.get("absent"):
        return [] if u is None else [f"expected no new word, got {u['word']} ({u['kind']})"]
    if u is None:
        return ["no unit covers it (treated as known or skipped)"]
    for k in ("word", "reading", "kind", "kanji"):
        if k in exp and u[k] != exp[k]:
            bad.append(f"{k}: {u[k]!r} != {exp[k]!r}")
    for k in ("known", "known_loose"):
        if k in exp and u[k] != exp[k]:
            bad.append(f"{k}: {u[k]} != {exp[k]}")
    if "gloss" in exp and exp["gloss"].lower() not in " | ".join(u["candidates"] + [u.get("meaning", "")]).lower():
        bad.append(f"gloss {exp['gloss']!r} not in {u['candidates'][:3]}")
    return bad

def main():
    sys.path.insert(0, HERE)
    from furigana import widen_bold, sentence_ruby
    try:
        import analyze
    except ImportError as e:
        analyze, why = None, str(e)
    fails = total = 0
    for case in CASES["analyze"]:
        total += 1
        try:
            bad = check_analyze(case, analyze) if analyze else [f"analyze.py unavailable: {why}"]
        except Exception as e:                 # a crash is a failure, not an abort
            bad = [f"{type(e).__name__}: {e}"]
        fails += bool(bad)
        if bad or VERBOSE:
            print(("FAIL " if bad else "ok   ") + case["id"] + ("" if not bad else ": " + "; ".join(bad)))
    for case in CASES["highlight"]:
        total += 1
        got = widen_bold(case["sentence"], case.get("pos", ""))
        bad = got != case["expect"]
        fails += bad
        if bad or VERBOSE:
            print(("FAIL " if bad else "ok   ") + case["id"] + (f": got {got}" if bad else ""))
    for case in CASES.get("ruby", []):
        total += 1
        got = sentence_ruby(case["sentence"], case.get("word", ""), case.get("reading", ""))
        bad = case["contains"] not in got
        fails += bad
        if bad or VERBOSE:
            print(("FAIL " if bad else "ok   ") + case["id"] + (f": got {got}" if bad else ""))
    print(f"{total - fails}/{total} cases pass")
    sys.exit(1 if fails else 0)

if __name__ == "__main__":
    main()
