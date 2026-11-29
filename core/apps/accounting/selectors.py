from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.db import models
from django.db.models import Count, Q, QuerySet, Sum
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext_lazy as _

from core.apps.accounts.models import LessonYear, Profession
from core.apps.accounts.selectors import (
    lesson_year_current,
    lesson_year_for_month,
    lesson_year_list,
)
from core.apps.students.models import Payer, Plan, Student, StudentPause
from core.apps.students.selectors import (
    plan_assignment_current,
    plan_assignment_list,
    student_pause_list,
)
from core.utils.months import date_add_months, month_range, month_start

from .models import (
    ExpectedPayment,
    Expense,
    ExpenseCategory,
    Payment,
    PaymentAllocation,
    RecurringExpense,
)

ZERO = Decimal("0.00")


def payment_target(*, student: Student | None, payer: Payer | None) -> Student | Payer:
    """The single student or payer a payment or an expected payment is about."""
    if student is not None and payer is None:
        return student
    if payer is not None and student is None:
        return payer
    raise ValueError("Exactly one of student or payer is required.")


# --- Expected payments ------------------------------------------------------


def expected_months_due(
    *, student: Student | None = None, payer: Payer | None = None
) -> dict[date, Plan]:
    """Every billed month the target owes, with the monthly plan in effect.

    Business rules (SPECS « Création des paiements attendus », « Pauses »): only
    months of a configured lesson year are due; a student owes from the month
    of the start date to the month of the end date, except months lying
    entirely within a pause; a family plan follows its assignment alone.
    Single-lesson plans never create expected payments.
    """
    target = payment_target(student=student, payer=payer)
    assignments = list(plan_assignment_list(student=student, payer=payer))
    pauses: list[StudentPause] = []
    first_month: date | None = None
    last_month: date | None = None
    if student is not None:
        # Queried afresh: the caller's instance may carry a stale prefetch.
        pauses = list(student_pause_list(student=student))
        first_month = month_start(student.start_date)
        if student.end_date is not None:
            last_month = month_start(student.end_date)

    months_due: dict[date, Plan] = {}
    for lesson_year in lesson_year_list(profession=target.profession):
        for month in lesson_year.months:
            if first_month is not None and month < first_month:
                continue
            if last_month is not None and month > last_month:
                continue
            assignment = plan_assignment_current(assignments=assignments, month=month)
            if assignment is None or not assignment.plan.is_monthly:
                continue
            is_paused = False
            for pause in pauses:
                if pause.covers_whole_month(month):
                    is_paused = True
                    break
            if is_paused:
                continue
            months_due[month] = assignment.plan
    return months_due


def expected_payment_list(
    *, student: Student | None = None, payer: Payer | None = None
) -> QuerySet[ExpectedPayment]:
    """Expected payments of one student or payer, oldest month first."""
    payment_target(student=student, payer=payer)
    expected_payments = ExpectedPayment.objects.select_related(
        "profession", "plan"
    ).prefetch_related("allocations__payment")
    if student is not None:
        return expected_payments.filter(student=student)
    return expected_payments.filter(payer=payer)


def expected_payment_get(
    *, profession: Profession, expected_payment_id: int
) -> ExpectedPayment:
    expected_payments = ExpectedPayment.objects.filter(
        profession=profession
    ).select_related("profession", "plan", "student", "payer")
    return get_object_or_404(expected_payments, pk=expected_payment_id)


def expected_payment_allocated_total(
    *, expected_payment: ExpectedPayment, exclude_payment: Payment | None = None
) -> Decimal:
    """Sum allocated to the month, optionally ignoring one payment being edited."""
    total = ZERO
    for allocation in expected_payment.allocations.all():
        if exclude_payment is not None and allocation.payment_id == exclude_payment.pk:
            continue
        total += allocation.amount
    return total


class MonthStatus(models.TextChoices):
    PAID = "paid", _("Payé")
    PARTIALLY_PAID = "partially_paid", _("Partiellement payé")
    UNPAID = "unpaid", _("Impayé")
    LATE = "late", _("En retard")
    CANCELLED = "cancelled", _("Annulé")


