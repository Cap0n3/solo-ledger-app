import datetime
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from core.apps.accounting.models import (
    ExpectedPayment,
    Expense,
    ExpenseCategory,
    Payment,
    PaymentMethod,
    RecurringExpense,
)
from core.apps.accounting.selectors import (
    MonthStatus,
    expected_payment_list,
    expected_payments_for_lesson_year,
    expense_total_for_fiscal_year,
    month_line_build,
    payment_allocation_propose,
    unallocated_credit_list,
)
from core.apps.accounting.services import (
    AllocationInput,
    expected_payment_amount_update,
    expected_payment_cancel,
    expected_payment_restore,
    expected_payments_sync,
    expense_category_archive,
    expense_category_create,
    expense_category_delete,
    expense_category_update,
    expense_create,
    expense_delete,
    expense_update,
    one_off_income_create,
    payment_create,
    payment_delete,
    payment_update,
    recurring_expense_create,
    recurring_expense_delete,
    recurring_expense_occurrence_record,
    recurring_expense_occurrence_skip,
    recurring_expense_occurrences_record_all,
    recurring_expense_update,
)
from core.apps.accounts.services import lesson_year_create, lesson_year_update
from core.apps.accounts.tests.factories import LessonYearFactory, ProfessionFactory
from core.apps.students.services import (
    plan_assign,
    plan_assignment_end,
    plan_assignment_remove_latest,
    student_pause_create,
    student_pause_delete,
    student_pause_update,
    student_update,
)
from core.apps.students.tests.factories import (
    PayerFactory,
    PlanFactory,
    StudentFactory,
)

from .factories import (
    ExpenseCategoryFactory,
    ExpenseFactory,
    RecurringExpenseFactory,
)

pytestmark = pytest.mark.django_db

SEPTEMBER = datetime.date(2026, 9, 1)
OCTOBER = datetime.date(2026, 10, 1)
NOVEMBER = datetime.date(2026, 11, 1)
DECEMBER = datetime.date(2026, 12, 1)
JANUARY = datetime.date(2027, 1, 1)
FEBRUARY = datetime.date(2027, 2, 1)
MARCH = datetime.date(2027, 3, 1)
APRIL = datetime.date(2027, 4, 1)
JULY = datetime.date(2027, 7, 1)
PRICE = Decimal("280.00")


def make_student(profession=None, start_date=SEPTEMBER, price=PRICE, **fields):
    """A student with a monthly plan from their start month, in a 2026-2027 year."""
    if profession is None:
        profession = ProfessionFactory.create()
    if not profession.lessonyear_set.exists():
        LessonYearFactory.create(profession=profession)
    student = StudentFactory.create(
        profession=profession, start_date=start_date, **fields
    )
    plan = PlanFactory.create(profession=profession, price=price)
    plan_assign(
        plan=plan,
        starts_on=start_date.replace(day=1),
        student=student,
    )
    return student


def months_of(student=None, payer=None):
    expected_payments = expected_payment_list(student=student, payer=payer)
    return [expected_payment.month for expected_payment in expected_payments]


def expected_for(month, student=None, payer=None):
    return expected_payment_list(student=student, payer=payer).get(month=month)


def student_fields(student, **overrides):
    fields = {
        "first_name": student.first_name,
        "last_name": student.last_name,
        "email": student.email,
        "phone": student.phone,
        "notes": student.notes,
        "start_date": student.start_date,
        "end_date": student.end_date,
        "status": student.status,
        "payment_reference_name": student.payment_reference_name,
        "payer": student.payer,
    }
    fields.update(overrides)
    return fields


def pay(student=None, payer=None, *, amount, received_on, months=None):
    """Record a payment allocated as proposed, or to the months given."""
    target = student if student is not None else payer
    if months is None:
        proposal = payment_allocation_propose(
            amount=amount, received_on=received_on, student=student, payer=payer
        )
        allocations = [
            AllocationInput(
                expected_payment=share.expected_payment, amount=share.amount
            )
            for share in proposal.shares
        ]
    else:
        allocations = [
            AllocationInput(
                expected_payment=expected_for(month, student=student, payer=payer),
                amount=share,
            )
            for month, share in months.items()
        ]
    return payment_create(
        profession=target.profession,
        received_on=received_on,
        amount=amount,
        method=PaymentMethod.BANK_TRANSFER,
        notes="",
        allocations=allocations,
        student=student,
        payer=payer,
    )


def line_for(month, today, student=None, payer=None):
    return month_line_build(
        expected_payment=expected_for(month, student=student, payer=payer), today=today
    )


# --- Creation of expected payments ------------------------------------------


def test_assigning_a_plan_creates_every_billed_month_from_the_start_date():
    student = make_student(start_date=datetime.date(2026, 10, 15))

    months = months_of(student)

    assert months[0] == OCTOBER
    assert months[-1] == JULY
    assert len(months) == 10
    assert expected_for(OCTOBER, student).amount == PRICE


def test_no_expected_payment_without_a_plan_or_with_a_single_lesson_plan():
    profession = ProfessionFactory.create()
    LessonYearFactory.create(profession=profession)
    without_plan = StudentFactory.create(profession=profession)
    single_lesson = StudentFactory.create(profession=profession)
    plan = PlanFactory.create(profession=profession, kind="single_lesson")
    plan_assign(plan=plan, starts_on=SEPTEMBER, student=single_lesson)
    expected_payments_sync(student=without_plan)

    assert months_of(without_plan) == []
    assert months_of(single_lesson) == []


