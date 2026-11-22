import datetime
from decimal import Decimal

import pytest
from django.urls import reverse

from core.apps.accounting.models import (
    Expense,
    ExpenseCategory,
    Payment,
    PaymentMethod,
)
from core.apps.accounting.selectors import expected_payment_list
from core.apps.accounting.services import (
    AllocationInput,
    one_off_income_create,
    payment_create,
)
from core.apps.accounts.tests.factories import LessonYearFactory, ProfessionFactory
from core.apps.students.services import plan_assign
from core.apps.students.tests.factories import (
    PayerFactory,
    PlanFactory,
    StudentFactory,
)

from .factories import ExpenseCategoryFactory, ExpenseFactory

pytestmark = pytest.mark.django_db

URL_NAMES = (
    "accounting:ledger_entry_list",
    "accounting:expense_list",
    "accounting:expense_create",
    "accounting:expense_category_list",
    "accounting:expense_category_create",
    "accounting:payment_create",
    "accounting:one_off_income_create",
)
SEPTEMBER = datetime.date(2026, 9, 1)
OCTOBER = datetime.date(2026, 10, 1)
PRICE = Decimal("280.00")


def make_student(profession=None, **fields):
    """A student with a 280 CHF monthly plan in a 2026-2027 lesson year."""
    if profession is None:
        profession = ProfessionFactory.create()
    if not profession.lessonyear_set.exists():
        LessonYearFactory.create(profession=profession)
    student = StudentFactory.create(profession=profession, **fields)
    plan = PlanFactory.create(profession=profession, price=PRICE)
    plan_assign(plan=plan, starts_on=SEPTEMBER, student=student)
    return student


def expected_for(student, month):
    return expected_payment_list(student=student).get(month=month)


def make_payment(student, received_on=datetime.date(2026, 8, 28)):
    return payment_create(
        profession=student.profession,
        received_on=received_on,
        amount=PRICE,
        method=PaymentMethod.BANK_TRANSFER,
        notes="",
        allocations=[],
        student=student,
    )


def make_settling_payment(student, month, received_on):
    """A payment of one month's price, allocated to the given lesson month."""
    allocation = AllocationInput(
        expected_payment=expected_for(student, month), amount=PRICE
    )
    return payment_create(
        profession=student.profession,
        received_on=received_on,
        amount=PRICE,
        method=PaymentMethod.BANK_TRANSFER,
        notes="",
        allocations=[allocation],
        student=student,
    )


def payment_data(target, /, **overrides):
    data = {
        "student": str(target.pk),
        "payer": "",
        "received_on": "2026-08-28",
        "amount": "280.00",
        "method": "bank_transfer",
        "notes": "",
    }
    data.update(overrides)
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
    assert "Cours de guitare" in response.content.decode()


# --- Payment form -----------------------------------------------------------


def test_payment_form_first_proposes_the_allocation_then_saves_it(client):
    student = make_student()
    client.force_login(student.profession.user)
    url = reverse("accounting:payment_create")

    proposed = client.post(url, payment_data(student, action="propose"))

    assert proposed.status_code == 200
    assert Payment.objects.count() == 0
    september = expected_for(student, SEPTEMBER)
    rows = proposed.context["allocation_rows"]
    assert rows[0].month.expected_payment == september
    assert rows[0].field.initial == PRICE
    assert rows[1].field.initial is None

    saved = client.post(
        url,
        payment_data(
            student,
            action="save",
            proposed_for=proposed.context["proposed_for"],
            **{f"month_{september.pk}": "280.00"},
        ),
    )

    assert saved.status_code == 302
    assert saved.url == reverse("students:student_detail", args=[student.pk])
    payment = Payment.objects.get()
    assert payment.allocations.get().expected_payment == september


def test_payment_is_not_saved_when_it_changed_since_the_proposal(client):
    student = make_student()
    client.force_login(student.profession.user)
    url = reverse("accounting:payment_create")
    proposed = client.post(url, payment_data(student, action="propose"))
    september = expected_for(student, SEPTEMBER)

    response = client.post(
        url,
        payment_data(
            student,
            amount="560.00",
            action="save",
            proposed_for=proposed.context["proposed_for"],
            **{f"month_{september.pk}": "280.00"},
        ),
    )

    assert response.status_code == 200
    assert Payment.objects.count() == 0
    assert response.context["is_proposal_refreshed"]
    proposed_amounts = [
        row.field.initial for row in response.context["allocation_rows"]
    ]
    assert proposed_amounts[:3] == [PRICE, PRICE, None]


