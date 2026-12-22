"""Check db/lsj.py against LSJ itself (Perseus' TEI) and rebuild it.

    git clone --depth 1 https://github.com/PerseusDL/lexica
    python scripts/lsj/update_lsj.py lexica/CTS_XML_TEI/perseus/pdllex/grc/lsj [--write]

The crawl behind db/lsj.py (scripts/dev/crawl_lsj_multi.py) took the first "Look up on Google" spelling of each
lsj.gr page, not the LSJ article, and so has lengths that LSJ does not give (κι^σσόφυλλον, ἵ^ππος, ἄ^ρι^στος).
A mark is kept if the article gives it: in the headword, in a quantity note ([ι_]), or on the same vowel of a form
that agrees with the headword up to the next letter. Where Perseus has no such entry, a mark is kept on a vowel in an
open syllable only. Marked headwords the crawl lacks are added.
"""
import argparse, collections, glob, importlib.util, os, re
import unicodedata as U

LETTERS = dict(zip("abgdevzhqiklmncoprstufxyw", "αβγδεϝζηθικλμνξοπρστυφχψω"))
LATIN = {v: k for k, v in LETTERS.items()}
DIACRITICS = {")": "̓", "(": "̔", "/": "́", "\\": "̀", "=": "͂", "|": "ͅ", "+": "̈"}
VOWELS = "αεηιουω"
DB = os.path.join(os.path.dirname(__file__), "..", "..", "grc_macronizer", "db", "lsj.py")


def nfc(s):
    return U.normalize("NFC", s)


def split_marks(s):
    """bare letters, and {index of the letter: marks after it}; s is Greek or beta code"""
    letters, marks = [], {}
    for c in U.normalize("NFD", s).lower():
        c = {"ς": "σ"}.get(c, LETTERS.get(c, c))
        if c in "^_":
            marks.setdefault(len(letters) - 1, set()).add(c)
        elif "α" <= c <= "ω" or c == "ϝ":
            letters.append(c)
    return "".join(letters), marks


def to_unicode(s):
    """beta code -> Unicode with ^ _ after the letter, or None if it holds anything else"""
    out, i, cap, pre = [], 0, False, ""
    while i < len(s):
        c = s[i]
        i += 1
        if c == "*":
            cap, pre = True, ""
        elif cap and c in DIACRITICS:
            pre += DIACRITICS[c]
        elif c in LETTERS:
            dia, mark, pre = pre, "", ""
            while i < len(s) and (s[i] in DIACRITICS or s[i] in "^_"):
                if s[i] in DIACRITICS:
                    dia += DIACRITICS[s[i]]
                else:
                    mark += s[i]
                i += 1
            if len(mark) > 1:
                return None
            if "̈" in dia:                 # the diaeresis comes first, else the accent does not compose
                dia = "̈" + dia.replace("̈", "")
            out.append(nfc((LETTERS[c].upper() if cap else LETTERS[c]) + dia) + mark)
            cap = False
        elif c != "-":
            return None
    return re.sub("σ$", "ς", "".join(out))


def well_formed(word):
    n = U.normalize("NFD", re.sub(r"[\^_]", "", word))
    return (n.count("́") + n.count("͂") == 1 and "̀" not in n
            and n.count("̓") + n.count("̔") <= 1 and len(split_marks(word)[0]) > 2
            and all(U.normalize("NFD", word[i - 1])[0].lower() in "αιυ" for i, c in enumerate(word) if c in "^_"))


def read_lsj(folder):
    articles, headwords = collections.defaultdict(str), collections.defaultdict(set)
    files = glob.glob(os.path.join(folder, "grc.lsj.perseus-eng*.xml"))
    if not files:
        raise SystemExit(f"no grc.lsj.perseus-eng*.xml in {folder}")
    for f in files:
        with open(f, encoding="utf8") as fh:
            text = fh.read()
        for e in re.finditer(r"<entryFree\b([^>]*)>(.*?)</entryFree>", text, re.S):
            key = re.search(r'key="([^"]*)"', e[1])
            if not key:
                continue
            key = re.sub(r"\d", "", key[1])
            articles[split_marks(key)[0]] += " " + re.sub(r"-(?=[a-z])", "", re.sub(r"<[^>]*>", "", e[2]))
            orth = re.search(r"<orth[^>]*>(.*?)</orth>", e[2], re.S)
            head = to_unicode(key)
            form = to_unicode(re.sub(r"<[^>]*>", "", orth[1]).strip()) if orth else None
            if head and form and re.sub(r"[\^_]", "", form) == re.sub(r"[\^_]", "", head):
                headwords[re.sub(r"[\^_]", "", head)].add(form)
    return articles, headwords


def in_article(article, word, i, mark):
    """does the article give this mark for letter i of the word?"""
    for token in re.findall(r"[a-z)(/\\=+|*'\^_]{2,}", article):
        if mark not in token:
            continue
        t, marks = split_marks(token)
        if (i < len(t) and mark in marks.get(i, ()) and t[:i + 1] == word[:i + 1]
                and (i + 1 >= len(word) or t[i + 1:i + 2] == word[i + 1] or i >= 3)):
            return True
    notes = re.findall(r"\[\s*(?:[a-z)(/\\=+|]*?)" + LATIN[word[i]] + r"[)(/\\=+|]*([\^_])", article)
    return word.index(word[i]) == i and mark in notes


def closed(word, i):
    rest = word[i + 1:]
    cluster = re.match(f"[^{VOWELS}]*", rest)[0]
    if cluster == rest:
        return bool(cluster)
    return bool(cluster) and (cluster[0] in "ζξψ" or (len(cluster) > 1
                              and not re.fullmatch("[πβφτδθκγχ][λρμν]", cluster)))


def rebuild(old, articles, headwords):
    new, count = {}, collections.Counter()
    for key, value in old.items():
        if re.search(r"[<>\[\]() ]", value):
            count["entries dropped (editorial signs, phrases)"] += 1
            continue
        word, i, out = split_marks(value)[0], -1, ""
        for c in nfc(value):
            if c not in "^_":
                i, out = i + 1, out + c
                continue
            if word in articles:
                keep = in_article(articles[word], word, i, c)
                count["marks LSJ gives" if keep else "marks removed (not in LSJ)"] += 1
            else:
                keep = not closed(word, i)
                count["marks kept (no entry in Perseus)" if keep else "marks removed (no entry, closed syllable)"] += 1
            out += c if keep else ""
        if re.search(r"[\^_]", out):
            new[key] = out
        else:
            count["entries dropped (no mark left)"] += 1
    known = {nfc(k) for k in old}
    for head, forms in headwords.items():
        form = next(iter(forms))
        if head not in known and len(forms) == 1 and re.search(r"[\^_]", form) and well_formed(form):
            new[head] = form
            count["entries added"] += 1
    return new, count


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--db", default=DB, help="the lsj.py to check")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    spec = importlib.util.spec_from_file_location("lsj_db", a.db)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    new, count = rebuild(module.lsj, *read_lsj(a.folder))
    for k, n in count.items():
        print(f"{n:7d} {k}")
    print(f"{len(module.lsj)} -> {len(new)} entries")
    if a.write:
        with open(DB, "w", encoding="utf8") as f:
            f.write("lsj = {\n" + "".join(f'    "{k}": "{v}",\n' for k, v in new.items()) + "}\n")


if __name__ == "__main__":
    main()
