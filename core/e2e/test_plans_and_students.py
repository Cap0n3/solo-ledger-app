import datetime
import re
from decimal import Decimal

from playwright.sync_api import expect

from core.apps.students.models import Student
from core.apps.students.tests.factories import PlanFactory, StudentFactory

from .conftest import (
    disable_browser_validation,
    is_page_marked,
    mark_page,
)


def test_plan_is_created_then_archived(signed_in):
    page = signed_in.open("/students/plans/")

    page.get_by_role("link", name="Nouvelle formule").click()
    page.get_by_label("Nom", exact=True).fill("Hebdomadaire")
    page.get_by_label("Prix (CHF)").fill("280.00")
    page.get_by_label("Type").select_option("monthly")
    page.get_by_role("button", name="Enregistrer").click()

    expect(page.get_by_text("Formule créée.")).to_be_visible()
    row = page.get_by_role("row").filter(has_text="Hebdomadaire")
    expect(row).to_contain_text("280.00")

    row.get_by_role("button", name="Archiver").click()

    expect(page.get_by_text("Formule archivée.")).to_be_visible()
    expect(page.get_by_role("row").filter(has_text="Hebdomadaire")).to_contain_text(
        "Archivée"
    )


def test_plan_price_must_be_rounded_to_5_centimes(signed_in):
    page = signed_in.open("/students/plans/new/")
    page.get_by_label("Nom", exact=True).fill("Hebdomadaire")
    price = page.get_by_label("Prix (CHF)")

    # The browser itself accepts a round price and refuses 279.99.
    price.fill("280.00")
    assert price.evaluate("field => field.validity.valid") is True
    price.fill("279.99")
    assert price.evaluate("field => field.validity.stepMismatch") is True
    page.get_by_role("button", name="Enregistrer").click()
    expect(page).to_have_url(re.compile(r"/students/plans/new/$"))

    # The server refuses it too when the browser check is bypassed.
    disable_browser_validation(page)
    page.get_by_role("button", name="Enregistrer").click()

    expect(page.get_by_text("arrondi aux 5 centimes")).to_be_visible()
    signed_in.open("/students/plans/")
    expect(page.get_by_text("Hebdomadaire")).to_have_count(0)


def test_student_created_with_a_plan_gets_its_expected_payments(signed_in, profession):
    PlanFactory.create(
        profession=profession, name="Hebdomadaire", price=Decimal("280.00")
    )
    page = signed_in.open("/students/")

    page.get_by_role("link", name="Ajouter un élève").click()
    page.get_by_label("Prénom").fill("[TEST] Alice")
    page.get_by_label("Nom", exact=True).fill("Example")
    page.get_by_label("Date de début des cours").fill("2026-09-01")
    page.get_by_label("Formule").select_option(label="Hebdomadaire")
    page.get_by_role("button", name="Enregistrer").click()

    expect(page.get_by_text("Élève créé.")).to_be_visible()
    expect(page.get_by_role("heading", name="[TEST] Alice Example")).to_be_visible()
    # September 2026 to July 2027: eleven months at the price of the plan.
    month_table = page.get_by_role("table").filter(has_text="Paiement attribué")
    expect(month_table.locator("tbody tr")).to_have_count(11)
    expect(month_table).to_contain_text("septembre 2026")
    expect(month_table).to_contain_text("juillet 2027")
    expect(month_table.locator("tbody tr").first).to_contain_text("280.00")


def test_student_search_and_status_filter_refresh_the_table_in_place(
    signed_in, profession
):
    StudentFactory.create(
        profession=profession, first_name="[TEST] Alice", last_name="Martin"
    )
    StudentFactory.create(
        profession=profession, first_name="[TEST] Bruno", last_name="Keller"
    )
    StudentFactory.create(
        profession=profession,
        first_name="[TEST] Chloé",
        last_name="Rey",
        status=Student.Status.ENDED,
        end_date=datetime.date(2026, 10, 31),
    )
    page = signed_in.open("/students/")
    table = page.locator("#student-table")
    expect(table).to_contain_text("Alice")
    expect(table).to_contain_text("Bruno")
    expect(table).not_to_contain_text("Chloé")
    # Everything refreshes by itself: no button to press.
    expect(page.get_by_role("button", name="Filtrer")).to_have_count(0)
    mark_page(page)

    search = page.get_by_placeholder("Rechercher un élève…")
    search.press_sequentially("Kell")

    expect(table).not_to_contain_text("Alice")
    expect(table).to_contain_text("Bruno")
    expect(page).to_have_url(re.compile(r"q=Kell"))

    search.press("ControlOrMeta+a")
    search.press("Backspace")
    expect(table).to_contain_text("Alice")
    page.get_by_label("Statut").select_option(label="Tous")

    expect(table).to_contain_text("Chloé")
    assert is_page_marked(page)


def test_student_pause_and_end_date_are_saved_from_the_student_page(
    signed_in, profession
):
    student = StudentFactory.create(profession=profession, first_name="[TEST] Alice")
    page = signed_in.open(f"/students/{student.pk}/")

    page.get_by_role("link", name="Ajouter une pause").click()
    page.get_by_label("Début de la pause").fill("2026-11-01")
    page.get_by_label("Fin de la pause").fill("2026-12-31")
    page.get_by_role("button", name="Enregistrer la pause").click()

    expect(page.get_by_text("Pause enregistrée.")).to_be_visible()
    expect(page.get_by_text("01.11.2026")).to_be_visible()
    expect(page.get_by_text("31.12.2026")).to_be_visible()


def test_payer_gets_a_family_plan_and_its_expected_payments(signed_in, profession):
    PlanFactory.create(profession=profession, name="Famille", price=Decimal("400.00"))
    page = signed_in.open("/students/payers/")

    page.get_by_role("link", name="Nouveau payeur").click()
    page.get_by_label("Nom", exact=True).fill("[TEST] Famille Martin")
    page.get_by_role("button", name="Enregistrer").click()
    expect(page.get_by_text("Payeur créé.")).to_be_visible()

    page.locator("a[href$='/plan/']").click()
    page.get_by_label("Formule").select_option(label="Famille")
    page.locator("#id_starts_on_0").select_option("9")
    page.locator("#id_starts_on_1").select_option("2026")
    page.get_by_role("button", name="Attribuer la formule").click()

    expect(page.get_by_text("Formule attribuée.")).to_be_visible()
    month_table = page.get_by_role("table").filter(has_text="Paiement attribué")
    expect(month_table.locator("tbody tr")).to_have_count(11)
    expect(month_table.locator("tbody tr").first).to_contain_text("400.00")
