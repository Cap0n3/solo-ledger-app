import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from core.apps.bank_imports.parsers import BankStatementParseError, statement_parse

SAMPLE_PATH = Path(__file__).parent / "data" / "statement.csv"

HEADER = (
    "Date de début:,01.08.2026,,,,,\n"
    "Date de fin:,21.10.2026,,,,,\n"
    "Monnaie:,CHF,,,,,\n"
    ",,,,,,\n"
    "Date,Type de transaction,Texte de notification,Crédit en CHF,Débit en CHF,"
    "Label,Catégorie\n"
    ",,,,,,\n"
)


def statement(*rows: str) -> bytes:
    return (HEADER + "".join(row + "\n" for row in rows)).encode()


def test_sample_statement_is_read_from_header_to_footer():
    parsed = statement_parse(SAMPLE_PATH.read_bytes())

    assert parsed.period_start == datetime.date(2026, 8, 1)
    assert parsed.period_end == datetime.date(2026, 10, 21)
    assert parsed.currency == "CHF"
    # Nine transactions; the disclaimer under them is not one.
    assert len(parsed.transactions) == 9
    credits = [line for line in parsed.transactions if line.is_credit]
    assert len(credits) == 6
    newest = parsed.transactions[0]
    assert newest.booked_on == datetime.date(2026, 10, 9)
    assert newest.amount == Decimal("280")
    assert newest.sender_text.startswith("TESTEUR ALICE")
    assert newest.communication == ""


def test_amounts_are_positive_whatever_the_direction_and_the_decimals():
    parsed = statement_parse(SAMPLE_PATH.read_bytes())
    amounts = {
        (transaction.is_credit, transaction.amount)
        for transaction in parsed.transactions
    }

    assert (False, Decimal("79.6")) in amounts
    assert (True, Decimal("475.8")) in amounts
    assert (False, Decimal("180")) in amounts


def test_sender_and_communication_are_cut_out_of_the_notification_text():
    parsed = statement_parse(SAMPLE_PATH.read_bytes())
    by_amount = {transaction.amount: transaction for transaction in parsed.transactions}

    with_reference = by_amount[Decimal("160")]
    assert with_reference.sender_text.startswith("FICTIF BRUNO")
    assert with_reference.communication == "MGR-00736- FICTIF BRUNO 26-27"
    # The communication stops where the bank's own references start.
    lesson = [
        transaction
        for transaction in parsed.transactions
        if transaction.communication == "COURS DE GUITARE"
    ]
    assert len(lesson) == 1
    assert lesson[0].sender_text.startswith("DAVID EXEMPLE")


def test_quoted_field_with_a_comma_stays_one_field():
    parsed = statement_parse(SAMPLE_PATH.read_bytes())

    twint = [
        transaction
        for transaction in parsed.transactions
        if "TWINT" in transaction.notification_text
    ]
    assert len(twint) == 1
    assert "FICTIF, FRANK" in twint[0].notification_text
    assert twint[0].is_credit is False


def test_windows_encoded_file_is_still_read():
    content = statement("05.10.2026,X,CRÉDIT EXPÉDITEUR: INVENTÉ CHLOÉ,270,,,").decode()

    parsed = statement_parse(content.encode("cp1252"))

    assert parsed.transactions[0].sender_text == "INVENTÉ CHLOÉ"


def test_file_without_the_column_header_is_refused():
    with pytest.raises(BankStatementParseError) as excinfo:
        statement_parse(b"just,some,other,file\n1,2,3,4\n")

    assert excinfo.value.line_number is None


def test_missing_column_is_refused():
    content = (
        "Date de début:,01.08.2026\nDate de fin:,21.10.2026\nMonnaie:,CHF\n"
        "Date,Type de transaction,Texte de notification,Débit en CHF\n"
    ).encode()

    with pytest.raises(BankStatementParseError) as excinfo:
        statement_parse(content)

    assert excinfo.value.line_number == 4


@pytest.mark.parametrize(
    "row",
    [
        "32.10.2026,X,CRÉDIT,280,,,",
        "05.10.2026,X,CRÉDIT,deux cents,,,",
        "05.10.2026,X,CRÉDIT,,,,",
        "05.10.2026,X",
    ],
    ids=["date", "amount", "no-amount", "short-row"],
)
def test_unreadable_line_is_refused_with_its_line_number(row):
    content = statement("06.10.2026,X,CRÉDIT,160,,,", row)

    with pytest.raises(BankStatementParseError) as excinfo:
        statement_parse(content)

    # Six header lines, one good line, then the faulty one.
    assert excinfo.value.line_number == 8


def test_missing_period_is_refused():
    content = (
        "Monnaie:,CHF\n"
        "Date,Type de transaction,Texte de notification,Crédit en CHF,Débit en CHF\n"
    ).encode()

    with pytest.raises(BankStatementParseError):
        statement_parse(content)
