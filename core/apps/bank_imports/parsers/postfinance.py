"""Parser of the PostFinance CSV export (« export_mouvements »).

Layout (SPECS « Structure du fichier CSV bancaire »): metadata lines
`Libellé:,valeur`, the column header, the transactions from the newest to the
oldest, then a disclaimer. Empty lines separate the blocks.
"""

import csv
import io
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.utils.translation import gettext as _

from .base import BankStatementParseError, ParsedStatement, ParsedTransaction

COLUMN_DATE = "Date"
COLUMN_NOTIFICATION = "Texte de notification"
COLUMN_CREDIT = "Crédit en CHF"
COLUMN_DEBIT = "Débit en CHF"
REQUIRED_COLUMNS = (COLUMN_DATE, COLUMN_NOTIFICATION, COLUMN_CREDIT, COLUMN_DEBIT)

METADATA_PERIOD_START = "Date de début:"
METADATA_PERIOD_END = "Date de fin:"
METADATA_CURRENCY = "Monnaie:"
FOOTER_LABEL = "Disclaimer:"

DATE_FORMAT = "%d.%m.%Y"

SENDER_MARKERS = ("DONNEUR D'ORDRE:", "EXPÉDITEUR:")
COMMUNICATION_MARKER = "COMMUNICATIONS:"
# Labels that end the zone opened by a previous one.
NOTIFICATION_MARKERS = (
    *SENDER_MARKERS,
    COMMUNICATION_MARKER,
    "REFERENCES:",
    "NO DE RÉFÉRENCE:",
    "DESTINATAIRE PAIEMENT:",
    "ID DE TRANSACTION:",
)
MARKER_PATTERN = re.compile(
    "|".join(re.escape(marker) for marker in NOTIFICATION_MARKERS)
)


def _decode(content: bytes) -> str:
    """The export is UTF-8; older ones may come in the Windows encoding."""
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace")


def _zone_after(text: str, markers: tuple[str, ...]) -> str:
    """What follows the first of `markers`, up to the next known label."""
    for marker in markers:
        start = text.find(marker)
        if start == -1:
            continue
        zone_start = start + len(marker)
        next_marker = MARKER_PATTERN.search(text, zone_start)
        zone_end = len(text) if next_marker is None else next_marker.start()
        return text[zone_start:zone_end].strip()
    return ""


def _date_parse(value: str, *, line_number: int) -> date:
    try:
        return datetime.strptime(value.strip(), DATE_FORMAT).date()
    except ValueError as error:
        raise BankStatementParseError(
            _("La date n'est pas lisible."), line_number=line_number
        ) from error


def _amount_parse(value: str, *, line_number: int) -> Decimal:
    try:
        amount = Decimal(value.strip())
    except InvalidOperation as error:
        raise BankStatementParseError(
            _("Le montant n'est pas lisible."), line_number=line_number
        ) from error
    if not amount.is_finite():
        raise BankStatementParseError(
            _("Le montant n'est pas lisible."), line_number=line_number
        )
    return abs(amount)


def _is_empty(row: list[str]) -> bool:
    return all(cell.strip() == "" for cell in row)


class PostFinanceParser:
    def parse(self, content: bytes) -> ParsedStatement:
        reader = csv.reader(io.StringIO(_decode(content)))
        metadata: dict[str, str] = {}
        columns: dict[str, int] | None = None
        transactions: list[ParsedTransaction] = []
        for row in reader:
            line_number = reader.line_num
            if _is_empty(row):
                continue
            first_cell = row[0].strip()
            if columns is None:
                if first_cell == COLUMN_DATE:
                    columns = self._columns(row, line_number=line_number)
                elif len(row) > 1:
                    metadata[first_cell] = row[1].strip()
                continue
            if first_cell == FOOTER_LABEL:
                break
            transactions.append(
                self._transaction(row, columns=columns, line_number=line_number)
            )
        if columns is None:
            raise BankStatementParseError(
                _("Ce fichier n'est pas un export de mouvements reconnu.")
            )
        return ParsedStatement(
            period_start=self._metadata_date(metadata, METADATA_PERIOD_START),
            period_end=self._metadata_date(metadata, METADATA_PERIOD_END),
            currency=metadata.get(METADATA_CURRENCY, ""),
            transactions=transactions,
        )

    def _columns(self, row: list[str], *, line_number: int) -> dict[str, int]:
        positions: dict[str, int] = {}
        for index, name in enumerate(row):
            positions[name.strip()] = index
        for name in REQUIRED_COLUMNS:
            if name not in positions:
                raise BankStatementParseError(
                    _("Une colonne attendue manque dans ce fichier."),
                    line_number=line_number,
                )
        return positions

    def _metadata_date(self, metadata: dict[str, str], label: str) -> date:
        value = metadata.get(label)
        if value is None:
            raise BankStatementParseError(
                _("La période du relevé manque dans l'en-tête du fichier.")
            )
        try:
            return datetime.strptime(value, DATE_FORMAT).date()
        except ValueError as error:
            raise BankStatementParseError(
                _("La période du relevé n'est pas lisible.")
            ) from error

    def _transaction(
        self, row: list[str], *, columns: dict[str, int], line_number: int
    ) -> ParsedTransaction:
        last_position = max(columns[name] for name in REQUIRED_COLUMNS)
        if len(row) <= last_position:
            raise BankStatementParseError(
                _("La ligne est incomplète."), line_number=line_number
            )
        credit = row[columns[COLUMN_CREDIT]].strip()
        debit = row[columns[COLUMN_DEBIT]].strip()
        if credit == "" and debit == "":
            raise BankStatementParseError(
                _("La ligne ne porte aucun montant."), line_number=line_number
            )
        is_credit = credit != ""
        amount_text = credit if is_credit else debit
        notification_text = row[columns[COLUMN_NOTIFICATION]].strip()
        return ParsedTransaction(
            booked_on=_date_parse(row[columns[COLUMN_DATE]], line_number=line_number),
            amount=_amount_parse(amount_text, line_number=line_number),
            is_credit=is_credit,
            notification_text=notification_text,
            sender_text=_zone_after(notification_text, SENDER_MARKERS),
            communication=_zone_after(notification_text, (COMMUNICATION_MARKER,)),
        )
