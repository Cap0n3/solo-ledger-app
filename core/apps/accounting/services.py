import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from core.apps.accounts.models import Profession
from core.apps.bank_imports.models import BankTransaction
from core.apps.students.models import Payer, Student
from core.utils.months import date_add_months

from .models import (
    ExpectedPayment,
    Expense,
    ExpenseCategory,
    Payment,
    PaymentAllocation,
    PaymentMethod,
    RecurringExpense,
)
from .selectors import (
    ZERO,
    expected_months_due,
    expected_payment_allocated_total,
    expected_payment_list,
    payment_allocated_total,
    payment_target,
    recurring_expense_due_dates,
)

logger = logging.getLogger(__name__)


# --- Expected payments ------------------------------------------------------


@dataclass(frozen=True)
class ExpectedPaymentSyncResult:
    created: int
    updated: int
    deleted: int
    kept_not_due: int


def _is_intact(expected_payment: ExpectedPayment) -> bool:
    """Whether nobody touched the month: it is then plain derived data."""
    if expected_payment.is_cancelled or expected_payment.is_amount_manual:
        return False
    return len(expected_payment.allocations.all()) == 0


@transaction.atomic
def expected_payments_sync(
    *, student: Student | None = None, payer: Payer | None = None
) -> ExpectedPaymentSyncResult:
    """Bring the expected payments of a student or payer in line with what is due.

    Business rules (SPECS « Création des paiements attendus »): missing months
    are created with a snapshot of the plan's price; an intact month follows a
    plan change; a month that is no longer due is deleted when intact, and
    otherwise kept and flagged (`is_due=False`). Paid, partially paid,
    cancelled or hand-edited months are never modified automatically.
    """
    target = payment_target(student=student, payer=payer)
    months_due = expected_months_due(student=student, payer=payer)
    created = 0
    updated = 0
    deleted = 0
    kept_not_due = 0
    existing_months: set[date] = set()
    for expected_payment in expected_payment_list(student=student, payer=payer):
        existing_months.add(expected_payment.month)
        is_intact = _is_intact(expected_payment)
        plan = months_due.get(expected_payment.month)
        if plan is None:
            if is_intact:
                expected_payment.delete()
                deleted += 1
            else:
                kept_not_due += 1
                if expected_payment.is_due:
                    expected_payment.is_due = False
                    expected_payment.save(update_fields=["is_due"])
            continue
        changed_fields: list[str] = []
        if not expected_payment.is_due:
            expected_payment.is_due = True
            changed_fields.append("is_due")
        if is_intact and expected_payment.plan_id != plan.pk:
            expected_payment.plan = plan
            expected_payment.amount = plan.price
            changed_fields.extend(["plan", "amount"])
        if changed_fields:
            expected_payment.save(update_fields=changed_fields)
            updated += 1
    for month, plan in months_due.items():
        if month in existing_months:
            continue
        expected_payment = ExpectedPayment(
            profession=target.profession,
            student=student,
            payer=payer,
            plan=plan,
            month=month,
            amount=plan.price,
        )
        expected_payment.full_clean()
        expected_payment.save()
        created += 1
    result = ExpectedPaymentSyncResult(
        created=created, updated=updated, deleted=deleted, kept_not_due=kept_not_due
    )
    if created or updated or deleted:
        logger.info(
            "Expected payments synced: student_id=%s payer_id=%s created=%s "
            "updated=%s deleted=%s kept_not_due=%s",
            student.pk if student is not None else None,
            payer.pk if payer is not None else None,
            created,
            updated,
            deleted,
            kept_not_due,
        )
    return result


@transaction.atomic
def expected_payments_sync_for_profession(*, profession: Profession) -> None:
    """Sync every student and payer, e.g. after a lesson year was set up."""
    for student in Student.objects.filter(profession=profession):
        expected_payments_sync(student=student)
    for payer in Payer.objects.filter(profession=profession):
        expected_payments_sync(payer=payer)


def _expected_payment_sync_target(expected_payment: ExpectedPayment) -> None:
    expected_payments_sync(
        student=expected_payment.student, payer=expected_payment.payer
    )


