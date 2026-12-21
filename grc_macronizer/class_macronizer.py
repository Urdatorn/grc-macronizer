from collections import Counter
from datetime import datetime
from importlib.resources import files
import logging
import os
from pathlib import Path
import pickle
import re
import warnings

from tqdm import tqdm

from grc_utils import ACCENTS, only_bases, CONSONANTS_LOWER_TO_UPPER, count_ambiguous_dichrona_in_open_syllables, count_dichrona_in_open_syllables, GRAVES, long_acute, lower_grc, no_macrons, normalize_word, paroxytone, patterns, proparoxytone, properispomenon, short_vowel, syllabifier, upper_grc, vowel, VOWELS_LOWER_TO_UPPER, word_with_real_dichrona

from .ascii import ascii_macronizer
from .barytone import replace_grave_with_acute, replace_acute_with_grave
from .class_text import Text
from .db.custom import custom_macronizer
from .db.lsj import lsj
from .db.proper_names import proper_names
from .db.wiktionary_ambiguous import wiktionary_ambiguous_map
from .db.wiktionary_singletons import wiktionary_singletons_map
from .format_macrons import macron_unicode_to_markup, merge_or_overwrite_markup
from .morph_disambiguator import morph_disambiguator
from .nominal_forms import macronize_nominal_forms
from .sanity_check import demacronize_diphthong, macronized_diphthong
from .lunate import has_lunate, normalize_lunate, restore_spelling
from .verbal_forms import macronize_verbal_forms

####################
# --- Preamble --- #
####################

# Logging setup

LOG_FORMAT = "%(asctime)s - %(process)d - %(message)s"  # the pid keeps lines of parallel workers apart


