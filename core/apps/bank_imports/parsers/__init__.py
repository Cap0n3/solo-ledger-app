"""Single entry point for reading a bank statement.

The bank's export format can change without notice: everything that knows it
lives in this package, and the rest of the application calls `statement_parse`.
"""

from .base import (
    BankStatementParseError,
    ParsedStatement,
    ParsedTransaction,
    StatementParser,
)
from .postfinance import PostFinanceParser

__all__ = [
    "BankStatementParseError",
    "ParsedStatement",
    "ParsedTransaction",
    "statement_parse",
]


def statement_parse(content: bytes) -> ParsedStatement:
    """Read a statement file with the parser of the only format known so far."""
    parser: StatementParser = PostFinanceParser()
    return parser.parse(content)