def test_new_lesson_year_creates_months_for_students_who_carry_on():
    student = make_student()
    stopped = make_student(
        profession=student.profession, end_date=datetime.date(2027, 6, 30)
    )

    lesson_year_create(
        profession=student.profession,
        first_month=datetime.date(2027, 9, 1),
        last_month=datetime.date(2028, 7, 1),
    )

    assert months_of(student)[-1] == datetime.date(2028, 7, 1)
    assert len(months_of(student)) == 22
    assert months_of(stopped)[-1] == datetime.date(2027, 6, 1)


def test_august_is_not_billed_between_two_lesson_years():
    student = make_student()
    lesson_year_create(
        profession=student.profession,
        first_month=datetime.date(2027, 9, 1),
        last_month=datetime.date(2028, 7, 1),
    )

    assert datetime.date(2027, 8, 1) not in months_of(student)


def test_plan_change_updates_only_untouched_months_from_its_start():
    student = make_student()
    pay(student, amount=PRICE, received_on=datetime.date(2026, 8, 28))
    expected_payment_amount_update(
        expected_payment=expected_for(FEBRUARY, student), amount=Decimal("140.00")
    )
    cheaper = PlanFactory.create(profession=student.profession, price=Decimal("160.00"))

    plan_assign(plan=cheaper, starts_on=JANUARY, student=student)

    assert expected_for(SEPTEMBER, student).amount == PRICE
    assert expected_for(DECEMBER, student).amount == PRICE
    assert expected_for(JANUARY, student).amount == Decimal("160.00")
    assert expected_for(FEBRUARY, student).amount == Decimal("140.00")
    assert expected_for(MARCH, student).amount == Decimal("160.00")


def test_changing_a_plan_price_never_rewrites_expected_payments():
    student = make_student()
    plan = expected_for(SEPTEMBER, student).plan
    plan.price = Decimal("300.00")
    plan.save()

    expected_payments_sync(student=student)

    assert expected_for(SEPTEMBER, student).amount == PRICE


def test_family_plan_follows_its_assignment_not_the_students_dates():
    profession = ProfessionFactory.create()
    LessonYearFactory.create(profession=profession)
    payer = PayerFactory.create(profession=profession)
    StudentFactory.create(
        profession=profession, payer=payer, start_date=datetime.date(2026, 11, 1)
    )
    family_plan = PlanFactory.create(profession=profession, price=Decimal("420.00"))

    assignment = plan_assign(plan=family_plan, starts_on=OCTOBER, payer=payer)
    assert months_of(payer=payer)[0] == OCTOBER
    assert len(months_of(payer=payer)) == 10

    plan_assignment_end(assignment=assignment, last_month=DECEMBER)
    assert months_of(payer=payer) == [OCTOBER, NOVEMBER, DECEMBER]


def test_family_plan_and_individual_plans_add_up():
    student = make_student()
    payer = PayerFactory.create(profession=student.profession)
    student.payer = payer
    student.save()
    family_plan = PlanFactory.create(
        profession=student.profession, price=Decimal("420.00")
    )

    plan_assign(plan=family_plan, starts_on=SEPTEMBER, payer=payer)

    assert len(months_of(student)) == 11
    assert len(months_of(payer=payer)) == 11


# --- Shrinking periods ------------------------------------------------------


def test_end_date_deletes_untouched_months_and_keeps_paid_ones_flagged():
    student = make_student()
    pay(
        student,
        amount=PRICE,
        received_on=datetime.date(2026, 9, 1),
        months={APRIL: PRICE},
    )

    student_update(
        student=student,
        **student_fields(student, end_date=datetime.date(2027, 3, 31)),
    )

    assert months_of(student)[-2:] == [MARCH, APRIL]
    assert expected_for(MARCH, student).is_due
    assert not expected_for(APRIL, student).is_due


def test_cancelled_and_hand_edited_months_survive_a_shrinking_period():
    student = make_student()
    expected_payment_cancel(expected_payment=expected_for(APRIL, student), reason="")
    expected_payment_amount_update(
        expected_payment=expected_for(JULY, student), amount=Decimal("100.00")
    )

    student_update(
        student=student,
        **student_fields(student, end_date=datetime.date(2027, 3, 31)),
    )

    kept = [
        expected_payment.month
        for expected_payment in expected_payment_list(student=student)
        if not expected_payment.is_due
    ]
    assert kept == [APRIL, JULY]


def test_removing_the_assignment_deletes_untouched_months():
    student = make_student()

    plan_assignment_remove_latest(student=student)

    assert months_of(student) == []


def test_shortening_the_lesson_year_deletes_untouched_months():
    student = make_student()
    lesson_year = student.profession.lessonyear_set.get()

    lesson_year_update(
        lesson_year=lesson_year,
        first_month=SEPTEMBER,
        last_month=datetime.date(2027, 6, 1),
    )

    assert months_of(student)[-1] == datetime.date(2027, 6, 1)


def test_a_flagged_month_is_due_again_when_the_period_grows_back():
    student = make_student()
    pay(
        student,
        amount=PRICE,
        received_on=datetime.date(2026, 9, 1),
        months={APRIL: PRICE},
    )
    student_update(
        student=student,
        **student_fields(student, end_date=datetime.date(2027, 3, 31)),
    )

    student_update(student=student, **student_fields(student, end_date=None))

    assert expected_for(APRIL, student).is_due
    assert months_of(student)[-1] == JULY


# --- Pauses -----------------------------------------------------------------


def test_pause_removes_only_the_months_lying_entirely_within_it():
    student = make_student()

    student_pause_create(
        student=student,
        starts_on=datetime.date(2027, 1, 15),
        ends_on=datetime.date(2027, 3, 10),
    )

    months = months_of(student)
    assert JANUARY in months
    assert FEBRUARY not in months
    assert MARCH in months