@dataclass(frozen=True)
class MonthLine:
    """One expected month with what was allocated to it and its computed status."""

    expected_payment: ExpectedPayment
    allocations: list[PaymentAllocation]
    allocated_total: Decimal
    remaining: Decimal
    status: MonthStatus
    is_paid_late: bool
    is_overdue: bool

    @property
    def status_label(self) -> str:
        return str(self.status.label)


def month_line_build(*, expected_payment: ExpectedPayment, today: date) -> MonthLine:
    """Compute the status of a month; nothing but the cancellation is stored.

    Business rule (SPECS « Attribution des paiements aux mois »): before the
    payment due day an unsettled month is unpaid, after it it is late; once
    fully settled it is paid, « paid late » when the settling payment was
    received after the due day.
    """
    allocations = list(expected_payment.allocations.all())
    allocated_total = ZERO
    last_received_on: date | None = None
    for allocation in allocations:
        allocated_total += allocation.amount
        received_on = allocation.payment.received_on
        if last_received_on is None or received_on > last_received_on:
            last_received_on = received_on
    remaining = max(expected_payment.amount - allocated_total, ZERO)
    due_date = expected_payment.due_date
    is_paid_late = False
    is_overdue = False
    if expected_payment.is_cancelled:
        status = MonthStatus.CANCELLED
        remaining = ZERO
    elif remaining == ZERO:
        status = MonthStatus.PAID
        is_paid_late = last_received_on is not None and last_received_on > due_date
    else:
        is_overdue = today > due_date
        if allocated_total > ZERO:
            status = MonthStatus.PARTIALLY_PAID
        elif is_overdue:
            status = MonthStatus.LATE
        else:
            status = MonthStatus.UNPAID
    return MonthLine(
        expected_payment=expected_payment,
        allocations=allocations,
        allocated_total=allocated_total,
        remaining=remaining,
        status=status,
        is_paid_late=is_paid_late,
        is_overdue=is_overdue,
    )


def expected_payments_for_lesson_year(
    *,
    lesson_year: LessonYear,
    today: date,
    student: Student | None = None,
    payer: Payer | None = None,
) -> list[MonthLine]:
    """Month-by-month situation of a student or payer for one lesson year."""
    expected_payments = expected_payment_list(student=student, payer=payer).filter(
        month__gte=lesson_year.first_month, month__lte=lesson_year.last_month
    )
    lines: list[MonthLine] = []
    for expected_payment in expected_payments:
        lines.append(month_line_build(expected_payment=expected_payment, today=today))
    return lines


def arrears_for_lesson_year(
    *,
    lesson_year: LessonYear,
    today: date,
    student: Student | None = None,
    payer: Payer | None = None,
) -> list[MonthLine]:
    """Unsettled months of the lesson years before `lesson_year` (« arriérés »)."""
    expected_payments = expected_payment_list(student=student, payer=payer).filter(
        month__lt=lesson_year.first_month, is_due=True, is_cancelled=False
    )
    lines: list[MonthLine] = []
    for expected_payment in expected_payments:
        line = month_line_build(expected_payment=expected_payment, today=today)
        if line.remaining > ZERO:
            lines.append(line)
    return lines


def expected_payments_no_longer_due(
    *, today: date, student: Student | None = None, payer: Payer | None = None
) -> list[MonthLine]:
    """Months kept although no longer due, for the user to sort out."""
    expected_payments = expected_payment_list(student=student, payer=payer).filter(
        is_due=False
    )
    lines: list[MonthLine] = []
    for expected_payment in expected_payments:
        lines.append(month_line_build(expected_payment=expected_payment, today=today))
    return lines


# --- Payments ---------------------------------------------------------------


def payment_list(*, profession: Profession) -> QuerySet[Payment]:
    return (
        Payment.objects.filter(profession=profession)
        .select_related("student", "payer")
        .prefetch_related("allocations__expected_payment")
    )


def payment_get(*, profession: Profession, payment_id: int) -> Payment:
    return get_object_or_404(payment_list(profession=profession), pk=payment_id)


