import pytest

from core.apps.bank_imports.matching import (
    has_invoice_reference,
    keyword_found,
    reference_name_matches,
    text_normalize,
)


def test_text_is_normalized_to_upper_case_words_without_accents():
    assert text_normalize("Chloé  d'Inventé-Rey, 2e") == "CHLOE D INVENTE REY 2E"


@pytest.mark.parametrize(
    ("reference_name", "text"),
    [
        ("Alice Testeur", "TESTEUR ALICE RUE DE L'EXEMPLE 1 1200 TESTVILLE"),
        ("Testeur Alice", "ALICE TESTEUR"),
        ("Chloé Inventé", "INVENTE CHLOE CHEMIN DE-L'ESSAI 3"),
        ("Alexandre Fictif", "000000-10/2026 FICTIF ALE XANDRE SUBSIDE"),
        ("Marie de la Tour", "TOUR MARIE AVENUE DU TEST"),
        ("[TEST] Lina Rossi", "TEST LINA ROSSI RUE DU TEST 7"),
    ],
    ids=["reversed", "same-order", "accents", "broken-word", "particles", "seed"],
)
def test_reference_name_is_found_whatever_the_order_the_accents_and_the_breaks(
    reference_name, text
):
    assert reference_name_matches(reference_name=reference_name, text=text)


@pytest.mark.parametrize(
    ("reference_name", "text"),
    [
        ("Alice Testeur", "TESTEUR BRUNO RUE DE L'EXEMPLE 1"),
        ("Alice Testeur", "ALICE AUTRE RUE DU TEST"),
        ("Alice Testeur", "ALYCE TESTEUR"),
        ("De La", "DELA RUE DE LA GARE"),
        ("", "TESTEUR ALICE"),
    ],
    ids=["first-name", "last-name", "misspelling", "particles-only", "empty"],
)
def test_reference_name_is_not_found_when_a_word_is_missing(reference_name, text):
    assert not reference_name_matches(reference_name=reference_name, text=text)


def test_keyword_is_found_as_a_whole_word_ignoring_case_and_accents():
    keywords = ["cours", "leçon", "MGR"]

    assert keyword_found(keywords=keywords, text="COURS DE GUITARE") == "cours"
    assert keyword_found(keywords=keywords, text="LECON DE CHANT") == "leçon"
    assert keyword_found(keywords=keywords, text="MGR-00736- FICTIF BRUNO") == "MGR"
    assert keyword_found(keywords=keywords, text="CONCOURS IMGRAPH") is None
    assert keyword_found(keywords=keywords, text="") is None
    assert keyword_found(keywords=[" "], text="ANYTHING") is None


def test_invoice_reference_is_letters_a_dash_and_digits():
    assert has_invoice_reference("MGR-00736- FICTIF BRUNO 26-27")
    assert has_invoice_reference("MG-000697")
    assert not has_invoice_reference("000000-10/2026-000000 SUBSIDE FICTIF")
    assert not has_invoice_reference("FICTIF BRUNO 26-27")
    assert not has_invoice_reference("")
