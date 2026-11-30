"""Fake bank statements for the tests, in the layout of the real export.

Every name is invented; nothing here comes from a real statement.
"""

from pathlib import Path

SAMPLE_PATH = Path(__file__).parent / "data" / "statement.csv"

HEADER = (
    "Date de début:,01.08.2026,,,,,\n"
    "Date de fin:,21.10.2026,,,,,\n"
    "Catégorie:,Tous,,,,,\n"
    "Compte:,CH0000000000000000000,,,,,\n"
    "Monnaie:,{currency},,,,,\n"
    ",,,,,,\n"
    "Date,Type de transaction,Texte de notification,Crédit en CHF,Débit en CHF,"
    "Label,Catégorie\n"
    ",,,,,,\n"
)
FOOTER = ",,,,,,\nDisclaimer:,,,,,,\nTexte factice.,,,,,,\n"


def credit(day: str, sender: str, amount: str, communication: str = "") -> str:
    """A transfer received, as the bank prints it."""
    text = f"CRÉDIT DONNEUR D'ORDRE: {sender} RUE DU TEST 1 1200 TESTVILLE"
    if communication:
        text += f" COMMUNICATIONS: {communication}"
    return f"{day},Enregistrement comptable,{text},{amount},,,Autres recettes"


def debit(day: str, amount: str) -> str:
    text = "DÉBIT CH0000000000000000001 COMMERCE FICTIF TESTVILLE"
    return f"{day},Enregistrement comptable,{text},,-{amount},,Dépenses autres"


def statement_bytes(*rows: str, currency: str = "CHF") -> bytes:
    """A statement file; rows go from the newest to the oldest, as exported."""
    body = "".join(row + "\n" for row in rows)
    return (HEADER.format(currency=currency) + body + FOOTER).encode()
