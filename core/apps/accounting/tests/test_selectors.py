import datetime
from decimal import Decimal

import pytest

from core.apps.accounting.models import RecurringExpense
from core.apps.accounting.selectors import (
    LedgerEntryKind,
    expense_category_choice_list,
    expense_category_list_items,
    expense_list,
    expense_total_for_fiscal_year,
    expense_totals_by_category,
    fiscal_year_list,
    income_for_fiscal_year,
    ledger_entry_list,
    ledger_entry_list_for_settled_month,
    recurring_expense_due_list,
    recurring_expense_list,
    recurring_expense_list_items,
    recurring_expense_yearly_total,
)
from core.apps.accounts.tests.factories import ProfessionFactory

from .factories import (
    ExpectedPaymentFactory,
    ExpenseCategoryFactory,
    ExpenseFactory,
    PaymentAllocationFactory,
    PaymentFactory,
    RecurringExpenseFactory,
)

pytestmark = pytest.mark.django_db

OCTOBER = datetime.date(2026, 10, 1)


def test_expense_paid_on_30_december_counts_in_that_fiscal_year():
    profession = ProfessionFactory.create()
    ExpenseFactory.create(
        profession=profession,
        paid_on=datetime.date(2026, 12, 30),
        amount=Decimal("120.00"),
    )
    ExpenseFactory.create(
        profession=profession, paid_on=datetime.date(2027, 1, 2), amount=Decimal("30")
    )

    total_2026 = expense_total_for_fiscal_year(profession=profession, fiscal_year=2026)
    total_2027 = expense_total_for_fiscal_year(profession=profession, fiscal_year=2027)
    november = expense_total_for_fiscal_year(
        profession=profession, fiscal_year=2026, paid_month=11
    )

    assert total_2026 == Decimal("120.00")
    assert total_2027 == Decimal("30.00")
    assert november == Decimal("0.00")


def test_expense_totals_by_label_cover_one_fiscal_year_in_label_order():
    profession = ProfessionFactory.create()
    software = ExpenseCategoryFactory.create(profession=profession, name="Informatique")
    ads = ExpenseCategoryFactory.create(profession=profession, name="Publicité")
    ExpenseCategoryFactory.create(profession=profession, name="Local")
    ExpenseFactory.create(
        profession=profession,
        category=ads,
        paid_on=datetime.date(2026, 3, 1),
        amount=Decimal("200.00"),
    )
    for month in (5, 6):
        ExpenseFactory.create(
            profession=profession,
            category=software,
            paid_on=datetime.date(2026, month, 1),
            amount=Decimal("15.00"),
        )
    ExpenseFactory.create(
        profession=profession,
        category=software,
        paid_on=datetime.date(2025, 12, 31),
        amount=Decimal("99.00"),
    )

    totals = expense_totals_by_category(profession=profession, fiscal_year=2026)

    rows = [(total.category.name, total.total, total.expense_count) for total in totals]
    assert rows == [
        ("Informatique", Decimal("30.00"), 2),
        ("Publicité", Decimal("200.00"), 1),
    ]


def test_fiscal_year_list_includes_a_year_with_only_expenses():
    profession = ProfessionFactory.create()
    ExpenseFactory.create(profession=profession, paid_on=datetime.date(2024, 7, 1))
    PaymentFactory.create(profession=profession, received_on=datetime.date(2025, 9, 1))

    years = fiscal_year_list(profession=profession, today=datetime.date(2026, 11, 22))

    assert years == [2026, 2025, 2024]


def test_ledger_merges_income_and_expenses_newest_first():
    profession = ProfessionFactory.create()
    PaymentFactory.create(
        profession=profession,
        received_on=datetime.date(2026, 10, 1),
        amount=Decimal("280.00"),
    )
    ExpenseFactory.create(
        profession=profession,
        paid_on=datetime.date(2026, 10, 15),
        amount=Decimal("45.00"),
    )
    ExpenseFactory.create(
        profession=profession, paid_on=datetime.date(2026, 11, 3), amount=Decimal("60")
    )

    entries = ledger_entry_list(profession=profession, fiscal_year=2026)

    rows = [(entry.kind, entry.entry_date, entry.amount) for entry in entries]
    assert rows == [
        (LedgerEntryKind.EXPENSE, datetime.date(2026, 11, 3), Decimal("60.00")),
        (LedgerEntryKind.EXPENSE, datetime.date(2026, 10, 15), Decimal("45.00")),
        (LedgerEntryKind.INCOME, datetime.date(2026, 10, 1), Decimal("280.00")),
    ]


