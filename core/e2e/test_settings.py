import re

from django.utils import timezone
from playwright.sync_api import expect


def test_payment_due_day_is_changed_in_the_settings(signed_in):
    page = signed_in.open("/accounts/settings/")
    due_day = page.get_by_label("Jour limite de paiement")

    due_day.fill("15")
    page.locator("main form").filter(has=due_day).get_by_role(
        "button", name="Enregistrer"
    ).click()

    expect(page.get_by_text("Jour limite de paiement mis à jour.")).to_be_visible()
    expect(page.get_by_label("Jour limite de paiement")).to_have_value("15")


def test_lesson_year_is_added_in_the_settings(signed_in):
    # A year after the 2026-2027 one of the fixture, among those the form offers.
    first_year = max(timezone.localdate().year + 1, 2027)
    page = signed_in.open("/accounts/settings/")

    page.get_by_role("link", name="Ajouter une année").click()
    page.locator("#id_first_month_0").select_option("9")
    page.locator("#id_first_month_1").select_option(str(first_year))
    page.locator("#id_last_month_0").select_option("7")
    page.locator("#id_last_month_1").select_option(str(first_year + 1))
    page.get_by_role("button", name="Enregistrer").click()

    expect(page.get_by_text("Année de cours créée.")).to_be_visible()
    expect(page.get_by_role("table")).to_contain_text(f"septembre {first_year}")
    expect(page.get_by_role("table")).to_contain_text(f"juillet {first_year + 1}")


def test_help_opens_on_the_section_of_the_current_page(signed_in):
    page = signed_in.open("/accounting/expenses/")

    page.get_by_role("link", name="Aide", exact=True).click()

    expect(page).to_have_url(re.compile(r"/accounts/help/#expenses$"))
    expect(page.get_by_role("heading", name="Les dépenses périodiques")).to_be_visible()
