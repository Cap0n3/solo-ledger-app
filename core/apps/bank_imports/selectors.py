from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from django.db import models
from django.db.models import Exists, OuterRef, QuerySet
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext_lazy as _

from core.apps.accounting.models import ExpectedPayment, Payment, PaymentMethod
from core.apps.accounting.selectors import (
    AllocationProposal,
    payment_allocation_propose,
)
from core.apps.accounts.models import Profession
from core.apps.students.models import Payer, PlanAssignment, Student
from core.apps.students.selectors import (
    ReferenceNameEntry,
    plan_list,
    reference_name_directory,
)

from .matching import has_invoice_reference, keyword_found, reference_name_matches
from .models import BankStatement, BankTransaction

# A payment entered by hand may carry the day of the order, the bank the day
# of the booking: a few days apart is still the same transfer.
MANUAL_PAYMENT_MAX_DAYS_APART = 3


class BankTransactionStatus(models.TextChoices):
    """Where a bank transaction stands; derived, never stored."""

    TO_VERIFY = "to_verify", _("À vérifier")
    MATCHED = "matched", _("Attribuée")
    NON_PROFESSIONAL = "non_professional", _("Non professionnelle")


def bank_statement_list(*, profession: Profession) -> QuerySet[BankStatement]:
    return BankStatement.objects.filter(profession=profession)


def _linked_payments() -> QuerySet[Payment]:
    """Subquery: the payments carried by the transaction of the outer query."""
    return Payment.objects.filter(bank_transaction=OuterRef("pk"))


def bank_transaction_list(
    *, profession: Profession, status: BankTransactionStatus
) -> QuerySet[BankTransaction]:
    """Bank transactions of a profession in one status, newest first, with
    the payments they carry."""
    transactions = BankTransaction.objects.filter(profession=profession)
    has_payment = Exists(_linked_payments())
    if status == BankTransactionStatus.NON_PROFESSIONAL:
        transactions = transactions.filter(is_non_professional=True)
    elif status == BankTransactionStatus.MATCHED:
        transactions = transactions.filter(has_payment, is_non_professional=False)
    else:
        transactions = transactions.filter(~has_payment, is_non_professional=False)
    return transactions.prefetch_related("payments__student", "payments__payer")


def bank_transaction_get(
    *, profession: Profession, bank_transaction_id: int
) -> BankTransaction:
    transactions = BankTransaction.objects.filter(profession=profession)
    return get_object_or_404(transactions, pk=bank_transaction_id)


def bank_transaction_status(
    *, bank_transaction: BankTransaction
) -> BankTransactionStatus:
    if bank_transaction.is_non_professional:
        return BankTransactionStatus.NON_PROFESSIONAL
    if bank_transaction.payments.exists():
        return BankTransactionStatus.MATCHED
    return BankTransactionStatus.TO_VERIFY


@dataclass(frozen=True)
class BankTransactionStatusCounts:
    to_verify: int
    matched: int
    non_professional: int


def bank_transaction_status_counts(
    *, profession: Profession
) -> BankTransactionStatusCounts:
    transactions = BankTransaction.objects.filter(profession=profession)
    professional = transactions.filter(is_non_professional=False)
    has_payment = Exists(_linked_payments())
    return BankTransactionStatusCounts(
        to_verify=professional.filter(~has_payment).count(),
        matched=professional.filter(has_payment).count(),
        non_professional=transactions.filter(is_non_professional=True).count(),
    )


def bank_transaction_to_verify_count(*, profession: Profession) -> int:
    """How many transactions wait for the user: the figure of the sidebar."""
    return bank_transaction_status_counts(profession=profession).to_verify


# --- Analysis of one transaction ---------------------------------------------


def _entry_targets(entry: ReferenceNameEntry) -> list[Student | Payer]:
    """Who a transfer under the names of `entry` may be paying for.

    A student paying for themself is the only candidate. A payer is a
    candidate when a family plan was assigned to it, and so is each of its
    students who has a plan of their own. When nobody has a plan yet, any of
    the students may be meant.
    """
    if entry.student is not None:
        return [entry.student]
    payer = entry.payer
    if payer is None:
        return []
    targets: list[Student | Payer] = []
    if PlanAssignment.objects.filter(payer=payer).exists():
        targets.append(payer)
    students = list(Student.objects.filter(payer=payer))
    for student in students:
        if PlanAssignment.objects.filter(student=student).exists():
            targets.append(student)
    if targets:
        return targets
    return list(students)


def _targets_named_in(
    *, text: str, directory: list[ReferenceNameEntry]
) -> list[Student | Payer]:
    targets: list[Student | Payer] = []
    for entry in directory:
        is_named = False
        for name in entry.names:
            if reference_name_matches(reference_name=name, text=text):
                is_named = True
                break
        if is_named:
            targets.extend(_entry_targets(entry))
    return targets


