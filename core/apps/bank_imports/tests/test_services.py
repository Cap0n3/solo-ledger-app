import datetime
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from core.apps.accounting.models import Payment, PaymentMethod
from core.apps.accounting.selectors import expected_payment_list
from core.apps.accounting.services import payment_create, payment_delete, payment_update
from core.apps.accounts.tests.factories import LessonYearFactory, ProfessionFactory
from core.apps.bank_imports.models import BankStatement, BankTransaction
from core.apps.bank_imports.selectors import (
    BankTransactionStatus,
    bank_transaction_status,
)
from core.apps.bank_imports.services import (
    MatchLine,
    bank_statement_import,
    bank_transaction_mark_non_professional,
    bank_transaction_mark_professional,
    bank_transaction_record_one_off,
    payment_match_confirm,
    payment_match_link,
    payment_match_unlink,
)
from core.apps.students.models import ReferenceNameAlias
from core.apps.students.services import plan_assign
from core.apps.students.tests.factories import (
    PayerFactory,
    PlanFactory,
    StudentFactory,
)

from .factories import BankTransactionFactory
from .statements import SAMPLE_PATH, credit, debit, statement_bytes

pytestmark = pytest.mark.django_db

SEPTEMBER = datetime.date(2026, 9, 1)
OCTOBER = datetime.date(2026, 10, 1)
PRICE = Decimal("280.00")


def make_profession():
    profession = ProfessionFactory.create()
    LessonYearFactory.create(profession=profession)
    return profession


def make_student(profession, *, first_name="Alice", last_name="Testeur", price=PRICE):
    """A student on a monthly plan since September 2026."""
    student = StudentFactory.create(
        profession=profession, first_name=first_name, last_name=last_name
    )
    plan = PlanFactory.create(profession=profession, price=price)
    plan_assign(plan=plan, starts_on=SEPTEMBER, student=student)
    return student


def import_statement(profession, *rows, **options):
    return bank_statement_import(
        profession=profession,
        file_name="statement.csv",
        content=statement_bytes(*rows, **options),
    )


def settled_months(target):
    """Months of a student or payer with something allocated, oldest first."""
    months = []
    for expected_payment in expected_payment_list(student=target).order_by("month"):
        if expected_payment.allocations.exists():
            months.append(expected_payment.month)
    return months


# --- Import ---------------------------------------------------------------------


def test_evident_credit_creates_a_payment_for_the_oldest_unpaid_month():
    profession = make_profession()
    student = make_student(profession)

    result = import_statement(profession, credit("02.10.2026", "TESTEUR ALICE", "280"))

    payment = Payment.objects.get()
    assert result.matched_count == 1
    assert payment.student == student
    assert payment.amount == PRICE
    assert payment.received_on == datetime.date(2026, 10, 2)
    assert payment.method == PaymentMethod.BANK_TRANSFER
    assert settled_months(student) == [SEPTEMBER]
    bank_transaction = BankTransaction.objects.get()
    assert payment.bank_transaction == bank_transaction
    assert bank_transaction.is_auto_matched is True


def test_credits_are_handled_in_the_order_the_money_arrived():
    """The file lists the newest first; September must be settled first."""
    profession = make_profession()
    student = make_student(profession)

    import_statement(
        profession,
        credit("28.09.2026", "TESTEUR ALICE", "280"),
        credit("29.08.2026", "TESTEUR ALICE", "280"),
    )

    september, october = expected_payment_list(student=student).order_by("month")[:2]
    assert september.allocations.get().payment.received_on == datetime.date(2026, 8, 29)
    assert october.allocations.get().payment.received_on == datetime.date(2026, 9, 28)


def test_credit_of_two_instalments_settles_two_months():
    profession = make_profession()
    student = make_student(profession)

    result = import_statement(profession, credit("02.10.2026", "TESTEUR ALICE", "560"))

    assert result.matched_count == 1
    assert settled_months(student) == [SEPTEMBER, OCTOBER]


@pytest.mark.parametrize(
    "amount", ["140", "300"], ids=["partial", "above-one-instalment"]
)
def test_amount_off_the_instalment_waits_to_be_verified(amount):
    profession = make_profession()
    make_student(profession)

    result = import_statement(profession, credit("02.10.2026", "TESTEUR ALICE", amount))

    assert result.to_verify_count == 1
    assert result.matched_count == 0
    assert not Payment.objects.exists()


