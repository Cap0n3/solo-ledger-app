import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from core.apps.accounting.models import Payment, PaymentMethod
from core.apps.accounting.services import (
    AllocationInput,
    one_off_income_create,
    payment_create,
)
from core.apps.accounts.models import Profession
from core.apps.students.models import Payer, Student
from core.apps.students.selectors import reference_name_directory
from core.apps.students.services import reference_name_alias_create

from .matching import reference_name_matches
from .models import BankStatement, BankTransaction
from .parsers import BankStatementParseError, ParsedTransaction, statement_parse
from .selectors import allocation_proposal_for_target, bank_transaction_analysis

logger = logging.getLogger(__name__)

CURRENCY = "CHF"

# What identifies a transaction, the bank giving no identifier: its day, its
# exact amount and its notification text (SPECS « Doublons »).
TransactionIdentity = tuple[date, Decimal, str]


@dataclass(frozen=True)
class BankStatementImportResult:
    """What an import did, for the summary shown to the user."""

    statement: BankStatement
    matched_count: int
    to_verify_count: int
    non_professional_count: int
    ignored_debit_count: int
    duplicate_count: int


@dataclass(frozen=True)
class MatchLine:
    """One payment to create from a transaction: who it is for and how much."""

    amount: Decimal
    student: Student | None = None
    payer: Payer | None = None

    @property
    def target(self) -> Student | Payer:
        if self.student is not None:
            return self.student
        if self.payer is not None:
            return self.payer
        raise ValueError("A match line needs a student or a payer.")


def _new_credits(
    *, profession: Profession, credits: list[ParsedTransaction]
) -> list[ParsedTransaction]:
    """The credits of a file the profession does not know yet.

    Business rule (SPECS « Doublons »): identical transactions are counted. A
    file with two of them adds one when one is already known, none when both
    are.
    """
    booked_days = {credit.booked_on for credit in credits}
    known: Counter[TransactionIdentity] = Counter()
    known_transactions = BankTransaction.objects.filter(
        profession=profession, booked_on__in=booked_days
    )
    for known_transaction in known_transactions:
        identity = (
            known_transaction.booked_on,
            known_transaction.amount,
            known_transaction.notification_text,
        )
        known[identity] += 1
    seen: Counter[TransactionIdentity] = Counter()
    new_credits: list[ParsedTransaction] = []
    for credit in credits:
        identity = (credit.booked_on, credit.amount, credit.notification_text)
        seen[identity] += 1
        if seen[identity] > known[identity]:
            new_credits.append(credit)
    return new_credits


def _payment_create_from(
    *, bank_transaction: BankTransaction, target: Student | Payer, amount: Decimal
) -> Payment:
    """A payment of the transaction for one target, settling the months the
    allocation rule proposes; what is left stays an unallocated credit."""
    proposal = allocation_proposal_for_target(
        bank_transaction=bank_transaction, target=target, amount=amount
    )
    allocations: list[AllocationInput] = []
    for share in proposal.shares:
        allocations.append(
            AllocationInput(
                expected_payment=share.expected_payment, amount=share.amount
            )
        )
    student = target if isinstance(target, Student) else None
    payer = target if isinstance(target, Payer) else None
    return payment_create(
        profession=bank_transaction.profession,
        received_on=bank_transaction.booked_on,
        amount=amount,
        method=PaymentMethod.BANK_TRANSFER,
        notes="",
        allocations=allocations,
        student=student,
        payer=payer,
        bank_transaction=bank_transaction,
    )


