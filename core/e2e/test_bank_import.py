import re

from playwright.sync_api import Page, expect

from core.apps.bank_imports.tests.factories import BankTransactionFactory
from core.apps.bank_imports.tests.statements import credit, debit, statement_bytes
from core.apps.students.tests.factories import StudentFactory

from .conftest import student_with_monthly_plan


def upload_statement(page: Page, *rows: str) -> None:
    """Send a fake statement through the import form."""
    page.get_by_label("Fichier du relevé (CSV)").set_input_files(
        {
            "name": "statement.csv",
            "mimeType": "text/csv",
            "buffer": statement_bytes(*rows),
        }
    )
    page.get_by_role("button", name="Importer le relevé").click()


def test_statement_is_imported_then_a_transaction_is_verified_by_hand(
    signed_in, profession
):
    student = student_with_monthly_plan(profession=profession)
    student.first_name = "Alice"
    student.last_name = "Testeur"
    student.save()
    page = signed_in.open("/bank-imports/")

    upload_statement(
        page,
        credit("05.10.2026", "AUTRE PARENT", "280"),
        credit("02.10.2026", "TESTEUR ALICE", "280"),
        debit("01.10.2026", "79.6"),
        credit("28.09.2026", "ADMINISTRATION FICTIVE", "475.8", "SUBSIDE FICTIF"),
    )

    # The summary says what happened to every line of the file.
    summary = page.locator(".alert-success")
    expect(summary).to_contain_text("1 paiement attribué automatiquement")
    expect(summary).to_contain_text("1 transaction à vérifier")
    expect(summary).to_contain_text("1 crédit non professionnel")
    expect(summary).to_contain_text("1 débit ignoré")
    sidebar_link = page.get_by_role("link", name=re.compile("Import bancaire"))
    expect(sidebar_link).to_contain_text("1")

    # The unknown sender waits; the user says who it pays for and keeps the name.
    row = page.get_by_role("row").filter(has_text="AUTRE PARENT")
    row.get_by_role("link", name="Vérifier").click()
    expect(page.get_by_text("Aucun nom de référence reconnu.")).to_be_visible()
    page.locator("#id_target_0").select_option(label="Alice Testeur")
    expect(page.locator("#id_amount_0")).to_have_value("280.00")
    page.get_by_label("Retenir ce nom pour les prochains imports").check()
    expect(page.get_by_label("Nom de l'expéditeur")).to_have_value("AUTRE PARENT")
    page.get_by_role("button", name="Enregistrer le paiement").click()

    expect(page.get_by_text("1 paiement enregistré.")).to_be_visible()
    expect(page.get_by_text("Aucune transaction à vérifier.")).to_be_visible()

    # Both transfers are matched; only the first was matched by the import.
    page.get_by_role("link", name=re.compile("Attribuées")).click()
    matched = page.locator("tbody tr")
    expect(matched).to_have_count(2)
    automatic = matched.filter(has_text="TESTEUR ALICE")
    expect(automatic).to_contain_text("Attribué automatiquement")
    expect(matched.filter(has_text="AUTRE PARENT")).not_to_contain_text(
        "Attribué automatiquement"
    )

    # The subsidy was set aside without anything to do.
    page.get_by_role("link", name=re.compile("Non professionnelles")).click()
    expect(page.locator("tbody tr")).to_have_count(1)
    expect(page.locator("tbody tr")).to_contain_text("ADMINISTRATION FICTIVE")

    # On the student page: September and October are paid, the name is kept.
    signed_in.open(f"/students/{student.pk}/")
    month_table = page.get_by_role("table").filter(has_text="Paiement attribué")
    months = month_table.locator("tbody tr")
    expect(months.filter(has_text="septembre 2026")).to_contain_text("Payé")
    expect(months.filter(has_text="octobre 2026")).to_contain_text("Payé")
    expect(months.filter(has_text="novembre 2026")).not_to_contain_text("Payé")
    expect(page.get_by_text("AUTRE PARENT")).to_be_visible()


def test_importing_the_same_statement_again_adds_nothing(signed_in, profession):
    student_with_monthly_plan(profession=profession)
    rows = (credit("05.10.2026", "EXPEDITEUR INCONNU", "95", "COURS DE GUITARE"),)
    page = signed_in.open("/bank-imports/")
    upload_statement(page, *rows)
    expect(page.locator(".alert-success")).to_contain_text("1 transaction à vérifier")

    signed_in.open("/bank-imports/")
    upload_statement(page, *rows)

    # Only what happened is named: nothing new, so nothing to verify.
    summary = page.locator(".alert-success")
    expect(summary).to_contain_text("1 transaction déjà importée")
    expect(summary).not_to_contain_text("à vérifier")
    expect(page.locator("tbody tr")).to_have_count(1)


def test_unreadable_statement_is_refused_with_the_line_at_fault(signed_in):
    page = signed_in.open("/bank-imports/")

    upload_statement(page, credit("32.10.2026", "TESTEUR ALICE", "280"))

    expect(page.locator(".alert-danger")).to_contain_text("Ligne 9")
    expect(page.get_by_text("Aucun relevé importé pour le moment.")).to_be_visible()


def test_transaction_is_set_aside_then_brought_back(signed_in, profession):
    BankTransactionFactory.create(
        profession=profession, sender_text="EXPEDITEUR INCONNU RUE DU TEST 1"
    )
    page = signed_in.open("/bank-imports/transactions/")

    page.get_by_role("link", name="Vérifier", exact=True).click()
    page.get_by_role("button", name="Classer non professionnel").click()
    expect(page.get_by_text("Transaction classée non professionnelle.")).to_be_visible()

    page.get_by_role("link", name=re.compile("Non professionnelles")).click()
    page.get_by_role("button", name="Reclasser").click()

    expect(page.get_by_role("heading", name="Vérifier une transaction")).to_be_visible()
    expect(page.get_by_role("button", name="Classer non professionnel")).to_be_visible()


def test_payment_from_the_bank_keeps_its_day_and_amount(signed_in, profession):
    student = student_with_monthly_plan(profession=profession)
    student.first_name = "Alice"
    student.last_name = "Testeur"
    student.save()
    page = signed_in.open("/bank-imports/")
    upload_statement(page, credit("02.10.2026", "TESTEUR ALICE", "280"))

    page.get_by_role("link", name=re.compile("Attribuées")).click()
    page.get_by_role("link", name="Modifier").click()

    expect(page.get_by_text("Ce paiement vient du relevé bancaire")).to_be_visible()
    expect(page.get_by_label("Montant (CHF)")).to_be_disabled()
    expect(page.get_by_label("Date de réception")).to_be_disabled()
    expect(page.get_by_label("Élève")).to_be_enabled()


def test_another_users_transactions_are_never_shown(signed_in):
    foreign = BankTransactionFactory.create(sender_text="EXPEDITEUR ETRANGER")
    StudentFactory.create(profession=foreign.profession)
    page = signed_in.open("/bank-imports/transactions/")

    expect(page.get_by_text("Aucune transaction à vérifier.")).to_be_visible()
    foreign_url = f"{signed_in.base_url}/bank-imports/transactions/{foreign.pk}/"
    response = page.goto(foreign_url)

    assert response is not None
    assert response.status == 404
