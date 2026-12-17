'''
Counting the dichrona that are still unmarked in every syllable, closed ones included.

The macronizer stops working on a token when grc_utils' count_dichrona_in_open_syllables()
reaches zero, since only open syllables need a vowel length to be scanned. With
Macronizer.macronize(..., hidden_lengths=True) it uses the count below instead, so that it
also looks for the "hidden" quantities of closed syllables (πρά_σσω, πί_πτω).
'''

import unicodedata

from grc_utils import DICHRONA
from grc_utils.filter_dichrona import has_iota_adscriptum, is_diphthong
from grc_utils.utils import oxia_to_tonos


def count_dichrona(string):
    '''
    Number of unmarked dichrona (no ^ or _ after them) in open and closed syllables alike.
    Diphthongs, circumflexed vowels and iota subscripts are not dichrona.

    >>> count_dichrona('ἄνδρα')
    2
    >>> count_dichrona('ἄ^νδρα')
    1
    >>> count_dichrona('πρᾶξαι')
    0
    '''
    string = unicodedata.normalize('NFC', oxia_to_tonos(string))

    chars, marked = [], []
    for char in string:
        if char in '^_':
            if marked:
                marked[-1] = True
        else:
            chars.append(char)
            marked.append(False)

    def in_diphthong(i):
        pairs = (''.join(chars[j:j + 2]) for j in (i - 1, i) if 0 <= j < len(chars) - 1)
        return any(is_diphthong(pair) or has_iota_adscriptum(pair) for pair in pairs)

    return sum(char in DICHRONA and not marked[i] and not in_diphthong(i) for i, char in enumerate(chars))