@transaction.atomic
def bank_statement_import(
    *, profession: Profession, file_name: str, content: bytes
) -> BankStatementImportResult:
    """Read a bank statement file and sort its credits.

    Business rules (SPECS « Structure du fichier CSV bancaire » and « Import et
    vérification des paiements »): debits are left out and not stored; credits
    already imported are not stored twice; a credit without any distinctive
    sign is non-professional; an evident match creates its payment at once;
    everything else waits to be verified. A file that cannot be read in full
    is refused as a whole.
    """
    try:
        parsed = statement_parse(content)
    except BankStatementParseError as error:
        if error.line_number is None:
            raise ValidationError(error.message, code="statement_unreadable") from error
        raise ValidationError(
            _("Ligne %(line)s : %(message)s"),
            code="statement_unreadable",
            params={"line": error.line_number, "message": error.message},
        ) from error
    if parsed.currency.upper() != CURRENCY:
        raise ValidationError(
            _("Ce relevé n'est pas en francs suisses."), code="statement_currency"
        )
    credits: list[ParsedTransaction] = []
    for parsed_transaction in parsed.transactions:
        if parsed_transaction.is_credit:
            credits.append(parsed_transaction)
    ignored_debit_count = len(parsed.transactions) - len(credits)
    new_credits = _new_credits(profession=profession, credits=credits)
    duplicate_count = len(credits) - len(new_credits)

    statement = BankStatement(
        profession=profession,
        file_name=file_name,
        period_start=parsed.period_start,
        period_end=parsed.period_end,
        ignored_debit_count=ignored_debit_count,
        duplicate_count=duplicate_count,
    )
    statement.full_clean()
    statement.save()

    # The file lists the newest first. Months are settled oldest first, so the
    # credits are handled in the order the money arrived.
    # Reversing first keeps the order of arrival within a day: the sort is
    # stable and only compares the days.
    oldest_first = list(new_credits)
    oldest_first.reverse()
    oldest_first.sort(key=lambda credit: credit.booked_on)
    directory = reference_name_directory(profession=profession)
    matched_count = 0
    to_verify_count = 0
    non_professional_count = 0
    for credit in oldest_first:
        bank_transaction = BankTransaction(
            profession=profession,
            statement=statement,
            booked_on=credit.booked_on,
            amount=credit.amount,
            notification_text=credit.notification_text,
            sender_text=credit.sender_text,
            communication=credit.communication,
        )
        bank_transaction.full_clean()
        bank_transaction.save()
        analysis = bank_transaction_analysis(
            bank_transaction=bank_transaction, directory=directory
        )
        target = analysis.single_target
        if not analysis.has_any_sign:
            bank_transaction.is_non_professional = True
            bank_transaction.save(update_fields=["is_non_professional"])
            non_professional_count += 1
        elif analysis.is_evident and target is not None:
            _payment_create_from(
                bank_transaction=bank_transaction,
                target=target,
                amount=bank_transaction.rounded_amount,
            )
            bank_transaction.is_auto_matched = True
            bank_transaction.save(update_fields=["is_auto_matched"])
            matched_count += 1
        else:
            to_verify_count += 1
    logger.info(
        "Bank statement imported: statement_id=%s profession_id=%s matched=%s "
        "to_verify=%s non_professional=%s ignored_debits=%s duplicates=%s",
        statement.pk,
        profession.pk,
        matched_count,
        to_verify_count,
        non_professional_count,
        ignored_debit_count,
        duplicate_count,
    )
    return BankStatementImportResult(
        statement=statement,
        matched_count=matched_count,
        to_verify_count=to_verify_count,
        non_professional_count=non_professional_count,
        ignored_debit_count=ignored_debit_count,
        duplicate_count=duplicate_count,
    )


def _bank_transaction_lock(*, bank_transaction: BankTransaction) -> BankTransaction:
    """The row re-read under a lock, so two clicks cannot both match it."""
    locked_rows = BankTransaction.objects.select_for_update()
    return locked_rows.get(pk=bank_transaction.pk)


def _unmatched_validate(*, bank_transaction: BankTransaction) -> None:
    if bank_transaction.payments.exists():
        raise ValidationError(
            _("Cette transaction est déjà attribuée."), code="transaction_matched"
        )


def _alias_remember(*, target: Student | Payer, alias_name: str) -> None:
    """Keep the sender's name for the next imports, unless it is already
    one of the names of the target."""
    owner: Student | Payer = target
    if isinstance(target, Student) and target.payer is not None:
        owner = target.payer
    known_names = [owner.reference_name]
    for alias in owner.reference_name_aliases.all():
        known_names.append(alias.name)
    for known_name in known_names:
        is_same_name = reference_name_matches(
            reference_name=known_name, text=alias_name
        ) and reference_name_matches(reference_name=alias_name, text=known_name)
        if is_same_name:
            return
    if isinstance(owner, Student):
        reference_name_alias_create(name=alias_name, student=owner)
    else:
        reference_name_alias_create(name=alias_name, payer=owner)


@transaction.atomic
def payment_match_confirm(
    *,
    bank_transaction: BankTransaction,
    lines: Sequence[MatchLine],
    alias_name: str = "",
) -> list[Payment]:
    """Turn a bank transaction into the payments the user decided.

    Business rules (SPECS « Attribution des paiements aux mois »): a payment
    is about one student or one payer, so a transfer covering several students
    is split into as many payments, which must add up to the transaction. Each
    payment settles the months the allocation rule proposes; the allocation
    stays correctable on the payment. `alias_name` is the sender's name to
    remember for the next imports; it only makes sense for a single line.
    """
    locked = _bank_transaction_lock(bank_transaction=bank_transaction)
    _unmatched_validate(bank_transaction=locked)
    if not lines:
        raise ValidationError(
            _("Indiquez au moins un élève ou un payeur."), code="match_without_line"
        )
    total = Decimal("0.00")
    for line in lines:
        total += line.amount
    if total != locked.rounded_amount:
        raise ValidationError(
            _(
                "Les montants doivent totaliser %(amount)s CHF, le montant de la "
                "transaction."
            ),
            code="match_total_mismatch",
            params={"amount": locked.rounded_amount},
        )
    payments: list[Payment] = []
    for line in lines:
        payments.append(
            _payment_create_from(
                bank_transaction=locked, target=line.target, amount=line.amount
            )
        )
    locked.is_non_professional = False
    locked.is_auto_matched = False
    locked.save(update_fields=["is_non_professional", "is_auto_matched"])
    if alias_name.strip() and len(lines) == 1:
        _alias_remember(target=lines[0].target, alias_name=alias_name.strip())
    logger.info(
        "Bank transaction matched: bank_transaction_id=%s payment_count=%s amount=%s",
        locked.pk,
        len(payments),
        locked.rounded_amount,
    )
    return payments


