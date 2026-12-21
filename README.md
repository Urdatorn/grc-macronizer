# grc-macronizer: A High-Precision Macronizer for Ancient Greek

[![DOI](docs/media/zenodo.24287341.svg)](https://doi.org/10.5281/zenodo.24287341)
[![PyPI](https://img.shields.io/pypi/v/grc-macronizer?color=blue&label=PyPI&logo=python&logoColor=white&cacheSeconds=3600)](https://pypi.org/project/grc-macronizer/)

<img src="docs/media/macronizer.gif" width="300">

This is the first software to automatically mark the vowel length of alphas, iotas and ypsilons in Ancient Greek text, a crucial task for any research on Greek prosody and verse. Developed by me, Albin Thörn Cleland, as part of my doctoral research at Lund university, it is geared towards batch macronizing corpora with machine-friendly markup, avoiding combining diacritics and everything that doesn't render in standard IDE and terminal fonts unless specifically asked for.

A quick and superficial presentation of the method and the results is included in [these slides](docs/Makroniserare_Filologkonferensen_25.pdf) (in Swedish).

# Installation

grc-macronizer needs Python 3.12. Install it from PyPI:

```
pip install grc-macronizer
```

It also needs a parser for tokens, lemmas, part of speech and morphology. Install one of the two (the macronizer stops with an error that tells you what to install if the chosen parser is missing):

- **odyCy** (the default, `Macronizer(parser='odycy')`), which is not on PyPI:

  ```
  pip install "grc-odycy-joint-trf @ https://huggingface.co/chcaa/grc_odycy_joint_trf/resolve/main/grc_odycy_joint_trf-0.7.0-py3-none-any.whl"
  ```

- **Stoicheia** ([Ericu950/Stoicheia-tagger-parser](https://huggingface.co/Ericu950/Stoicheia-tagger-parser), `Macronizer(parser='stoicheia')`). The model (1.7 GB) is downloaded from the Hugging Face Hub on first use, and a GPU is recommended:

  ```
  pip install "grc-macronizer[stoicheia]"
  ```

To work on the code instead, clone the repository and install it with `pip install -e ".[test]"` (plus a parser, as above). Check the installation with `python scripts/macronize_tests.py`, and run the test suite with `pytest` from the repository root.

# How to use

Start macronizing by running the notebook [here](macronize.ipynb), or by modifying this minimal script:

```
import re

from grc_macronizer import Macronizer

macronizer = Macronizer(make_prints=False)  # or Macronizer(parser='stoicheia', make_prints=False)

input = "Δαρείου καὶ Παρυσάτιδος γίγνονται παῖδες δύο, πρεσβύτερος μὲν Ἀρταξέρξης, νεώτερος δὲ Κῦρος"

output = macronizer.macronize(input)

output_split = [sentence for sentence in re.findall(r'[^.\n;\u037e]+[.\n;\u037e]?', output) if sentence]
for line in output_split[:500]:
    print(line)
```

For epic diction (Homer, Hesiod, the Homeric Hymns, Apollonius Rhodius and all later hexameter and elegiac poets), pass `genre='epic'`: `macronizer.macronize(text, genre='epic')`. The verse lexicon then takes its lengths from epic verse only, metrical lengthening included (ἀ_θάνατος); for any other genre it takes them from drama and lyric only, so that epic lengths never reach prose or drama.

Note that if you have a newer spaCy pipeline for Ancient Greek, it is easy to substitute it for odyCy. Indeed, the *rest of the software has no legacy dependencies and should run with the latest python*.

# Machine Learning

This software was used to prepare training data for different transformer models, which pick up on and generalize the regularities and slightly improve the scores on [Norma, the benchmark for macronization](https://huggingface.co/datasets/Urdatorn/norma).

# License

(C) 2024 Albin Thörn Cleland

This repository is under the MIT license (see [LICENSE](LICENSE)). If you have found this repository useful, please cite it in the following way:

> Thörn Cleland, Albin and Eric Cullhed (Forthcoming). Automatic Annotation of Ancient Greek Vowel Length.
