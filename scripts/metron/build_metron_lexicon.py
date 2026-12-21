"""Build the verse lexicons of vowel lengths from the Metron dataset: grc_macronizer/db/metron.pkl (non-epic verse,
the default) and grc_macronizer/db/metron_epic.pkl (epic diction, used with genre='epic').

    python3 scripts/metron/build_metron_lexicon.py METRON.parquet NORMA_DIR [--report report.tsv]

Epic: every line in dactylic hexameter or elegiac pentameter (Homer, Hesiod, the Homeric Hymns, Apollonius,
Callimachus, Theocritus, Aratus, Nicander, Oppian, Quintus, Nonnus, Colluthus, Tryphiodorus, the elegists, and the
hexameter oracles of comedy). Non-epic: all other lines (drama, Pindar, Lycophron, iambic and lyric metres).

METRON.parquet: data/metron.parquet of the Metron dataset (huggingface.co/datasets/Urdatorn/metron).
NORMA_DIR: a clone of the Norma benchmark (huggingface.co/datasets/Urdatorn/norma); every Metron line whose
text overlaps a Norma line is left out first, so that the lexicon does not see the benchmark.

Evidence, per word form, from each line's syllables (Norma markup: [heavy] {light}):
- an α, ι or υ that is the only vowel of an open syllable: heavy -> long (_), light -> short (^);
- an α, ι or υ in a closed syllable, where Metron's `hidden_lengths` marks it as settled (^ or _ whose entry in
  `hidden_sources` has no `doubt:` or `abstain:` prefix).
Skipped as no evidence:
- the last syllable of a line (anceps, brevis in longo);
- a vowel followed by a vowel, in the word or across a word boundary (correption, hiatus, digamma);
- a heavy open syllable followed by two consonants or ζ ξ ψ (weight by position where a division left the
  syllable open);
- in the non-epic lexicon only, in dactylic lyric, a heavy open syllable followed by two light syllables of the
  same word (metrical lengthening: ἀθάνατος). The epic lexicon keeps such lengths (ἀ_θάνατος), since in epic the
  vowel is long as the verse has it;
- a vowel with a circumflex or an iota subscript (long anyway), and every vowel of a syllable with more than
  one vowel (diphthongs, synizesis).
The two lexicons are built separately. A length goes into a lexicon if every attestation of the form agrees, or if at least 10 attestations agree
and at most 5% disagree (Διόνυσον: 86 long, 1 short); other disputed positions are left out (--report lists them).
"""
import argparse
import collections
import json
import pickle
import re
import unicodedata
from pathlib import Path

import pyarrow.parquet as pq
from grc_utils import normalize_word

VOWELS = set("αεηιουω")
DICHRONA = set("αιυ")
CIRC, IOTA_SUB, DIAER = "͂", "ͅ", "̈"
SYL = re.compile(r"([\[{])([^\]}]*)[\]}]")


def base(ch):
    d = unicodedata.normalize("NFD", ch)
    return d[0].lower(), d[1:]


def is_letter(ch):
    return unicodedata.category(ch)[0] == "L"


def letters_key(s):
    """the bare letters of a line, for matching Metron with Norma"""
    return "".join(base(c)[0] for c in unicodedata.normalize("NFC", s) if is_letter(c))


def norma_keys(norma_dir):
    keys = set()
    for f in sorted(Path(norma_dir, "data").glob("*.jsonl")):
        for line in open(f, encoding="utf8"):
            r = json.loads(line)
            if r.get("task") == "macronize":
                k = letters_key(r["text"].replace("^", "").replace("_", ""))
                if len(k) >= 12:
                    keys.add(k)
    return keys


def overlaps_norma(k, nkeys, grams):
    if k in nkeys:
        return True
    if len(k) < 12:
        return False
    # a Norma line inside the Metron line or the other way round (rows joined or divided differently)
    for i in range(0, len(k) - 11, 6):
        for n in grams.get(k[i:i + 12], ()):
            if n in k or k in n:
                return True
    return False


def settled_marks(hidden, sources):
    """positions (in the line's text) of the hidden lengths whose evidence is settled"""
    if not hidden:
        return {}
    entries = sources.split(" | ") if sources else []
    out, n, k = {}, 0, 0
    for ch in hidden:
        if ch in "^_?":
            e = entries[k] if k < len(entries) else ""
            k += 1
            pre = e.split(":", 1)[1].strip() if ":" in e else ""
            if ch != "?" and not pre.startswith(("doubt:", "abstain:")):
                out[n - 1] = ch
        elif ch not in "[]{}":
            n += 1
    return out


