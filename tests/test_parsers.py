"""A missing parser raises ParserNotInstalledError, which says what to install."""
import sys

import pytest

from grc_macronizer import Macronizer, ParserNotInstalledError
from grc_macronizer import odycy_parser, stoicheia_parser


def test_missing_odycy(monkeypatch):
    monkeypatch.setitem(sys.modules, "grc_odycy_joint_trf", None)  # import fails
    monkeypatch.setattr(odycy_parser, "_cached_nlp", None)
    with pytest.raises(ParserNotInstalledError, match="grc-odycy-joint-trf @ https://"):
        odycy_parser.get_nlp()


def test_missing_stoicheia_dependencies(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", None)
    monkeypatch.setattr(stoicheia_parser, "_model", None)
    with pytest.raises(ParserNotInstalledError, match=r"grc-macronizer\[stoicheia\]"):
        stoicheia_parser.tag([["λόγος"]])


def test_macronize_without_parser(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "grc_odycy_joint_trf", None)
    monkeypatch.setattr(odycy_parser, "_cached_nlp", None)
    with pytest.raises(ParserNotInstalledError):
        Macronizer(make_prints=False, doc_from_file=False).macronize("ἄνδρα μοι ἔννεπε, μοῦσα")


def test_unknown_parser():
    with pytest.raises(ValueError):
        Macronizer(parser="spacy")
