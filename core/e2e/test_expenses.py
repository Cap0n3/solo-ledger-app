import re

from playwright.sync_api import expect

from core.apps.accounting.tests.factories import ExpenseCategoryFactory

from .conftest import disable_browser_validation


def test_label_then_expense_are_created_corrected_and_deleted(signed_in):
    page = signed_in.open("/accounting/expenses/")
    expect(page.get_by_text("Commencez par créer vos labels")).to_be_visible()

    page.get_by_role("link", name="Gérer les labels").click()
    page.get_by_role("link", name="Nouveau label").click()
    page.get_by_label("Nom du label").fill("Informatique")
    page.get_by_role("button", name="Enregistrer").click()
    expect(page.get_by_text("Label créé.")).to_be_visible()

    page.get_by_role("link", name="Retour aux dépenses").click()
    page.get_by_role("link", name="Saisir une dépense").click()
    page.get_by_label("Description").fill("[TEST] Abonnement logiciel")
    page.get_by_label("Label").select_option(label="Informatique")
    page.get_by_label("Date de paiement").fill("2026-10-02")
    page.get_by_label("Montant (CHF)").fill("15.00")
    page.get_by_label("Mode de paiement").select_option("twint")
    page.get_by_role("button", name="Enregistrer").click()

    expect(page.get_by_text("Dépense enregistrée.")).to_be_visible()
    expect(page).to_have_url(re.compile(r"year=2026"))
    row = page.get_by_role("row").filter(has_text="[TEST] Abonnement logiciel")
    expect(row).to_contain_text("15.00")
    expect(row).to_contain_text("02.10.2026")

    row.get_by_role("link", name="Modifier").click()
    page.get_by_label("Montant (CHF)").fill("50.00")
    page.get_by_role("button", name="Enregistrer").click()
    expect(row).to_contain_text("50.00")

    row.get_by_role("link", name="Supprimer").click()
    page.get_by_role("button", name="Supprimer la dépense").click()

    expect(page.get_by_text("Dépense supprimée.")).to_be_visible()
    expect(row).to_have_count(0)


def test_amount_must_be_rounded_to_5_centimes(signed_in, profession):
    category = ExpenseCategoryFactory.create(profession=profession, name="Informatique")
    page = signed_in.open("/accounting/expenses/new/")
    page.get_by_label("Description").fill("[TEST] Abonnement logiciel")
    page.get_by_label("Label").select_option(str(category.pk))
    page.get_by_label("Date de paiement").fill("2026-10-02")
    amount = page.get_by_label("Montant (CHF)")

    # The browser itself accepts round amounts and refuses 9.99.
    for accepted in ("15.00", "450.00", "462.50", "0.05"):
        amount.fill(accepted)
        assert amount.evaluate("field => field.validity.valid") is True, accepted
    amount.fill("9.99")
    assert amount.evaluate("field => field.validity.stepMismatch") is True
    page.get_by_role("button", name="Enregistrer").click()
    expect(page).to_have_url(re.compile(r"/accounting/expenses/new/$"))

    # The server refuses it too when the browser check is bypassed.
    disable_browser_validation(page)
    page.get_by_role("button", name="Enregistrer").click()

    expect(page.get_by_text("arrondi aux 5 centimes")).to_be_visible()
    signed_in.open("/accounting/expenses/")
    expect(page.get_by_text("[TEST] Abonnement logiciel")).to_have_count(0)


def test_archived_label_is_no_longer_offered(signed_in, profession):
    ExpenseCategoryFactory.create(profession=profession, name="Local")
    page = signed_in.open("/accounting/expenses/categories/")

    page.get_by_role("row").filter(has_text="Local").get_by_role(
        "button", name="Archiver"
    ).click()

    expect(page.get_by_text("Label archivé.")).to_be_visible()
    signed_in.open("/accounting/expenses/new/")
    expect(page.get_by_text("Aucun label disponible")).to_be_visible()
    expect(page.get_by_label("Label").locator("option")).to_have_count(1)