def payment_allocated_total(*, payment: Payment) -> Decimal:
    total = ZERO
    for allocation in payment.allocations.all():
        total += allocation.amount
    return total


@dataclass(frozen=True)
class UnallocatedCredit:
    """Part of a monthly payment not allocated to any month (« avoir »)."""

    payment: Payment
    amount: Decimal


def unallocated_credit_list(
    *, student: Student | None = None, payer: Payer | None = None
) -> list[UnallocatedCredit]:
    target = payment_target(student=student, payer=payer)
    payments = payment_list(profession=target.profession).filter(
        kind=Payment.Kind.MONTHLY
    )
    if student is not None:
        payments = payments.filter(student=student)
    else:
        payments = payments.filter(payer=payer)
    credits: list[UnallocatedCredit] = []
    for payment in payments:
        unallocated = payment.amount - payment_allocated_total(payment=payment)
        if unallocated > ZERO:
            credits.append(UnallocatedCredit(payment=payment, amount=unallocated))
    return credits


def one_off_income_list(*, student: Student) -> QuerySet[Payment]:
    """One-off income linked to the student (single lessons, gift vouchers)."""
    return payment_list(profession=student.profession).filter(
        kind=Payment.Kind.ONE_OFF, student=student
    )


@dataclass(frozen=True)
class PaymentOverview:
    """What a student or payer page shows about payments for one lesson year."""

    lesson_years: list[LessonYear]
    lesson_year: LessonYear | None
    lines: list[MonthLine]
    arrears: list[MonthLine]
    credits: list[UnallocatedCredit]
    no_longer_due: list[MonthLine]
    expected_total: Decimal
    allocated_total: Decimal
    remaining_total: Decimal

    @property
    def has_content(self) -> bool:
        return bool(self.lines or self.arrears or self.credits or self.no_longer_due)


def lesson_year_for_overview(
    *, profession: Profession, lesson_year_id: str | None, today: date
) -> LessonYear | None:
    """The lesson year picked in the period selector, else the current one."""
    if lesson_year_id is not None and lesson_year_id.isdigit():
        lesson_year = (
            lesson_year_list(profession=profession)
            .filter(pk=int(lesson_year_id))
            .first()
        )
        if lesson_year is not None:
            return lesson_year
    return lesson_year_current(profession=profession, today=today)


def payment_overview(
    *,
    today: date,
    lesson_year: LessonYear | None,
    student: Student | None = None,
    payer: Payer | None = None,
) -> PaymentOverview:
    """Month-by-month situation, arrears, credits and months to sort out."""
    target = payment_target(student=student, payer=payer)
    lines: list[MonthLine] = []
    arrears: list[MonthLine] = []
    if lesson_year is not None:
        lines = expected_payments_for_lesson_year(
            lesson_year=lesson_year, today=today, student=student, payer=payer
        )
        arrears = arrears_for_lesson_year(
            lesson_year=lesson_year, today=today, student=student, payer=payer
        )
    expected_total = ZERO
    allocated_total = ZERO
    remaining_total = ZERO
    for line in lines:
        if line.status == MonthStatus.CANCELLED or not line.expected_payment.is_due:
            continue
        expected_total += line.expected_payment.amount
        allocated_total += line.allocated_total
        remaining_total += line.remaining
    return PaymentOverview(
        lesson_years=list(lesson_year_list(profession=target.profession)),
        lesson_year=lesson_year,
        lines=lines,
        arrears=arrears,
        credits=unallocated_credit_list(student=student, payer=payer),
        no_longer_due=expected_payments_no_longer_due(
            today=today, student=student, payer=payer
        ),
        expected_total=expected_total,
        allocated_total=allocated_total,
        remaining_total=remaining_total,
    )


# --- Allocation of a payment to months --------------------------------------


@dataclass(frozen=True)
class AllocatableMonth:
    """A month a payment may be allocated to, with what is still owed on it."""

    expected_payment: ExpectedPayment
    remaining: Decimal


