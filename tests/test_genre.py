import pytest

from grc_macronizer.class_macronizer import check_genre


def test_default_and_alias():
    assert check_genre('attic') == 'attic'
    assert check_genre('prose') == 'attic'  # old default, kept as an alias
    assert check_genre('epic') == 'epic'


def test_unknown_genre_is_rejected():
    with pytest.raises(ValueError):
        check_genre('ionic')