def _is_amount_known(*, profession: Profession, amount: Decimal) -> bool:
    """Whether the amount is one a student would pay: a monthly price or a
    multiple of it, the price of a single lesson, or an amount still expected."""
    for plan in plan_list(profession=profession):
        if plan.price <= 0:
            continue
        if plan.is_monthly and amount % plan.price == 0:
            return True
        if not plan.is_monthly and amount == plan.price:
            return True
    expected_payments = ExpectedPayment.objects.filter(
        profession=profession, is_due=True, is_cancelled=False, amount=amount
    )
    return expected_payments.exists()


def _manual_payment_candidates(
    *, bank_transaction: BankTransaction, targets: list[Student | Payer]
) -> list[Payment]:
    """Payments entered by hand that look like this very transfer: same
    target, same amount, a bank transfer received a few days apart at most,
    and not yet linked to a bank transaction."""
    days_apart = timedelta(days=MANUAL_PAYMENT_MAX_DAYS_APART)
    payments = Payment.objects.filter(
        profession=bank_transaction.profession,
        kind=Payment.Kind.MONTHLY,
        method=PaymentMethod.BANK_TRANSFER,
        bank_transaction__isnull=True,
        amount=bank_transaction.rounded_amount,
        received_on__gte=bank_transaction.booked_on - days_apart,
        received_on__lte=bank_transaction.booked_on + days_apart,
    )
    candidates: list[Payment] = []
    for target in targets:
        if isinstance(target, Student):
            candidates.extend(payments.filter(student=target))
        else:
            candidates.extend(payments.filter(payer=target))
    return candidates


def allocation_proposal_for_target(
    *, bank_transaction: BankTransaction, target: Student | Payer, amount: Decimal
) -> AllocationProposal:
    """How `amount` of the transaction would settle the months of `target`."""
    if isinstance(target, Student):
        return payment_allocation_propose(
            amount=amount, received_on=bank_transaction.booked_on, student=target
        )
    return payment_allocation_propose(
        amount=amount, received_on=bank_transaction.booked_on, payer=target
    )


@dataclass(frozen=True)
class TransactionAnalysis:
    """The distinctive signs of a credit and what they lead to.

    Business rule (SPECS « Transactions non professionnelles »): a credit
    without any sign is non-professional; with signs but no certain match it
    is to verify. Only an evident match creates a payment by itself.
    """

    name_targets: list[Student | Payer]
    is_amount_known: bool
    keyword: str | None
    has_invoice_reference: bool
    proposal: AllocationProposal | None
    payment_candidates: list[Payment]

    @property
    def has_any_sign(self) -> bool:
        return (
            bool(self.name_targets)
            or self.is_amount_known
            or self.keyword is not None
            or self.has_invoice_reference
        )

    @property
    def single_target(self) -> Student | Payer | None:
        if len(self.name_targets) == 1:
            return self.name_targets[0]
        return None

    @property
    def is_evident(self) -> bool:
        """One target, months settled exactly with nothing to check, and no
        payment entered by hand that could be the same transfer."""
        if self.single_target is None or self.proposal is None:
            return False
        if self.payment_candidates:
            return False
        is_settled_exactly = (
            bool(self.proposal.shares)
            and not self.proposal.warnings
            and self.proposal.unallocated == 0
        )
        return is_settled_exactly


def bank_transaction_analysis(
    *,
    bank_transaction: BankTransaction,
    directory: list[ReferenceNameEntry] | None = None,
) -> TransactionAnalysis:
    """Look for the signs of a student's payment in a bank transaction.

    `directory` avoids reading the reference names again for every
    transaction of an import; it must be the one of the same profession.
    """
    profession = bank_transaction.profession
    if directory is None:
        directory = reference_name_directory(profession=profession)
    # The sender is the strongest sign; the communication is only a fallback.
    name_targets = _targets_named_in(
        text=bank_transaction.sender_text, directory=directory
    )
    if not name_targets:
        name_targets = _targets_named_in(
            text=bank_transaction.communication, directory=directory
        )
    amount = bank_transaction.rounded_amount
    proposal: AllocationProposal | None = None
    if len(name_targets) == 1:
        proposal = allocation_proposal_for_target(
            bank_transaction=bank_transaction, target=name_targets[0], amount=amount
        )
    return TransactionAnalysis(
        name_targets=name_targets,
        is_amount_known=_is_amount_known(profession=profession, amount=amount),
        keyword=keyword_found(
            keywords=profession.payment_keyword_list,
            text=bank_transaction.communication,
        ),
        has_invoice_reference=has_invoice_reference(bank_transaction.communication),
        proposal=proposal,
        payment_candidates=_manual_payment_candidates(
            bank_transaction=bank_transaction, targets=name_targets
        ),
    )