def allocatable_month_list(
    *,
    student: Student | None = None,
    payer: Payer | None = None,
    exclude_payment: Payment | None = None,
) -> list[AllocatableMonth]:
    """Every month of the target still owing something, arrears included.

    `exclude_payment` is the payment being edited: its own allocations are
    ignored so that the months it currently settles stay available.
    """
    expected_payments = expected_payment_list(student=student, payer=payer).filter(
        is_due=True, is_cancelled=False
    )
    months: list[AllocatableMonth] = []
    for expected_payment in expected_payments:
        allocated_total = expected_payment_allocated_total(
            expected_payment=expected_payment, exclude_payment=exclude_payment
        )
        remaining = expected_payment.amount - allocated_total
        if remaining > ZERO:
            months.append(
                AllocatableMonth(expected_payment=expected_payment, remaining=remaining)
            )
    return months


class AllocationWarning(models.TextChoices):
    """Why a proposed allocation needs the user's attention.

    The bank import reuses these to flag a payment « à vérifier ».
    """

    PARTIAL_PAYMENT = (
        "partial_payment",
        _("Le montant ne couvre pas une mensualité entière : paiement partiel."),
    )
    UNALLOCATED_CREDIT = (
        "unallocated_credit",
        _("Une partie du montant reste un avoir non attribué."),
    )
    ARREARS_EXIST = (
        "arrears_exist",
        _(
            "Un arriéré d'une année précédente existe : il n'est jamais soldé "
            "automatiquement."
        ),
    )
    NO_LESSON_YEAR = (
        "no_lesson_year",
        _("Aucune année de cours ne correspond à cette date : rien n'est attribué."),
    )


@dataclass(frozen=True)
class ProposedShare:
    expected_payment: ExpectedPayment
    amount: Decimal


@dataclass(frozen=True)
class AllocationProposal:
    shares: list[ProposedShare]
    unallocated: Decimal
    warnings: list[AllocationWarning]

    def amount_for(self, expected_payment: ExpectedPayment) -> Decimal | None:
        for share in self.shares:
            if share.expected_payment.pk == expected_payment.pk:
                return share.amount
        return None


def lesson_year_for_payment(
    *, profession: Profession, received_on: date
) -> LessonYear | None:
    """The lesson year a payment received on that day is about.

    Business rule: a payment received in the gap between two lesson years
    (e.g. in August) belongs to the next one.
    """
    month = month_start(received_on)
    lesson_year = lesson_year_for_month(profession=profession, month=month)
    if lesson_year is not None:
        return lesson_year
    return (
        lesson_year_list(profession=profession)
        .filter(first_month__gt=month)
        .order_by("first_month")
        .first()
    )


def payment_allocation_propose(
    *,
    amount: Decimal,
    received_on: date,
    student: Student | None = None,
    payer: Payer | None = None,
    exclude_payment: Payment | None = None,
) -> AllocationProposal:
    """Propose how a payment is split over the months still owed.

    Business rules (SPECS « Attribution des paiements aux mois »): the payment
    goes to the oldest unsettled month of the lesson year concerned, then to
    the following ones, by whole instalments. An amount below the first open
    month is proposed as a partial payment. What is left over stays an
    unallocated credit. Arrears of earlier lesson years are never proposed.
    A family plan may be settled in several transfers, so for a payer a partial
    share is normal and carries no warning.
    """
    target = payment_target(student=student, payer=payer)
    warnings: list[AllocationWarning] = []
    lesson_year = lesson_year_for_payment(
        profession=target.profession, received_on=received_on
    )
    if lesson_year is None:
        warnings.append(AllocationWarning.NO_LESSON_YEAR)
        return AllocationProposal(shares=[], unallocated=amount, warnings=warnings)

    open_months: list[AllocatableMonth] = []
    has_arrears = False
    for month in allocatable_month_list(
        student=student, payer=payer, exclude_payment=exclude_payment
    ):
        if month.expected_payment.month < lesson_year.first_month:
            has_arrears = True
        elif month.expected_payment.month <= lesson_year.last_month:
            open_months.append(month)
    is_received_between_years = not lesson_year.contains(month_start(received_on))
    if has_arrears and is_received_between_years:
        warnings.append(AllocationWarning.ARREARS_EXIST)

    shares: list[ProposedShare] = []
    left = amount
    for month in open_months:
        if left <= ZERO:
            break
        if left >= month.remaining:
            shares.append(
                ProposedShare(
                    expected_payment=month.expected_payment, amount=month.remaining
                )
            )
            left -= month.remaining
            continue
        if payer is not None:
            shares.append(
                ProposedShare(expected_payment=month.expected_payment, amount=left)
            )
            left = ZERO
        elif not shares:
            shares.append(
                ProposedShare(expected_payment=month.expected_payment, amount=left)
            )
            left = ZERO
            warnings.append(AllocationWarning.PARTIAL_PAYMENT)
        break
    if left > ZERO:
        warnings.append(AllocationWarning.UNALLOCATED_CREDIT)
    return AllocationProposal(shares=shares, unallocated=left, warnings=warnings)


