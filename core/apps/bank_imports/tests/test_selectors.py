import datetime
from decimal import Decimal

import pytest

from core.apps.accounting.models import PaymentMethod
from core.apps.accounting.services import payment_create
from core.apps.accounts.tests.factories import LessonYearFactory, ProfessionFactory
from core.apps.bank_imports.selectors import (
    BankTransactionStatus,
    bank_statement_list,
    bank_transaction_analysis,
    bank_transaction_list,
    bank_transaction_status_counts,
    bank_transaction_to_verify_count,
)
from core.apps.students.services import plan_assign
from core.apps.students.tests.factories import (
    PayerFactory,
    PlanFactory,
    StudentFactory,
)

from .factories import BankStatementFactory, BankTransactionFactory

pytestmark = pytest.mark.django_db

SEPTEMBER = datetime.date(2026, 9, 1)
PRICE = Decimal("280.00")


def make_student(profession, *, first_name="Alice", last_name="Testeur"):
    if not profession.lessonyear_set.exists():
        LessonYearFactory.create(profession=profession)
    student = StudentFactory.create(
        profession=profession, first_name=first_name, last_name=last_name
    )
    plan = PlanFactory.create(profession=profession, price=PRICE)
    plan_assign(plan=plan, starts_on=SEPTEMBER, student=student)
    return student


def test_transactions_are_listed_by_their_derived_status():
    profession = ProfessionFactory.create()
    student = make_student(profession)
    to_verify = BankTransactionFactory.create(profession=profession)
    matched = BankTransactionFactory.create(profession=profession)
    non_professional = BankTransactionFactory.create(
        profession=profession, is_non_professional=True
    )
    payment_create(
        profession=profession,
        received_on=matched.booked_on,
        amount=PRICE,
        method=PaymentMethod.BANK_TRANSFER,
        notes="",
        allocations=[],
        student=student,
        bank_transaction=matched,
    )

    def listed(status):
        return list(bank_transaction_list(profession=profession, status=status))

    counts = bank_transaction_status_counts(profession=profession)
    assert listed(BankTransactionStatus.TO_VERIFY) == [to_verify]
    assert listed(BankTransactionStatus.MATCHED) == [matched]
    assert listed(BankTransactionStatus.NON_PROFESSIONAL) == [non_professional]
    assert (counts.to_verify, counts.matched, counts.non_professional) == (1, 1, 1)
    assert bank_transaction_to_verify_count(profession=profession) == 1


def test_bank_selectors_never_return_another_professions_data():
    profession = ProfessionFactory.create()
    own_statement = BankStatementFactory.create(profession=profession)
    own = BankTransactionFactory.create(profession=profession, statement=own_statement)
    BankTransactionFactory.create()
    BankTransactionFactory.create(is_non_professional=True)

    assert list(bank_statement_list(profession=profession)) == [own_statement]
    listed = bank_transaction_list(
        profession=profession, status=BankTransactionStatus.TO_VERIFY
    )
    assert list(listed) == [own]
    non_professional = bank_transaction_list(
        profession=profession, status=BankTransactionStatus.NON_PROFESSIONAL
    )
    assert list(non_professional) == []
    assert bank_transaction_to_verify_count(profession=profession) == 1


def test_analysis_reads_the_four_signs_of_a_student_payment():
    profession = ProfessionFactory.create()
    student = make_student(profession)
    bank_transaction = BankTransactionFactory.create(
        profession=profession,
        sender_text="TESTEUR ALICE RUE DU TEST 1",
        communication="MGR-00736 COURS DE GUITARE",
    )
    unknown = BankTransactionFactory.create(
        profession=profession,
        amount=Decimal("475.80"),
        sender_text="ADMINISTRATION FICTIVE",
        communication="000000-10/2026 SUBSIDE FICTIF",
    )

    analysis = bank_transaction_analysis(bank_transaction=bank_transaction)
    nothing = bank_transaction_analysis(bank_transaction=unknown)

    assert analysis.name_targets == [student]
    assert analysis.is_amount_known is True
    assert analysis.keyword == "cours"
    assert analysis.has_invoice_reference is True
    assert analysis.is_evident is True
    assert nothing.has_any_sign is False
    assert nothing.is_evident is False


def test_analysis_never_recognises_a_student_of_another_profession():
    profession = ProfessionFactory.create()
    make_student(ProfessionFactory.create())
    bank_transaction = BankTransactionFactory.create(
        profession=profession, sender_text="TESTEUR ALICE"
    )

    analysis = bank_transaction_analysis(bank_transaction=bank_transaction)

    assert analysis.name_targets == []
    # The amount is no sign either: the plan at 280 CHF belongs to the other one.
    assert analysis.is_amount_known is False


def test_sender_name_wins_over_a_name_in_the_communication():
    profession = ProfessionFactory.create()
    alice = make_student(profession)
    make_student(profession, first_name="Bruno", last_name="Fictif")
    bank_transaction = BankTransactionFactory.create(
        profession=profession,
        sender_text="TESTEUR ALICE",
        communication="POUR FICTIF BRUNO",
    )
    only_in_communication = BankTransactionFactory.create(
        profession=profession,
        sender_text="EMPLOYEUR FICTIF SA",
        communication="COURS TESTEUR ALICE",
    )

    by_sender = bank_transaction_analysis(bank_transaction=bank_transaction)
    by_communication = bank_transaction_analysis(bank_transaction=only_in_communication)

    assert by_sender.name_targets == [alice]
    assert by_communication.name_targets == [alice]


def test_payer_with_a_family_plan_and_a_student_plan_gives_two_possible_targets():
    profession = ProfessionFactory.create()
    LessonYearFactory.create(profession=profession)
    payer = PayerFactory.create(profession=profession, name="Parent Fictif")
    family_plan = PlanFactory.create(profession=profession, price=Decimal("420.00"))
    plan_assign(plan=family_plan, starts_on=SEPTEMBER, payer=payer)
    student = make_student(profession, first_name="Enfant", last_name="Fictif")
    student.payer = payer
    student.save()
    bank_transaction = BankTransactionFactory.create(
        profession=profession, sender_text="FICTIF PARENT", amount=Decimal("420.00")
    )

    analysis = bank_transaction_analysis(bank_transaction=bank_transaction)

    assert analysis.name_targets == [payer, student]
    assert analysis.single_target is None
    assert analysis.is_evident is False
