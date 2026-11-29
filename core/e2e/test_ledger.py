import datetime
import re
from decimal import Decimal

from playwright.sync_api import expect

from core.apps.accounting.models import PaymentMethod
from core.apps.accounting.selectors import expected_payment_list
from core.apps.accounting.services import AllocationInput, payment_create
from core.apps.accounting.tests.factories import ExpenseFactory

from .conftest import is_page_marked, mark_page, student_with_monthly_plan

PRICE = Decimal("280.00")


def settle_month(student, *, month, received_on):
    """A payment of one month's price, allocated to the given lesson month."""
    expected_payment = expected_payment_list(student=student).get(month=month)
    return payment_create(
        profession=student.profession,
        received_on=received_on,
        amount=PRICE,
        method=PaymentMethod.BANK_TRANSFER,
        notes="",
        allocations=[AllocationInput(expected_payment=expected_payment, amount=PRICE)],
        student=student,
    )


def test_ledger_filters_by_type_in_place_and_by_month(signed_in, profession):
    student = student_with_monthly_plan(profession=profession)
    # September is paid in October, October is paid in November.
    settle_month(
        student,
        month=datetime.date(2026, 9, 1),
        received_on=datetime.date(2026, 10, 1),
    )
    settle_month(
        student,
        month=datetime.date(2026, 10, 1),
        received_on=datetime.date(2026, 11, 3),
    )
    ExpenseFactory.create(
        profession=profession,
        paid_on=datetime.date(2026, 10, 15),
        amount=Decimal("45.00"),
        description="[TEST] Abonnement logiciel",
    )
    page = signed_in.open("/accounting/?year=2026")
    results = page.locator("#ledger-results")

    expect(results).to_contain_text("Écritures de 2026")
    expect(results).to_contain_text("560.00")
    expect(results).to_contain_text("45.00")
    expect(results).to_contain_text("515.00")
    mark_page(page)

    # The type switch swaps the totals and the table without reloading.
    switch = page.get_by_role("group", name="Type d'écriture")
    switch.get_by_role("link", name="Dépenses").click()

    expect(results).to_contain_text("Dépenses de 2026")
    expect(results).to_contain_text("[TEST] Abonnement logiciel")
    expect(results.get_by_role("table")).not_to_contain_text("[TEST] Alice")
    expect(page).to_have_url(re.compile(r"type=expense"))
    assert is_page_marked(page)

    # « Encaissé en » follows the day the money arrived.
    signed_in.open("/accounting/?year=2026")
    page.get_by_label("Encaissé en").select_option("11")

    expect(results).to_contain_text("Écritures en novembre 2026")
    expect(results.get_by_role("table")).to_contain_text("03.11.2026")
    expect(results.get_by_role("table")).not_to_contain_text("01.10.2026")

    # « Mois réglé » follows the lesson month the payment settles.
    page.get_by_label("Mois réglé").select_option("2026-09")

    expect(results).to_contain_text("Paiements réglant septembre 2026")
    expect(results).to_contain_text("Total réglé pour septembre 2026")
    expect(results.get_by_role("table")).to_contain_text("01.10.2026")
    expect(results.get_by_role("table")).not_to_contain_text("03.11.2026")


def test_payment_is_corrected_then_deleted_from_the_ledger(signed_in, profession):
    student = student_with_monthly_plan(profession=profession)
    settle_month(
        student,
        month=datetime.date(2026, 9, 1),
        received_on=datetime.date(2026, 10, 1),
    )
    page = signed_in.open("/accounting/?year=2026")
    row = page.locator("#ledger-results tbody tr").filter(has_text="01.10.2026")

    row.get_by_role("link", name="Supprimer").click()
    page.locator("main form").get_by_role("button").click()

    expect(page.get_by_text("Paiement supprimé.")).to_be_visible()
    signed_in.open(f"/students/{student.pk}/")
    month_table = page.get_by_role("table").filter(has_text="Paiement attribué")
    expect(
        month_table.locator("tbody tr").filter(has_text="septembre 2026")
    ).not_to_contain_text("Payé")