def expected_payment_cancel(
    *, expected_payment: ExpectedPayment, reason: str
) -> ExpectedPayment:
    """Mark a month as cancelled: it is no longer owed (SPECS « Annulation »)."""
    if expected_payment.allocations.exists():
        raise ValidationError(
            _(
                "Un paiement est attribué à ce mois : retirez d'abord cette "
                "attribution."
            ),
            code="has_allocations",
        )
    expected_payment.is_cancelled = True
    expected_payment.cancellation_reason = reason
    expected_payment.full_clean()
    expected_payment.save(update_fields=["is_cancelled", "cancellation_reason"])
    logger.info(
        "Expected payment cancelled: expected_payment_id=%s month=%s amount=%s",
        expected_payment.pk,
        expected_payment.month,
        expected_payment.amount,
    )
    return expected_payment


@transaction.atomic
def expected_payment_restore(*, expected_payment: ExpectedPayment) -> None:
    """Undo a cancellation. A month that is no longer due disappears again."""
    if not expected_payment.is_cancelled:
        raise ValidationError(_("Ce mois n'est pas annulé."), code="not_cancelled")
    expected_payment.is_cancelled = False
    expected_payment.cancellation_reason = ""
    expected_payment.save(update_fields=["is_cancelled", "cancellation_reason"])
    logger.info(
        "Expected payment restored: expected_payment_id=%s month=%s",
        expected_payment.pk,
        expected_payment.month,
    )
    _expected_payment_sync_target(expected_payment)


def expected_payment_amount_update(
    *, expected_payment: ExpectedPayment, amount: Decimal
) -> ExpectedPayment:
    """Correct the amount of a month by hand; it is then never recomputed."""
    if expected_payment.is_cancelled:
        raise ValidationError(
            _("Rétablissez d'abord ce mois annulé."), code="cancelled"
        )
    allocated_total = expected_payment_allocated_total(
        expected_payment=expected_payment
    )
    if amount < allocated_total:
        raise ValidationError(
            _("Le montant attendu ne peut pas être inférieur au montant déjà payé."),
            code="below_allocated",
        )
    previous_amount = expected_payment.amount
    expected_payment.amount = amount
    expected_payment.is_amount_manual = True
    expected_payment.full_clean()
    expected_payment.save(update_fields=["amount", "is_amount_manual"])
    logger.info(
        "Expected payment amount updated: expected_payment_id=%s month=%s "
        "previous=%s amount=%s",
        expected_payment.pk,
        expected_payment.month,
        previous_amount,
        amount,
    )
    return expected_payment


# --- Payments ---------------------------------------------------------------


@dataclass(frozen=True)
class AllocationInput:
    """The share of a payment the user gives to one expected month."""

    expected_payment: ExpectedPayment
    amount: Decimal


def _allocations_replace(
    *, payment: Payment, allocations: Sequence[AllocationInput]
) -> None:
    """Replace the allocations of a payment after checking each share.

    A share must go to a month of the same student or payer, still owed, and
    cannot exceed what remains due on it; the shares cannot exceed the payment.
    """
    payment.allocations.all().delete()
    total = ZERO
    seen_ids: set[int] = set()
    rows: list[PaymentAllocation] = []
    for allocation in allocations:
        expected_payment = allocation.expected_payment
        if allocation.amount <= ZERO:
            continue
        if expected_payment.pk in seen_ids:
            raise ValidationError(
                _("Un mois ne peut recevoir qu'une part du paiement."),
                code="duplicate_month",
            )
        seen_ids.add(expected_payment.pk)
        is_same_target = (
            expected_payment.profession_id == payment.profession_id
            and expected_payment.student_id == payment.student_id
            and expected_payment.payer_id == payment.payer_id
        )
        if not is_same_target:
            raise ValidationError(
                _("Un mois attribué ne concerne pas cet élève ou ce payeur."),
                code="foreign_expected_payment",
            )
        if expected_payment.is_cancelled:
            raise ValidationError(
                _("Un paiement ne peut pas être attribué à un mois annulé."),
                code="cancelled_month",
            )
        remaining = expected_payment.amount - expected_payment_allocated_total(
            expected_payment=expected_payment, exclude_payment=payment
        )
        if allocation.amount > remaining:
            raise ValidationError(
                _("La part attribuée à %(month)s dépasse le montant encore dû.")
                % {"month": f"{expected_payment.month:%m.%Y}"},
                code="above_remaining",
            )
        total += allocation.amount
        rows.append(
            PaymentAllocation(
                payment=payment,
                expected_payment=expected_payment,
                amount=allocation.amount,
            )
        )
    if total > payment.amount:
        raise ValidationError(
            _("Les parts attribuées dépassent le montant du paiement."),
            code="above_payment",
        )
    PaymentAllocation.objects.bulk_create(rows)


