"""Sentence splitting: abbreviations split only where they should, and hedging
does not change the split."""
from __future__ import annotations

import pytest

from app.orchestration.pipeline import _hedged_text
from app.services.verification_checks import split_sentences


@pytest.mark.parametrize(
    "text, expected",
    [
        # Uppercase acronyms are not abbreviations, so these must split.
        ("Results on MS. The model reached 28.4 BLEU.", 2),
        ("The baseline AL. The model reached 28.4 BLEU.", 2),
        # Real abbreviations do not split.
        ("Fig. 2 shows the model reached 32.1 BLEU. It is clear.", 2),
        ("Dr. Smith said it worked. It did.", 2),
        ("Compared to vs. the baseline it wins. Yes.", 2),
        ("Results match et al. in this study. It is clear.", 2),
        # Decimals are not sentence ends.
        ("The model reached 28.4 BLEU. It is clear.", 2),
    ],
)
def test_split_count(text: str, expected: int) -> None:
    assert len(split_sentences(text)) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Results on MS. The model reached 28.4 BLEU.",
        "Fig. 2 shows the model reached 32.1 BLEU. Training took three weeks.",
        "Dr. Smith said it worked. It did.",
        "Compared to vs. the baseline it wins. Yes.",
    ],
)
def test_hedging_keeps_the_split(text: str) -> None:
    """_hedged_text lowercases the first letter; the split must not change."""
    assert len(split_sentences(_hedged_text(text))) == len(split_sentences(text))
