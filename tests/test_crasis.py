'''
odyCy splits some crasis forms in two (κἀγώ -> κἀ + γώ). Text rejoins them, so the crasis
vowel reaches mark_crasis and is marked long. Needs the odyCy model.
'''
import unicodedata

import pytest

from grc_macronizer import Macronizer

pytest.importorskip("grc_odycy_joint_trf", reason="needs the odyCy model")


@pytest.fixture(scope="module")
def macronizer():
    return Macronizer(make_prints=False)


@pytest.mark.parametrize("text, expected", [
    ("κἀγὼ λέγω.", "κἀ_γὼ"),
    ("κἀγώ φημι.", "κἀ_γώ"),
    ("τἀγαθὰ λέγω.", "τἀ_γα"),   # not split by odyCy; must keep working
])
def test_crasis_marked_long(macronizer, text, expected):
    out = macronizer.macronize(unicodedata.normalize("NFC", text))
    assert unicodedata.normalize("NFC", expected) in unicodedata.normalize("NFC", out), out