@transaction.atomic
def payment_create(
    *,
    profession: Profession,
    received_on: date,
    amount: Decimal,
    method: PaymentMethod,
    notes: str,
    allocations: Sequence[AllocationInput],
    student: Student | None = None,
    payer: Payer | None = None,
    bank_transaction: BankTransaction | None = None,
) -> Payment:
    """Record a monthly payment and allocate it to the months given.

    Business rule: a payment is about a single student, or a single payer
    settling a family plan. Whatever is not allocated stays a credit.
    `bank_transaction` is the bank transaction the payment comes from, if any.
    """
    payment = Payment(
        profession=profession,
        kind=Payment.Kind.MONTHLY,
        student=student,
        payer=payer,
        received_on=received_on,
        amount=amount,
        method=method,
        notes=notes,
        bank_transaction=bank_transaction,
    )
    payment.full_clean()
    payment.save()
    _allocations_replace(payment=payment, allocations=allocations)
    logger.info(
        "Payment created: payment_id=%s student_id=%s payer_id=%s amount=%s "
        "received_on=%s allocated=%s",
        payment.pk,
        payment.student_id,
        payment.payer_id,
        amount,
        received_on,
        payment_allocated_total(payment=payment),
    )
    return payment


def _bank_payment_validate(
    *, payment: Payment, received_on: date, amount: Decimal
) -> None:
    """Business rule (SPECS « Import et vérification des paiements »): a
    payment that comes from the bank keeps the day and the amount of the
    statement; only its target and its months can be corrected."""
    if not payment.is_from_bank:
        return
    has_bank_fact_changed = (
        received_on != payment.received_on or amount != payment.amount
    )
    if has_bank_fact_changed:
        raise ValidationError(
            _(
                "Ce paiement vient du relevé bancaire : sa date et son montant ne "
                "se modifient pas."
            ),
            code="bank_payment_locked",
        )


@transaction.atomic
def payment_update(
    *,
    payment: Payment,
    received_on: date,
    amount: Decimal,
    method: PaymentMethod,
    notes: str,
    allocations: Sequence[AllocationInput],
    student: Student | None = None,
    payer: Payer | None = None,
) -> Payment:
    """Correct a monthly payment; its allocations are replaced by those given."""
    if payment.is_one_off:
        raise ValueError("Use one_off_income_update for a one-off income.")
    _bank_payment_validate(payment=payment, received_on=received_on, amount=amount)
    previous_student = payment.student
    previous_payer = payment.payer
    payment.allocations.all().delete()
    payment.student = student
    payment.payer = payer
    payment.received_on = received_on
    payment.amount = amount
    payment.method = method
    payment.notes = notes
    payment.full_clean()
    payment.save()
    _allocations_replace(payment=payment, allocations=allocations)
    logger.info(
        "Payment updated: payment_id=%s student_id=%s payer_id=%s amount=%s "
        "received_on=%s",
        payment.pk,
        payment.student_id,
        payment.payer_id,
        amount,
        received_on,
    )
    # A month kept only because this payment settled it may now be removable.
    expected_payments_sync(student=student, payer=payer)
    has_target_changed = (
        getattr(previous_student, "pk", None) != payment.student_id
        or getattr(previous_payer, "pk", None) != payment.payer_id
    )
    if has_target_changed:
        expected_payments_sync(student=previous_student, payer=previous_payer)
    return payment


@transaction.atomic
def payment_delete(*, payment: Payment) -> None:
    """Delete a payment or a one-off income; the months it settled are freed."""
    payment_id = payment.pk
    amount = payment.amount
    student = payment.student
    payer = payment.payer
    is_one_off = payment.is_one_off
    payment.delete()
    logger.info("Payment deleted: payment_id=%s amount=%s", payment_id, amount)
    if not is_one_off:
        expected_payments_sync(student=student, payer=payer)


def one_off_income_create(
    *,
    profession: Profession,
    received_on: date,
    amount: Decimal,
    method: PaymentMethod,
    label: str,
    notes: str,
    student: Student | None,
    bank_transaction: BankTransaction | None = None,
) -> Payment:
    """Record a one-off income (single lesson, gift voucher).

    Business rule (SPECS « Recettes ponctuelles »): it is never allocated to a
    month and the link to a student is optional. `bank_transaction` is the
    bank transaction the income comes from, if any.
    """
    payment = Payment(
        profession=profession,
        kind=Payment.Kind.ONE_OFF,
        student=student,
        received_on=received_on,
        amount=amount,
        method=method,
        label=label,
        notes=notes,
        bank_transaction=bank_transaction,
    )
    payment.full_clean()
    payment.save()
    logger.info(
        "One-off income created: payment_id=%s student_id=%s amount=%s received_on=%s",
        payment.pk,
        payment.student_id,
        amount,
        received_on,
    )
    return payment


