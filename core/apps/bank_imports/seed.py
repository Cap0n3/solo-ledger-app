"""A fake bank statement for development: every status of the bank import.

The statement is built in memory in the layout of the real export and goes
through the import service, so seeded data obeys the business rules. Senders
are the seeded students, whose names carry « [TEST] »; nothing here is real.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from django.core.management.base import OutputWrapper
from django.utils import timezone

from core.apps.accounting.selectors import payment_allocation_propose
from core.apps.accounts.models import Profession
from core.apps.students.models import Student
from core.apps.students.selectors import student_current_plan, student_list
from core.utils.months import month_start

from .matching import text_normalize
from .selectors import bank_statement_list
from .services import bank_statement_import

FILE_NAME = "TEST_export_mouvements.csv"
DATE_FORMAT = "%d.%m.%Y"
PARTIAL_AMOUNT = Decimal("100.00")


@dataclass(frozen=True)
class SeedCredit:
    days_ago: int
    sender: str
    amount: Decimal
    communication: str


def _credit_row(*, credit: SeedCredit, today: date) -> str:
    day = today - timedelta(days=credit.days_ago)
    text = f"CRÉDIT DONNEUR D'ORDRE: {credit.sender} RUE DU TEST 1 1200 TESTVILLE"
    if credit.communication:
        text += f" COMMUNICATIONS: {credit.communication}"
    return (
        f"{day:{DATE_FORMAT}},Enregistrement comptable,{text},"
        f"{credit.amount},,,Autres recettes"
    )


def _debit_row(*, days_ago: int, amount: Decimal, today: date) -> str:
    day = today - timedelta(days=days_ago)
    text = "DÉBIT CH0000000000000000001 TEST COMMERCE FICTIF TESTVILLE"
    return f"{day:{DATE_FORMAT}},Enregistrement comptable,{text},,-{amount},,Dépenses"


def _statement_content(*, rows: list[str], today: date) -> bytes:
    start = today - timedelta(days=30)
    lines = [
        f"Date de début:,{start:{DATE_FORMAT}},,,,,",
        f"Date de fin:,{today:{DATE_FORMAT}},,,,,",
        "Catégorie:,Tous,,,,,",
        "Compte:,CH0000000000000000000,,,,,",
        "Monnaie:,CHF,,,,,",
        ",,,,,,",
        "Date,Type de transaction,Texte de notification,Crédit en CHF,"
        "Débit en CHF,Label,Catégorie",
        ",,,,,,",
        *rows,
        ",,,,,,",
        "Disclaimer:,,,,,,",
        "Relevé fictif généré pour les tests.,,,,,,",
    ]
    return ("\n".join(lines) + "\n").encode()


def _students_paying_for_themselves(*, profession: Profession) -> list[Student]:
    students: list[Student] = []
    for student in student_list(profession=profession):
        if student.payer is None:
            students.append(student)
    return students


def _student_with_an_evident_payment(
    *, students: list[Student], today: date
) -> tuple[Student, Decimal] | None:
    """A student whose monthly price, received today, settles a month exactly."""
    month = month_start(today)
    for student in students:
        plan = student_current_plan(student=student, month=month)
        if plan is None or not plan.is_monthly:
            continue
        proposal = payment_allocation_propose(
            amount=plan.price, received_on=today, student=student
        )
        has_nothing_to_check = not proposal.warnings and proposal.unallocated == 0
        is_evident = bool(proposal.shares) and has_nothing_to_check
        if is_evident:
            return student, plan.price
    return None


def seed_profession_bank_statement(
    *, profession: Profession, stdout: OutputWrapper
) -> None:
    """Import one fake statement: a payment matched automatically, credits to
    verify, a non-professional credit and ignored debits.

    Idempotent: a profession that already has a statement is left untouched.
    """
    if bank_statement_list(profession=profession).exists():
        stdout.write(f"Bank statement of '{profession.name}' already seeded")
        return
    today = timezone.localdate()
    students = _students_paying_for_themselves(profession=profession)
    credits: list[SeedCredit] = []
    evident = _student_with_an_evident_payment(students=students, today=today)
    evident_student: Student | None = None
    if evident is not None:
        evident_student, price = evident
        credits.append(
            SeedCredit(
                days_ago=0,
                sender=text_normalize(evident_student.reference_name),
                amount=price,
                communication="",
            )
        )
    for student in students:
        if student != evident_student:
            # An amount below a monthly price: proposed, never matched alone.
            credits.append(
                SeedCredit(
                    days_ago=4,
                    sender=text_normalize(student.reference_name),
                    amount=PARTIAL_AMOUNT,
                    communication="",
                )
            )
            break
    credits.append(
        SeedCredit(
            days_ago=6,
            sender="TEST EXPEDITEUR INCONNU",
            amount=Decimal("95.00"),
            communication="TEST COURS",
        )
    )
    credits.append(
        SeedCredit(
            days_ago=9,
            sender="TEST ADMINISTRATION FICTIVE",
            amount=Decimal("475.80"),
            communication="TEST SUBSIDE FICTIF",
        )
    )
    rows: list[str] = []
    for credit in credits:
        rows.append(_credit_row(credit=credit, today=today))
    rows.append(_debit_row(days_ago=2, amount=Decimal("79.60"), today=today))
    rows.append(_debit_row(days_ago=7, amount=Decimal("34.80"), today=today))
    result = bank_statement_import(
        profession=profession,
        file_name=FILE_NAME,
        content=_statement_content(rows=rows, today=today),
    )
    stdout.write(
        f"Seeded '{profession.name}': bank statement with "
        f"{result.matched_count} matched, {result.to_verify_count} to verify, "
        f"{result.non_professional_count} non-professional"
    )