def test_payment_form_shows_the_warnings_of_the_proposal(client):
    student = make_student()
    client.force_login(student.profession.user)

    response = client.post(
        reverse("accounting:payment_create"),
        payment_data(student, amount="300.00", action="propose"),
    )

    assert "avoir non attribué" in response.content.decode()


def test_payment_needs_a_student_or_a_payer_but_not_both(client):
    student = make_student()
    payer = PayerFactory.create(profession=student.profession)
    client.force_login(student.profession.user)
    url = reverse("accounting:payment_create")

    neither = client.post(url, payment_data(student, student="", action="propose"))
    both = client.post(
        url, payment_data(student, payer=str(payer.pk), action="propose")
    )

    assert neither.context["form"].non_field_errors()
    assert both.context["form"].non_field_errors()


def test_payment_form_is_prefilled_from_the_student_page(client):
    student = make_student()
    client.force_login(student.profession.user)

    response = client.get(reverse("accounting:payment_create"), {"student": student.pk})

    assert response.context["form"].initial["student"] == student


def test_payment_update_shows_and_replaces_the_current_allocation(client):
    student = make_student()
    payment = make_payment(student)
    client.force_login(student.profession.user)
    url = reverse("accounting:payment_update", args=[payment.pk])
    october = expected_for(student, OCTOBER)

    shown = client.get(url)
    saved = client.post(
        url,
        payment_data(
            student,
            action="save",
            proposed_for=shown.context["proposed_for"],
            **{f"month_{october.pk}": "280.00"},
        ),
    )

    assert saved.status_code == 302
    assert payment.allocations.get().expected_payment == october


def test_payment_delete_asks_for_confirmation_then_deletes(client):
    student = make_student()
    payment = make_payment(student)
    client.force_login(student.profession.user)
    url = reverse("accounting:payment_delete", args=[payment.pk])

    confirmation = client.get(url)
    assert confirmation.status_code == 200
    assert Payment.objects.count() == 1

    response = client.post(url)

    assert response.status_code == 302
    assert Payment.objects.count() == 0


# --- One-off income ---------------------------------------------------------


def test_one_off_income_is_created_without_a_student(client):
    profession = ProfessionFactory.create()
    client.force_login(profession.user)

    response = client.post(
        reverse("accounting:one_off_income_create"),
        {
            "label": "[TEST] Bon cadeau 5 cours",
            "received_on": "2026-09-03",
            "amount": "450.00",
            "method": "bank_transfer",
            "student": "",
            "notes": "",
        },
    )

    assert response.status_code == 302
    assert response.url == reverse("accounting:ledger_entry_list")
    income = Payment.objects.get()
    assert income.is_one_off
    assert income.student is None
    assert income.profession == profession


# --- Expected payments ------------------------------------------------------


def test_month_can_be_cancelled_restored_and_its_amount_corrected(client):
    student = make_student()
    client.force_login(student.profession.user)
    september = expected_for(student, SEPTEMBER)

    client.post(
        reverse("accounting:expected_payment_cancel", args=[september.pk]),
        {"reason": "Accident"},
    )
    september.refresh_from_db()
    assert september.is_cancelled
    assert september.cancellation_reason == "Accident"

    client.post(reverse("accounting:expected_payment_restore", args=[september.pk]))
    september.refresh_from_db()
    assert not september.is_cancelled

    client.post(
        reverse("accounting:expected_payment_amount_update", args=[september.pk]),
        {"amount": "140.00"},
    )
    september.refresh_from_db()
    assert september.amount == Decimal("140.00")
    assert september.is_amount_manual


def test_cancelling_a_paid_month_shows_the_refusal(client):
    student = make_student()
    september = expected_for(student, SEPTEMBER)
    payment = make_payment(student)
    payment.allocations.create(expected_payment=september, amount=PRICE)
    client.force_login(student.profession.user)

    response = client.post(
        reverse("accounting:expected_payment_cancel", args=[september.pk]),
        {"reason": ""},
    )

    assert response.status_code == 200
    assert response.context["form"].non_field_errors()


# --- Ledger -----------------------------------------------------------------