@transaction.atomic
def payment_match_link(
    *, bank_transaction: BankTransaction, payment: Payment
) -> Payment:
    """Say that a payment entered by hand is this very bank transaction.

    Business rule (SPECS « Import et vérification des paiements »): the two
    are linked and no second payment is created. The payment takes the day of
    the statement, which is the day the money arrived.
    """
    locked = _bank_transaction_lock(bank_transaction=bank_transaction)
    _unmatched_validate(bank_transaction=locked)
    if payment.profession_id != locked.profession_id:
        raise ValidationError(
            _("Ce paiement n'appartient pas à cette activité."),
            code="payment_profession_mismatch",
        )
    if payment.is_from_bank:
        raise ValidationError(
            _("Ce paiement est déjà relié à une transaction bancaire."),
            code="payment_already_linked",
        )
    if payment.amount != locked.rounded_amount:
        raise ValidationError(
            _("Le montant du paiement diffère de celui de la transaction."),
            code="payment_amount_mismatch",
        )
    payment.bank_transaction = locked
    payment.received_on = locked.booked_on
    payment.full_clean()
    payment.save(update_fields=["bank_transaction", "received_on"])
    locked.is_non_professional = False
    locked.is_auto_matched = False
    locked.save(update_fields=["is_non_professional", "is_auto_matched"])
    logger.info(
        "Bank transaction linked to an existing payment: bank_transaction_id=%s "
        "payment_id=%s",
        locked.pk,
        payment.pk,
    )
    return payment


@transaction.atomic
def payment_match_unlink(*, payment: Payment) -> Payment:
    """Detach a payment from its bank transaction, which goes back to the
    list to verify; the payment stays, as if entered by hand."""
    bank_transaction = payment.bank_transaction
    bank_transaction_id = payment.bank_transaction_id
    payment.bank_transaction = None
    payment.save(update_fields=["bank_transaction"])
    if bank_transaction is not None and not bank_transaction.payments.exists():
        bank_transaction.is_auto_matched = False
        bank_transaction.save(update_fields=["is_auto_matched"])
    logger.info(
        "Payment detached from its bank transaction: payment_id=%s "
        "bank_transaction_id=%s",
        payment.pk,
        bank_transaction_id,
    )
    return payment


@transaction.atomic
def bank_transaction_record_one_off(
    *, bank_transaction: BankTransaction, label: str, student: Student | None
) -> Payment:
    """Record a credit as a one-off income (a gift voucher paid by transfer).

    Business rule (SPECS « Transactions non professionnelles »): no match is
    looked for; the user gives the label and may choose a student.
    """
    locked = _bank_transaction_lock(bank_transaction=bank_transaction)
    _unmatched_validate(bank_transaction=locked)
    payment = one_off_income_create(
        profession=locked.profession,
        received_on=locked.booked_on,
        amount=locked.rounded_amount,
        method=PaymentMethod.BANK_TRANSFER,
        label=label,
        notes="",
        student=student,
        bank_transaction=locked,
    )
    locked.is_non_professional = False
    locked.is_auto_matched = False
    locked.save(update_fields=["is_non_professional", "is_auto_matched"])
    logger.info(
        "Bank transaction recorded as one-off income: bank_transaction_id=%s "
        "payment_id=%s amount=%s",
        locked.pk,
        payment.pk,
        payment.amount,
    )
    return payment


@transaction.atomic
def bank_transaction_mark_non_professional(
    *, bank_transaction: BankTransaction
) -> BankTransaction:
    """Set a credit aside as unrelated to the profession."""
    locked = _bank_transaction_lock(bank_transaction=bank_transaction)
    _unmatched_validate(bank_transaction=locked)
    locked.is_non_professional = True
    locked.is_auto_matched = False
    locked.save(update_fields=["is_non_professional", "is_auto_matched"])
    logger.info(
        "Bank transaction marked non-professional: bank_transaction_id=%s", locked.pk
    )
    return locked


def bank_transaction_mark_professional(
    *, bank_transaction: BankTransaction
) -> BankTransaction:
    """Bring a non-professional credit back to the list to verify."""
    bank_transaction.is_non_professional = False
    bank_transaction.save(update_fields=["is_non_professional"])
    logger.info(
        "Bank transaction marked professional: bank_transaction_id=%s",
        bank_transaction.pk,
    )
    return bank_transaction