def test_ending_or_deleting_a_pause_recreates_the_months_due_again():
    student = make_student()
    pause = student_pause_create(
        student=student, starts_on=datetime.date(2027, 1, 1), ends_on=None
    )
    assert months_of(student)[-1] == DECEMBER

    student_pause_update(
        pause=pause,
        starts_on=datetime.date(2027, 1, 1),
        ends_on=datetime.date(2027, 2, 28),
    )
    assert JANUARY not in months_of(student)
    assert MARCH in months_of(student)

    student_pause_delete(pause=pause)
    assert len(months_of(student)) == 11


def test_a_paid_month_within_a_pause_is_kept_and_flagged():
    student = make_student()
    pay(
        student,
        amount=PRICE,
        received_on=datetime.date(2026, 9, 1),
        months={FEBRUARY: PRICE},
    )

    student_pause_create(
        student=student,
        starts_on=datetime.date(2027, 1, 1),
        ends_on=datetime.date(2027, 2, 28),
    )

    assert JANUARY not in months_of(student)
    assert not expected_for(FEBRUARY, student).is_due


def test_pauses_of_a_student_cannot_overlap():
    student = make_student()
    student_pause_create(
        student=student,
        starts_on=datetime.date(2027, 1, 15),
        ends_on=datetime.date(2027, 3, 10),
    )

    with pytest.raises(ValidationError) as excinfo:
        student_pause_create(
            student=student, starts_on=datetime.date(2027, 3, 10), ends_on=None
        )

    assert excinfo.value.code == "overlap"


def test_a_students_pause_leaves_the_family_plan_untouched():
    student = make_student()
    payer = PayerFactory.create(profession=student.profession)
    student.payer = payer
    student.save()
    family_plan = PlanFactory.create(profession=student.profession)
    plan_assign(plan=family_plan, starts_on=SEPTEMBER, payer=payer)

    student_pause_create(
        student=student, starts_on=datetime.date(2027, 1, 1), ends_on=None
    )

    assert len(months_of(payer=payer)) == 11


# --- Allocation of payments to months ---------------------------------------


def test_roger_example_from_the_specification():
    """SPECS « Attribution des paiements aux mois »: Roger M., 280 CHF a month."""
    roger = make_student()

    pay(roger, amount=PRICE, received_on=datetime.date(2026, 8, 28))
    pay(roger, amount=PRICE, received_on=datetime.date(2026, 9, 25))
    mid_november = datetime.date(2026, 11, 15)
    assert line_for(NOVEMBER, mid_november, roger).status == MonthStatus.LATE
    pay(roger, amount=PRICE, received_on=datetime.date(2026, 11, 24))
    pay(roger, amount=PRICE, received_on=datetime.date(2026, 11, 28))

    today = datetime.date(2026, 11, 30)
    september = line_for(SEPTEMBER, today, roger)
    october = line_for(OCTOBER, today, roger)
    november = line_for(NOVEMBER, today, roger)
    december = line_for(DECEMBER, today, roger)
    assert september.status == MonthStatus.PAID and not september.is_paid_late
    assert october.status == MonthStatus.PAID and not october.is_paid_late
    assert november.status == MonthStatus.PAID and november.is_paid_late
    assert november.allocations[0].payment.received_on == datetime.date(2026, 11, 24)
    assert december.status == MonthStatus.PAID and not december.is_paid_late
    assert line_for(JANUARY, today, roger).status == MonthStatus.UNPAID


def test_a_payment_of_several_instalments_is_spread_oldest_month_first():
    student = make_student()

    proposal = payment_allocation_propose(
        amount=Decimal("560.00"),
        received_on=datetime.date(2026, 9, 2),
        student=student,
    )

    assert [share.expected_payment.month for share in proposal.shares] == [
        SEPTEMBER,
        OCTOBER,
    ]
    assert proposal.unallocated == Decimal("0.00")
    assert proposal.warnings == []


def test_cancelled_month_is_skipped_by_the_proposal():
    student = make_student()
    expected_payment_cancel(
        expected_payment=expected_for(SEPTEMBER, student), reason="Accident"
    )

    proposal = payment_allocation_propose(
        amount=PRICE, received_on=datetime.date(2026, 9, 2), student=student
    )

    assert proposal.shares[0].expected_payment.month == OCTOBER


def test_mid_month_start_partial_payment_then_adjusted_amount_is_paid():
    """SPECS « Début et fin en cours de mois »: no prorata, the user adjusts."""
    student = make_student(start_date=datetime.date(2026, 10, 15))
    today = datetime.date(2026, 10, 20)
    assert expected_for(OCTOBER, student).amount == PRICE

    proposal = payment_allocation_propose(
        amount=Decimal("140.00"), received_on=today, student=student
    )
    assert "partial_payment" in proposal.warnings
    pay(student, amount=Decimal("140.00"), received_on=today)
    assert line_for(OCTOBER, today, student).status == MonthStatus.PARTIALLY_PAID

    expected_payment_amount_update(
        expected_payment=expected_for(OCTOBER, student), amount=Decimal("140.00")
    )

    october = line_for(OCTOBER, today, student)
    assert october.status == MonthStatus.PAID
    assert october.expected_payment.is_amount_manual


def test_leftover_below_an_instalment_stays_an_unallocated_credit():
    student = make_student()

    proposal = payment_allocation_propose(
        amount=Decimal("300.00"),
        received_on=datetime.date(2026, 9, 2),
        student=student,
    )
    pay(student, amount=Decimal("300.00"), received_on=datetime.date(2026, 9, 2))

    assert [share.amount for share in proposal.shares] == [PRICE]
    assert proposal.unallocated == Decimal("20.00")
    assert "unallocated_credit" in proposal.warnings
    credits = unallocated_credit_list(student=student)
    assert [credit.amount for credit in credits] == [Decimal("20.00")]
    today = datetime.date(2026, 9, 2)
    assert line_for(OCTOBER, today, student).status == MonthStatus.UNPAID


