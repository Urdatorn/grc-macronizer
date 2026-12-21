"""Score a verse lexicon (word form -> form with ^ _) on Norma, word by word, as the macronizer looks it up.

    python3 scripts/metron/eval_lexicon_norma.py NORMA_DIR grc_macronizer/db/metron.pkl [other.pkl ...]

For every token of Norma's `macronize` and `hidden_length` lines, the lexicon's marks are compared with the gold
marks of the same letters: precision = agreeing / compared, recall = agreeing / gold marks.
(Norma's hidden_length gold marks only settled lengths; ? and unmarked closed vowels are not scored.)
"""
import json
import pickle
import re
import sys
import unicodedata
from pathlib import Path

from grc_utils import normalize_word


def marks_of(token):
    """(key, {letter index: mark}) of a token with ^ _ markup"""
    out, n, letters = {}, 0, []
    for ch in unicodedata.normalize("NFC", token):
        if ch in "^_":
            out[n - 1] = ch
        elif unicodedata.category(ch)[0] == "L":
            letters.append(ch)
            n += 1
    return "".join(letters), out


def main():
    norma, dbs = sys.argv[1], sys.argv[2:]
    lines = {"macronize": [], "hidden_length": []}
    for f in sorted(Path(norma, "data").glob("*.jsonl")):
        for l in open(f, encoding="utf8"):
            r = json.loads(l)
            if r["task"] in lines:
                lines[r["task"]].append(r["text"])
    for path in dbs:
        db = pickle.load(open(path, "rb"))
        print(f"{path}: {len(db)} forms")
        for task, texts in lines.items():
            gold = comp = agree = 0
            for t in texts:
                for tok in t.split():
                    elided = bool(re.search(r"[᾽’']", tok))
                    key, gm = marks_of(tok)
                    if not key:
                        continue
                    gold += len(gm)
                    k = normalize_word(key + ("᾽" if elided else ""))
                    hit = db.get(k)
                    if not hit:
                        continue
                    k2, pm = marks_of(hit)
                    if k2.lower() != key.lower():
                        continue
                    for i, m in pm.items():
                        if i in gm:
                            comp += 1
                            agree += m == gm[i]
            print(f"  {task:13s} gold {gold:5d}  compared {comp:5d}  precision {agree / max(comp, 1):.3f}  recall {agree / max(gold, 1):.3f}")


if __name__ == "__main__":
    main()