def test_ledger_lists_income_of_the_fiscal_year_it_was_received(client):
    student = make_student()
    make_payment(student, received_on=datetime.date(2026, 12, 28))
    make_payment(student, received_on=datetime.date(2027, 1, 5))
    one_off_income_create(
        profession=student.profession,
        received_on=datetime.date(2026, 9, 3),
        amount=Decimal("90.00"),
        method=PaymentMethod.CASH,
        label="[TEST] Cours à la carte",
        notes="",
        student=None,
    )
    client.force_login(student.profession.user)

    response = client.get(reverse("accounting:ledger_entry_list"), {"year": "2026"})

    assert response.context["fiscal_year"] == 2026
    assert response.context["totals"].income == Decimal("370.00")
    assert len(response.context["entries"]) == 2
    assert "[TEST] Cours à la carte" in response.content.decode()


def test_ledger_month_filter_lists_the_income_received_that_month(client):
    student = make_student()
    make_payment(student, received_on=datetime.date(2026, 9, 28))
    make_payment(student, received_on=datetime.date(2026, 10, 5))
    make_payment(student, received_on=datetime.date(2027, 10, 5))
    client.force_login(student.profession.user)

    response = client.get(
        reverse("accounting:ledger_entry_list"), {"year": "2026", "month": "10"}
    )

    entries = response.context["entries"]
    assert [entry.entry_date for entry in entries] == [datetime.date(2026, 10, 5)]
    assert response.context["selected_month"] == datetime.date(2026, 10, 1)
    assert response.context["totals"].income == PRICE
    assert response.context["fiscal_year_totals"].income == 2 * PRICE


@pytest.mark.parametrize("month", ["0", "13", "mars", ""])
def test_ledger_ignores_a_month_that_does_not_exist(client, month):
    student = make_student()
    make_payment(student, received_on=datetime.date(2026, 9, 28))
    make_payment(student, received_on=datetime.date(2026, 10, 5))
    client.force_login(student.profession.user)

    response = client.get(
        reverse("accounting:ledger_entry_list"), {"year": "2026", "month": month}
    )

    assert response.context["selected_month"] is None
    assert len(response.context["entries"]) == 2
    assert response.context["totals"].income == 2 * PRICE


def test_ledger_settled_month_ignores_the_fiscal_year_and_the_month_received(client):
    student = make_student()
    make_settling_payment(student, SEPTEMBER, datetime.date(2026, 8, 28))
    october_payment = make_settling_payment(
        student, OCTOBER, datetime.date(2026, 9, 28)
    )
    # Received the same day but left unallocated: it settles no month.
    make_payment(student, received_on=datetime.date(2026, 9, 28))
    client.force_login(student.profession.user)

    response = client.get(
        reverse("accounting:ledger_entry_list"),
        {"year": "2027", "month": "3", "settled": "2026-10"},
    )

    assert response.context["settled_month"] == OCTOBER
    assert response.context["selected_month"] is None
    entries = response.context["entries"]
    assert [entry.payment for entry in entries] == [october_payment]
    assert response.context["income_total"] == PRICE
    assert "Total réglé pour octobre 2026" in response.content.decode()


@pytest.mark.parametrize("settled", ["2026-13", "octobre", "2026-08", ""])
def test_ledger_ignores_a_settled_month_outside_the_lesson_years(client, settled):
    student = make_student()
    make_payment(student, received_on=datetime.date(2026, 8, 28))
    client.force_login(student.profession.user)

    response = client.get(
        reverse("accounting:ledger_entry_list"), {"year": "2026", "settled": settled}
    )

    assert response.context["settled_month"] is None
    assert response.context["fiscal_year"] == 2026
    assert response.context["totals"].income == PRICE


# --- Data separation --------------------------------------------------------


def test_ledger_settled_month_never_counts_another_professions_income(client):
    own = make_student()
    foreign = make_student()
    make_settling_payment(own, SEPTEMBER, datetime.date(2026, 8, 28))
    make_settling_payment(foreign, SEPTEMBER, datetime.date(2026, 8, 28))
    client.force_login(own.profession.user)

    response = client.get(
        reverse("accounting:ledger_entry_list"), {"settled": "2026-09"}
    )

    assert len(response.context["entries"]) == 1
    assert response.context["income_total"] == PRICE