def test_payment_received_on_28_december_pays_january_but_is_2026_income():
    """SPECS « Année de cours et année fiscale »."""
    from core.apps.accounting.selectors import income_for_fiscal_year

    student = make_student()
    for day in (
        datetime.date(2026, 8, 28),
        datetime.date(2026, 9, 28),
        datetime.date(2026, 10, 28),
        datetime.date(2026, 11, 28),
    ):
        pay(student, amount=PRICE, received_on=day)

    payment = pay(student, amount=PRICE, received_on=datetime.date(2026, 12, 28))

    assert payment.allocations.get().expected_payment.month == JANUARY
    assert payment.fiscal_year == 2026
    profession = student.profession
    assert income_for_fiscal_year(profession=profession, fiscal_year=2026) == Decimal(
        "1400.00"
    )
    assert income_for_fiscal_year(profession=profession, fiscal_year=2027) == Decimal(
        "0.00"
    )


def test_ledger_month_filter_follows_the_date_received_not_the_month_paid():
    """A payment received in September for October is September income."""
    from core.apps.accounting.selectors import (
        income_for_fiscal_year,
        ledger_entry_list,
    )

    student = make_student()
    pay(student, amount=PRICE, received_on=datetime.date(2026, 8, 28))
    october_payment = pay(student, amount=PRICE, received_on=datetime.date(2026, 9, 28))
    profession = student.profession

    assert october_payment.allocations.get().expected_payment.month == OCTOBER
    received_in_september = ledger_entry_list(
        profession=profession, fiscal_year=2026, month=9
    )
    received_in_october = ledger_entry_list(
        profession=profession, fiscal_year=2026, month=10
    )
    assert [entry.payment for entry in received_in_september] == [october_payment]
    assert received_in_october == []
    september_income = income_for_fiscal_year(
        profession=profession, fiscal_year=2026, received_month=9
    )
    assert september_income == PRICE


def test_settled_month_counts_each_payment_for_its_share_of_that_month():
    """« Mois réglé »: what was paid for a lesson month, whenever it was received."""
    from core.apps.accounting.selectors import (
        income_for_settled_month,
        ledger_entry_list_for_settled_month,
    )

    student = make_student()
    profession = student.profession
    double_payment = pay(
        student, amount=2 * PRICE, received_on=datetime.date(2026, 8, 28)
    )
    one_off_income_create(
        profession=profession,
        received_on=datetime.date(2026, 10, 3),
        amount=Decimal("90.00"),
        method=PaymentMethod.CASH,
        label="[TEST] Cours à la carte",
        notes="",
        student=student,
    )

    entries = ledger_entry_list_for_settled_month(
        profession=profession, settled_month=OCTOBER
    )

    assert [entry.payment for entry in entries] == [double_payment]
    assert entries[0].amount == PRICE
    assert entries[0].entry_date == datetime.date(2026, 8, 28)
    october_total = income_for_settled_month(
        profession=profession, settled_month=OCTOBER
    )
    assert october_total == PRICE


def test_settled_month_includes_a_payment_received_in_another_fiscal_year():
    from core.apps.accounting.selectors import ledger_entry_list_for_settled_month

    student = make_student()
    for day in (
        datetime.date(2026, 8, 28),
        datetime.date(2026, 9, 28),
        datetime.date(2026, 10, 28),
        datetime.date(2026, 11, 28),
    ):
        pay(student, amount=PRICE, received_on=day)
    january_payment = pay(
        student, amount=PRICE, received_on=datetime.date(2026, 12, 28)
    )

    entries = ledger_entry_list_for_settled_month(
        profession=student.profession, settled_month=JANUARY
    )

    assert [entry.payment for entry in entries] == [january_payment]


def test_august_payment_goes_to_the_new_year_and_never_settles_arrears():
    """SPECS « Cas non évidents »: arrears are settled by hand only."""
    profession = ProfessionFactory.create()
    LessonYearFactory.create(
        profession=profession,
        first_month=datetime.date(2025, 9, 1),
        last_month=datetime.date(2026, 7, 1),
    )
    LessonYearFactory.create(profession=profession)
    student = make_student(profession=profession, start_date=datetime.date(2026, 7, 1))
    assert months_of(student)[0] == datetime.date(2026, 7, 1)

    proposal = payment_allocation_propose(
        amount=PRICE, received_on=datetime.date(2026, 8, 20), student=student
    )

    assert [share.expected_payment.month for share in proposal.shares] == [SEPTEMBER]
    assert "arrears_exist" in proposal.warnings

    pay(
        student,
        amount=PRICE,
        received_on=datetime.date(2026, 8, 20),
        months={datetime.date(2026, 7, 1): PRICE},
    )
    today = datetime.date(2026, 8, 20)
    july = line_for(datetime.date(2026, 7, 1), today, student)
    assert july.status == MonthStatus.PAID


def test_payment_without_any_lesson_year_ahead_stays_unallocated():
    student = make_student()

    proposal = payment_allocation_propose(
        amount=PRICE, received_on=datetime.date(2027, 8, 20), student=student
    )

    assert proposal.shares == []
    assert proposal.unallocated == PRICE
    assert "no_lesson_year" in proposal.warnings


def test_family_plan_is_settled_in_several_transfers_without_warning():
    profession = ProfessionFactory.create()
    LessonYearFactory.create(profession=profession)
    payer = PayerFactory.create(profession=profession)
    family_plan = PlanFactory.create(profession=profession, price=Decimal("420.00"))
    plan_assign(plan=family_plan, starts_on=SEPTEMBER, payer=payer)
    today = datetime.date(2026, 9, 5)

    first = payment_allocation_propose(
        amount=Decimal("210.00"), received_on=today, payer=payer
    )
    assert first.warnings == []
    pay(payer=payer, amount=Decimal("210.00"), received_on=today)
    assert line_for(SEPTEMBER, today, payer=payer).status == MonthStatus.PARTIALLY_PAID

    pay(payer=payer, amount=Decimal("210.00"), received_on=today)

    assert line_for(SEPTEMBER, today, payer=payer).status == MonthStatus.PAID
    assert line_for(OCTOBER, today, payer=payer).status == MonthStatus.UNPAID