def test_ledger_month_filter_follows_the_day_paid_for_expenses():
    profession = ProfessionFactory.create()
    PaymentFactory.create(
        profession=profession,
        received_on=datetime.date(2026, 10, 1),
        amount=Decimal("280.00"),
    )
    ExpenseFactory.create(
        profession=profession,
        paid_on=datetime.date(2026, 10, 15),
        amount=Decimal("45.00"),
    )
    ExpenseFactory.create(
        profession=profession, paid_on=datetime.date(2026, 11, 3), amount=Decimal("60")
    )

    october = ledger_entry_list(profession=profession, fiscal_year=2026, month=10)

    assert [entry.amount for entry in october] == [Decimal("45.00"), Decimal("280.00")]
    assert income_for_fiscal_year(
        profession=profession, fiscal_year=2026, received_month=10
    ) == Decimal("280.00")
    assert expense_total_for_fiscal_year(
        profession=profession, fiscal_year=2026, paid_month=10
    ) == Decimal("45.00")


def test_settled_month_view_never_lists_expenses():
    profession = ProfessionFactory.create()
    expected = ExpectedPaymentFactory.create(profession=profession, month=OCTOBER)
    payment = PaymentFactory.create(
        profession=profession,
        student=expected.student,
        received_on=datetime.date(2026, 9, 28),
    )
    PaymentAllocationFactory.create(
        payment=payment, expected_payment=expected, amount=Decimal("280.00")
    )
    ExpenseFactory.create(profession=profession, paid_on=datetime.date(2026, 10, 2))

    entries = ledger_entry_list_for_settled_month(
        profession=profession, settled_month=OCTOBER
    )

    assert [entry.kind for entry in entries] == [LedgerEntryKind.INCOME]
    assert entries[0].payment == payment


def test_choice_list_hides_archived_labels_except_the_one_already_carried():
    profession = ProfessionFactory.create()
    active = ExpenseCategoryFactory.create(profession=profession, name="Informatique")
    archived = ExpenseCategoryFactory.create(
        profession=profession, name="Formation", is_archived=True
    )

    choices = list(expense_category_choice_list(profession=profession))
    choices_with_archived = list(
        expense_category_choice_list(profession=profession, include=archived)
    )

    assert choices == [active]
    assert choices_with_archived == [active, archived]


def test_expense_selectors_never_return_another_professions_data():
    profession = ProfessionFactory.create()
    april = datetime.date(2026, 4, 1)
    own = ExpenseFactory.create(profession=profession, paid_on=april)
    ExpenseFactory.create(paid_on=april, amount=Decimal("999.00"))

    assert list(expense_list(profession=profession)) == [own]
    assert list(expense_list(profession=profession, category=own.category)) == [own]
    items = expense_category_list_items(profession=profession)
    assert [(item.category, item.expense_count) for item in items] == [
        (own.category, 1)
    ]
    assert items[0].recurring_expense_count == 0
    assert (
        expense_total_for_fiscal_year(profession=profession, fiscal_year=2026)
        == own.amount
    )
    totals = expense_totals_by_category(profession=profession, fiscal_year=2026)
    assert [total.category for total in totals] == [own.category]
    entries = ledger_entry_list(profession=profession, fiscal_year=2026)
    assert [entry.expense for entry in entries] == [own]


def test_ledger_can_keep_only_income_or_only_expenses():
    profession = ProfessionFactory.create()
    PaymentFactory.create(profession=profession, received_on=datetime.date(2026, 10, 1))
    ExpenseFactory.create(profession=profession, paid_on=datetime.date(2026, 10, 15))

    income_only = ledger_entry_list(
        profession=profession, fiscal_year=2026, kind=LedgerEntryKind.INCOME
    )
    expenses_only = ledger_entry_list(
        profession=profession, fiscal_year=2026, kind=LedgerEntryKind.EXPENSE
    )

    assert [entry.kind for entry in income_only] == [LedgerEntryKind.INCOME]
    assert [entry.kind for entry in expenses_only] == [LedgerEntryKind.EXPENSE]


# --- Recurring expenses -----------------------------------------------------

TODAY = datetime.date(2026, 11, 29)


def test_due_list_proposes_the_oldest_occurrence_and_counts_the_ones_behind():
    profession = ProfessionFactory.create()
    rent = RecurringExpenseFactory.create(
        profession=profession, next_due_on=datetime.date(2026, 9, 1)
    )
    RecurringExpenseFactory.create(
        profession=profession, next_due_on=datetime.date(2026, 11, 30)
    )

    occurrences = recurring_expense_due_list(profession=profession, today=TODAY)

    assert len(occurrences) == 1
    assert occurrences[0].recurring_expense == rent
    assert occurrences[0].due_on == datetime.date(2026, 9, 1)
    # September is proposed; October and November wait behind it.
    assert occurrences[0].later_pending_count == 2


