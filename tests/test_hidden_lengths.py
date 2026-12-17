'''
macronize(..., hidden_lengths=True) also looks for vowel lengths in closed syllables.
The parser is replaced by blank docs, so no model is needed.
'''
import unicodedata

import pytest
import spacy
from spacy.tokens import Doc

from grc_macronizer import Macronizer, class_text, odycy_parser
from grc_macronizer.hidden_lengths import count_dichrona


@pytest.mark.parametrize("word, expected", [
    ("ἄνδρα", 2), ("ἄ^νδρα", 1), ("ἄ^νδρα^", 0),
    ("ἄλλος", 1), ("νύξ", 1),            # closed only: no open dichronon at all
    ("πρᾶξαι", 0), ("ταύτῃ", 0), ("τῷ", 0),
    ("ἀΐσσω", 2),                        # diaeresis: no diphthong
    ("ἄνδρα μοι ἔννεπε", 2),
])
def test_count_dichrona(word, expected):
    assert count_dichrona(unicodedata.normalize("NFC", word)) == expected
    assert count_dichrona(unicodedata.normalize("NFD", word)) == expected


@pytest.fixture
def macronizer(monkeypatch, tmp_path):
    vocab = spacy.blank("grc").vocab

    def docs_for_sentences(sentences):
        docs = []
        for sentence in sentences:
            doc = Doc(vocab, words=sentence.split())
            for token in doc:
                token.lemma_, token.pos_ = token.text, "X"
            docs.append(doc)
        return docs

    monkeypatch.setattr(odycy_parser, "vocab", lambda: vocab)
    monkeypatch.setattr(odycy_parser, "docs_for_sentences", docs_for_sentences)
    monkeypatch.setattr(class_text, "__file__", str(tmp_path / "a" / "b" / "class_text.py"))  # parser cache
    monkeypatch.chdir(tmp_path)  # diagnostics
    return Macronizer(make_prints=False)


def test_closed_only_word(macronizer):
    assert macronizer.macronize("πίπτει") == "πίπτει"
    assert macronizer.macronize("πίπτει", hidden_lengths=True) == "πί_πτει"


def test_modes_do_not_share_the_parser_cache(macronizer):
    '''The default mode parses (and caches) only the lines with open dichrona.'''
    text = "πίπτει\nλόγος\nθεά"
    default = macronizer.macronize(text)
    hidden = macronizer.macronize(text, hidden_lengths=True)
    assert default.split("\n")[0] == "πίπτει"
    assert hidden.split("\n")[0] == "πί_πτει"
    assert macronizer.macronize(text) == default


def test_prints(macronizer, capsys):
    macronizer.make_prints = True
    macronizer.macronize("πίπτει", hidden_lengths=True)
    assert "open and closed" in capsys.readouterr().out