def test_credit_received_in_august_while_arrears_exist_waits_to_be_verified():
    """An arrear of the previous lesson year is never settled automatically."""
    profession = ProfessionFactory.create()
    LessonYearFactory.create(
        profession=profession,
        first_month=datetime.date(2025, 9, 1),
        last_month=datetime.date(2026, 7, 1),
    )
    LessonYearFactory.create(profession=profession)
    student = StudentFactory.create(
        profession=profession,
        first_name="Alice",
        last_name="Testeur",
        start_date=datetime.date(2026, 7, 1),
    )
    plan = PlanFactory.create(profession=profession, price=PRICE)
    plan_assign(plan=plan, starts_on=datetime.date(2026, 7, 1), student=student)

    result = import_statement(profession, credit("20.08.2026", "TESTEUR ALICE", "280"))

    assert result.to_verify_count == 1
    assert not Payment.objects.exists()


def test_name_shared_by_two_students_waits_to_be_verified():
    profession = make_profession()
    make_student(profession)
    make_student(profession)  # another « Alice Testeur »

    result = import_statement(profession, credit("02.10.2026", "TESTEUR ALICE", "280"))

    assert result.to_verify_count == 1
    assert not Payment.objects.exists()


def test_payer_with_one_student_on_a_plan_pays_for_that_student():
    profession = make_profession()
    payer = PayerFactory.create(profession=profession, name="Parent Fictif")
    student = make_student(profession, first_name="Enfant", last_name="Fictif")
    student.payer = payer
    student.save()

    result = import_statement(profession, credit("02.10.2026", "FICTIF PARENT", "280"))

    assert result.matched_count == 1
    assert Payment.objects.get().student == student


def test_payer_family_plan_is_paid_to_the_payer_even_in_several_transfers():
    profession = make_profession()
    payer = PayerFactory.create(profession=profession, name="Parent Fictif")
    plan = PlanFactory.create(profession=profession, price=Decimal("420.00"))
    plan_assign(plan=plan, starts_on=SEPTEMBER, payer=payer)

    result = import_statement(
        profession,
        credit("04.09.2026", "FICTIF PARENT", "210"),
        credit("02.09.2026", "FICTIF PARENT", "210"),
    )

    assert result.matched_count == 2
    september = expected_payment_list(payer=payer).get(month=SEPTEMBER)
    assert september.allocations.count() == 2
    assert all(payment.payer == payer for payment in Payment.objects.all())


def test_unrounded_bank_amount_gives_a_payment_rounded_to_5_centimes():
    profession = make_profession()
    student = make_student(profession)

    import_statement(profession, credit("02.10.2026", "TESTEUR ALICE", "279.99"))

    payment = Payment.objects.get()
    bank_transaction = BankTransaction.objects.get()
    assert payment.amount == PRICE
    assert bank_transaction.amount == Decimal("279.99")
    assert settled_months(student) == [SEPTEMBER]


def test_sample_file_sorts_student_payments_from_everything_else():
    profession = make_profession()
    alice = make_student(profession)
    make_student(profession, first_name="Bruno", last_name="Fictif")

    result = bank_statement_import(
        profession=profession,
        file_name="statement.csv",
        content=SAMPLE_PATH.read_bytes(),
    )

    assert result.ignored_debit_count == 3
    # Alice pays her 280 CHF: evident.
    assert result.matched_count == 1
    assert Payment.objects.get().student == alice
    # The subsidy carries no sign at all.
    non_professional = BankTransaction.objects.get(is_non_professional=True)
    assert non_professional.amount == Decimal("475.8")
    assert result.non_professional_count == 1
    # Bruno's 160 (not his instalment), an invoice reference without a known
    # sender, a keyword without a known sender, a known amount: to verify.
    assert result.to_verify_count == 4


def test_debits_are_counted_but_never_stored():
    profession = make_profession()

    result = import_statement(profession, debit("05.10.2026", "79.6"))

    assert result.ignored_debit_count == 1
    assert not BankTransaction.objects.exists()
    assert BankStatement.objects.get().ignored_debit_count == 1


# --- Duplicates -----------------------------------------------------------------


def test_importing_the_same_file_twice_adds_nothing():
    profession = make_profession()
    student = make_student(profession)
    rows = (
        credit("02.10.2026", "TESTEUR ALICE", "280"),
        credit("28.09.2026", "INCONNU FICTIF", "95", "COURS DE GUITARE"),
    )

    import_statement(profession, *rows)
    second = import_statement(profession, *rows)

    assert second.duplicate_count == 2
    assert second.matched_count == 0
    assert BankTransaction.objects.count() == 2
    assert Payment.objects.count() == 1
    assert settled_months(student) == [SEPTEMBER]