def test_one_transfer_for_two_students_is_recorded_as_two_payments():
    first = make_student()
    second = make_student(profession=first.profession)
    received_on = datetime.date(2026, 9, 2)

    with pytest.raises(ValidationError) as excinfo:
        payment_create(
            profession=first.profession,
            received_on=received_on,
            amount=Decimal("560.00"),
            method=PaymentMethod.BANK_TRANSFER,
            notes="",
            allocations=[
                AllocationInput(expected_for(SEPTEMBER, first), PRICE),
                AllocationInput(expected_for(SEPTEMBER, second), PRICE),
            ],
            student=first,
        )
    assert excinfo.value.code == "foreign_expected_payment"
    assert Payment.objects.count() == 0

    pay(first, amount=PRICE, received_on=received_on)
    pay(second, amount=PRICE, received_on=received_on)

    assert line_for(SEPTEMBER, received_on, first).status == MonthStatus.PAID
    assert line_for(SEPTEMBER, received_on, second).status == MonthStatus.PAID


def test_allocations_cannot_exceed_the_payment_or_what_a_month_still_owes():
    student = make_student()
    received_on = datetime.date(2026, 9, 2)

    with pytest.raises(ValidationError) as above_payment:
        pay(
            student,
            amount=PRICE,
            received_on=received_on,
            months={SEPTEMBER: PRICE, OCTOBER: PRICE},
        )
    with pytest.raises(ValidationError) as above_remaining:
        pay(
            student,
            amount=Decimal("600.00"),
            received_on=received_on,
            months={SEPTEMBER: Decimal("300.00")},
        )

    assert above_payment.value.code == "above_payment"
    assert above_remaining.value.code == "above_remaining"
    assert Payment.objects.count() == 0


# --- Late months, due day ---------------------------------------------------


def test_unpaid_month_turns_late_after_the_due_day_which_can_be_changed():
    student = make_student()

    on_the_due_day = line_for(SEPTEMBER, datetime.date(2026, 9, 10), student)
    the_day_after = line_for(SEPTEMBER, datetime.date(2026, 9, 11), student)
    assert on_the_due_day.status == MonthStatus.UNPAID
    assert the_day_after.status == MonthStatus.LATE

    student.profession.payment_due_day = 20
    student.profession.save()

    recomputed = line_for(SEPTEMBER, datetime.date(2026, 9, 11), student)
    assert recomputed.status == MonthStatus.UNPAID


# --- Cancelling months ------------------------------------------------------


def test_cancelled_month_is_not_owed_and_can_be_restored():
    student = make_student()
    september = expected_for(SEPTEMBER, student)
    today = datetime.date(2026, 9, 20)

    expected_payment_cancel(expected_payment=september, reason="Accident")
    cancelled = line_for(SEPTEMBER, today, student)
    assert cancelled.status == MonthStatus.CANCELLED
    assert cancelled.remaining == Decimal("0.00")

    expected_payment_restore(expected_payment=expected_for(SEPTEMBER, student))
    assert line_for(SEPTEMBER, today, student).status == MonthStatus.LATE


def test_a_month_with_a_payment_cannot_be_cancelled():
    student = make_student()
    pay(student, amount=PRICE, received_on=datetime.date(2026, 8, 28))

    with pytest.raises(ValidationError) as excinfo:
        expected_payment_cancel(
            expected_payment=expected_for(SEPTEMBER, student), reason=""
        )

    assert excinfo.value.code == "has_allocations"


def test_expected_amount_cannot_go_below_what_was_paid():
    student = make_student()
    pay(student, amount=PRICE, received_on=datetime.date(2026, 8, 28))

    with pytest.raises(ValidationError) as excinfo:
        expected_payment_amount_update(
            expected_payment=expected_for(SEPTEMBER, student), amount=Decimal("100.00")
        )

    assert excinfo.value.code == "below_allocated"


# --- Editing and deleting payments ------------------------------------------


def test_deleting_a_payment_frees_its_months():
    student = make_student()
    payment = pay(student, amount=PRICE, received_on=datetime.date(2026, 8, 28))
    today = datetime.date(2026, 9, 1)

    payment_delete(payment=payment)

    assert line_for(SEPTEMBER, today, student).status == MonthStatus.UNPAID
    assert Payment.objects.count() == 0


def test_deleting_the_payment_of_a_month_no_longer_due_removes_that_month():
    student = make_student()
    payment = pay(
        student,
        amount=PRICE,
        received_on=datetime.date(2026, 9, 1),
        months={APRIL: PRICE},
    )
    student_update(
        student=student,
        **student_fields(student, end_date=datetime.date(2027, 3, 31)),
    )

    payment_delete(payment=payment)

    assert months_of(student)[-1] == MARCH


def test_updating_a_payment_replaces_its_allocations():
    student = make_student()
    payment = pay(student, amount=PRICE, received_on=datetime.date(2026, 8, 28))
    today = datetime.date(2026, 9, 1)

    payment_update(
        payment=payment,
        received_on=datetime.date(2026, 8, 28),
        amount=Decimal("560.00"),
        method=PaymentMethod.TWINT,
        notes="",
        allocations=[
            AllocationInput(expected_for(OCTOBER, student), PRICE),
            AllocationInput(expected_for(NOVEMBER, student), PRICE),
        ],
        student=student,
    )

    assert line_for(SEPTEMBER, today, student).status == MonthStatus.UNPAID
    assert line_for(OCTOBER, today, student).status == MonthStatus.PAID
    assert line_for(NOVEMBER, today, student).status == MonthStatus.PAID