def configure_logging(log_dir=Path("diagnostics") / "logs"):
    '''
    Point the root logger at a fresh log file named after the current process, and return its path.

    Called once at import. Worker processes forked from a parent that already imported the package
    (e.g. a multiprocessing.Pool after a preload) inherit the parent's file handler, so their lines
    would all go to one file; such workers should call configure_logging() again (e.g. in the pool
    initializer) to get a file of their own. Every line also carries the pid.
    '''
    log_dir = Path(log_dir)  # relative to working directory!
    os.makedirs(log_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = log_dir / f"macronizer_{stamp}_{os.getpid()}.log"
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    return path


log_filename = configure_logging()

logging.info("Starting new log...")
for line in ascii_macronizer:
    logging.info(line)

###########################
# Load pickled databases  #
###########################

lsj_keys_path = files("grc_macronizer.db").joinpath("lsj_keys.pkl")
with lsj_keys_path.open("rb") as f:
    lsj_keys = pickle.load(f)

# Convert lsj_keys to a set for faster lookups
lsj_keys_set = {only_bases(key) for key in lsj_keys}

# Metron (huggingface.co/datasets/Urdatorn/metron): word forms with the lengths their verse attestations
# show, built by scripts/metron/build_metron_lexicon.py; it replaces the older lexicon culled from Hypotactic.
# Two lexicons: metron.pkl from non-epic verse (drama, lyric, iambi), the default, and metron_epic.pkl from
# epic diction (hexameters and elegiacs, metrical lengthening included: ἀ_θάνατος), used with genre='epic'.
with files("grc_macronizer.db").joinpath("metron.pkl").open("rb") as f:
    metron = pickle.load(f)
with files("grc_macronizer.db").joinpath("metron_epic.pkl").open("rb") as f:
    metron_epic = pickle.load(f)

#######################
# --- Main class ---  #
#######################

# Crasis: a coronis on the second letter (κἀγώ, τἀπί, χἄμα, θἀτέρου) marks a vowel contracted
# across a word boundary, and a contracted vowel is long. The breathing sign never sits on a
# non-initial vowel otherwise, so the pattern is unambiguous.
_CRASIS_RE = re.compile(r'^([κτχθΚΤΧΘ])([ἀἄἂἈἌἊ])[\^_]?')


def mark_crasis(token):
    """
    >>> mark_crasis('κἀγώ')
    'κἀ_γώ'
    >>> mark_crasis('τἀ^πὶ')
    'τἀ_πὶ'
    >>> mark_crasis('καλά')
    'καλά'
    """
    return _CRASIS_RE.sub(r'\1\2_', token)


class Macronizer:
    def __init__(self, 
                 macronize_everything=True,
                 make_prints=True,
                 unicode=False,
                 debug=False,
                 doc_from_file=True,
                 no_metron=False,
                 no_hypotactic=None,
                 custom_doc="",
                 lowercase=False,
                 parser='odycy'):
        '''
        parser: 'odycy' (default) or 'stoicheia' (Ericu950/Stoicheia-tagger-parser, see
        stoicheia_parser.py) for tokens, lemmas, POS and morphology.
        no_metron: leave out the verse lexicons (Metron). no_hypotactic is its former name, still accepted.
        The genre is given to macronize(): genre='epic' (Homer, Hesiod, the Hymns, Apollonius and all later
        epic and elegiac diction) looks words up in the epic lexicon first, any other genre in the non-epic one.
        '''
        if parser not in ('odycy', 'stoicheia'):
            raise ValueError(f"parser must be 'odycy' or 'stoicheia', not {parser!r}")
        self.parser = parser

        self.macronize_everything = macronize_everything
        self.make_prints = make_prints
        self.unicode = unicode
        self.debug = debug
        self.doc_from_file = doc_from_file
        if no_hypotactic is not None:
            warnings.warn("no_hypotactic is deprecated: the verse lexicon is now Metron's; use no_metron",
                          DeprecationWarning, stacklevel=2)
            no_metron = no_hypotactic
        self.no_metron = no_metron
        self.custom_doc = custom_doc
        self.lowercase = lowercase
            
    def wiktionary(self, word, lemma, pos, morph):
        """
        Should return with macron_unicode_to_markup
        """
        word = normalize_word(no_macrons(word.replace('^', '').replace('_', '')))
        word_lower = lower_grc(word[0]) + word[1:]
        
        if word in wiktionary_singletons_map:
            disambiguated = wiktionary_singletons_map[word][0][0] # get the db_word singleton content
            return macron_unicode_to_markup(disambiguated)
        elif word_lower in wiktionary_singletons_map:
            disambiguated = wiktionary_singletons_map[word_lower][0][0]
            word_recapitalized = upper_grc(disambiguated[0]) + disambiguated[1:]
            return macron_unicode_to_markup(word_recapitalized)
        elif word in wiktionary_ambiguous_map: # format: [[unnormalized tokens with macrons], [table names], [row headers 1], row headers 2], [column header 1], [column header 2]]
            match = wiktionary_ambiguous_map[word]
            #print(match)
            disambiguated = morph_disambiguator(word, lemma, pos, morph, token=match[0], tense=match[1], case_voice=match[2], mode=match[3], person=match[4], number=match[5])
            return macron_unicode_to_markup(disambiguated)
        elif word_lower in wiktionary_ambiguous_map: # format: [[unnormalized tokens with macrons], [table names], [row headers 1], row headers 2], [column header 1], [column header 2]]
            match = wiktionary_ambiguous_map[word]
            disambiguated = morph_disambiguator(word, lemma, pos, morph, token=match[0], tense=match[1], case_voice=match[2], mode=match[3], person=match[4], number=match[5])
            word_recapitalized = upper_grc(disambiguated[0]) + disambiguated[1:]
            return macron_unicode_to_markup(word_recapitalized)
        else:
            return word
    
    def metron(self, word, genre='prose'):
        '''
        Lengths from the verse lexicon of the text's genre: the epic lexicon for genre='epic', else the
        non-epic one. Positions that lexicon leaves unmarked are filled from the other one.

        >>> metron('ἀγαθῆς')
        >>> ἀ^γα^θῆς
        '''
        if self.no_metron:
            return word

        word = word.replace('^', '').replace('_', '')
        word = normalize_word(word)

        first, second = (metron_epic, metron) if genre == 'epic' else (metron, metron_epic)
        macronized = merge_or_overwrite_markup(second.get(word), first.get(word), precedence='old')
        
        if macronized:
            macronized = demacronize_diphthong(macronized)

        return macronized

    def macronize(self, text, genre='prose', diagnostics_tag=None):
        """
        Macronization is a modular and recursive process comprised of the following 13 steps, 
        with the high-trust db modules first, then the algorithmic modules, the recursive ones and finally the metron db module:
            
            [custom]
            [wiktionary]
            [lsj]

            [nominal forms]
            [verbal forms]
            [accent rules]
            [prefixes]

            [double-accent recursion]
            [reversed-elision recursion]
            [wrong-case recursion]
            [oxytonizing recursion]
            [decapitalization recursion]

            [metron]
            [accent rules] (re-applied in overwrite mode as a sanity check)

        Accent rules relies on the output of the other modules for optimal performance.
        Metron has special safety measures in place; refer to its docstring below. 
        My design goal is that it should be easy for the "power user" to change the order of the other modules, and to graft in new ones.

        Diagnostics written to diagnostics/ (relative to the working directory) for every call:
            modules/<tag>_<module>_results.txt   every form a module helped macronize, at any recursion depth
            still_ambiguous/still_ambiguous_<tag>.tsv   tokens left with unmarked dichrona
            traces/<tag>.tsv   one row per token sent to the modules: sentence index (the token's doc in
                               the call), token, lemma, POS, morph, unmarked open-syllable dichrona before
                               and after, the result, and the top-level credits (see credit() below)
        <tag> is diagnostics_tag if given (e.g. "<work>.<chunk>"), else "<timestamp>_<pid>".
        After the call, self.module_counts, self.module_credit_tokens and self.module_credit_dichrona
        hold this call's totals.
        """

        text_object = Text(text, genre, doc_from_file=self.doc_from_file, debug=self.debug, custom_doc=self.custom_doc, parser=self.parser) # lowercase only the output (see the return), since lowercased input hides proper names from odyCy and the dbs
        token_lemma_pos_morph = text_object.token_lemma_pos_morph # format: [[orth, token.lemma_, token.pos_, token.morph], ...]

        # lists to keep track of the modules' efficacy
        
        custom_results = []
        wiktionary_results = []
        lsj_results = []

        nominal_forms_results = []
        verbal_forms_results = []
        accent_rules_results = []
        prefix_results = []

        double_accent_recursion_results = []
        reversed_elision_recursion_results = []
        case_ending_recursion_results = []
        oxytonization_results = []
        decapitalization_results = []
        
        metron_results = []

        credits = [] # (module, dichrona resolved) for the top-level token being macronized

        def credit(name, old_token, new_token, recursion_depth):
            '''
            Top-level credit: how many unmarked open-syllable dichrona a module resolved for the token
            being macronized. Only the top-level call is credited, so the work done inside a recursive
            pass is credited to the recursion module that started it, and the credits of a token add up
            to what the cascade resolved for it. (The *_results lists, by contrast, record successes at
            every recursion depth, so their counts overlap.)
            '''
            if recursion_depth == 1:
                resolved = count_dichrona_in_open_syllables(old_token) - count_dichrona_in_open_syllables(new_token)
                if resolved:
                    credits.append((name, resolved))

        def macronization_modules(token, lemma, pos, morph, recursion_depth=0, oxytonized_pass=False, capitalized_pass=False, decapitalized_pass=False, different_ending_pass=False, is_lemma=False, double_accent_pass=False, reversed_elision_pass=False):
            '''
            NOTE it is possible to change the order of modules without having to rewrite too many lines. 
            '''
            
            recursion_depth += 1
            if recursion_depth > 10:
                raise RecursionError("Maximum recursion depth exceeded in macronization_modules")
            
            if oxytonized_pass:
                logging.debug(f'🔄 Macronizing (oxytonized): {token} ({lemma}, {pos}, {morph})')
            elif capitalized_pass:
                logging.debug(f'🔄 Macronizing (capitalized): {token} ({lemma}, {pos}, {morph})')
            elif decapitalized_pass:
                logging.debug(f'🔄 Macronizing (decapitalized): {token} ({lemma}, {pos}, {morph})')
            elif different_ending_pass:
                logging.debug(f'🔄 Macronizing (different-ending): {token} ({lemma}, {pos}, {morph})')
            elif is_lemma:
                logging.debug(f'🔄 Macronizing (lemma): {token} ({lemma}, {pos}, {morph})')
            elif reversed_elision_pass:
                logging.debug(f'🔄 Macronizing (reversed elision): {token} ({lemma}, {pos}, {morph})')
            else:
                logging.debug(f'🔄 Macronizing: {token} ({lemma}, {pos}, {morph})')

            macronized_token = mark_crasis(token)

            ### CUSTOM OVERRIDING ###

            # Minimal pairs requiring special disambiguation

            if token == 'ἄλλα':
                if 'Fem' in morph.get("Gender"):
                    logging.debug(f'\t✅ Macronized feminine {token}')
                    credit('custom', token, 'ἄλλα_', recursion_depth)
                    return 'ἄλλα_'
                else:
                    logging.debug(f'\t✅ Macronized neutre {token}')
                    credit('custom', token, 'ἄλλα^', recursion_depth)
                    return 'ἄλλα^' # neutre plural
            
            custom_token = custom_macronizer(macronized_token)
            merged_custom_token = merge_or_overwrite_markup(custom_token, macronized_token)
            if custom_token != macronized_token:
                logging.debug(f'\t✅ Custom helped: {macronized_token} => {merged_custom_token}, with {count_dichrona_in_open_syllables(merged_custom_token)} left')
                credit('custom', macronized_token, merged_custom_token, recursion_depth)
            else:
                logging.debug(f'\t❌ Custom did not help')
            macronized_token = merged_custom_token

            if count_dichrona_in_open_syllables(macronized_token) == 0:
                custom_results.append(macronized_token)
                return macronized_token

            ### DB MODULES ####

            # WIKTIONARY

            old_macronized_token = macronized_token
            wiktionary_token = self.wiktionary(macronized_token, lemma, pos, morph)
            macronized_token = merge_or_overwrite_markup(wiktionary_token, macronized_token)
            if count_dichrona_in_open_syllables(macronized_token) < count_dichrona_in_open_syllables(old_macronized_token):
                wiktionary_results.append(macronized_token)
                credit('wiktionary', old_macronized_token, macronized_token, recursion_depth)
                logging.debug(f'\t✅ Wiktionary helped: {old_macronized_token} => {macronized_token}, with {count_dichrona_in_open_syllables(macronized_token)} left')
            else:
                logging.debug(f'\t❌ Wiktionary did not help')
            
            if count_dichrona_in_open_syllables(macronized_token) == 0:
                return macronized_token

            # LSJ
            
            old_macronized_token = macronized_token
            lsj_token = lsj.get(token, token)
            if normalize_word(lsj_token.replace('^', '').replace('_', '')) == normalize_word(token.replace('^', '').replace('_', '')): # There are some accent bugs in the lsj db. Better safe than sorry
                macronized_token = merge_or_overwrite_markup(lsj_token, macronized_token)
                if count_dichrona_in_open_syllables(macronized_token) < count_dichrona_in_open_syllables(old_macronized_token):
                    lsj_results.append(macronized_token)
                    credit('lsj', old_macronized_token, macronized_token, recursion_depth)
                    logging.debug(f'\t✅ LSJ helped: {old_macronized_token} => {macronized_token}, with {count_dichrona_in_open_syllables(macronized_token)} left')
                else:
                    logging.debug(f'\t❌ LSJ did not help')

            if count_dichrona_in_open_syllables(macronized_token) == 0:
                return macronized_token

            ### ALGORITHMIC MODULES ###

            old_macronized_token = macronized_token
            nominal_forms_token = macronize_nominal_forms(token, lemma, pos, morph, debug=self.debug)
            macronized_token = merge_or_overwrite_markup(nominal_forms_token, macronized_token)
            if count_dichrona_in_open_syllables(macronized_token) < count_dichrona_in_open_syllables(old_macronized_token):
                nominal_forms_results.append(macronized_token)
                credit('nominal_forms', old_macronized_token, macronized_token, recursion_depth)
                logging.debug(f'\t✅ Nominal forms helped: {old_macronized_token} => {macronized_token}, with {count_dichrona_in_open_syllables(macronized_token)} left')
            else:
                logging.debug(f'\t❌ Nominal forms did not help')


            old_macronized_token = macronized_token
            verbal_forms_token = macronize_verbal_forms(token, lemma, pos, morph, debug=self.debug)
            macronized_token = merge_or_overwrite_markup(verbal_forms_token, macronized_token)
            if count_dichrona_in_open_syllables(macronized_token) < count_dichrona_in_open_syllables(old_macronized_token):
                verbal_forms_results.append(macronized_token)
                credit('verbal_forms', old_macronized_token, macronized_token, recursion_depth)
                logging.debug(f'\t✅ Verbal forms helped: {old_macronized_token} => {macronized_token}, with {count_dichrona_in_open_syllables(macronized_token)} left')
            else:
                logging.debug(f'\t❌ Verbal forms did not help')
            
            if count_dichrona_in_open_syllables(macronized_token) == 0:
                return macronized_token

            old_macronized_token = macronized_token
            accent_rules_token = self.apply_accentuation_rules(macronized_token) # accent rules benefit from earlier macronization
            macronized_token = merge_or_overwrite_markup(accent_rules_token, macronized_token)
            if count_dichrona_in_open_syllables(macronized_token) < count_dichrona_in_open_syllables(old_macronized_token):
                accent_rules_results.append(macronized_token)
                credit('accent_rules', old_macronized_token, macronized_token, recursion_depth)
                logging.debug(f'\t✅ Accent rules helped: {old_macronized_token} => {macronized_token}, with {count_dichrona_in_open_syllables(macronized_token)} left')
            else:
                logging.debug(f'\t❌ Accent rules did not help')

            if count_dichrona_in_open_syllables(macronized_token) == 0:
                return macronized_token
            
            ### PREFIXES ###
            '''
            If the word's lemma minus a prefix string is still an LSJ entry, then we macronize the prefix.
            Example: ἀφίκοντο can be macronized to ἀ^φίκοντο because ικνεομαι is in LSJ
            '''
            dichronic_prefixes = {
                                'ἀνα': 'ἀ^να^', 
                                'ἀντι': 'ἀντι^',
                                'ἀπο': 'ἀ^πο',
                                'ἀφ': 'ἀ^φ',
                                'δια': 'δι^α^',
                                'ἐπι': 'ἐπι^',
                                'κατα': 'κα^τα^',
                                'καθ': 'κα^θ',
                                'μετα': 'μετα^',
                                'παρα': 'πα^ρα^',
                                'περι': 'περι^',
                                'συν': 'συ^ν',
                                'ξυν': 'ξυ^ν',
                                'συμ': 'συ^μ',
                                'ὑπερ': 'ὑ^περ',
                                'ὑπο': 'ὑ^πο',
                                'ὑφ': 'ὑ^φ',
            }

            dichronic_prefixes_unaspirated_elision = { # these need to be checked after the above since they are substrings of some of them
                                'ἀν': 'ἀ^ν', # e.g. ἀν-ειλέω 
                                'ἀπ': 'ἀ^π',
                                'δι': 'δι^', # e.g. δι-έχω
                                'κατ': 'κα^τ',
                                'παρ': 'πα^ρ',
                                'ὑπ': 'ὑ^π'
            }

            prefix_match = ''
            macronized_prefix_match = ''
            unprefixed_lemma = ''
            old_macronized_token = macronized_token
            for prefix, macronized_prefix in dichronic_prefixes.items():
                if token.startswith(prefix) and lemma.startswith(prefix):
                    prefix_match = prefix
                    macronized_prefix_match = macronized_prefix

                    unprefixed_lemma = lemma.removeprefix(prefix) # cool python 3.9 method!
                    unprefixed_lemma = only_bases(unprefixed_lemma)
                    logging.debug(f'\t Unprefixed lemma for {token}: {unprefixed_lemma}')
                    break
                
            for prefix, macronized_prefix in dichronic_prefixes_unaspirated_elision.items():
                if token.startswith(prefix) and lemma.startswith(prefix):
                    prefix_match = prefix
                    macronized_prefix_match = macronized_prefix

                    unprefixed_lemma = lemma.removeprefix(prefix)
                    unprefixed_lemma = only_bases(unprefixed_lemma)
                    logging.debug(f'\t Unprefixed lemma for {token}: {unprefixed_lemma}')
                    break

            if unprefixed_lemma in lsj_keys_set:
                prefix_token = token.removeprefix(prefix_match)
                prefix_token = macronized_prefix_match + prefix_token
                prefix_token = normalize_word(prefix_token)
                logging.debug(f'\t Prefix token for {token}: {prefix_token}')

                macronized_token = merge_or_overwrite_markup(prefix_token, macronized_token)
                if count_dichrona_in_open_syllables(macronized_token) < count_dichrona_in_open_syllables(old_macronized_token):
                    prefix_results.append(macronized_token)
                    credit('prefix', old_macronized_token, macronized_token, recursion_depth)
                    logging.debug(f'\t✅ Prefix macronization helped: {count_dichrona_in_open_syllables(macronized_token)} left')
                else:
                    logging.debug(f'\t❌ Prefix macronization did not help')

            if count_dichrona_in_open_syllables(macronized_token) == 0:
                return macronized_token

            #################
            ### RECURSION ###
            #################

            '''
            # Example of working two-level recursion:
                # 2025-03-30 11:39:44,565 - 🔄 Macronizing: Διὰ (διά, ADP, )
                # 2025-03-30 11:39:44,565 - 🔄 Macronizing (oxytonized): Διά (διά, ADP, )
                # 2025-03-30 11:39:44,566 - 	 Decapitalizing Διά as διά
                # 2025-03-30 11:39:44,566 - 🔄 Macronizing (oxytonized): διά (διά, ADP, )
                # 2025-03-30 11:39:44,566 - 	✅ Custom: διά => δι^ά^, with 0 left
                # 2025-03-30 11:39:44,566 - 	✅ Decapitalization helped: 0 left
                # 2025-03-30 11:39:44,567 - 	✅ Oxytonizing helped: : 0 left
            '''

            ### DOUBLE-ACCENT RECURSION ###

            '''
            Recursively handle paroxytone or properispomenon tokens with >1 accent, like Καλλίμαχός or οἷός or πράγματά.
            # NOTE that if follows that such tokens cannot have final long, and so no risk of loosing iota subscript.
            Hence we should be able to safely use only_bases().
            # NOTE that what we need to handle is just that final accent can be on *the last or next to last syllable*. 
            '''

            if not double_accent_pass and len(normalize_word(token)) > 1:
                accents = [char for char in token if char in ACCENTS]
                if len(accents) > 1:
                    one_accent_token_last = ''
                    one_accent_token_next_to_last = ''
                    reconstituted_token = ''
                    old_macronized_token = macronized_token

                    if token[-1] in ACCENTS:
                        one_accent_token_last = token[:-1] + only_bases(token[-1])
                    if token[-2] in ACCENTS:
                        one_accent_token_next_to_last = token[:-2] + only_bases(token[-2:])
                    
                    if one_accent_token_last:
                        one_accent_token_last = macronization_modules(one_accent_token_last, lemma, pos, morph, recursion_depth, oxytonized_pass=oxytonized_pass, capitalized_pass=capitalized_pass, decapitalized_pass=decapitalized_pass, different_ending_pass=different_ending_pass, is_lemma=is_lemma, double_accent_pass=True)
                        logging.debug(f'\t One-accent token macronized (last): {one_accent_token_last}')
                        if one_accent_token_last[-1] == '_' or not one_accent_token_last: # no words with 2 accents have final long (they are either proparoxytone or properispomenon)
                            pass
                        elif one_accent_token_last[-1] == '^':
                            reconstituted_token = one_accent_token_last[:-2] + token[-1] + one_accent_token_last[-1]
                        else:
                            reconstituted_token = one_accent_token_last[:-1] + token[-1]
                    
                    if one_accent_token_next_to_last:
                        one_accent_token_next_to_last = macronization_modules(one_accent_token_next_to_last, lemma, pos, morph, recursion_depth, oxytonized_pass=oxytonized_pass, capitalized_pass=capitalized_pass, decapitalized_pass=decapitalized_pass, different_ending_pass=different_ending_pass, is_lemma=is_lemma, double_accent_pass=True)
                        logging.debug(f'\t One-accent token macronized (next to last): {one_accent_token_next_to_last}')
                        if one_accent_token_next_to_last[-2] == '_' or not one_accent_token_next_to_last: # no words with 2 accents have final long (they are either proparoxytone or properispomenon)
                            pass
                        elif one_accent_token_next_to_last[-2] == '^':
                            reconstituted_token = one_accent_token_next_to_last[:-3] + token[-2] + one_accent_token_next_to_last[-2] + token[-1]
                        else:
                            reconstituted_token = one_accent_token_next_to_last[:-2] + token[-2:]
                    if reconstituted_token:    
                        macronized_token = merge_or_overwrite_markup(reconstituted_token, macronized_token)
                    if count_dichrona_in_open_syllables(macronized_token) < count_dichrona_in_open_syllables(old_macronized_token):
                        double_accent_recursion_results.append(macronized_token)
                        credit('double_accent_recursion', old_macronized_token, macronized_token, recursion_depth)
                        logging.debug(f'\t✅ Double accent macronization helped: {count_dichrona_in_open_syllables(macronized_token)} left')
                    else:
                        logging.debug(f'\t❌ Double accent macronization did not help')
                    
            if count_dichrona_in_open_syllables(macronized_token) == 0:
                return macronized_token

            ### REVERSED-ELISION RECURSION ###

            '''
            Handle elided words like παρ'
            Elided final vowels: {"α^", "ε", "ι^"}. 
                - Example of elided alpha: διωλόμεσθ' (Sophocles)
            
            NOTE: When sent to full recursion, a reversed non-existent token like *διωλόμεσθι will get macronized by the proparoxytone rule
            and merged, introducing an error. Hence the extra check for ^ in the newly macronized token before re-elision.
            '''

            elided_vowels = ["ε", "ι", "α"]
            old_macronized_token = macronized_token
            if not reversed_elision_pass and token[-1] == "'":
                for elided_vowel in elided_vowels: # try each vowel until one helps
                    reversed_elision_token = token[:-1] + elided_vowel # remove the apostrophe and add a vowel
                    reversed_elision_token = macronization_modules(reversed_elision_token, lemma, pos, morph, recursion_depth, oxytonized_pass=oxytonized_pass, capitalized_pass=capitalized_pass, decapitalized_pass=decapitalized_pass, different_ending_pass=different_ending_pass, is_lemma=is_lemma, double_accent_pass=double_accent_pass, reversed_elision_pass=True)
                    logging.debug(f'\t Reversed elision token: {reversed_elision_token}')
                    if reversed_elision_token[-1] == '^' or reversed_elision_token[-1] == '_': # drop the restored vowel together with its mark
                        restored_token = reversed_elision_token[:-2] + "'"
                    else:
                        restored_token = reversed_elision_token[:-1] + "'"
                    macronized_token = merge_or_overwrite_markup(restored_token, macronized_token)
                    if count_dichrona_in_open_syllables(macronized_token) < count_dichrona_in_open_syllables(old_macronized_token):
                        reversed_elision_recursion_results.append(macronized_token)
                        credit('reversed_elision_recursion', old_macronized_token, macronized_token, recursion_depth)
                        logging.debug(f'\t✅ Reversed elision with {elided_vowel} helped: {count_dichrona_in_open_syllables(macronized_token)} left')
                        break
                    logging.debug(f'\t❌ Reversed elision with {elided_vowel} did not help')

            ### WRONG-CASE-ENDING RECURSION ### 

            '''
            e.g. πόλιν should go through πόλις
            '''

            # 2nd declension
            ''' 
            Confirmed to yield στρα^τηγόν when having only "στρα^τηγός" in the db
            '''
            if not different_ending_pass and len(token) > 2 and only_bases(lemma[-2:]) == 'ος': # we enforce length for the last two chars to really be an ending (and for there to be dichrona)
                logging.debug(f'\t Testing for 2D wrong-case-ending recursion: {macronized_token} ({lemma})')
                old_macronized_token = macronized_token
                restored_token = ''

                # cases only differing wrt the last char: gen and acc sing, and nom plur
                if (only_bases(macronized_token[-2:]) == 'ου' and 'Gen' in morph.get("Case")) or (only_bases(macronized_token[-2:]) == 'ον' and 'Acc' in morph.get("Case")) or (only_bases(macronized_token[-2:]) == 'οι' and 'Nom' in morph.get("Case")):
                    nominative_token = token[:-1] + 'ς'
                    nominative_token = macronization_modules(nominative_token, lemma, pos, morph, recursion_depth, oxytonized_pass=oxytonized_pass, capitalized_pass=capitalized_pass, decapitalized_pass=decapitalized_pass, different_ending_pass=True, is_lemma=is_lemma)
                    restored_token = nominative_token[:-1] + token[-1]

                # non-oxytone dative
                elif token[-1] == 'ῳ' and 'Dat' in morph.get("Case"):
                    nominative_token = token[:-1] + 'ος'
                    nominative_token = macronization_modules(nominative_token, lemma, pos, morph, recursion_depth, oxytonized_pass=oxytonized_pass, capitalized_pass=capitalized_pass, decapitalized_pass=decapitalized_pass, different_ending_pass=True, is_lemma=is_lemma)
                    restored_token = nominative_token[:-2] + token[-1]

                # oxytone dative
                elif token[-1] == 'ῷ' and 'Dat' in morph.get("Case"):
                    nominative_token = token[:-1] + 'ός'
                    nominative_token = macronization_modules(nominative_token, lemma, pos, morph, recursion_depth, oxytonized_pass=oxytonized_pass, capitalized_pass=capitalized_pass, decapitalized_pass=decapitalized_pass, different_ending_pass=True, is_lemma=is_lemma)
                    restored_token = nominative_token[:-2] + token[-1]

                # non-oxytone gen plur
                elif token[-2:] == 'ων' and 'Gen' in morph.get("Case"):
                    nominative_token = token[:-2] + 'ος'
                    nominative_token = macronization_modules(nominative_token, lemma, pos, morph, recursion_depth, oxytonized_pass=oxytonized_pass, capitalized_pass=capitalized_pass, decapitalized_pass=decapitalized_pass, different_ending_pass=True, is_lemma=is_lemma)
                    restored_token = nominative_token[:-2] + token[-2:]
                
                # oxytone gen plur
                elif token[-2:] == 'ῶν' and 'Gen' in morph.get("Case"):
                    nominative_token = token[:-2] + 'ός'
                    nominative_token = macronization_modules(nominative_token, lemma, pos, morph, recursion_depth, oxytonized_pass=oxytonized_pass, capitalized_pass=capitalized_pass, decapitalized_pass=decapitalized_pass, different_ending_pass=True, is_lemma=is_lemma)
                    restored_token = nominative_token[:-2] + token[-2:]

                # non-oxytone dat plur
                elif token[-3:] == 'οις' and 'Dat' in morph.get("Case"):
                    nominative_token = token[:-3] + 'ος'
                    nominative_token = macronization_modules(nominative_token, lemma, pos, morph, recursion_depth, oxytonized_pass=oxytonized_pass, capitalized_pass=capitalized_pass, decapitalized_pass=decapitalized_pass, different_ending_pass=True, is_lemma=is_lemma)
                    restored_token = nominative_token[:-2] + token[-3:]

                # oxytone dat plur
                elif token[-3:] == 'οῖς' and 'Dat' in morph.get("Case"):
                    nominative_token = token[:-3] + 'ός'
                    nominative_token = macronization_modules(nominative_token, lemma, pos, morph, recursion_depth, oxytonized_pass=oxytonized_pass, capitalized_pass=capitalized_pass, decapitalized_pass=decapitalized_pass, different_ending_pass=True, is_lemma=is_lemma)
                    restored_token = nominative_token[:-2] + token[-3:]
                
                # non-oxytone acc plur
                elif token[-3:] == 'ους' and 'Acc' in morph.get("Case"):
                    nominative_token = token[:-3] + 'ος'
                    nominative_token = macronization_modules(nominative_token, lemma, pos, morph, recursion_depth, oxytonized_pass=oxytonized_pass, capitalized_pass=capitalized_pass, decapitalized_pass=decapitalized_pass, different_ending_pass=True, is_lemma=is_lemma)
                    restored_token = nominative_token[:-2] + token[-3:]

                # oxytone acc plur
                elif token[-3:] == 'ούς' and 'Acc' in morph.get("Case"):
                    nominative_token = token[:-3] + 'ος'
                    nominative_token = macronization_modules(nominative_token, lemma, pos, morph, recursion_depth, oxytonized_pass=oxytonized_pass, capitalized_pass=capitalized_pass, decapitalized_pass=decapitalized_pass, different_ending_pass=True, is_lemma=is_lemma)
                    restored_token = nominative_token[:-2] + token[-3:]

                macronized_token = merge_or_overwrite_markup(restored_token, macronized_token)

                if count_dichrona_in_open_syllables(macronized_token) < count_dichrona_in_open_syllables(old_macronized_token):
                    case_ending_recursion_results.append(macronized_token)
                    credit('case_ending_recursion', old_macronized_token, macronized_token, recursion_depth)
                    logging.debug(f'\t✅ Wrong-case-ending (D2) helped: {count_dichrona_in_open_syllables(macronized_token)} left')
                else:
                    logging.debug(f'\t❌ Wrong-case-ending (D2) did not help')
            
            # 1st declension
            if not different_ending_pass and len(token) > 2 and (only_bases(lemma[-1]) == 'α' or only_bases(lemma[-1]) == 'η') and "Fem" in morph.get("Gender"):
                logging.debug(f'\t Testing for 1D wrong-case-ending recursion: {macronized_token} ({lemma})')
                old_macronized_token = macronized_token
                restored_token = ''

                # gen sing
                if (token[-2:] == 'ης' or token[-2:] == 'ας') and 'Gen' in morph.get("Case"): # e.g. οἰκίας
                    nominative_token = token[:-1] # e.g. οἰκία
                if token[-2:] == 'ῆς' and 'Gen' in morph.get("Case"): # e.g. καλῆς
                    nominative_token = token[:-2] + 'ή' # e.g. καλή, note that this does not accomodate -α following non-ειρ.
                if token[-2:] == 'ᾶς' and 'Gen' in morph.get("Case"): # e.g. καλᾶς
                    nominative_token = token[:-2] + 'ά' # e.g. καλά
                else:
                    nominative_token = ""
                if nominative_token:
                    nominative_token = macronization_modules(nominative_token, lemma, pos, morph, recursion_depth, oxytonized_pass=oxytonized_pass, capitalized_pass=capitalized_pass, decapitalized_pass=decapitalized_pass, different_ending_pass=True, is_lemma=is_lemma)
                    if nominative_token[-1] == '^' or nominative_token[-1] == '_': # e.g. κα^λά_ ; note that ending changes so is not to be macronized
                        restored_token = nominative_token[:-2] + token[-2:] # e.g. κα^λ + ᾶς
                    else:
                        restored_token = nominative_token[:-1] + token[-2:] # e.g. κα^λά => κα^λ + ᾶς

                # dat sing
                if (token[-1] == 'ῃ' or token[-1] == 'ῇ' or token[-1] == 'ᾳ' or token[-1] == 'ᾷ') and 'Dat' in morph.get("Case") and pos == 'NOUN': # adjectives have D1 lemmata
                    nominative_token = macronized_token[:-1] + lemma[-1]
                    nominative_token = macronization_modules(nominative_token, lemma, pos, morph, recursion_depth, oxytonized_pass=oxytonized_pass, capitalized_pass=capitalized_pass, decapitalized_pass=decapitalized_pass, different_ending_pass=True, is_lemma=is_lemma)
                    if nominative_token[-1] == '^' or nominative_token[-1] == '_':
                        restored_token = nominative_token[:-2] + token[-1:] # e.g. κα^λ + ῇ
                    else:
                        restored_token = nominative_token[:-1] + token[-1:]

                # acc sing
                if (only_bases(token)[-2:] == 'ην' or only_bases(token)[-2:] == 'αν') and 'Acc' in morph.get("Case") and pos == 'NOUN': # adjectives have D1 lemmata
                    nominative_token = macronized_token[:-2] + lemma[-1]
                    nominative_token = macronization_modules(nominative_token, lemma, pos, morph, recursion_depth, oxytonized_pass=oxytonized_pass, capitalized_pass=capitalized_pass, decapitalized_pass=decapitalized_pass, different_ending_pass=True, is_lemma=is_lemma)
                    if nominative_token[-1] == '^' or nominative_token[-1] == '_':
                        restored_token = nominative_token[:-2] + token[-1]
                    else: 
                        restored_token = nominative_token[:-1] + token[-1]
                
                if restored_token:
                    macronized_token = merge_or_overwrite_markup(restored_token, macronized_token)

                    if count_dichrona_in_open_syllables(macronized_token) < count_dichrona_in_open_syllables(old_macronized_token):
                        case_ending_recursion_results.append(macronized_token)
                        credit('case_ending_recursion', old_macronized_token, macronized_token, recursion_depth)
                        logging.debug(f'\t✅ Wrong-case-ending (D1) helped: {count_dichrona_in_open_syllables(macronized_token)} left')
                    else:
                        logging.debug(f'\t❌ Wrong-case-ending (D1) did not help')
            
            ### OXYTONIZING RECURSION ###
            if (
                not oxytonized_pass and (
                    macronized_token[-1] in GRAVES or
                    (len(macronized_token) > 1 and macronized_token[-2] in GRAVES)
                )
            ): # e.g. στρατηγὸν
                old_macronized_token = macronized_token
                oxytonized_token = old_macronized_token[:-2] + replace_grave_with_acute(old_macronized_token[-2:])
                oxytonized_token = macronization_modules(oxytonized_token, lemma, pos, morph, recursion_depth, oxytonized_pass=True, capitalized_pass=capitalized_pass, decapitalized_pass=decapitalized_pass, is_lemma=is_lemma)
                rebarytonized_token = ''
                if len(oxytonized_token) > 2:
                    rebarytonized_token = oxytonized_token[:-3] + replace_acute_with_grave(oxytonized_token[-3:])
                else:
                    rebarytonized_token = oxytonized_token[:-2] + replace_acute_with_grave(oxytonized_token[-2:])
                macronized_token = merge_or_overwrite_markup(rebarytonized_token, macronized_token)
                if count_dichrona_in_open_syllables(macronized_token) < count_dichrona_in_open_syllables(old_macronized_token):
                    oxytonization_results.append(macronized_token)
                    credit('oxytonization', old_macronized_token, macronized_token, recursion_depth)
                    logging.debug(f'\t✅ Oxytonizing helped: : {count_dichrona_in_open_syllables(macronized_token)} left')
                else:
                    logging.debug(f'\t❌ Oxytonizing did not help')

            if count_dichrona_in_open_syllables(macronized_token) == 0:
                return macronized_token

            ### DECAPITALIZING RECURSION ###
            
            '''Useful because many editions capitalize the first word of a sentence or section! '''

            if count_dichrona_in_open_syllables(macronized_token) > 0 and (token[0] in VOWELS_LOWER_TO_UPPER.values() or token[0] in CONSONANTS_LOWER_TO_UPPER.values()):
                old_macronized_token = macronized_token
                decapitalized_token = lower_grc(token[0]) + token[1:]
                if not decapitalized_pass and macronized_token != decapitalized_token: # without the capitalized_pass check, we get infinite recursion for capitalized tokens
                    logging.debug(f'\t Decapitalizing {macronized_token} as {decapitalized_token}')
                    
                    decapitalized_token = macronization_modules(decapitalized_token, lemma, pos, morph, recursion_depth, oxytonized_pass=oxytonized_pass, capitalized_pass=capitalized_pass,  decapitalized_pass=True, different_ending_pass=different_ending_pass, is_lemma=is_lemma, double_accent_pass=double_accent_pass, reversed_elision_pass=reversed_elision_pass)
                    recapitalized_token = token[0] + decapitalized_token[1:] # restore the original first character

                    macronized_token = merge_or_overwrite_markup(recapitalized_token, macronized_token)

                    if count_dichrona_in_open_syllables(macronized_token) < count_dichrona_in_open_syllables(old_macronized_token):
                        decapitalization_results.append(macronized_token)
                        credit('decapitalization', old_macronized_token, macronized_token, recursion_depth)
                        logging.debug(f'\t✅ Decapitalization helped: {count_dichrona_in_open_syllables(macronized_token)} left')
                    else:
                        logging.debug(f'\t❌ Decapitalization did not help')

            ###########################
            # METRON (SPECIAL SAFETY) #
            ###########################

            '''
            Metron is the wildest of the databases, because it is culled directly from verse (lengths shown by the
            metre, so poetic and dialect lengths come with it).
            To minimize bugs, the safety-net idea here is that
                1) metron is the last module so that fully macronized tokens will not reach it,
                2) the merge is done with precedence='old' so that metron does not overwrite any previous macronization, 
                3) bugs like θύ^ελλα_ν should be allowed to be corrected by an extra final accent-rule call.
            '''

            old_macronized_token = macronized_token
            metron_token = self.metron(macronized_token, genre)
            macronized_token = merge_or_overwrite_markup(metron_token, macronized_token, precedence='old')
            if count_dichrona_in_open_syllables(macronized_token) < count_dichrona_in_open_syllables(old_macronized_token):
                metron_results.append(macronized_token)
                credit('metron', old_macronized_token, macronized_token, recursion_depth)
                logging.debug(f'\t✅ Metron helped: {old_macronized_token} => {macronized_token}, with {count_dichrona_in_open_syllables(macronized_token)} left')
            else:
                logging.debug(f'\t❌ Metron did not help')

            old_macronized_token = macronized_token
            accent_rules_token = self.apply_accentuation_rules(macronized_token) # accent rules benefit from earlier macronization
            macronized_token = merge_or_overwrite_markup(accent_rules_token, macronized_token)

            if count_dichrona_in_open_syllables(macronized_token) < count_dichrona_in_open_syllables(old_macronized_token):
                accent_rules_results.append(macronized_token)
                credit('accent_rules_final', old_macronized_token, macronized_token, recursion_depth)
                logging.debug(f'\t✅ Accent rules (final) helped: {old_macronized_token} => {macronized_token}, with {count_dichrona_in_open_syllables(macronized_token)} left')
            else:
                logging.debug(f'\t❌ Accent rules (final) did not help')
    
            ################
            # SANITY CHECK #
            ################

            macronized_normalized_for_checking = normalize_word(macronized_token.replace("^", "").replace("_", ""))
            token_normalized_for_checking = normalize_word(token.replace("^", "").replace("_", ""))
            if macronized_normalized_for_checking != token_normalized_for_checking: 
                logging.warning(f"Watch out! We just accidentally perverted a token: {token_normalized_for_checking} has become {macronized_normalized_for_checking}")

            macronized_token = demacronize_diphthong(macronized_token)

            return macronized_token

        macronized_tokens = []
        still_ambiguous = []
        trace_rows = []
        module_credit_tokens = Counter()
        module_credit_dichrona = Counter()
        sentence_indices = getattr(text_object, 'token_sentence_indices', [None] * len(token_lemma_pos_morph))
        for (token, lemma, pos, morph), sentence_idx in tqdm(zip(token_lemma_pos_morph, sentence_indices), total=len(token_lemma_pos_morph), desc="Macronizing tokens ☕️", leave=self.make_prints):
            logging.debug(f'Sending to macronization_modules: {token} ({lemma}, {pos}, {morph})')
            credits.clear()
            if has_lunate(token) and not any(m in token for m in "^_"):
                # look up with ordinary sigmas, then put the lunate spelling back (see lunate.py)
                result = macronization_modules(normalize_lunate(token), normalize_lunate(lemma), pos, morph)
                restored = restore_spelling(result, token)
                if restored is None:
                    logging.warning(f"Lunate sigma: could not align {result} with {token}; leaving it unmacronized")
                    restored = token
                result = restored
            else:
                result = macronization_modules(token, lemma, pos, morph)
            result = mark_crasis(result) # no later module may overwrite the long crasis vowel
            result = re.sub(r"'[\^_]", "'", result) # a mark after an elision apostrophe belongs to the elided vowel
            left = count_dichrona_in_open_syllables(result)
            if left > 0:
                still_ambiguous.append((result, lemma, pos, morph))
            macronized_tokens.append(result)
            credit_str = ",".join(f"{name}={n}" for name, n in credits)
            for name, n in credits:
                module_credit_tokens[name] += 1
                module_credit_dichrona[name] += n
            trace_rows.append(f"{sentence_idx}\t{token}\t{lemma}\t{pos}\t{morph}\t{count_dichrona_in_open_syllables(token)}\t{left}\t{result}\t{credit_str}")
            logging.debug(f'Result: {token} => {result}, {left} left, credits [{credit_str}]')

        logging.info(f'\n\n### END OF MACRONIZATION ###\n\n')

        text_object.macronized_words = macronized_tokens
        text_object.integrate() # creates the final .macronized_text

        if self.make_prints:
            the_ratio = self.macronization_ratio(text, text_object.macronized_text, count_all_dichrona=True, count_proper_names=True)
        
        # MODULE EFFICACY LISTS

        results_dict = {
            "custom_results": custom_results,
            "wiktionary_results": wiktionary_results,
            "lsj_results": lsj_results,

            "nominal_forms_results": nominal_forms_results,
            "verbal_forms_results": verbal_forms_results,
            "accent_rules_results": accent_rules_results,
            "prefix_results": prefix_results,

            "double_accent_recursion_results": double_accent_recursion_results,
            "case_ending_recursion_results": case_ending_recursion_results,
            "reversed_elision_recursion_results": reversed_elision_recursion_results,
            "oxytonization_results": oxytonization_results,
            "decapitalization_results": decapitalization_results,

            "metron_results": metron_results,
        }

        self.module_counts = {name.removesuffix("_results"): len(result_list) for name, result_list in results_dict.items()} # for callers that aggregate across calls
        self.module_credit_tokens = dict(module_credit_tokens) # top-level credits: tokens a module resolved at least one dichronon of
        self.module_credit_dichrona = dict(module_credit_dichrona) # top-level credits: dichrona a module resolved

        module_dir = Path("diagnostics") / "modules"
        module_dir.mkdir(parents=True, exist_ok=True)  # better than os.makedirs

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f") # one stamp per call, unique across parallel processes with the pid
        tag = diagnostics_tag if diagnostics_tag else f"{timestamp}_{os.getpid()}"
        for name, result_list in results_dict.items():
            logging.debug(f'RESULT LIST: Found {len(result_list)} results in {name}')

            out_path = module_dir / f"{tag}_{name}.txt"
            with out_path.open("w", encoding="utf-8") as f:
                for word in result_list:
                    f.write(f"{word}\n")

        # TRACES

        trace_dir = Path("diagnostics") / "traces"
        trace_dir.mkdir(parents=True, exist_ok=True)
        with (trace_dir / f"{tag}.tsv").open("w", encoding="utf-8") as f:
            f.write("sentence\ttoken\tlemma\tpos\tmorph\tbefore\tafter\tresult\tcredits\n")
            for row in trace_rows:
                f.write(row + "\n")

        # STILL_AMBIGUOUS

        def sort_by_occurrences(lst):
            count = Counter(x[0] for x in lst)
            sorted_lst = sorted(lst, key=lambda x: (-count[x[0]], x[0]))  # Sort by frequency (desc), then by value (asc)
            return sorted_lst, count  # Return sorted list + count dictionary

        sorted_list, counts = sort_by_occurrences(still_ambiguous)  # Preserve order
        # Remove duplicates while preserving order (based on first element of quadruple)
        seen = set()
        unique_sorted_list = []
        for item in sorted_list:
            key = item[0]
            if key not in seen:
                seen.add(key)
                unique_sorted_list.append(item)

        file_version = 1
        file_stub = ''
        file_name = ''

        still_ambiguous_dir = Path("diagnostics") / "still_ambiguous"
        still_ambiguous_dir.mkdir(parents=True, exist_ok=True)  # Create directory if it doesn't exist

        if len(macronized_tokens) > 0 and diagnostics_tag:
            file_name = still_ambiguous_dir / f'still_ambiguous_{diagnostics_tag}.tsv'
            with file_name.open('w', encoding='utf-8') as f:
                for item in unique_sorted_list:
                    count = counts[item[0]]
                    f.write(f"{count}\t{item[0]}\t{item[1]}\t{item[2]}\t{item[3]}\n")
        elif len(macronized_tokens) > 0:
            if macronized_tokens[0]:
                file_stub = still_ambiguous_dir / f'still_ambiguous_{macronized_tokens[0].replace("^", "").replace("_", "")}'
            else:
                file_stub = still_ambiguous_dir / 'still_ambiguous'

            while True:
                file_name = file_stub.with_name(f'{file_stub.stem}_{file_version}.tsv')  # Output TSV now
                if not file_name.exists():
                    break
                file_version += 1

            with file_name.open('w', encoding='utf-8') as f:
                for item in unique_sorted_list:
                    count = counts[item[0]]
                    f.write(f"{count}\t{item[0]}\t{item[1]}\t{item[2]}\t{item[3]}\n")

        if self.lowercase:
            return lower_grc(text_object.macronized_text)
        return text_object.macronized_text

    def macronization_ratio(self, text, macronized_text, count_all_dichrona=True, count_proper_names=True):
        def remove_proper_names(text):
            # Build a regex pattern that matches whole words from the set
            pattern = r'\b(?:' + '|'.join(re.escape(name) for name in tqdm(proper_names, desc="Building proper names pattern")) + r')\b'

            # Remove names, handling extra spaces that might appear
            cleaned_text = re.sub(pattern, '', text).strip()
            cleaned_text = re.sub(r'\s+', ' ', cleaned_text)

            return cleaned_text

        text = normalize_word(text)
        if not count_proper_names:
            logging.debug("\nRemoving proper names...")
            text = remove_proper_names(text)

        print("###### STATS ######")

        count_before = 0
        count_after = 0

        if not count_all_dichrona:
            count_before = count_ambiguous_dichrona_in_open_syllables(text)
            count_after = count_ambiguous_dichrona_in_open_syllables(macronized_text)
            print(f"Dichrona in open syllables not covered by accent rules before: \t\t\t{count_before}")
            print(f"Dichrona in open syllables not covered by accent rules after: \t{count_after}")
        else:
            count_before = count_dichrona_in_open_syllables(text)
            count_after = count_dichrona_in_open_syllables(macronized_text)
            print(f"Dichrona in open syllables before:            {count_before}")
            print(f"Unmacronized dichrona in open syllables left: {count_after}")
            
        difference = count_before - count_after

        print(f"\n\033[32m{difference}\033[0m dichrona macronized.")

        ratio = difference / count_before if count_before > 0 else 0

        print(f"\nMacronization ratio: \033[32m{ratio:.2%}\033[0m")

        return ratio
    
    def apply_accentuation_rules(self, old_version):
        if "'" in old_version:
            return old_version

        if not old_version:
            return old_version
        old_version = normalize_word(old_version)

        new_version = old_version.replace('_', '').replace('^', '') # this will be updated later

        list_of_syllables = syllabifier(old_version) # important: needs to use old_version, for markup to potentially decide short_vowel and long_acute
        total_syllables = len(list_of_syllables)

        syllable_positions = [ # can't filter out sylls here because I want to join them later
            (-(total_syllables - i), syllable)  # Position from the end
            for i, syllable in enumerate(list_of_syllables)
        ]

        if not syllable_positions:
            return old_version
        
        ultima = list_of_syllables[-1]
        penultima = list_of_syllables[-2] if len(list_of_syllables) > 1 else None

        modified_syllable_positions = []
        for position, syllable in syllable_positions:
            modified_syllable = syllable.replace('_', '').replace('^', '')  # Create a new variable to store modifications
            if position == -2 and paroxytone(new_version) and short_vowel(ultima):
                # Find the last vowel in syllable and append '^' after it
                for i in range(len(syllable)-1, -1, -1): # NB: len(syllable)-1 is the index of the last character (0-indexed); -1 is to go backwards
                    if vowel(syllable[i]) and word_with_real_dichrona(syllable):
                        modified_syllable = syllable[:i+1] + '^' + syllable[i+1:].replace("^", "").replace("_", "")
                        break
            elif position == -1 and paroxytone(new_version) and long_acute(penultima):
                # Find the last vowel in syllable and append '_' after it
                for i in range(len(syllable)-1, -1, -1):
                    if vowel(syllable[i]) and word_with_real_dichrona(syllable):
                        modified_syllable = syllable[:i+1] + '_' + syllable[i+1:].replace("^", "").replace("_", "")
                        break
            elif position == -1 and (properispomenon(new_version) or proparoxytone(new_version)):
                # Find the last vowel in syllable and append '^' after it
                for i in range(len(syllable)-1, -1, -1):
                    if vowel(syllable[i]) and word_with_real_dichrona(syllable):
                        modified_syllable = syllable[:i+1] + '^' + syllable[i+1:].replace("^", "").replace("_", "")
                        break
            modified_syllable_positions.append((position, modified_syllable))
            
        new_version = ''.join(syllable for _, syllable in modified_syllable_positions)

        merged = merge_or_overwrite_markup(new_version, old_version)

        if macronized_diphthong(merged):
            logging.debug(f"apply_accentuation_rules just macronized a diphthong, so we returned the old version: {merged}")
            return old_version
        return merged
