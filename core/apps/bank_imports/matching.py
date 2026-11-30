"""Text comparison for the bank import: pure functions, no database access.

Bank texts are upper-case, may carry accents, put the first name and the last
name in either order and sometimes break a word in two (« ALE XANDRE »). The
comparisons here ignore all of that (SPECS « Texte de notification »).
"""

import re
import unicodedata

# Shorter words (« DE », « LE », initials) are found in almost any text.
MINIMUM_NAME_WORD_LENGTH = 3
# « MGR-00736 », « MG-000697 »: a few letters, a dash, digits.
INVOICE_REFERENCE_PATTERN = re.compile(r"(?<![A-Z0-9])[A-Z]{2,5}-\d{3,}")


def text_without_accents(text: str) -> str:
    """Upper-case text with its accents removed, punctuation kept."""
    decomposed = unicodedata.normalize("NFD", text)
    letters: list[str] = []
    for character in decomposed:
        if unicodedata.category(character) != "Mn":
            letters.append(character)
    return "".join(letters).upper()


def text_normalize(text: str) -> str:
    """Upper-case words of letters and digits, separated by single spaces."""
    words = re.sub(r"[^A-Z0-9]+", " ", text_without_accents(text))
    return words.strip()


def text_compact(text: str) -> str:
    """The normalized text with every space removed."""
    return text_normalize(text).replace(" ", "")


def reference_name_matches(*, reference_name: str, text: str) -> bool:
    """Whether every word of the reference name is found in the text.

    The words are looked for in the text stripped of its spaces, so their
    order does not matter and a word the bank broke in two is still found.
    Words too short to mean anything are left out; a name made only of such
    words never matches. There is no tolerance for misspellings: a near miss
    is left for the user to decide.
    """
    words: list[str] = []
    for word in text_normalize(reference_name).split():
        if len(word) >= MINIMUM_NAME_WORD_LENGTH:
            words.append(word)
    if not words:
        return False
    compact_text = text_compact(text)
    return all(word in compact_text for word in words)


def keyword_found(*, keywords: list[str], text: str) -> str | None:
    """The first keyword present in the text as a whole word, if any.

    Case and accents are ignored. « MGR » is found in « MGR-00736 », not in
    « IMGRAPH ».
    """
    padded_text = f" {text_normalize(text)} "
    for keyword in keywords:
        normalized_keyword = text_normalize(keyword)
        if normalized_keyword and f" {normalized_keyword} " in padded_text:
            return keyword
    return None


def has_invoice_reference(text: str) -> bool:
    """Whether the text carries something shaped like an invoice reference.

    The reference is never looked up: invoicing happens outside the
    application, so it only strengthens a match.
    """
    return INVOICE_REFERENCE_PATTERN.search(text_without_accents(text)) is not None
