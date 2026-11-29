from playwright.sync_api import Locator, Page, expect

from .conftest import student_with_monthly_plan


def month_row(page: Page, month: str) -> Locator:
    """The line of one lesson month in the table of expected payments."""
    month_table = page.get_by_role("table").filter(has_text="Paiement attribué")
    return month_table.locator("tbody tr").filter(has_text=month)


def test_payment_is_proposed_for_the_oldest_unpaid_months_then_saved(
    signed_in, profession
):
    student = student_with_monthly_plan(profession=profession)
    page = signed_in.open(f"/students/{student.pk}/")

    page.get_by_role("link", name="Saisir un paiement").click()
    expect(page.get_by_label("Élève")).to_have_value(str(student.pk))
    page.get_by_label("Date de réception").fill("2026-10-02")
    page.get_by_label("Montant (CHF)").fill("560.00")
    page.get_by_label("Mode de paiement").select_option("twint")

    # The proposal arrives by itself, without reloading the page.
    allocation = page.locator("#allocation-section")
    expect(allocation).to_contain_text("Attribution aux mois")
    expect(allocation.get_by_label("septembre 2026")).to_have_value("280.00")
    expect(allocation.get_by_label("octobre 2026")).to_have_value("280.00")
    expect(allocation.get_by_label("novembre 2026")).to_have_value("")

    page.get_by_role("button", name="Enregistrer le paiement").click()

    expect(page.get_by_text("Paiement enregistré.")).to_be_visible()
    expect(month_row(page, "septembre 2026")).to_contain_text("Payé")
    expect(month_row(page, "octobre 2026")).to_contain_text("Payé")
    expect(month_row(page, "novembre 2026")).not_to_contain_text("Payé")
    expect(month_row(page, "septembre 2026")).to_contain_text("02.10.2026")


def test_payment_above_one_month_leaves_the_rest_as_an_unallocated_credit(
    signed_in, profession
):
    """Months are settled by whole instalments: 300 CHF pays September and the
    remaining 20 CHF stay a credit, never a part of October."""
    student = student_with_monthly_plan(profession=profession)
    page = signed_in.open(f"/accounting/payments/new/?student={student.pk}")

    page.get_by_label("Date de réception").fill("2026-09-05")
    page.get_by_label("Montant (CHF)").fill("300.00")
    page.get_by_label("Mode de paiement").select_option("cash")
    allocation = page.locator("#allocation-section")
    expect(allocation.get_by_label("septembre 2026")).to_have_value("280.00")
    expect(allocation.get_by_label("octobre 2026")).to_have_value("")
    expect(allocation).to_contain_text("reste un avoir non attribué")
    page.get_by_role("button", name="Enregistrer le paiement").click()

    expect(page.get_by_text("Paiement enregistré.")).to_be_visible()
    expect(month_row(page, "septembre 2026")).to_contain_text("Payé")
    expect(month_row(page, "octobre 2026")).not_to_contain_text("Payé")
    expect(month_row(page, "octobre 2026")).not_to_contain_text("Partiellement")
    credits = page.locator("main").filter(has_text="Avoirs non attribués")
    expect(credits).to_contain_text("20.00")


def test_payment_below_one_month_is_proposed_as_a_partial_payment(
    signed_in, profession
):
    student = student_with_monthly_plan(profession=profession)
    page = signed_in.open(f"/accounting/payments/new/?student={student.pk}")

    page.get_by_label("Date de réception").fill("2026-09-05")
    page.get_by_label("Montant (CHF)").fill("100.00")
    page.get_by_label("Mode de paiement").select_option("cash")
    allocation = page.locator("#allocation-section")
    expect(allocation.get_by_label("septembre 2026")).to_have_value("100.00")
    expect(allocation).to_contain_text("paiement partiel")
    page.get_by_role("button", name="Enregistrer le paiement").click()

    expect(page.get_by_text("Paiement enregistré.")).to_be_visible()
    expect(month_row(page, "septembre 2026")).to_contain_text("Partiellement payé")


def test_month_is_cancelled_then_restored(signed_in, profession):
    student = student_with_monthly_plan(profession=profession)
    page = signed_in.open(f"/students/{student.pk}/")

    month_row(page, "novembre 2026").get_by_role("link", name="Annuler").click()
    page.get_by_label("Motif").fill("[TEST] Accident")
    page.get_by_role("button", name="Annuler le mois").click()

    expect(page.get_by_text("Mois annulé.")).to_be_visible()
    expect(month_row(page, "novembre 2026")).to_contain_text("Annulé")

    month_row(page, "novembre 2026").get_by_role("button", name="Rétablir").click()

    expect(page.get_by_text("Mois rétabli.")).to_be_visible()
    expect(month_row(page, "novembre 2026")).not_to_contain_text("Annulé")


def test_expected_amount_of_a_month_is_changed_by_hand(signed_in, profession):
    student = student_with_monthly_plan(profession=profession)
    page = signed_in.open(f"/students/{student.pk}/")

    month_row(page, "septembre 2026").get_by_role("link", name="Montant").click()
    page.get_by_label("Montant attendu (CHF)").fill("140.00")
    page.get_by_role("button", name="Enregistrer").click()

    expect(page.get_by_text("Montant attendu modifié.")).to_be_visible()
    expect(month_row(page, "septembre 2026")).to_contain_text("140.00")
    expect(month_row(page, "octobre 2026")).to_contain_text("280.00")


def test_one_off_income_is_entered_from_the_ledger(signed_in):
    page = signed_in.open("/accounting/")

    page.get_by_role("link", name="Saisir une recette ponctuelle").click()
    page.get_by_label("Libellé").fill("[TEST] Bon cadeau")
    page.get_by_label("Date de réception").fill("2026-10-10")
    page.get_by_label("Montant (CHF)").fill("50.00")
    page.get_by_label("Mode de paiement").select_option("cash")
    page.get_by_role("button", name="Enregistrer").click()

    expect(page.get_by_text("Recette ponctuelle enregistrée.")).to_be_visible()
    signed_in.open("/accounting/?year=2026")
    results = page.locator("#ledger-results")
    expect(results).to_contain_text("[TEST] Bon cadeau")
    expect(results).to_contain_text("50.00")
