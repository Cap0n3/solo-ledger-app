import datetime
import re
from decimal import Decimal

from playwright.sync_api import Locator, Page, expect

from core.apps.accounting.tests.factories import (
    ExpenseCategoryFactory,
    RecurringExpenseFactory,
)


def due_card(page: Page) -> Locator:
    return page.locator(".card").filter(has_text="Dépenses périodiques à enregistrer")


def test_recurring_expense_created_with_a_past_occurrence_is_proposed(
    signed_in, profession
):
    ExpenseCategoryFactory.create(profession=profession, name="Local")
    page = signed_in.open("/accounting/expenses/")
    expect(due_card(page)).to_have_count(0)

    page.get_by_role("link", name="Dépenses périodiques").click()
    page.get_by_role("link", name="Nouvelle dépense périodique").click()
    page.get_by_label("Description").fill("[TEST] Loyer de la salle")
    page.get_by_label("Label").select_option(label="Local")
    page.get_by_label("Montant de chaque échéance (CHF)").fill("450.00")
    page.get_by_label("Périodicité").select_option("monthly")
    page.get_by_label("Première échéance").fill("2026-09-01")
    page.get_by_label("Date de fin").fill("2026-09-30")
    page.get_by_role("button", name="Enregistrer").click()

    expect(page.get_by_text("Dépense périodique enregistrée.")).to_be_visible()
    row = page.get_by_role("row").filter(has_text="[TEST] Loyer de la salle")
    expect(row).to_contain_text("Mensuelle")
    expect(row).to_contain_text(re.compile(r"5.400\.00"))
    expect(row).to_contain_text("À enregistrer")

    page.get_by_role("link", name="Retour aux dépenses").click()

    card_row = due_card(page).get_by_role("row").filter(has_text="[TEST] Loyer")
    expect(card_row).to_contain_text("01.09.2026")
    expect(card_row).to_contain_text("450.00")
    # A single occurrence waits: nothing to record in bulk.
    expect(card_row.get_by_role("button", name="Tout enregistrer")).to_have_count(0)


def test_occurrences_are_recorded_adjusted_skipped_then_recorded_together(
    signed_in, profession
):
    # June to October 2026: five occurrences, all fallen due whatever the day.
    RecurringExpenseFactory.create(
        profession=profession,
        description="[TEST] Loyer de la salle",
        amount=Decimal("450.00"),
        next_due_on=datetime.date(2026, 6, 1),
        ends_on=datetime.date(2026, 10, 15),
    )
    page = signed_in.open("/accounting/expenses/")
    row = due_card(page).get_by_role("row").filter(has_text="[TEST] Loyer")
    expect(row).to_contain_text("01.06.2026")
    expect(row).to_contain_text("4 autres échéances en attente")

    row.get_by_role("button", name="Enregistrer", exact=True).click()
    expect(page.get_by_text("Dépense enregistrée.")).to_be_visible()
    expect(row).to_contain_text("01.07.2026")

    row.get_by_role("link", name="Ajuster").click()
    expect(page.get_by_label("Montant (CHF)")).to_have_value("450.00")
    page.get_by_label("Date de paiement").fill("2026-07-05")
    page.get_by_label("Montant (CHF)").fill("462.50")
    page.get_by_role("button", name="Enregistrer la dépense").click()
    expect(page.get_by_text("Dépense enregistrée.")).to_be_visible()
    expect(row).to_contain_text("01.08.2026")

    row.get_by_role("button", name="Ignorer").click()
    expect(page.get_by_text("Échéance ignorée.")).to_be_visible()
    expect(row).to_contain_text("01.09.2026")
    expect(row).to_contain_text("1 autre échéance en attente")

    row.get_by_role("button", name="Tout enregistrer").click()
    expect(page.get_by_text("2 dépenses enregistrées.")).to_be_visible()
    expect(due_card(page)).to_have_count(0)

    # June, July (adjusted), September and October are in the books; August is not.
    recorded = page.get_by_role("row").filter(has_text="Périodique")
    expect(recorded).to_have_count(4)
    expect(recorded.filter(has_text="05.07.2026")).to_contain_text("462.50")
    expect(page.get_by_role("row").filter(has_text="01.08.2026")).to_have_count(0)
    expect(page.get_by_text(re.compile(r"Total des dépenses 2026"))).to_be_visible()

    page.get_by_role("link", name="Dépenses périodiques").click()
    expect(
        page.get_by_role("row").filter(has_text="[TEST] Loyer de la salle")
    ).to_contain_text("Terminée")


def test_recurring_expense_never_appears_in_the_ledger_until_recorded(
    signed_in, profession
):
    RecurringExpenseFactory.create(
        profession=profession,
        description="[TEST] Loyer de la salle",
        next_due_on=datetime.date(2026, 9, 1),
        ends_on=datetime.date(2026, 9, 30),
    )
    page = signed_in.open("/accounting/?year=2026")
    expect(page.locator("#ledger-results")).not_to_contain_text("[TEST] Loyer")

    signed_in.open("/accounting/expenses/")
    due_card(page).get_by_role("button", name="Enregistrer", exact=True).click()
    expect(page.get_by_text("Dépense enregistrée.")).to_be_visible()

    signed_in.open("/accounting/?year=2026")
    expect(page.locator("#ledger-results")).to_contain_text("[TEST] Loyer de la salle")