def test_overlapping_statements_only_add_the_new_credits():
    profession = make_profession()
    student = make_student(profession)
    september_credit = credit("02.09.2026", "TESTEUR ALICE", "280")

    import_statement(profession, september_credit)
    second = import_statement(
        profession, credit("02.10.2026", "TESTEUR ALICE", "280"), september_credit
    )

    assert second.duplicate_count == 1
    assert second.matched_count == 1
    assert settled_months(student) == [SEPTEMBER, OCTOBER]


def test_two_identical_credits_are_both_kept_then_never_doubled():
    profession = make_profession()
    twin = credit("02.10.2026", "INCONNU FICTIF", "95", "COURS DE GUITARE")

    first = import_statement(profession, twin, twin)
    second = import_statement(profession, twin, twin)
    third = import_statement(profession, twin, twin, twin)

    assert first.to_verify_count == 2
    assert second.duplicate_count == 2
    assert third.duplicate_count == 2
    assert third.to_verify_count == 1
    assert BankTransaction.objects.count() == 3


def test_same_credit_is_imported_separately_for_another_profession():
    profession = make_profession()
    other_profession = make_profession()
    row = credit("02.10.2026", "INCONNU FICTIF", "95", "COURS DE GUITARE")

    import_statement(profession, row)
    second = import_statement(other_profession, row)

    assert second.duplicate_count == 0
    assert BankTransaction.objects.filter(profession=other_profession).count() == 1


# --- Refused files ----------------------------------------------------------------


def test_unreadable_file_is_refused_as_a_whole():
    profession = make_profession()
    make_student(profession)

    with pytest.raises(ValidationError) as excinfo:
        import_statement(
            profession,
            credit("02.10.2026", "TESTEUR ALICE", "280"),
            credit("32.10.2026", "TESTEUR ALICE", "280"),
        )

    assert excinfo.value.code == "statement_unreadable"
    assert "10" in excinfo.value.messages[0]
    assert not BankStatement.objects.exists()
    assert not BankTransaction.objects.exists()
    assert not Payment.objects.exists()


def test_statement_in_another_currency_is_refused():
    profession = make_profession()

    with pytest.raises(ValidationError) as excinfo:
        import_statement(
            profession, credit("02.10.2026", "TESTEUR ALICE", "280"), currency="EUR"
        )

    assert excinfo.value.code == "statement_currency"
    assert not BankStatement.objects.exists()


# --- Data separation -----------------------------------------------------------------


def test_student_of_another_profession_is_never_recognised():
    profession = make_profession()
    foreign_student = make_student(make_profession())

    result = import_statement(profession, credit("02.10.2026", "TESTEUR ALICE", "280"))

    assert result.matched_count == 0
    assert not Payment.objects.filter(student=foreign_student).exists()
    assert not Payment.objects.exists()


# --- Hand-entered payments ------------------------------------------------------


def manual_payment(student, *, received_on, method=PaymentMethod.BANK_TRANSFER):
    return payment_create(
        profession=student.profession,
        received_on=received_on,
        amount=PRICE,
        method=method,
        notes="",
        allocations=[],
        student=student,
    )


def test_credit_matching_a_hand_entered_payment_is_not_counted_twice():
    profession = make_profession()
    student = make_student(profession)
    existing = manual_payment(student, received_on=datetime.date(2026, 9, 30))

    result = import_statement(profession, credit("02.10.2026", "TESTEUR ALICE", "280"))

    assert result.to_verify_count == 1
    assert list(Payment.objects.all()) == [existing]


def test_linking_the_hand_entered_payment_creates_nothing():
    profession = make_profession()
    student = make_student(profession)
    existing = manual_payment(student, received_on=datetime.date(2026, 9, 30))
    import_statement(profession, credit("02.10.2026", "TESTEUR ALICE", "280"))
    bank_transaction = BankTransaction.objects.get()

    payment_match_link(bank_transaction=bank_transaction, payment=existing)

    existing.refresh_from_db()
    assert Payment.objects.count() == 1
    assert existing.bank_transaction == bank_transaction
    assert existing.received_on == datetime.date(2026, 10, 2)
    status = bank_transaction_status(bank_transaction=bank_transaction)
    assert status == BankTransactionStatus.MATCHED