def test_ledger_month_filter_never_counts_another_professions_income(client):
    own = make_student()
    foreign = make_student()
    make_payment(own, received_on=datetime.date(2026, 10, 5))
    make_payment(foreign, received_on=datetime.date(2026, 10, 6))
    client.force_login(own.profession.user)

    response = client.get(
        reverse("accounting:ledger_entry_list"), {"year": "2026", "month": "10"}
    )

    assert len(response.context["entries"]) == 1
    assert response.context["totals"].income == PRICE
    assert response.context["fiscal_year_totals"].income == PRICE


def test_ledger_never_shows_another_professions_income(client):
    own = make_student()
    foreign = make_student()
    make_payment(own)
    one_off_income_create(
        profession=foreign.profession,
        received_on=datetime.date(2026, 8, 28),
        amount=Decimal("450.00"),
        method=PaymentMethod.CASH,
        label="[TEST] Foreign voucher",
        notes="",
        student=None,
    )
    client.force_login(own.profession.user)

    response = client.get(reverse("accounting:ledger_entry_list"), {"year": "2026"})

    assert response.context["totals"].income == PRICE
    assert "[TEST] Foreign voucher" not in response.content.decode()


def test_payment_and_month_pages_return_404_for_another_profession(client):
    profession = ProfessionFactory.create()
    foreign = make_student()
    foreign_payment = make_payment(foreign)
    foreign_income = one_off_income_create(
        profession=foreign.profession,
        received_on=datetime.date(2026, 8, 28),
        amount=Decimal("90.00"),
        method=PaymentMethod.CASH,
        label="[TEST] Foreign",
        notes="",
        student=None,
    )
    foreign_month = expected_for(foreign, SEPTEMBER)
    client.force_login(profession.user)

    get_urls = (
        reverse("accounting:payment_update", args=[foreign_payment.pk]),
        reverse("accounting:payment_delete", args=[foreign_payment.pk]),
        reverse("accounting:one_off_income_update", args=[foreign_income.pk]),
        reverse("accounting:expected_payment_cancel", args=[foreign_month.pk]),
        reverse("accounting:expected_payment_amount_update", args=[foreign_month.pk]),
        reverse("accounting:payment_create") + f"?student={foreign.pk}",
        reverse("accounting:one_off_income_create") + f"?student={foreign.pk}",
    )
    for url in get_urls:
        assert client.get(url).status_code == 404, url
    post_urls = (
        reverse("accounting:payment_delete", args=[foreign_payment.pk]),
        reverse("accounting:expected_payment_restore", args=[foreign_month.pk]),
        reverse("accounting:expected_payment_cancel", args=[foreign_month.pk]),
    )
    for url in post_urls:
        assert client.post(url).status_code == 404, url
    assert Payment.objects.filter(pk=foreign_payment.pk).exists()
    foreign_month.refresh_from_db()
    assert not foreign_month.is_cancelled


def test_another_professions_student_or_payer_is_a_field_error(client):
    profession = ProfessionFactory.create()
    foreign = make_student()
    foreign_payer = PayerFactory.create(profession=foreign.profession)
    client.force_login(profession.user)

    as_student = client.post(
        reverse("accounting:payment_create"), payment_data(foreign, action="propose")
    )
    as_payer = client.post(
        reverse("accounting:payment_create"),
        payment_data(foreign, student="", payer=str(foreign_payer.pk), action="save"),
    )
    as_income = client.post(
        reverse("accounting:one_off_income_create"),
        {
            "label": "[TEST] Voucher",
            "received_on": "2026-09-03",
            "amount": "90.00",
            "method": "cash",
            "student": str(foreign.pk),
            "notes": "",
        },
    )

    assert "student" in as_student.context["form"].errors
    assert "payer" in as_payer.context["form"].errors
    assert "student" in as_income.context["form"].errors
    assert Payment.objects.count() == 0


def test_a_posted_month_of_another_student_is_ignored(client):
    """Allocation inputs exist only for the months of the chosen student."""
    own = make_student()
    foreign = make_student()
    foreign_month = expected_for(foreign, SEPTEMBER)
    client.force_login(own.profession.user)
    url = reverse("accounting:payment_create")
    proposed = client.post(url, payment_data(own, action="propose"))

    client.post(
        url,
        payment_data(
            own,
            action="save",
            proposed_for=proposed.context["proposed_for"],
            **{f"month_{foreign_month.pk}": "280.00"},
        ),
    )

    assert foreign_month.allocations.count() == 0
    assert Payment.objects.get().allocations.count() == 0