# --- Ledger and fiscal year -------------------------------------------------


# --- Expense categories -----------------------------------------------------


def expense_category_list(*, profession: Profession) -> QuerySet[ExpenseCategory]:
    return ExpenseCategory.objects.filter(profession=profession)


def expense_category_get(
    *, profession: Profession, category_id: int
) -> ExpenseCategory:
    return get_object_or_404(
        expense_category_list(profession=profession), pk=category_id
    )


def expense_category_choice_list(
    *, profession: Profession, include: ExpenseCategory | None = None
) -> QuerySet[ExpenseCategory]:
    """Labels the expense form offers: the ones not archived, plus the label an
    expense being edited already carries, archived or not."""
    categories = expense_category_list(profession=profession)
    if include is None:
        return categories.filter(is_archived=False)
    return categories.filter(Q(is_archived=False) | Q(pk=include.pk))


@dataclass(frozen=True)
class ExpenseCategoryListItem:
    category: ExpenseCategory
    expense_count: int
    recurring_expense_count: int

    @property
    def is_used(self) -> bool:
        """A label carried by an expense or a recurring expense is archived,
        never deleted."""
        return self.expense_count > 0 or self.recurring_expense_count > 0


def expense_category_list_items(
    *, profession: Profession
) -> list[ExpenseCategoryListItem]:
    """Rows of the label list with how many expenses carry each label."""
    count_rows = (
        Expense.objects.filter(profession=profession)
        .values("category_id")
        .annotate(total=Count("pk"))
    )
    counts: dict[int, int] = {}
    for row in count_rows:
        counts[row["category_id"]] = row["total"]
    recurring_count_rows = (
        RecurringExpense.objects.filter(profession=profession)
        .values("category_id")
        .annotate(total=Count("pk"))
    )
    recurring_counts: dict[int, int] = {}
    for row in recurring_count_rows:
        recurring_counts[row["category_id"]] = row["total"]
    items: list[ExpenseCategoryListItem] = []
    for category in expense_category_list(profession=profession):
        items.append(
            ExpenseCategoryListItem(
                category=category,
                expense_count=counts.get(category.pk, 0),
                recurring_expense_count=recurring_counts.get(category.pk, 0),
            )
        )
    return items


# --- Expenses ---------------------------------------------------------------


def expense_list(
    *,
    profession: Profession,
    fiscal_year: int | None = None,
    category: ExpenseCategory | None = None,
) -> QuerySet[Expense]:
    """Expenses of a profession, newest first, optionally those of one fiscal
    year (by the day they were paid) and of one label."""
    expenses = Expense.objects.filter(profession=profession).select_related("category")
    if fiscal_year is not None:
        expenses = expenses.filter(paid_on__year=fiscal_year)
    if category is not None:
        expenses = expenses.filter(category=category)
    return expenses


def expense_get(*, profession: Profession, expense_id: int) -> Expense:
    return get_object_or_404(expense_list(profession=profession), pk=expense_id)


