"""
Stoicheia-tagger-parser (Ericu950/Stoicheia-tagger-parser) as an alternative to odyCy.

Selected with Macronizer(parser="stoicheia"); the default is odycy_parser.py, with the same
interface (vocab(), docs_for_sentences()). The model is a character-level joint tagger,
lemmatizer and dependency parser trained on the OGA treebank. Its native output is the
AGDT/Perseus 9-position tag, the same scheme as OGA's CoNLL-U files, so this module turns
each predicted word into an oga_conllu.OgaToken and reuses oga_conllu's AGDT -> UD mapping.
The result is a list of spaCy Docs with the same lemma_/pos_/morph conventions as odyCy's,
and everything downstream of Text is unchanged.

Stoicheia does not tokenize; tokenize() below splits a sentence the way Text's
diagnostic word_list() does (whitespace and the same punctuation set; elision apostrophes
stay on their word), so every word token is a word of the text.

Requires transformers, torch and huggingface_hub (the model code is fetched from the Hub
with trust_remote_code). The model has 405M parameters; a GPU is recommended.
"""

from __future__ import annotations

import re
import sys

from .oga_conllu import OgaToken, _build_morph_string

REPO = "Ericu950/Stoicheia-tagger-parser"
MAX_WORDS = 300     # model limit 384 words / 2048 characters per sentence
MAX_CHARS = 1800
BATCH = 32

# the punctuation word_list() strips, each as its own token
_PUNCT = r'·;·\.,!?;:"()\[\]{}<>«»⌞⌟\-—…|⏑⏓†×'
_TOKEN_RE = re.compile(rf'[^\s{_PUNCT}]+|[{_PUNCT}]')

# AGDT positional tag: pos, person, number, tense, mood, voice, gender, case, degree
_XPOS_KEYS = (None, "Person", "Number", "Tense", "Mood", "Voice", "Gender", "Case", "Degree")

_model = _proc = _device = None


def tokenize(sentence):
    """
    -> (tokens, spaces): tokens split like word_list() plus punctuation tokens, and
    whether each token is followed by whitespace.

    >>> tokenize("κἀγὼ λέγω, ὦ φίλ' ἄνερ.")
    (['κἀγὼ', 'λέγω', ',', 'ὦ', "φίλ'", 'ἄνερ', '.'], [True, False, True, True, True, False, False])
    """
    tokens, spaces = [], []
    for m in _TOKEN_RE.finditer(sentence):
        tokens.append(m.group())
        spaces.append(m.end() < len(sentence) and sentence[m.end()].isspace())
    return tokens, spaces


def xpos_to_oga_token(form, lemma, xpos):
    """
    >>> t = xpos_to_oga_token("λέγω", "λέγω", "v1spia---")
    >>> t.upos, t.feats["Mood"], t.feats["Number"]
    ('v', 'i', 's')
    """
    xpos = (xpos or "").ljust(9, "-")
    feats = {k: c for k, c in zip(_XPOS_KEYS, xpos) if k and c != "-"}
    return OgaToken(form=form, lemma=lemma or form, upos=xpos[0], xpos=xpos, feats=feats)


def _load():
    global _model, _proc, _device
    if _model is None:
        try:
            import torch
            from huggingface_hub import hf_hub_download, snapshot_download
            from safetensors.torch import load_file
            from transformers import AutoConfig, AutoModel
        except ImportError as e:
            from .odycy_parser import ParserNotInstalledError
            raise ParserNotInstalledError(
                f"The Stoicheia parser (Macronizer(parser='stoicheia')) needs {e.name}, which is "
                "not installed. Install its dependencies with\n\n"
                '    pip install "grc-macronizer[stoicheia]"\n\n'
                "The model itself is downloaded from the Hugging Face Hub on first use."
            ) from e
        local = snapshot_download(REPO, allow_patterns=["*.json", "*.txt", "*.py", "*.model"])
        if local not in sys.path:
            sys.path.insert(0, local)
        from processing_char_bert_joint import CharBertJointProcessor
        _device = "cuda" if torch.cuda.is_available() else "cpu"
        # from_config + load_state_dict rather than from_pretrained: older transformers
        # (e.g. 4.41, odyCy's pin) fail on this checkpoint's safetensors metadata
        config = AutoConfig.from_pretrained(REPO, trust_remote_code=True)
        _model = AutoModel.from_config(config, trust_remote_code=True)
        _model.load_state_dict(load_file(hf_hub_download(REPO, "model.safetensors")), strict=True)
        _model = _model.to(_device).eval()
        _proc = CharBertJointProcessor.from_pretrained(local)
    return _model, _proc, _device


def _chunks(tokens):
    """Split a token list into pieces within the model's word and character limits."""
    piece, n_chars = [], 0
    for t in tokens:
        if piece and (len(piece) >= MAX_WORDS or n_chars + len(t) + 1 > MAX_CHARS):
            yield piece
            piece, n_chars = [], 0
        piece.append(t)
        n_chars += len(t) + 1
    if piece:
        yield piece


def tag(token_lists):
    """Tag pre-tokenized sentences -> per sentence, a list of (form, lemma, xpos)."""
    model, proc, device = _load()  # first, so a missing torch gets the informative error
    import torch
    pieces, owner = [], []
    for s, tokens in enumerate(token_lists):
        for piece in _chunks(tokens):
            pieces.append(piece)
            owner.append(s)
    out = [[] for _ in token_lists]
    for i in range(0, len(pieces), BATCH):
        batch = proc(pieces[i:i + BATCH])
        inputs = {k: v.to(device) for k, v in batch.items() if k != "_forms"}
        with torch.no_grad(), torch.autocast(device, dtype=torch.bfloat16, enabled=device == "cuda"):
            res = model(**inputs)
        for s, words in zip(owner[i:i + BATCH], proc.decode(res, batch)):
            out[s].extend((w["form"], w["lemma"], w["xpos"]) for w in words)
    return out


def vocab():
    """Blank Ancient Greek vocab: Stoicheia docs need no odyCy weights."""
    from .class_text import _get_blank_vocab
    return _get_blank_vocab()


def docs_for_sentences(sentences):
    """Tokenize, tag and build one spaCy Doc per sentence (odyCy-style lemma_/pos_/morph)."""
    from spacy.tokens import Doc
    tokenized = [tokenize(s) for s in sentences]
    tagged = tag([t for t, _ in tokenized])
    docs = []
    for (tokens, spaces), words in zip(tokenized, tagged):
        # The model reads punctuation tokens (as a feature of the neighbouring word) but returns
        # analyses for words only, in order (and skips words it cannot encode): align them.
        doc = Doc(vocab(), words=tokens, spaces=spaces)
        k = 0
        for tok in doc:
            if k < len(words) and words[k][0] == tok.text:
                form, lemma, xpos = words[k]
                k += 1
                pos, ufeats = _build_morph_string(xpos_to_oga_token(form, lemma, xpos))
                tok.lemma_ = lemma or form
                tok.pos_ = pos
                tok.set_morph(ufeats)
            else:
                # punctuation, or a word the model skips (e.g. one with digamma, not in its alphabet)
                tok.lemma_ = tok.text
                tok.pos_ = "PUNCT" if re.fullmatch(f"[{_PUNCT}]", tok.text) else "X"
        assert k == len(words), (tokens, [w[0] for w in words])
        docs.append(doc)
    return docs
