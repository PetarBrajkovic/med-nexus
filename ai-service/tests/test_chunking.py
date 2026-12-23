import pytest

from app.chunking import CHUNK_OVERLAP, CHUNK_SIZE, chunk_text
from app.embeddings import get_models


@pytest.mark.parametrize("text", ["", " \t\n"])
def test_empty_text(text):
    assert chunk_text(text) == []


def test_short_text_preserves_whitespace_and_case():
    text = "  Metformin\n\nDose: 500 mg.\t"
    assert chunk_text(text) == [text]


def test_exact_boundary():
    text = "pain " * CHUNK_SIZE
    assert chunk_text(text) == [text]
    assert len(chunk_text(text + "fever")) == 2


def test_long_text_has_overlap_and_reaches_the_end():
    words = ["pain"] * 350 + ["fever"] * 50 + ["cough"] * 350 + ["rash"] * 51
    chunks = chunk_text(" ".join(words))
    assert [chunk.split() for chunk in chunks] == [words[:400], words[350:750], words[700:]]
    assert len(chunks[0].split()) == CHUNK_SIZE
    assert chunks[0].split()[-CHUNK_OVERLAP:] == chunks[1].split()[:CHUNK_OVERLAP]


def test_overlap_keeps_whole_wordpieces_together():
    text = "metformin " * 150
    first, last = chunk_text(text)
    assert first == " ".join(["metformin"] * 133)
    assert last == "metformin " * 34


def test_unicode_and_wordpieces_are_verbatim_and_fit_the_model():
    text = "🩺 Résumé\n" + "β-blockers: 50 μg — metformin.\t" * 100 + "End."
    chunks = chunk_text(text)
    tokenizer = get_models().tokenizer
    assert len(chunks) > 2
    assert chunks[0].startswith("🩺 Résumé\n")
    assert chunks[-1].endswith("End.")
    for chunk in chunks:
        assert chunk in text
        assert len(tokenizer.encode(chunk)) <= 512