def one_off_income_update(
    *,
    payment: Payment,
    received_on: date,
    amount: Decimal,
    method: PaymentMethod,
    label: str,
    notes: str,
    student: Student | None,
) -> Payment:
    if not payment.is_one_off:
        raise ValueError("Use payment_update for a monthly payment.")
    _bank_payment_validate(payment=payment, received_on=received_on, amount=amount)
    payment.student = student
    payment.received_on = received_on
    payment.amount = amount
    payment.method = method
    payment.label = label
    payment.notes = notes
    payment.full_clean()
    payment.save()
    logger.info(
        "One-off income updated: payment_id=%s student_id=%s amount=%s received_on=%s",
        payment.pk,
        payment.student_id,
        amount,
        received_on,
    )
    return payment


# --- Expense categories -----------------------------------------------------


def expense_category_create(*, profession: Profession, name: str) -> ExpenseCategory:
    category = ExpenseCategory(profession=profession, name=name)
    category.full_clean()
    category.save()
    logger.info(
        "Expense category created: category_id=%s profession_id=%s",
        category.pk,
        profession.pk,
    )
    return category


def expense_category_update(*, category: ExpenseCategory, name: str) -> ExpenseCategory:
    category.name = name
    category.full_clean()
    category.save()
    logger.info("Expense category updated: category_id=%s", category.pk)
    return category


def expense_category_archive(*, category: ExpenseCategory) -> ExpenseCategory:
    category.is_archived = True
    category.save(update_fields=["is_archived"])
    logger.info("Expense category archived: category_id=%s", category.pk)
    return category


def expense_category_unarchive(*, category: ExpenseCategory) -> ExpenseCategory:
    category.is_archived = False
    category.save(update_fields=["is_archived"])
    logger.info("Expense category unarchived: category_id=%s", category.pk)
    return category


@transaction.atomic
def expense_category_delete(*, category: ExpenseCategory) -> None:
    """Delete a label never used; a label carried by expenses or by recurring
    expenses is archived instead."""
    is_used = category.expenses.exists() or category.recurring_expenses.exists()
    if is_used:
        raise ValidationError(
            _("Ce label est déjà utilisé : archivez-le plutôt."),
            code="category_used",
        )
    category_id = category.pk
    category.delete()
    logger.info("Expense category deleted: category_id=%s", category_id)


# --- Expenses ---------------------------------------------------------------


def _expense_category_validate(*, category: ExpenseCategory) -> None:
    if category.is_archived:
        raise ValidationError(
            _("Ce label est archivé : réactivez-le ou choisissez-en un autre."),
            code="category_archived",
        )


def expense_create(
    *,
    profession: Profession,
    category: ExpenseCategory,
    paid_on: date,
    amount: Decimal,
    method: PaymentMethod,
    description: str,
    notes: str,
    recurring_expense: RecurringExpense | None = None,
) -> Expense:
    """Record an expense.

    Business rule (SPECS « Gestion des dépenses »): expenses are entered or
    confirmed by hand, never from a bank import, and count in the fiscal year
    of `paid_on`. `recurring_expense` is the recurring expense whose occurrence
    this expense records, if any.
    """
    _expense_category_validate(category=category)
    expense = Expense(
        profession=profession,
        category=category,
        paid_on=paid_on,
        amount=amount,
        method=method,
        description=description,
        notes=notes,
        recurring_expense=recurring_expense,
    )
    expense.full_clean()
    expense.save()
    logger.info(
        "Expense created: expense_id=%s category_id=%s amount=%s paid_on=%s",
        expense.pk,
        category.pk,
        amount,
        paid_on,
    )
    return expense


def expense_update(
    *,
    expense: Expense,
    category: ExpenseCategory,
    paid_on: date,
    amount: Decimal,
    method: PaymentMethod,
    description: str,
    notes: str,
) -> Expense:
    """Correct an expense.

    An archived label is refused only when the label changes: an old expense
    that already carries it can still be corrected.
    """
    if category.pk != expense.category_id:
        _expense_category_validate(category=category)
    expense.category = category
    expense.paid_on = paid_on
    expense.amount = amount
    expense.method = method
    expense.description = description
    expense.notes = notes
    expense.full_clean()
    expense.save()
    logger.info(
        "Expense updated: expense_id=%s category_id=%s amount=%s paid_on=%s",
        expense.pk,
        category.pk,
        amount,
        paid_on,
    )
    return expense


