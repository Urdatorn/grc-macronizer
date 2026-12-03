"""
odyCy (grc_odycy_joint_trf) as the parser for Text: tokens, lemmas, POS and morphology.

The default; the alternative is stoicheia_parser.py. Both modules have the same interface,
used by Text:

    vocab()                         the spaCy Vocab to read cached DocBins with
    docs_for_sentences(sentences)   one spaCy Doc per sentence

grc_odycy_joint_trf is imported only when one of these is called.
"""

from tqdm import tqdm

ODYCY_WHEEL = "https://huggingface.co/chcaa/grc_odycy_joint_trf/resolve/main/grc_odycy_joint_trf-0.7.0-py3-none-any.whl"

_cached_nlp = None


class ParserNotInstalledError(ImportError):
    """The parser chosen with Macronizer(parser=...) is not installed."""


def get_nlp():
    '''
    grc_odycy_joint_trf.load() takes several seconds (disk I/O + weight
    deserialization) and previously ran on every single Text() construction,
    even in the custom_doc/doc_from_file branches where it is only ever used
    for its .vocab (no forward pass). Caching it here is a pure performance
    fix -- it does not change which model or vocab is used, only how often
    it's loaded from disk.
    '''
    global _cached_nlp
    if _cached_nlp is None:
        try:
            import grc_odycy_joint_trf
        except ImportError as e:
            raise ParserNotInstalledError(
                "The odyCy parser (the default, Macronizer(parser='odycy')) is not installed. "
                "Install it with\n\n"
                f'    pip install "grc-odycy-joint-trf @ {ODYCY_WHEEL}"\n\n'
                "or use the Stoicheia parser instead: pip install \"grc-macronizer[stoicheia]\" "
                "and Macronizer(parser='stoicheia')."
            ) from e
        _cached_nlp = grc_odycy_joint_trf.load()
    return _cached_nlp


def vocab():
    return get_nlp().vocab


def docs_for_sentences(sentences):
    nlp = get_nlp()
    return list(tqdm(nlp.pipe(sentences), total=len(sentences), leave=False, desc="odyCy pipeline"))