def evidence(text, syllables, hidden, sources=None, dactylic=False):
    """[(word, letter index in the word, mark)] of one line"""
    syls = [(m.group(1) == "[", m.group(2)) for m in SYL.finditer(syllables)]
    chars, sidx = [], []
    for k, (_, body) in enumerate(syls):
        for ch in body:
            chars.append(ch)
            sidx.append(k)
    if "".join(chars) != text:
        return []
    hmark = settled_marks(hidden, sources)
    # per syllable: vowel positions, open or closed
    sv = collections.defaultdict(list)
    last_letter = {}
    for i, ch in enumerate(chars):
        if is_letter(ch):
            last_letter[sidx[i]] = ch
            if base(ch)[0] in VOWELS:
                sv[sidx[i]].append(i)
    out = []
    # words: maximal runs of letters (elided forms keep their apostrophe out of the key)
    for m in re.finditer(r"\S+", text):
        word_pos = [i for i in range(m.start(), m.end()) if is_letter(chars[i])]
        if not word_pos:
            continue
        word = "".join(chars[i] for i in word_pos)
        if re.search(r"[᾽’']", m.group()):           # elided: keyed with the apostrophe, never as a full word
            word += "᾽"
        for wi, i in enumerate(word_pos):
            b, marks = base(chars[i])
            if b not in DICHRONA or CIRC in marks or IOTA_SUB in marks:
                continue
            s = sidx[i]
            if len(sv[s]) != 1:                      # diphthong or synizesis
                continue
            if s == len(syls) - 1:                    # last syllable of the line
                continue
            heavy = syls[s][0]
            closed = base(last_letter[s])[0] not in VOWELS
            if closed:
                if hmark.get(i) in ("^", "_"):
                    out.append((word, wi, hmark[i]))
                continue
            # what follows the vowel: the next letters up to the next vowel
            j, cons = i + 1, ""
            while j < len(chars) and not (is_letter(chars[j]) and base(chars[j])[0] in VOWELS):
                if is_letter(chars[j]):
                    cons += base(chars[j])[0]
                j += 1
            if j < len(chars) and cons == "":     # vowel before vowel (in the word or across a boundary)
                continue
            if heavy and (len(cons) >= 2 or (cons and cons[0] in "ζξψ")):
                continue
            if heavy and dactylic and s + 2 < len(syls) and sv[s + 2]:
                if (not syls[s + 1][0] and not syls[s + 2][0]
                        and not re.search(r"\s", "".join(chars[i:sv[s + 2][0]]))):   # both in this word
                    continue
            out.append((word, wi, "_" if heavy else "^"))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("metron")
    ap.add_argument("norma")
    db = Path(__file__).resolve().parents[2] / "grc_macronizer/db"
    ap.add_argument("--out", default=str(db / "metron.pkl"))
    ap.add_argument("--out-epic", default=str(db / "metron_epic.pkl"))
    ap.add_argument("--report")
    a = ap.parse_args()

    nkeys = norma_keys(a.norma)
    grams = collections.defaultdict(set)
    for n in nkeys:
        for i in range(len(n) - 11):
            grams[n[i:i + 12]].add(n)
    rows = pq.read_table(a.metron, columns=["id", "text", "syllables", "hidden_lengths", "hidden_sources", "meter"]).to_pylist()
    kept, dropped = [], []
    for r in rows:
        (dropped if overlaps_norma(letters_key(r["text"]), nkeys, grams) else kept).append(r)
    print(f"{len(rows)} Metron lines; {len(dropped)} overlap Norma and are left out")

    for epic, out in ((False, a.out), (True, a.out_epic)):
        lines = [r for r in kept if is_epic(r["meter"]) == epic]
        print(f"{'epic' if epic else 'non-epic'}: {len(lines)} lines")
        build(lines, epic, out, a.report and a.report.replace(".tsv", "") + ("_epic" if epic else "") + ".tsv")


def is_epic(meter):
    return (meter or "") in ("dactylic hexameter", "elegiac pentameter")


def build(lines, epic, out_path, report):
    votes = collections.defaultdict(lambda: collections.defaultdict(collections.Counter))
    for r in lines:
        dactylic = not epic and bool(re.search(r"hexameter|pentameter|dactyl|(^|[\s_])\d*\s?da\d*($|[\s_])", r["meter"] or ""))
        for word, wi, mark in evidence(r["text"], r["syllables"], r["hidden_lengths"], r["hidden_sources"], dactylic):
            votes[normalize_word(word)][wi][mark] += 1

    lexicon, disputed = {}, []
    for key, pos in votes.items():
        word = list(unicodedata.normalize("NFC", key))
        marks = {}
        for wi, c in pos.items():
            (top, n), = c.most_common(1)
            if len(c) == 1 or (n >= 10 and sum(c.values()) - n <= 0.05 * sum(c.values())):
                marks[wi] = top
            else:
                disputed.append((key, wi, dict(c)))
        if not marks:
            continue
        out, li = [], 0
        for ch in word:
            out.append(ch)
            if is_letter(ch):
                if li in marks:
                    out.append(marks[li])
                li += 1
        lexicon[key] = "".join(out)
    with open(out_path, "wb") as f:
        pickle.dump(lexicon, f)
    nmarks = sum(v.count("^") + v.count("_") for v in lexicon.values())
    print(f"  {len(lexicon)} word forms, {nmarks} lengths -> {out_path}; {len(disputed)} disputed positions left out")
    if report:
        with open(report, "w", encoding="utf8") as f:
            f.write("form\tletter\tvotes\n")
            for key, wi, c in sorted(disputed):
                f.write(f"{key}\t{wi}\t{c}\n")


if __name__ == "__main__":
    main()