def test_due_list_includes_an_occurrence_due_today():
    recurring_expense = RecurringExpenseFactory.create(next_due_on=TODAY)

    occurrences = recurring_expense_due_list(
        profession=recurring_expense.profession, today=TODAY
    )

    assert [occurrence.due_on for occurrence in occurrences] == [TODAY]


def test_due_list_stops_at_the_end_date():
    profession = ProfessionFactory.create()
    ending = RecurringExpenseFactory.create(
        profession=profession,
        next_due_on=datetime.date(2026, 8, 1),
        ends_on=datetime.date(2026, 9, 15),
    )
    RecurringExpenseFactory.create(
        profession=profession,
        next_due_on=datetime.date(2026, 10, 1),
        ends_on=datetime.date(2026, 9, 30),
    )

    occurrences = recurring_expense_due_list(profession=profession, today=TODAY)

    # August and September fall before the end date; October does not.
    assert [occurrence.recurring_expense for occurrence in occurrences] == [ending]
    assert occurrences[0].later_pending_count == 1


def test_yearly_total_adds_the_running_recurring_expenses_only():
    profession = ProfessionFactory.create()
    RecurringExpenseFactory.create(
        profession=profession,
        amount=Decimal("450.00"),
        frequency=RecurringExpense.Frequency.MONTHLY,
    )
    RecurringExpenseFactory.create(
        profession=profession,
        amount=Decimal("90.00"),
        frequency=RecurringExpense.Frequency.QUARTERLY,
    )
    RecurringExpenseFactory.create(
        profession=profession,
        amount=Decimal("120.00"),
        frequency=RecurringExpense.Frequency.YEARLY,
    )
    RecurringExpenseFactory.create(
        profession=profession,
        amount=Decimal("999.00"),
        next_due_on=datetime.date(2026, 10, 1),
        ends_on=datetime.date(2026, 9, 30),
    )

    total = recurring_expense_yearly_total(profession=profession)

    # 450 x 12 + 90 x 4 + 120 x 1; the ended one costs nothing more.
    assert total == Decimal("5880.00")


def test_recurring_expense_list_items_count_expenses_and_put_ended_ones_last():
    profession = ProfessionFactory.create()
    ended = RecurringExpenseFactory.create(
        profession=profession,
        next_due_on=datetime.date(2026, 7, 1),
        ends_on=datetime.date(2026, 6, 30),
    )
    running = RecurringExpenseFactory.create(
        profession=profession, next_due_on=datetime.date(2026, 12, 1)
    )
    ExpenseFactory.create(
        profession=profession, category=running.category, recurring_expense=running
    )
    ExpenseFactory.create(profession=profession)

    items = recurring_expense_list_items(profession=profession, today=TODAY)

    assert [(item.recurring_expense, item.expense_count) for item in items] == [
        (running, 1),
        (ended, 0),
    ]
    assert [item.pending_count for item in items] == [0, 0]


def test_a_december_occurrence_paid_in_january_counts_in_the_year_it_was_paid():
    """Fiscal rule: the expense follows `paid_on`, not the due date."""
    recurring_expense = RecurringExpenseFactory.create(
        next_due_on=datetime.date(2027, 1, 1)
    )
    profession = recurring_expense.profession
    ExpenseFactory.create(
        profession=profession,
        category=recurring_expense.category,
        recurring_expense=recurring_expense,
        paid_on=datetime.date(2027, 1, 4),
        amount=Decimal("450.00"),
    )

    total_2026 = expense_total_for_fiscal_year(profession=profession, fiscal_year=2026)
    total_2027 = expense_total_for_fiscal_year(profession=profession, fiscal_year=2027)

    assert total_2026 == Decimal("0.00")
    assert total_2027 == Decimal("450.00")


def test_recurring_expense_selectors_never_return_another_professions_data():
    profession = ProfessionFactory.create()
    own = RecurringExpenseFactory.create(
        profession=profession,
        next_due_on=datetime.date(2026, 11, 1),
        amount=Decimal("50.00"),
    )
    foreign = RecurringExpenseFactory.create(
        next_due_on=datetime.date(2026, 11, 1), amount=Decimal("999.00")
    )
    ExpenseFactory.create(
        profession=foreign.profession,
        category=foreign.category,
        recurring_expense=foreign,
    )

    assert list(recurring_expense_list(profession=profession)) == [own]
    occurrences = recurring_expense_due_list(profession=profession, today=TODAY)
    assert [occurrence.recurring_expense for occurrence in occurrences] == [own]
    items = recurring_expense_list_items(profession=profession, today=TODAY)
    assert [(item.recurring_expense, item.pending_count) for item in items] == [
        (own, 1)
    ]
    assert recurring_expense_yearly_total(profession=profession) == Decimal("600.00")
    category_items = expense_category_list_items(profession=profession)
    assert [item.recurring_expense_count for item in category_items] == [1]
