import datetime
from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.apps.accounting.models import Payment, PaymentMethod
from core.apps.accounting.services import payment_create
from core.apps.accounts.tests.factories import LessonYearFactory, ProfessionFactory
from core.apps.bank_imports.models import BankStatement, BankTransaction
from core.apps.students.models import ReferenceNameAlias
from core.apps.students.services import plan_assign
from core.apps.students.tests.factories import PlanFactory, StudentFactory

from .factories import BankTransactionFactory
from .statements import credit, debit, statement_bytes

pytestmark = pytest.mark.django_db

URL_NAMES = (
    "bank_imports:bank_statement_list",
    "bank_imports:bank_transaction_list",
)
PRICE = Decimal("280.00")


def make_student(profession=None, *, first_name="Alice", last_name="Testeur"):
    if profession is None:
        profession = ProfessionFactory.create()
    if not profession.lessonyear_set.exists():
        LessonYearFactory.create(profession=profession)
    student = StudentFactory.create(
        profession=profession, first_name=first_name, last_name=last_name
    )
    plan = PlanFactory.create(profession=profession, price=PRICE)
    plan_assign(plan=plan, starts_on=datetime.date(2026, 9, 1), student=student)
    return student


def upload(client, *rows):
    statement = SimpleUploadedFile(
        "statement.csv", statement_bytes(*rows), content_type="text/csv"
    )
    return client.post(
        reverse("bank_imports:bank_statement_list"), {"statement": statement}
    )


def verify_url(bank_transaction):
    return reverse("bank_imports:bank_transaction_verify", args=[bank_transaction.pk])


def match_data(target_value, amount, **extra):
    data = {
        "action": "match",
        "target_0": target_value,
        "amount_0": amount,
        "target_1": "",
        "amount_1": "",
        "target_2": "",
        "amount_2": "",
        "alias_name": "",
    }
    data.update(extra)
    return data


@pytest.mark.parametrize("url_name", URL_NAMES)
def test_pages_redirect_anonymous_user_to_login(client, url_name):
    response = client.get(reverse(url_name))

    assert response.status_code == 302
    assert response.url.startswith(reverse("accounts:login"))


@pytest.mark.parametrize("url_name", URL_NAMES)
def test_pages_render_with_the_users_own_profession(client, url_name):
    profession = ProfessionFactory.create(name="Cours de guitare")
    client.force_login(profession.user)

    response = client.get(reverse(url_name))

    assert response.status_code == 200
    assert response.context["nav_section"] == "bank_imports"


def test_upload_imports_the_statement_and_sums_it_up(client):
    student = make_student()
    client.force_login(student.profession.user)

    response = upload(
        client,
        credit("02.10.2026", "TESTEUR ALICE", "280"),
        debit("01.10.2026", "79.6"),
        credit("28.09.2026", "INCONNU FICTIF", "95", "COURS DE GUITARE"),
    )

    assert response.status_code == 302
    expected_url = reverse("bank_imports:bank_transaction_list") + "?status=to_verify"
    assert response.url == expected_url
    page = client.get(response.url)
    content = page.content.decode()
    assert "1 paiement attribué automatiquement" in content
    assert "1 transaction à vérifier" in content
    assert "1 débit ignoré" in content
    assert BankStatement.objects.get().profession == student.profession
    assert Payment.objects.get().student == student
    # The sidebar says how many transactions wait.
    assert page.context["bank_transactions_to_verify_count"] == 1


def test_upload_of_an_unreadable_file_shows_the_line_and_saves_nothing(client):
    profession = ProfessionFactory.create()
    client.force_login(profession.user)

    response = upload(client, credit("32.10.2026", "TESTEUR ALICE", "280"))

    assert response.status_code == 200
    errors = response.context["form"].non_field_errors()
    assert errors
    assert "Ligne 9" in errors[0]
    assert not BankStatement.objects.exists()


def test_transaction_list_shows_one_status_and_only_the_professions_transactions(
    client,
):
    profession = ProfessionFactory.create()
    BankTransactionFactory.create(
        profession=profession, sender_text="EXPEDITEUR A VERIFIER"
    )
    BankTransactionFactory.create(
        profession=profession,
        sender_text="EXPEDITEUR ECARTE",
        is_non_professional=True,
    )
    BankTransactionFactory.create(sender_text="EXPEDITEUR ETRANGER")
    client.force_login(profession.user)
    url = reverse("bank_imports:bank_transaction_list")

    to_verify = client.get(url).content.decode()
    non_professional = client.get(url, {"status": "non_professional"}).content.decode()

    assert "EXPEDITEUR A VERIFIER" in to_verify
    assert "EXPEDITEUR ECARTE" not in to_verify
    assert "EXPEDITEUR ECARTE" in non_professional
    assert "EXPEDITEUR ETRANGER" not in to_verify
    assert "EXPEDITEUR ETRANGER" not in non_professional


def test_verify_page_proposes_the_recognised_student_and_the_months(client):
    student = make_student()
    bank_transaction = BankTransactionFactory.create(
        profession=student.profession, amount=Decimal("140.00")
    )
    client.force_login(student.profession.user)

    response = client.get(verify_url(bank_transaction))

    analysis = response.context["analysis"]
    initial = response.context["match_form"].initial
    assert analysis.name_targets == [student]
    assert initial["target_0"] == f"student:{student.pk}"
    assert initial["amount_0"] == Decimal("140.00")
    assert "paiement partiel" in response.content.decode()