def expense_total_for_fiscal_year(
    *, profession: Profession, fiscal_year: int, paid_month: int | None = None
) -> Decimal:
    """Total paid out during the fiscal (calendar) year.

    Business rule: an expense belongs to the fiscal year of the day it was
    paid. `paid_month` (1 to 12) narrows the total to one month of that year.
    """
    expenses = Expense.objects.filter(profession=profession, paid_on__year=fiscal_year)
    if paid_month is not None:
        expenses = expenses.filter(paid_on__month=paid_month)
    total = expenses.aggregate(total=Sum("amount"))["total"]
    if total is None:
        return ZERO
    return Decimal(total)


@dataclass(frozen=True)
class ExpenseCategoryTotal:
    """What one label cost over a fiscal year."""

    category: ExpenseCategory
    total: Decimal
    expense_count: int


def expense_totals_by_category(
    *, profession: Profession, fiscal_year: int
) -> list[ExpenseCategoryTotal]:
    """Expenses of the fiscal year added up per label, in label order.

    Labels without any expense that year are left out. The income statement
    will show the same breakdown.
    """
    rows = (
        Expense.objects.filter(profession=profession, paid_on__year=fiscal_year)
        .values("category_id")
        .annotate(total=Sum("amount"), expense_count=Count("pk"))
    )
    totals_by_category_id: dict[int, Decimal] = {}
    counts_by_category_id: dict[int, int] = {}
    for row in rows:
        totals_by_category_id[row["category_id"]] = Decimal(row["total"])
        counts_by_category_id[row["category_id"]] = int(row["expense_count"])
    totals: list[ExpenseCategoryTotal] = []
    for category in expense_category_list(profession=profession):
        if category.pk not in totals_by_category_id:
            continue
        totals.append(
            ExpenseCategoryTotal(
                category=category,
                total=totals_by_category_id[category.pk],
                expense_count=counts_by_category_id[category.pk],
            )
        )
    return totals


# --- Recurring expenses -----------------------------------------------------


def recurring_expense_list(*, profession: Profession) -> QuerySet[RecurringExpense]:
    """Recurring expenses of a profession, by next occurrence."""
    recurring_expenses = RecurringExpense.objects.filter(profession=profession)
    return recurring_expenses.select_related("category")


def recurring_expense_get(
    *, profession: Profession, recurring_expense_id: int
) -> RecurringExpense:
    return get_object_or_404(
        recurring_expense_list(profession=profession), pk=recurring_expense_id
    )


def recurring_expense_due_dates(
    *, recurring_expense: RecurringExpense, today: date
) -> list[date]:
    """Occurrences fallen due and neither recorded nor skipped, oldest first.

    Business rule (SPECS « Dépenses périodiques »): an occurrence is proposed
    once its day is reached, never ahead, and none falls after the end date.
    """
    last_day = today
    if recurring_expense.ends_on is not None and recurring_expense.ends_on < today:
        last_day = recurring_expense.ends_on
    due_dates: list[date] = []
    due_on = recurring_expense.next_due_on
    while due_on <= last_day:
        due_dates.append(due_on)
        due_on = date_add_months(
            due_on,
            recurring_expense.interval_months,
            anchor_day=recurring_expense.due_day,
        )
    return due_dates


@dataclass(frozen=True)
class DueOccurrence:
    """The oldest occurrence of a recurring expense waiting to be recorded.

    Occurrences are handled in order, so only the oldest one is proposed;
    `later_pending_count` says how many more are waiting behind it.
    """

    recurring_expense: RecurringExpense
    due_on: date
    later_pending_count: int


def recurring_expense_due_list(
    *, profession: Profession, today: date
) -> list[DueOccurrence]:
    """One line per recurring expense with an occurrence fallen due, oldest first."""
    occurrences: list[DueOccurrence] = []
    for recurring_expense in recurring_expense_list(profession=profession):
        due_dates = recurring_expense_due_dates(
            recurring_expense=recurring_expense, today=today
        )
        if not due_dates:
            continue
        occurrences.append(
            DueOccurrence(
                recurring_expense=recurring_expense,
                due_on=due_dates[0],
                later_pending_count=len(due_dates) - 1,
            )
        )
    return occurrences