def test_cash_payment_of_the_same_amount_is_not_taken_for_the_transfer():
    profession = make_profession()
    student = make_student(profession)
    manual_payment(
        student, received_on=datetime.date(2026, 10, 1), method=PaymentMethod.CASH
    )

    result = import_statement(profession, credit("02.10.2026", "TESTEUR ALICE", "280"))

    assert result.matched_count == 1
    assert Payment.objects.count() == 2


def test_linking_a_payment_of_another_amount_is_refused():
    student = make_student(make_profession())
    existing = manual_payment(student, received_on=datetime.date(2026, 10, 1))
    bank_transaction = BankTransactionFactory.create(
        profession=student.profession, amount=Decimal("300.00")
    )

    with pytest.raises(ValidationError) as excinfo:
        payment_match_link(bank_transaction=bank_transaction, payment=existing)

    assert excinfo.value.code == "payment_amount_mismatch"


# --- Verification by the user ---------------------------------------------------


def test_confirming_a_partial_amount_leaves_the_month_partially_paid():
    profession = make_profession()
    student = make_student(profession)
    import_statement(profession, credit("02.10.2026", "TESTEUR ALICE", "140"))
    bank_transaction = BankTransaction.objects.get()

    payments = payment_match_confirm(
        bank_transaction=bank_transaction,
        lines=[MatchLine(student=student, amount=Decimal("140.00"))],
    )

    september = expected_payment_list(student=student).get(month=SEPTEMBER)
    assert september.allocations.get().amount == Decimal("140.00")
    assert payments[0].bank_transaction == bank_transaction
    bank_transaction.refresh_from_db()
    assert bank_transaction.is_auto_matched is False


def test_transfer_for_two_students_is_split_into_two_payments():
    profession = make_profession()
    first = make_student(profession, first_name="Enfant", last_name="Un")
    second = make_student(profession, first_name="Enfant", last_name="Deux")
    bank_transaction = BankTransactionFactory.create(
        profession=profession, amount=Decimal("560.00"), sender_text="PARENT FICTIF"
    )

    payments = payment_match_confirm(
        bank_transaction=bank_transaction,
        lines=[
            MatchLine(student=first, amount=PRICE),
            MatchLine(student=second, amount=PRICE),
        ],
    )

    assert [payment.student for payment in payments] == [first, second]
    assert settled_months(first) == [SEPTEMBER]
    assert settled_months(second) == [SEPTEMBER]


def test_split_must_add_up_to_the_transaction():
    profession = make_profession()
    student = make_student(profession)
    bank_transaction = BankTransactionFactory.create(
        profession=profession, amount=Decimal("560.00")
    )

    with pytest.raises(ValidationError) as excinfo:
        payment_match_confirm(
            bank_transaction=bank_transaction,
            lines=[MatchLine(student=student, amount=PRICE)],
        )

    assert excinfo.value.code == "match_total_mismatch"
    assert not Payment.objects.exists()


def test_transaction_is_matched_only_once():
    profession = make_profession()
    student = make_student(profession)
    bank_transaction = BankTransactionFactory.create(profession=profession)
    lines = [MatchLine(student=student, amount=PRICE)]
    payment_match_confirm(bank_transaction=bank_transaction, lines=lines)

    with pytest.raises(ValidationError) as excinfo:
        payment_match_confirm(bank_transaction=bank_transaction, lines=lines)

    assert excinfo.value.code == "transaction_matched"
    assert Payment.objects.count() == 1


def test_remembered_sender_name_is_recognised_at_the_next_import():
    profession = make_profession()
    student = make_student(profession)
    import_statement(profession, credit("02.09.2026", "AUTRE PARENT", "280"))
    bank_transaction = BankTransaction.objects.get()

    payment_match_confirm(
        bank_transaction=bank_transaction,
        lines=[MatchLine(student=student, amount=PRICE)],
        alias_name="AUTRE PARENT",
    )
    result = import_statement(profession, credit("02.10.2026", "PARENT AUTRE", "280"))

    assert ReferenceNameAlias.objects.get().student == student
    assert result.matched_count == 1
    assert settled_months(student) == [SEPTEMBER, OCTOBER]


def test_remembered_name_goes_to_the_payer_of_the_student():
    profession = make_profession()
    payer = PayerFactory.create(profession=profession, name="Parent Fictif")
    student = make_student(profession, first_name="Enfant", last_name="Fictif")
    student.payer = payer
    student.save()
    bank_transaction = BankTransactionFactory.create(
        profession=profession, sender_text="AUTRE PARENT"
    )

    payment_match_confirm(
        bank_transaction=bank_transaction,
        lines=[MatchLine(student=student, amount=PRICE)],
        alias_name="AUTRE PARENT",
    )

    alias = ReferenceNameAlias.objects.get()
    assert alias.payer == payer
    assert alias.student is None