# --- One-off income ---------------------------------------------------------


def test_one_off_income_is_never_allocated_and_needs_no_student():
    student = make_student()
    profession = student.profession

    gift_voucher = one_off_income_create(
        profession=profession,
        received_on=datetime.date(2026, 9, 3),
        amount=Decimal("450.00"),
        method=PaymentMethod.BANK_TRANSFER,
        label="[TEST] Bon cadeau 5 cours",
        notes="",
        student=None,
    )
    single_lesson = one_off_income_create(
        profession=profession,
        received_on=datetime.date(2026, 9, 3),
        amount=Decimal("90.00"),
        method=PaymentMethod.CASH,
        label="[TEST] Cours à la carte",
        notes="",
        student=student,
    )

    assert gift_voucher.student is None
    assert gift_voucher.allocations.count() == 0
    assert single_lesson.allocations.count() == 0
    today = datetime.date(2026, 9, 3)
    assert line_for(SEPTEMBER, today, student).status == MonthStatus.UNPAID
    assert unallocated_credit_list(student=student) == []


def test_lesson_year_overview_lists_only_the_months_of_that_year():
    student = make_student()
    lesson_year = student.profession.lessonyear_set.get()
    lesson_year_create(
        profession=student.profession,
        first_month=datetime.date(2027, 9, 1),
        last_month=datetime.date(2028, 7, 1),
    )

    lines = expected_payments_for_lesson_year(
        lesson_year=lesson_year, today=datetime.date(2026, 9, 1), student=student
    )

    assert len(lines) == 11
    assert ExpectedPayment.objects.filter(student=student).count() == 22


# --- Expenses ---------------------------------------------------------------


def expense_fields(**overrides):
    fields = {
        "paid_on": datetime.date(2026, 10, 2),
        "amount": Decimal("45.00"),
        "method": PaymentMethod.TWINT,
        "description": "[TEST] Software subscription",
        "notes": "",
    }
    fields.update(overrides)
    return fields


def test_expense_create_refuses_an_archived_label():
    category = ExpenseCategoryFactory.create(is_archived=True)

    with pytest.raises(ValidationError) as excinfo:
        expense_create(
            profession=category.profession, category=category, **expense_fields()
        )

    assert excinfo.value.code == "category_archived"
    assert not Expense.objects.exists()


def test_expense_create_refuses_a_label_of_another_profession():
    profession = ProfessionFactory.create()
    foreign_category = ExpenseCategoryFactory.create()

    with pytest.raises(ValidationError):
        expense_create(
            profession=profession, category=foreign_category, **expense_fields()
        )

    assert not Expense.objects.exists()


def test_expense_update_keeps_an_archived_label_but_refuses_switching_to_one():
    expense = ExpenseFactory.create()
    expense_category_archive(category=expense.category)
    other_archived = ExpenseCategoryFactory.create(
        profession=expense.profession, is_archived=True
    )

    updated = expense_update(
        expense=expense,
        category=expense.category,
        **expense_fields(amount=Decimal("50.00"), method=PaymentMethod.CASH),
    )

    assert updated.amount == Decimal("50.00")
    assert updated.method == PaymentMethod.CASH
    with pytest.raises(ValidationError) as excinfo:
        expense_update(expense=expense, category=other_archived, **expense_fields())
    assert excinfo.value.code == "category_archived"


def test_expense_delete_removes_it_from_the_fiscal_year_total():
    expense = ExpenseFactory.create(paid_on=datetime.date(2026, 10, 2))
    profession = expense.profession

    expense_delete(expense=expense)

    total = expense_total_for_fiscal_year(profession=profession, fiscal_year=2026)
    assert total == Decimal("0.00")
    assert not Expense.objects.exists()


def test_expense_category_name_must_be_unique_within_the_profession():
    category = ExpenseCategoryFactory.create(name="Informatique")
    ExpenseCategoryFactory.create(name="Informatique")  # another profession
    other = ExpenseCategoryFactory.create(profession=category.profession, name="Local")

    with pytest.raises(ValidationError):
        expense_category_create(profession=category.profession, name="Informatique")
    with pytest.raises(ValidationError):
        expense_category_update(category=other, name="Informatique")

    renamed = expense_category_update(category=other, name="Matériel")
    assert renamed.name == "Matériel"


def test_expense_category_delete_is_refused_once_used():
    expense = ExpenseFactory.create()
    unused = ExpenseCategoryFactory.create(profession=expense.profession)

    with pytest.raises(ValidationError) as excinfo:
        expense_category_delete(category=expense.category)
    expense_category_delete(category=unused)

    assert excinfo.value.code == "category_used"
    assert ExpenseCategory.objects.filter(pk=expense.category.pk).exists()
    assert not ExpenseCategory.objects.filter(pk=unused.pk).exists()


# --- Recurring expenses -----------------------------------------------------

TODAY = datetime.date(2026, 11, 29)


def recurring_expense_fields(**overrides):
    fields = {
        "description": "[TEST] Room rent",
        "amount": Decimal("450.00"),
        "method": PaymentMethod.BANK_TRANSFER,
        "frequency": RecurringExpense.Frequency.MONTHLY,
        "ends_on": None,
        "notes": "",
    }
    fields.update(overrides)
    return fields


def occurrence_fields(recurring_expense, **overrides):
    fields = {
        "due_on": recurring_expense.next_due_on,
        "today": TODAY,
        "paid_on": recurring_expense.next_due_on,
        "amount": recurring_expense.amount,
        "method": PaymentMethod(recurring_expense.method),
        "notes": "",
    }
    fields.update(overrides)
    return fields