# --- Expenses ---------------------------------------------------------------


def expense_data(category, /, **overrides):
    data = {
        "description": "[TEST] Abonnement logiciel",
        "category": str(category.pk),
        "paid_on": "2026-10-02",
        "amount": "15.00",
        "method": "twint",
        "notes": "",
    }
    data.update(overrides)
    return data


def make_expenses(profession):
    """Two labels, three expenses of which one in 2025, plus a foreign one."""
    software = ExpenseCategoryFactory.create(profession=profession, name="Informatique")
    ads = ExpenseCategoryFactory.create(profession=profession, name="Publicité")
    ExpenseFactory.create(
        profession=profession,
        category=software,
        paid_on=datetime.date(2026, 10, 2),
        amount=Decimal("15.00"),
        description="[TEST] Abonnement logiciel",
    )
    ExpenseFactory.create(
        profession=profession,
        category=ads,
        paid_on=datetime.date(2026, 3, 5),
        amount=Decimal("120.00"),
        description="[TEST] Flyers",
    )
    ExpenseFactory.create(
        profession=profession,
        category=ads,
        paid_on=datetime.date(2025, 11, 5),
        amount=Decimal("80.00"),
        description="[TEST] Affiche 2025",
    )
    ExpenseFactory.create(
        paid_on=datetime.date(2026, 10, 2), description="[TEST] Dépense étrangère"
    )
    return software, ads


def test_expense_list_shows_the_fiscal_year_with_a_total_per_label(client):
    profession = ProfessionFactory.create()
    make_expenses(profession)
    client.force_login(profession.user)

    response = client.get(reverse("accounting:expense_list"), {"year": "2026"})

    content = response.content.decode()
    assert response.context["nav_section"] == "expenses"
    assert response.context["fiscal_year_expense_total"] == Decimal("135.00")
    totals = response.context["category_totals"]
    assert [(total.category.name, total.total) for total in totals] == [
        ("Informatique", Decimal("15.00")),
        ("Publicité", Decimal("120.00")),
    ]
    assert "[TEST] Abonnement logiciel" in content
    assert "[TEST] Flyers" in content
    assert "[TEST] Affiche 2025" not in content
    assert "[TEST] Dépense étrangère" not in content


def test_expense_list_filters_by_label_and_ignores_a_foreign_one(client):
    profession = ProfessionFactory.create()
    _software, ads = make_expenses(profession)
    foreign_category = ExpenseCategoryFactory.create()
    client.force_login(profession.user)

    response = client.get(
        reverse("accounting:expense_list"), {"year": "2026", "category": str(ads.pk)}
    )
    ignored = client.get(
        reverse("accounting:expense_list"),
        {"year": "2026", "category": str(foreign_category.pk)},
    )

    content = response.content.decode()
    assert response.context["selected_category"] == ads
    assert response.context["expense_total"] == Decimal("120.00")
    assert "[TEST] Flyers" in content
    assert "[TEST] Abonnement logiciel" not in content
    assert ignored.context["selected_category"] is None
    assert ignored.context["expense_total"] == Decimal("135.00")


def test_expense_create_adds_an_expense_to_the_current_profession(client):
    category = ExpenseCategoryFactory.create()
    client.force_login(category.profession.user)

    response = client.post(reverse("accounting:expense_create"), expense_data(category))

    assert response.status_code == 302
    assert response.url == reverse("accounting:expense_list") + "?year=2026"
    expense = Expense.objects.get()
    assert expense.profession == category.profession
    assert expense.category == category
    assert expense.amount == Decimal("15.00")
    assert expense.method == PaymentMethod.TWINT
    assert expense.paid_on == datetime.date(2026, 10, 2)


def test_expense_create_without_any_label_points_to_label_creation(client):
    profession = ProfessionFactory.create()
    client.force_login(profession.user)

    response = client.get(reverse("accounting:expense_create"))

    assert response.context["has_categories"] is False
    assert reverse("accounting:expense_category_create") in response.content.decode()