def expense_delete(*, expense: Expense) -> None:
    expense_id = expense.pk
    amount = expense.amount
    expense.delete()
    logger.info("Expense deleted: expense_id=%s amount=%s", expense_id, amount)


# --- Recurring expenses -----------------------------------------------------


def recurring_expense_create(
    *,
    profession: Profession,
    category: ExpenseCategory,
    description: str,
    amount: Decimal,
    method: PaymentMethod,
    frequency: RecurringExpense.Frequency,
    first_due_on: date,
    ends_on: date | None,
    notes: str,
) -> RecurringExpense:
    """Describe an expense that comes back every month, quarter or year.

    Business rule (SPECS « Dépenses périodiques »): a recurring expense never
    creates a ledger entry by itself. Occurrences are proposed from
    `first_due_on`, even when that day is already past.
    """
    _expense_category_validate(category=category)
    if ends_on is not None and ends_on < first_due_on:
        raise ValidationError(
            _("La date de fin ne peut pas précéder la première échéance."),
            code="ends_before_first_occurrence",
        )
    recurring_expense = RecurringExpense(
        profession=profession,
        category=category,
        description=description,
        amount=amount,
        method=method,
        frequency=frequency,
        due_day=first_due_on.day,
        next_due_on=first_due_on,
        ends_on=ends_on,
        notes=notes,
    )
    recurring_expense.full_clean()
    recurring_expense.save()
    logger.info(
        "Recurring expense created: recurring_expense_id=%s category_id=%s "
        "amount=%s frequency=%s next_due_on=%s",
        recurring_expense.pk,
        category.pk,
        amount,
        frequency,
        first_due_on,
    )
    return recurring_expense


def recurring_expense_update(
    *,
    recurring_expense: RecurringExpense,
    category: ExpenseCategory,
    description: str,
    amount: Decimal,
    method: PaymentMethod,
    frequency: RecurringExpense.Frequency,
    next_due_on: date,
    ends_on: date | None,
    notes: str,
) -> RecurringExpense:
    """Correct a recurring expense.

    Business rule (SPECS « Dépenses périodiques »): only the occurrences to
    come follow the change; expenses already recorded keep their amount. An end
    date before the next occurrence ends the recurring expense.
    """
    if category.pk != recurring_expense.category_id:
        _expense_category_validate(category=category)
    # The anchor day follows the date only when the user moves it: an
    # occurrence brought back to 28 February must go on to 31 March.
    if next_due_on != recurring_expense.next_due_on:
        recurring_expense.due_day = next_due_on.day
    recurring_expense.category = category
    recurring_expense.description = description
    recurring_expense.amount = amount
    recurring_expense.method = method
    recurring_expense.frequency = frequency
    recurring_expense.next_due_on = next_due_on
    recurring_expense.ends_on = ends_on
    recurring_expense.notes = notes
    recurring_expense.full_clean()
    recurring_expense.save()
    logger.info(
        "Recurring expense updated: recurring_expense_id=%s category_id=%s "
        "amount=%s frequency=%s next_due_on=%s",
        recurring_expense.pk,
        category.pk,
        amount,
        frequency,
        next_due_on,
    )
    return recurring_expense


@transaction.atomic
def recurring_expense_delete(*, recurring_expense: RecurringExpense) -> None:
    """Delete a recurring expense that never produced an expense; one that did
    is ended with an end date instead, so its expenses keep their origin."""
    if recurring_expense.expenses.exists():
        raise ValidationError(
            _(
                "Des dépenses ont déjà été enregistrées pour cette dépense "
                "périodique. Indiquez plutôt une date de fin."
            ),
            code="recurring_expense_used",
        )
    recurring_expense_id = recurring_expense.pk
    recurring_expense.delete()
    logger.info(
        "Recurring expense deleted: recurring_expense_id=%s", recurring_expense_id
    )


def _recurring_expense_lock(*, recurring_expense: RecurringExpense) -> RecurringExpense:
    """The row re-read under a lock, so two clicks on the same occurrence
    cannot both record it."""
    locked_rows = RecurringExpense.objects.select_for_update()
    return locked_rows.get(pk=recurring_expense.pk)