def test_recurring_expense_create_starts_at_the_first_occurrence_without_any_expense():
    category = ExpenseCategoryFactory.create()

    recurring_expense = recurring_expense_create(
        profession=category.profession,
        category=category,
        first_due_on=datetime.date(2026, 8, 31),
        **recurring_expense_fields(),
    )

    assert recurring_expense.next_due_on == datetime.date(2026, 8, 31)
    assert recurring_expense.due_day == 31
    assert not Expense.objects.exists()


def test_recurring_expense_create_refuses_an_archived_or_foreign_label():
    profession = ProfessionFactory.create()
    archived = ExpenseCategoryFactory.create(profession=profession, is_archived=True)
    foreign = ExpenseCategoryFactory.create()

    with pytest.raises(ValidationError) as excinfo:
        recurring_expense_create(
            profession=profession,
            category=archived,
            first_due_on=datetime.date(2026, 10, 1),
            **recurring_expense_fields(),
        )
    with pytest.raises(ValidationError):
        recurring_expense_create(
            profession=profession,
            category=foreign,
            first_due_on=datetime.date(2026, 10, 1),
            **recurring_expense_fields(),
        )

    assert excinfo.value.code == "category_archived"
    assert not RecurringExpense.objects.exists()


def test_recurring_expense_create_refuses_an_end_before_the_first_occurrence():
    category = ExpenseCategoryFactory.create()

    with pytest.raises(ValidationError) as excinfo:
        recurring_expense_create(
            profession=category.profession,
            category=category,
            first_due_on=datetime.date(2026, 10, 1),
            **recurring_expense_fields(ends_on=datetime.date(2026, 9, 30)),
        )

    assert excinfo.value.code == "ends_before_first_occurrence"


def test_recording_an_occurrence_creates_a_linked_expense_and_moves_to_the_next():
    recurring_expense = RecurringExpenseFactory.create(
        next_due_on=datetime.date(2026, 10, 1)
    )

    expense = recurring_expense_occurrence_record(
        recurring_expense=recurring_expense,
        **occurrence_fields(
            recurring_expense,
            paid_on=datetime.date(2026, 10, 3),
            amount=Decimal("460.00"),
            method=PaymentMethod.TWINT,
        ),
    )

    recurring_expense.refresh_from_db()
    assert expense.recurring_expense == recurring_expense
    assert expense.profession == recurring_expense.profession
    assert expense.category == recurring_expense.category
    assert expense.description == recurring_expense.description
    assert expense.paid_on == datetime.date(2026, 10, 3)
    assert expense.amount == Decimal("460.00")
    assert expense.method == PaymentMethod.TWINT
    assert recurring_expense.next_due_on == datetime.date(2026, 11, 1)


def test_changing_the_recurring_amount_never_rewrites_recorded_expenses():
    recurring_expense = RecurringExpenseFactory.create(
        next_due_on=datetime.date(2026, 10, 1), amount=Decimal("450.00")
    )
    expense = recurring_expense_occurrence_record(
        recurring_expense=recurring_expense, **occurrence_fields(recurring_expense)
    )
    recurring_expense.refresh_from_db()

    recurring_expense_update(
        recurring_expense=recurring_expense,
        category=recurring_expense.category,
        next_due_on=recurring_expense.next_due_on,
        **recurring_expense_fields(amount=Decimal("480.00")),
    )

    expense.refresh_from_db()
    assert expense.amount == Decimal("450.00")
    assert recurring_expense.amount == Decimal("480.00")


def test_an_occurrence_is_recorded_only_once():
    """A double click posts the same due date twice: the second is refused."""
    recurring_expense = RecurringExpenseFactory.create(
        next_due_on=datetime.date(2026, 10, 1)
    )
    fields = occurrence_fields(recurring_expense)
    recurring_expense_occurrence_record(recurring_expense=recurring_expense, **fields)

    with pytest.raises(ValidationError) as excinfo:
        recurring_expense_occurrence_record(
            recurring_expense=recurring_expense, **fields
        )

    assert excinfo.value.code == "occurrence_already_handled"
    assert Expense.objects.count() == 1


def test_an_occurrence_not_yet_due_is_refused():
    recurring_expense = RecurringExpenseFactory.create(
        next_due_on=datetime.date(2026, 12, 1)
    )

    with pytest.raises(ValidationError) as excinfo:
        recurring_expense_occurrence_record(
            recurring_expense=recurring_expense, **occurrence_fields(recurring_expense)
        )
    with pytest.raises(ValidationError):
        recurring_expense_occurrence_skip(
            recurring_expense=recurring_expense,
            due_on=recurring_expense.next_due_on,
            today=TODAY,
        )

    recurring_expense.refresh_from_db()
    assert excinfo.value.code == "occurrence_not_due"
    assert recurring_expense.next_due_on == datetime.date(2026, 12, 1)
    assert not Expense.objects.exists()


def test_an_ended_recurring_expense_records_nothing_more():
    recurring_expense = RecurringExpenseFactory.create(
        next_due_on=datetime.date(2026, 10, 1), ends_on=datetime.date(2026, 9, 30)
    )

    with pytest.raises(ValidationError) as excinfo:
        recurring_expense_occurrence_record(
            recurring_expense=recurring_expense, **occurrence_fields(recurring_expense)
        )

    assert excinfo.value.code == "recurring_expense_ended"
    assert not Expense.objects.exists()