@dataclass(frozen=True)
class RecurringExpenseListItem:
    recurring_expense: RecurringExpense
    expense_count: int
    pending_count: int


def recurring_expense_list_items(
    *, profession: Profession, today: date
) -> list[RecurringExpenseListItem]:
    """Rows of the recurring expense list, the ended ones last, with how many
    expenses each one has already produced and how many occurrences wait."""
    count_rows = (
        Expense.objects.filter(profession=profession, recurring_expense__isnull=False)
        .values("recurring_expense_id")
        .annotate(total=Count("pk"))
    )
    counts: dict[int, int] = {}
    for row in count_rows:
        counts[row["recurring_expense_id"]] = row["total"]
    active_items: list[RecurringExpenseListItem] = []
    ended_items: list[RecurringExpenseListItem] = []
    for recurring_expense in recurring_expense_list(profession=profession):
        due_dates = recurring_expense_due_dates(
            recurring_expense=recurring_expense, today=today
        )
        item = RecurringExpenseListItem(
            recurring_expense=recurring_expense,
            expense_count=counts.get(recurring_expense.pk, 0),
            pending_count=len(due_dates),
        )
        if recurring_expense.is_active:
            active_items.append(item)
        else:
            ended_items.append(item)
    return active_items + ended_items


def recurring_expense_yearly_total(*, profession: Profession) -> Decimal:
    """What the recurring expenses still running cost over twelve months.

    A forecast, not a fiscal total: nothing here is a ledger entry.
    """
    total = ZERO
    for recurring_expense in recurring_expense_list(profession=profession):
        if recurring_expense.is_active:
            total += recurring_expense.yearly_amount
    return total


# --- Ledger -----------------------------------------------------------------


class LedgerEntryKind(models.TextChoices):
    INCOME = "income", _("Recette")
    EXPENSE = "expense", _("Dépense")


@dataclass(frozen=True)
class LedgerEntry:
    """A line of the ledger (« écriture comptable »): money actually received
    or paid out, never an expected amount.

    There is no ledger table: entries are read from payments and expenses, so
    amounts are never duplicated. `amount` is always positive; `kind` says
    which way the money went, and exactly one of `payment` and `expense` is set.
    """

    kind: LedgerEntryKind
    entry_date: date
    amount: Decimal
    payment: Payment | None = None
    expense: Expense | None = None

    @property
    def is_expense(self) -> bool:
        return self.kind == LedgerEntryKind.EXPENSE


def _income_entry(*, payment: Payment, amount: Decimal) -> LedgerEntry:
    return LedgerEntry(
        kind=LedgerEntryKind.INCOME,
        entry_date=payment.received_on,
        amount=amount,
        payment=payment,
    )


def ledger_entry_list(
    *,
    profession: Profession,
    fiscal_year: int,
    month: int | None = None,
    kind: LedgerEntryKind | None = None,
) -> list[LedgerEntry]:
    """Income and expenses of the fiscal (calendar) year, newest first.

    Income is dated by the day it was received, expenses by the day they were
    paid. `month` (1 to 12) narrows the list to one calendar month of that
    year; it is never the lesson month a payment settles. `kind` keeps only
    the income or only the expenses.
    """
    entries: list[LedgerEntry] = []
    if kind != LedgerEntryKind.EXPENSE:
        payments = payment_list(profession=profession).filter(
            received_on__year=fiscal_year
        )
        if month is not None:
            payments = payments.filter(received_on__month=month)
        for payment in payments:
            entries.append(_income_entry(payment=payment, amount=payment.amount))
    if kind != LedgerEntryKind.INCOME:
        expenses = expense_list(profession=profession, fiscal_year=fiscal_year)
        if month is not None:
            expenses = expenses.filter(paid_on__month=month)
        for expense in expenses:
            entries.append(
                LedgerEntry(
                    kind=LedgerEntryKind.EXPENSE,
                    entry_date=expense.paid_on,
                    amount=expense.amount,
                    expense=expense,
                )
            )
    # Both querysets come newest first; the stable sort keeps that order within a day.
    entries.sort(key=lambda entry: entry.entry_date, reverse=True)
    return entries