@pytest.mark.parametrize("is_foreign", [True, False], ids=["foreign", "archived"])
def test_expense_create_refuses_a_foreign_or_archived_label_as_a_field_error(
    client, is_foreign
):
    profession = ProfessionFactory.create()
    ExpenseCategoryFactory.create(profession=profession)
    if is_foreign:
        category = ExpenseCategoryFactory.create()
    else:
        category = ExpenseCategoryFactory.create(
            profession=profession, is_archived=True
        )
    client.force_login(profession.user)

    response = client.post(reverse("accounting:expense_create"), expense_data(category))

    assert response.status_code == 200
    assert "category" in response.context["form"].errors
    assert not Expense.objects.exists()


def test_expense_update_keeps_an_archived_label_available(client):
    expense = ExpenseFactory.create()
    expense.category.is_archived = True
    expense.category.save()
    client.force_login(expense.profession.user)
    url = reverse("accounting:expense_update", args=[expense.pk])

    page = client.get(url)
    data = expense_data(expense.category, amount="50.00", description="[TEST] Corrigé")
    response = client.post(url, data)

    assert list(page.context["form"].fields["category"].queryset) == [expense.category]
    assert response.status_code == 302
    expense.refresh_from_db()
    assert expense.amount == Decimal("50.00")
    assert expense.description == "[TEST] Corrigé"


def test_expense_delete_asks_for_confirmation_then_deletes(client):
    expense = ExpenseFactory.create(description="[TEST] Jeu de cordes")
    client.force_login(expense.profession.user)
    url = reverse("accounting:expense_delete", args=[expense.pk])

    page = client.get(url)
    assert page.status_code == 200
    assert "[TEST] Jeu de cordes" in page.content.decode()
    assert Expense.objects.filter(pk=expense.pk).exists()

    response = client.post(url)
    assert response.status_code == 302
    assert response.url == reverse("accounting:expense_list") + "?year=2026"
    assert not Expense.objects.filter(pk=expense.pk).exists()


def test_expense_and_label_pages_return_404_for_another_profession(client):
    expense = ExpenseFactory.create()
    category = expense.category
    client.force_login(ProfessionFactory.create().user)

    get_urls = [
        reverse("accounting:expense_update", args=[expense.pk]),
        reverse("accounting:expense_delete", args=[expense.pk]),
        reverse("accounting:expense_category_update", args=[category.pk]),
    ]
    post_urls = [
        reverse("accounting:expense_delete", args=[expense.pk]),
        reverse("accounting:expense_category_archive_toggle", args=[category.pk]),
        reverse("accounting:expense_category_delete", args=[category.pk]),
    ]
    for url in get_urls:
        assert client.get(url).status_code == 404, url
    for url in post_urls:
        assert client.post(url).status_code == 404, url
    assert Expense.objects.filter(pk=expense.pk).exists()
    category.refresh_from_db()
    assert category.is_archived is False


# --- Expense categories (« labels ») ----------------------------------------


def test_expense_category_list_shows_only_the_professions_labels(client):
    profession = ProfessionFactory.create()
    make_expenses(profession)
    ExpenseCategoryFactory.create(name="Label étranger")
    client.force_login(profession.user)

    response = client.get(reverse("accounting:expense_category_list"))

    content = response.content.decode()
    items = response.context["items"]
    assert [(item.category.name, item.expense_count) for item in items] == [
        ("Informatique", 1),
        ("Publicité", 2),
    ]
    assert "Label étranger" not in content
    assert response.context["nav_section"] == "expenses"


def test_expense_category_create_then_rejects_the_same_name(client):
    profession = ProfessionFactory.create()
    client.force_login(profession.user)
    url = reverse("accounting:expense_category_create")

    created = client.post(url, {"name": "Informatique"})
    duplicate = client.post(url, {"name": "Informatique"})

    assert created.status_code == 302
    assert ExpenseCategory.objects.get().profession == profession
    assert duplicate.status_code == 200
    assert duplicate.context["form"].errors
    assert ExpenseCategory.objects.count() == 1


def test_expense_category_update_renames_the_label(client):
    category = ExpenseCategoryFactory.create(name="Informatique")
    client.force_login(category.profession.user)

    response = client.post(
        reverse("accounting:expense_category_update", args=[category.pk]),
        {"name": "Logiciels"},
    )

    assert response.status_code == 302
    category.refresh_from_db()
    assert category.name == "Logiciels"