def _occurrence_validate(
    *, recurring_expense: RecurringExpense, due_on: date, today: date
) -> None:
    """Refuse anything but the oldest waiting occurrence, once its day is reached."""
    if due_on != recurring_expense.next_due_on:
        raise ValidationError(
            _("Cette échéance a déjà été traitée."), code="occurrence_already_handled"
        )
    if not recurring_expense.is_active:
        raise ValidationError(
            _("Cette dépense périodique est terminée."), code="recurring_expense_ended"
        )
    if due_on > today:
        raise ValidationError(
            _("Cette échéance n'est pas encore atteinte."), code="occurrence_not_due"
        )


def _occurrence_advance(*, recurring_expense: RecurringExpense) -> None:
    recurring_expense.next_due_on = date_add_months(
        recurring_expense.next_due_on,
        recurring_expense.interval_months,
        anchor_day=recurring_expense.due_day,
    )
    recurring_expense.save(update_fields=["next_due_on"])


@transaction.atomic
def recurring_expense_occurrence_record(
    *,
    recurring_expense: RecurringExpense,
    due_on: date,
    today: date,
    paid_on: date,
    amount: Decimal,
    method: PaymentMethod,
    notes: str,
) -> Expense:
    """Confirm an occurrence fallen due: it becomes an expense.

    Business rule (SPECS « Dépenses périodiques »): the expense is recorded
    with the day and the amount actually paid, which may differ from the
    recurring expense, and counts in the fiscal year of `paid_on`. Occurrences
    are handled oldest first; `due_on` names the one the user saw.
    """
    locked = _recurring_expense_lock(recurring_expense=recurring_expense)
    _occurrence_validate(recurring_expense=locked, due_on=due_on, today=today)
    expense = expense_create(
        profession=locked.profession,
        category=locked.category,
        paid_on=paid_on,
        amount=amount,
        method=method,
        description=locked.description,
        notes=notes,
        recurring_expense=locked,
    )
    _occurrence_advance(recurring_expense=locked)
    logger.info(
        "Recurring expense occurrence recorded: recurring_expense_id=%s "
        "expense_id=%s due_on=%s amount=%s next_due_on=%s",
        locked.pk,
        expense.pk,
        due_on,
        amount,
        locked.next_due_on,
    )
    return expense


@transaction.atomic
def recurring_expense_occurrences_record_all(
    *, recurring_expense: RecurringExpense, due_on: date, today: date
) -> list[Expense]:
    """Confirm in one go every occurrence fallen due, each as planned.

    Business rule (SPECS « Dépenses périodiques »): after a long absence the
    waiting occurrences can be confirmed together. Each becomes an expense paid
    on its due date, for the amount and by the method of the recurring expense.
    `due_on` names the oldest one the user saw; a refusal records nothing.
    """
    locked = _recurring_expense_lock(recurring_expense=recurring_expense)
    _occurrence_validate(recurring_expense=locked, due_on=due_on, today=today)
    due_dates = recurring_expense_due_dates(recurring_expense=locked, today=today)
    expenses: list[Expense] = []
    for occurrence_due_on in due_dates:
        expense = expense_create(
            profession=locked.profession,
            category=locked.category,
            paid_on=occurrence_due_on,
            amount=locked.amount,
            method=PaymentMethod(locked.method),
            description=locked.description,
            notes="",
            recurring_expense=locked,
        )
        expenses.append(expense)
        _occurrence_advance(recurring_expense=locked)
    logger.info(
        "Recurring expense occurrences recorded together: recurring_expense_id=%s "
        "count=%s amount=%s first_due_on=%s next_due_on=%s",
        locked.pk,
        len(expenses),
        locked.amount,
        due_on,
        locked.next_due_on,
    )
    return expenses


@transaction.atomic
def recurring_expense_occurrence_skip(
    *, recurring_expense: RecurringExpense, due_on: date, today: date
) -> None:
    """Skip an occurrence that was not paid: no expense, the next one follows."""
    locked = _recurring_expense_lock(recurring_expense=recurring_expense)
    _occurrence_validate(recurring_expense=locked, due_on=due_on, today=today)
    _occurrence_advance(recurring_expense=locked)
    logger.info(
        "Recurring expense occurrence skipped: recurring_expense_id=%s due_on=%s "
        "next_due_on=%s",
        locked.pk,
        due_on,
        locked.next_due_on,
    )