def income_for_fiscal_year(
    *, profession: Profession, fiscal_year: int, received_month: int | None = None
) -> Decimal:
    """Total income received during the fiscal (calendar) year.

    Business rule: income belongs to the fiscal year of the date it was
    received, whatever lesson month it pays for. `received_month` (1 to 12)
    narrows the total to the income received during that month of the year.
    """
    payments = Payment.objects.filter(
        profession=profession, received_on__year=fiscal_year
    )
    if received_month is not None:
        payments = payments.filter(received_on__month=received_month)
    total = payments.aggregate(total=Sum("amount"))["total"]
    if total is None:
        return ZERO
    return Decimal(total)


@dataclass(frozen=True)
class SettledMonthGroup:
    """The lesson months of one lesson year, offered by the settled-month filter."""

    lesson_year_name: str
    months: list[date]


def settled_month_groups(*, profession: Profession) -> list[SettledMonthGroup]:
    """Lesson months a payment can settle, grouped by lesson year, newest year first."""
    groups: list[SettledMonthGroup] = []
    for lesson_year in lesson_year_list(profession=profession):
        months = month_range(lesson_year.first_month, lesson_year.last_month)
        group = SettledMonthGroup(lesson_year_name=lesson_year.name, months=months)
        groups.append(group)
    return groups


def ledger_entry_list_for_settled_month(
    *, profession: Profession, settled_month: date
) -> list[LedgerEntry]:
    """Payments that settle a lesson month, whenever they were received.

    This is a lesson-year view, not a fiscal one: the date received is ignored.
    Each entry carries only the part of the payment allocated to that month, so
    a payment covering two months counts for its share in each. One-off income
    settles no month and never appears here.
    """
    payments = (
        payment_list(profession=profession)
        .filter(allocations__expected_payment__month=settled_month)
        .distinct()
    )
    entries: list[LedgerEntry] = []
    for payment in payments:
        settled_amount = ZERO
        for allocation in payment.allocations.all():
            if allocation.expected_payment.month == settled_month:
                settled_amount += allocation.amount
        entries.append(_income_entry(payment=payment, amount=settled_amount))
    return entries


def income_for_settled_month(*, profession: Profession, settled_month: date) -> Decimal:
    """Total allocated to a lesson month, whenever the money was received.

    Not a fiscal figure: use `income_for_fiscal_year` for income by date received.
    """
    total = PaymentAllocation.objects.filter(
        payment__profession=profession, expected_payment__month=settled_month
    ).aggregate(total=Sum("amount"))["total"]
    if total is None:
        return ZERO
    return Decimal(total)


@dataclass(frozen=True)
class FiscalTotals:
    """Income received and expenses paid over a fiscal period, and the balance."""

    income: Decimal
    expenses: Decimal

    @property
    def balance(self) -> Decimal:
        return self.income - self.expenses


def fiscal_totals(
    *, profession: Profession, fiscal_year: int, month: int | None = None
) -> FiscalTotals:
    """Income and expenses of the fiscal (calendar) year, or of one calendar
    month of it: income by the day received, expenses by the day paid."""
    return FiscalTotals(
        income=income_for_fiscal_year(
            profession=profession, fiscal_year=fiscal_year, received_month=month
        ),
        expenses=expense_total_for_fiscal_year(
            profession=profession, fiscal_year=fiscal_year, paid_month=month
        ),
    )


def fiscal_year_list(*, profession: Profession, today: date) -> list[int]:
    """Fiscal years to offer in the period selector, newest first.

    The current year, plus every year with income received or expenses paid.
    """
    years = {today.year}
    for received_on in Payment.objects.filter(profession=profession).dates(
        "received_on", "year"
    ):
        years.add(received_on.year)
    for paid_on in Expense.objects.filter(profession=profession).dates(
        "paid_on", "year"
    ):
        years.add(paid_on.year)
    return sorted(years, reverse=True)
