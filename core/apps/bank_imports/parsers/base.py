"""What every bank statement parser returns, whatever the bank's format.

Nothing outside `parsers/` may depend on the columns or the wording of a bank
export: the rest of the application only sees these normalized objects.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True)
class ParsedTransaction:
    """One line of a statement.

    `amount` is always positive; `is_credit` says which way the money went.
    `sender_text` is who sent the money, followed by whatever the bank prints
    after the name (usually an address). `communication` is the free text of
    the transfer. Both are empty when the bank gives none.
    """

    booked_on: date
    amount: Decimal
    is_credit: bool
    notification_text: str
    sender_text: str
    communication: str


@dataclass(frozen=True)
class ParsedStatement:
    period_start: date
    period_end: date
    currency: str
    transactions: list[ParsedTransaction]


class BankStatementParseError(Exception):
    """The file cannot be read as a statement.

    `message` is shown to the user. `line_number` is the line of the file at
    fault, when a single line is.
    """

    def __init__(self, message: str, *, line_number: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.line_number = line_number


class StatementParser(Protocol):
    def parse(self, content: bytes) -> ParsedStatement:
        """Read a whole file, or raise `BankStatementParseError`."""
        ...