def test_confirming_a_transaction_creates_the_payment_and_remembers_the_name(client):
    student = make_student()
    bank_transaction = BankTransactionFactory.create(
        profession=student.profession, sender_text="AUTRE PARENT RUE DU TEST 2"
    )
    client.force_login(student.profession.user)

    response = client.post(
        verify_url(bank_transaction),
        match_data(
            f"student:{student.pk}",
            "280.00",
            remember_name="on",
            alias_name="AUTRE PARENT",
        ),
    )

    assert response.status_code == 302
    payment = Payment.objects.get()
    assert payment.student == student
    assert payment.bank_transaction == bank_transaction
    assert ReferenceNameAlias.objects.get().name == "AUTRE PARENT"


def test_split_whose_total_differs_is_refused_on_the_form(client):
    student = make_student()
    bank_transaction = BankTransactionFactory.create(
        profession=student.profession, amount=Decimal("560.00")
    )
    client.force_login(student.profession.user)

    response = client.post(
        verify_url(bank_transaction), match_data(f"student:{student.pk}", "280.00")
    )

    assert response.status_code == 200
    assert response.context["match_form"].non_field_errors()
    assert not Payment.objects.exists()


def test_student_of_another_profession_is_a_field_error(client):
    profession = ProfessionFactory.create()
    foreign_student = make_student()
    bank_transaction = BankTransactionFactory.create(profession=profession)
    client.force_login(profession.user)

    response = client.post(
        verify_url(bank_transaction),
        match_data(f"student:{foreign_student.pk}", "280.00"),
    )

    assert response.status_code == 200
    assert "target_0" in response.context["match_form"].errors
    assert not Payment.objects.exists()


def test_one_off_income_is_recorded_from_a_transaction(client):
    profession = ProfessionFactory.create()
    bank_transaction = BankTransactionFactory.create(
        profession=profession, amount=Decimal("50.00")
    )
    client.force_login(profession.user)

    response = client.post(
        verify_url(bank_transaction),
        {
            "action": "one_off",
            "one_off-label": "[TEST] Bon cadeau",
            "one_off-student": "",
        },
    )

    assert response.status_code == 302
    payment = Payment.objects.get()
    assert payment.is_one_off
    assert payment.label == "[TEST] Bon cadeau"
    assert payment.bank_transaction == bank_transaction


def test_linking_an_existing_payment_creates_nothing(client):
    student = make_student()
    existing = payment_create(
        profession=student.profession,
        received_on=datetime.date(2026, 10, 1),
        amount=PRICE,
        method=PaymentMethod.BANK_TRANSFER,
        notes="",
        allocations=[],
        student=student,
    )
    bank_transaction = BankTransactionFactory.create(profession=student.profession)
    client.force_login(student.profession.user)

    page = client.get(verify_url(bank_transaction))
    response = client.post(
        reverse(
            "bank_imports:payment_match_link",
            args=[bank_transaction.pk, existing.pk],
        )
    )

    assert page.context["analysis"].payment_candidates == [existing]
    assert response.status_code == 302
    existing.refresh_from_db()
    assert existing.bank_transaction == bank_transaction
    assert Payment.objects.count() == 1


def test_non_professional_flag_is_set_then_removed(client):
    profession = ProfessionFactory.create()
    bank_transaction = BankTransactionFactory.create(profession=profession)
    client.force_login(profession.user)
    args = [bank_transaction.pk]

    client.post(
        reverse("bank_imports:bank_transaction_mark_non_professional", args=args)
    )
    bank_transaction.refresh_from_db()
    was_flagged = bank_transaction.is_non_professional
    response = client.post(
        reverse("bank_imports:bank_transaction_mark_professional", args=args)
    )

    bank_transaction.refresh_from_db()
    assert was_flagged is True
    assert bank_transaction.is_non_professional is False
    assert response.url == verify_url(bank_transaction)


def test_detaching_a_payment_sends_the_transaction_back_to_verify(client):
    student = make_student()
    client.force_login(student.profession.user)
    upload(client, credit("02.10.2026", "TESTEUR ALICE", "280"))
    payment = Payment.objects.get()

    response = client.post(
        reverse("bank_imports:payment_match_unlink", args=[payment.pk])
    )

    payment.refresh_from_db()
    assert response.status_code == 302
    assert payment.bank_transaction is None
    page = client.get(reverse("bank_imports:bank_transaction_list"))
    assert list(page.context["transactions"]) == [BankTransaction.objects.get()]


def test_matched_transaction_cannot_be_verified_again(client):
    student = make_student()
    client.force_login(student.profession.user)
    upload(client, credit("02.10.2026", "TESTEUR ALICE", "280"))
    bank_transaction = BankTransaction.objects.get()

    response = client.get(verify_url(bank_transaction))

    assert response.status_code == 302
    assert "status=matched" in response.url


def test_bank_pages_return_404_for_another_profession(client):
    student = make_student()
    bank_transaction = BankTransactionFactory.create(profession=student.profession)
    payment = payment_create(
        profession=student.profession,
        received_on=datetime.date(2026, 10, 1),
        amount=PRICE,
        method=PaymentMethod.BANK_TRANSFER,
        notes="",
        allocations=[],
        student=student,
        bank_transaction=bank_transaction,
    )
    other = BankTransactionFactory.create(profession=student.profession)
    client.force_login(ProfessionFactory.create().user)

    assert client.get(verify_url(other)).status_code == 404
    post_urls = [
        verify_url(other),
        reverse("bank_imports:payment_match_link", args=[other.pk, payment.pk]),
        reverse("bank_imports:bank_transaction_mark_non_professional", args=[other.pk]),
        reverse("bank_imports:bank_transaction_mark_professional", args=[other.pk]),
        reverse("bank_imports:payment_match_unlink", args=[payment.pk]),
    ]
    for url in post_urls:
        assert client.post(url, {"action": "match"}).status_code == 404, url
    payment.refresh_from_db()
    other.refresh_from_db()
    assert payment.bank_transaction == bank_transaction
    assert other.is_non_professional is False