def test_expense_category_archive_toggle_flips_the_flag(client):
    category = ExpenseCategoryFactory.create()
    client.force_login(category.profession.user)
    url = reverse("accounting:expense_category_archive_toggle", args=[category.pk])

    client.post(url)
    category.refresh_from_db()
    assert category.is_archived is True

    client.post(url)
    category.refresh_from_db()
    assert category.is_archived is False


def test_expense_category_delete_is_refused_once_used(client):
    expense = ExpenseFactory.create()
    unused = ExpenseCategoryFactory.create(profession=expense.profession)
    client.force_login(expense.profession.user)

    refused = client.post(
        reverse("accounting:expense_category_delete", args=[expense.category.pk]),
        follow=True,
    )
    client.post(reverse("accounting:expense_category_delete", args=[unused.pk]))

    assert "archivez-le plutôt" in refused.content.decode()
    assert ExpenseCategory.objects.filter(pk=expense.category.pk).exists()
    assert not ExpenseCategory.objects.filter(pk=unused.pk).exists()


# --- Ledger with expenses ---------------------------------------------------


def test_ledger_mixes_expenses_with_income_and_shows_the_balance(client):
    student = make_student()
    profession = student.profession
    make_payment(student, received_on=datetime.date(2026, 10, 1))
    ExpenseFactory.create(
        profession=profession,
        paid_on=datetime.date(2026, 10, 15),
        amount=Decimal("45.00"),
        description="[TEST] Abonnement logiciel",
    )
    ExpenseFactory.create(
        profession=profession,
        paid_on=datetime.date(2026, 11, 3),
        amount=Decimal("500.00"),
        description="[TEST] Ampli",
    )
    ExpenseFactory.create(
        paid_on=datetime.date(2026, 10, 2), description="[TEST] Autre"
    )
    client.force_login(profession.user)

    year = client.get(reverse("accounting:ledger_entry_list"), {"year": "2026"})
    october = client.get(
        reverse("accounting:ledger_entry_list"), {"year": "2026", "month": "10"}
    )

    content = year.content.decode()
    assert [entry.kind.value for entry in year.context["entries"]] == [
        "expense",
        "expense",
        "income",
    ]
    assert year.context["totals"].income == Decimal("280.00")
    assert year.context["totals"].expenses == Decimal("545.00")
    assert year.context["totals"].balance == Decimal("-265.00")
    assert "[TEST] Abonnement logiciel" in content
    assert "[TEST] Autre" not in content
    assert "-265.00 CHF" in content
    assert october.context["totals"].expenses == Decimal("45.00")
    assert october.context["totals"].balance == Decimal("235.00")
    assert october.context["fiscal_year_totals"].balance == Decimal("-265.00")
    assert len(october.context["entries"]) == 2


def test_ledger_type_switch_keeps_one_kind_and_leaves_the_totals_alone(client):
    student = make_student()
    profession = student.profession
    make_payment(student, received_on=datetime.date(2026, 10, 1))
    ExpenseFactory.create(
        profession=profession,
        paid_on=datetime.date(2026, 10, 15),
        amount=Decimal("45.00"),
        description="[TEST] Abonnement logiciel",
    )
    client.force_login(profession.user)
    url = reverse("accounting:ledger_entry_list")

    expenses = client.get(url, {"year": "2026", "month": "10", "type": "expense"})
    income = client.get(url, {"year": "2026", "type": "income"})
    unknown = client.get(url, {"year": "2026", "type": "refund"})
    settled = client.get(url, {"settled": "2026-10", "type": "expense"})

    content = expenses.content.decode()
    assert [entry.kind.value for entry in expenses.context["entries"]] == ["expense"]
    assert expenses.context["selected_kind"] == "expense"
    assert expenses.context["totals"].income == PRICE
    assert expenses.context["totals"].balance == PRICE - Decimal("45.00")
    assert "Dépenses en octobre 2026" in content
    assert 'href="?year=2026&amp;month=10&amp;type=income"' in content
    assert 'href="?year=2026&amp;month=10"' in content
    assert [entry.kind.value for entry in income.context["entries"]] == ["income"]
    assert "Recettes de 2026" in income.content.decode()
    assert unknown.context["selected_kind"] == ""
    assert len(unknown.context["entries"]) == 2
    assert settled.context["selected_kind"] == ""
    assert "aria-current" not in settled.content.decode()