def test_name_already_known_is_not_remembered_twice():
    profession = make_profession()
    student = make_student(profession)
    bank_transaction = BankTransactionFactory.create(profession=profession)

    payment_match_confirm(
        bank_transaction=bank_transaction,
        lines=[MatchLine(student=student, amount=PRICE)],
        alias_name="TESTEUR ALICE",
    )

    assert not ReferenceNameAlias.objects.exists()


def test_credit_recorded_as_one_off_income_is_never_allocated():
    profession = make_profession()
    student = make_student(profession)
    bank_transaction = BankTransactionFactory.create(
        profession=profession, amount=Decimal("50.00")
    )

    payment = bank_transaction_record_one_off(
        bank_transaction=bank_transaction, label="[TEST] Bon cadeau", student=None
    )

    assert payment.is_one_off
    assert payment.amount == Decimal("50.00")
    assert payment.bank_transaction == bank_transaction
    assert settled_months(student) == []


def test_non_professional_flag_goes_both_ways_but_never_on_a_matched_transaction():
    profession = make_profession()
    student = make_student(profession)
    bank_transaction = BankTransactionFactory.create(profession=profession)

    bank_transaction_mark_non_professional(bank_transaction=bank_transaction)
    bank_transaction.refresh_from_db()
    flagged = bank_transaction_status(bank_transaction=bank_transaction)
    bank_transaction_mark_professional(bank_transaction=bank_transaction)
    restored = bank_transaction_status(bank_transaction=bank_transaction)
    payment_match_confirm(
        bank_transaction=bank_transaction,
        lines=[MatchLine(student=student, amount=PRICE)],
    )

    assert flagged == BankTransactionStatus.NON_PROFESSIONAL
    assert restored == BankTransactionStatus.TO_VERIFY
    with pytest.raises(ValidationError):
        bank_transaction_mark_non_professional(bank_transaction=bank_transaction)


# --- Payments that come from the bank -------------------------------------------


def test_deleting_an_imported_payment_sends_the_transaction_back_to_verify():
    profession = make_profession()
    student = make_student(profession)
    import_statement(profession, credit("02.10.2026", "TESTEUR ALICE", "280"))
    bank_transaction = BankTransaction.objects.get()

    payment_delete(payment=Payment.objects.get())

    status = bank_transaction_status(bank_transaction=bank_transaction)
    assert status == BankTransactionStatus.TO_VERIFY
    assert settled_months(student) == []
    assert BankTransaction.objects.filter(pk=bank_transaction.pk).exists()


def test_detaching_a_payment_keeps_it_and_frees_the_transaction():
    profession = make_profession()
    make_student(profession)
    import_statement(profession, credit("02.10.2026", "TESTEUR ALICE", "280"))
    bank_transaction = BankTransaction.objects.get()

    payment = payment_match_unlink(payment=Payment.objects.get())

    bank_transaction.refresh_from_db()
    assert payment.bank_transaction is None
    assert bank_transaction.is_auto_matched is False
    status = bank_transaction_status(bank_transaction=bank_transaction)
    assert status == BankTransactionStatus.TO_VERIFY


def test_imported_payment_keeps_the_day_and_the_amount_of_the_bank():
    profession = make_profession()
    student = make_student(profession)
    other = make_student(profession, first_name="Bruno", last_name="Fictif")
    import_statement(profession, credit("02.10.2026", "TESTEUR ALICE", "280"))
    payment = Payment.objects.get()

    with pytest.raises(ValidationError) as excinfo:
        payment_update(
            payment=payment,
            student=student,
            received_on=payment.received_on,
            amount=Decimal("300.00"),
            method=PaymentMethod.BANK_TRANSFER,
            notes="",
            allocations=[],
        )
    # The student, wrongly guessed, can still be corrected.
    payment_update(
        payment=payment,
        student=other,
        received_on=payment.received_on,
        amount=payment.amount,
        method=PaymentMethod.BANK_TRANSFER,
        notes="",
        allocations=[],
    )

    payment.refresh_from_db()
    assert excinfo.value.code == "bank_payment_locked"
    assert payment.student == other
    assert payment.amount == PRICE