def test_skipping_an_occurrence_moves_on_without_any_expense():
    recurring_expense = RecurringExpenseFactory.create(
        next_due_on=datetime.date(2026, 10, 1),
        frequency=RecurringExpense.Frequency.QUARTERLY,
    )

    recurring_expense_occurrence_skip(
        recurring_expense=recurring_expense,
        due_on=datetime.date(2026, 10, 1),
        today=TODAY,
    )

    recurring_expense.refresh_from_db()
    assert recurring_expense.next_due_on == datetime.date(2027, 1, 1)
    assert not Expense.objects.exists()


def test_occurrences_due_on_the_31st_come_back_to_the_31st_after_a_short_month():
    recurring_expense = RecurringExpenseFactory.create(
        next_due_on=datetime.date(2026, 8, 31)
    )

    for _index in range(2):
        recurring_expense.refresh_from_db()
        recurring_expense_occurrence_skip(
            recurring_expense=recurring_expense,
            due_on=recurring_expense.next_due_on,
            today=TODAY,
        )

    recurring_expense.refresh_from_db()
    assert recurring_expense.next_due_on == datetime.date(2026, 10, 31)


def test_recurring_expense_update_keeps_the_anchor_day_unless_the_date_moves():
    recurring_expense = RecurringExpenseFactory.create(
        next_due_on=datetime.date(2027, 2, 28), due_day=31
    )

    recurring_expense_update(
        recurring_expense=recurring_expense,
        category=recurring_expense.category,
        next_due_on=datetime.date(2027, 2, 28),
        **recurring_expense_fields(amount=Decimal("470.00")),
    )
    assert recurring_expense.due_day == 31

    recurring_expense_update(
        recurring_expense=recurring_expense,
        category=recurring_expense.category,
        next_due_on=datetime.date(2027, 3, 5),
        **recurring_expense_fields(),
    )
    assert recurring_expense.due_day == 5


def test_recording_with_an_archived_label_is_refused_until_it_is_reactivated():
    recurring_expense = RecurringExpenseFactory.create(
        next_due_on=datetime.date(2026, 10, 1)
    )
    expense_category_archive(category=recurring_expense.category)

    with pytest.raises(ValidationError) as excinfo:
        recurring_expense_occurrence_record(
            recurring_expense=recurring_expense, **occurrence_fields(recurring_expense)
        )

    recurring_expense.refresh_from_db()
    assert excinfo.value.code == "category_archived"
    assert recurring_expense.next_due_on == datetime.date(2026, 10, 1)


def test_recurring_expense_delete_is_refused_once_an_expense_came_from_it():
    used = RecurringExpenseFactory.create(next_due_on=datetime.date(2026, 10, 1))
    recurring_expense_occurrence_record(
        recurring_expense=used, **occurrence_fields(used)
    )
    unused = RecurringExpenseFactory.create(profession=used.profession)

    with pytest.raises(ValidationError) as excinfo:
        recurring_expense_delete(recurring_expense=used)
    recurring_expense_delete(recurring_expense=unused)

    assert excinfo.value.code == "recurring_expense_used"
    assert list(RecurringExpense.objects.all()) == [used]


def test_expense_category_delete_is_refused_when_a_recurring_expense_carries_it():
    recurring_expense = RecurringExpenseFactory.create()

    with pytest.raises(ValidationError) as excinfo:
        expense_category_delete(category=recurring_expense.category)

    assert excinfo.value.code == "category_used"


def test_recording_all_creates_one_planned_expense_per_occurrence_fallen_due():
    recurring_expense = RecurringExpenseFactory.create(
        next_due_on=datetime.date(2026, 9, 1), amount=Decimal("450.00")
    )

    expenses = recurring_expense_occurrences_record_all(
        recurring_expense=recurring_expense,
        due_on=datetime.date(2026, 9, 1),
        today=TODAY,
    )

    recurring_expense.refresh_from_db()
    assert [expense.paid_on for expense in expenses] == [
        datetime.date(2026, 9, 1),
        datetime.date(2026, 10, 1),
        datetime.date(2026, 11, 1),
    ]
    assert all(expense.amount == Decimal("450.00") for expense in expenses)
    assert all(expense.recurring_expense == recurring_expense for expense in expenses)
    # December is not due yet on 29 November: it stays for later.
    assert recurring_expense.next_due_on == datetime.date(2026, 12, 1)
    assert Expense.objects.count() == 3


def test_recording_all_stops_at_the_end_date():
    recurring_expense = RecurringExpenseFactory.create(
        next_due_on=datetime.date(2026, 8, 1), ends_on=datetime.date(2026, 9, 15)
    )

    expenses = recurring_expense_occurrences_record_all(
        recurring_expense=recurring_expense,
        due_on=datetime.date(2026, 8, 1),
        today=TODAY,
    )

    recurring_expense.refresh_from_db()
    assert len(expenses) == 2
    assert recurring_expense.is_active is False


def test_recording_all_from_a_stale_page_records_nothing():
    recurring_expense = RecurringExpenseFactory.create(
        next_due_on=datetime.date(2026, 10, 1)
    )

    with pytest.raises(ValidationError) as excinfo:
        recurring_expense_occurrences_record_all(
            recurring_expense=recurring_expense,
            due_on=datetime.date(2026, 9, 1),
            today=TODAY,
        )

    assert excinfo.value.code == "occurrence_already_handled"
    assert not Expense.objects.exists()


def test_recording_all_with_an_archived_label_records_nothing():
    recurring_expense = RecurringExpenseFactory.create(
        next_due_on=datetime.date(2026, 9, 1)
    )
    expense_category_archive(category=recurring_expense.category)

    with pytest.raises(ValidationError):
        recurring_expense_occurrences_record_all(
            recurring_expense=recurring_expense,
            due_on=datetime.date(2026, 9, 1),
            today=TODAY,
        )

    recurring_expense.refresh_from_db()
    assert recurring_expense.next_due_on == datetime.date(2026, 9, 1)
    assert not Expense.objects.exists()
