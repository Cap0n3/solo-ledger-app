from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import QuerySet
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django.views.decorators.http import require_POST

from core.apps.accounts.decorators import profession_required
from core.apps.accounts.types import ProfessionHttpRequest
from core.apps.students.models import Payer, Student
from core.apps.students.selectors import payer_get, student_get
from core.utils.forms import add_service_errors

from . import selectors, services
from .forms import (
    AllocationForm,
    ExpectedPaymentAmountForm,
    ExpectedPaymentCancelForm,
    ExpenseCategoryForm,
    ExpenseForm,
    OccurrenceReferenceForm,
    OneOffIncomeForm,
    PaymentForm,
    RecurringExpenseForm,
    RecurringExpenseOccurrenceForm,
    bank_facts_lock,
)
from .models import (
    ExpectedPayment,
    Expense,
    ExpenseCategory,
    Payment,
    PaymentMethod,
    RecurringExpense,
)
from .selectors import AllocatableMonth, AllocationProposal

ACTION_SAVE = "save"
# The three-button switch above the ledger table: all entries, income or expenses.
LEDGER_KIND_FILTERS = (
    ("", _("Tout")),
    (selectors.LedgerEntryKind.INCOME.value, _("Recettes")),
    (selectors.LedgerEntryKind.EXPENSE.value, _("Dépenses")),
)


@dataclass(frozen=True)
class LedgerKindLink:
    """One of the « Tout / Recettes / Dépenses » switches above the ledger table."""

    value: str
    label: str
    url: str
    is_selected: bool


def _ledger_kind_links(
    *, fiscal_year: int, received_month: int | None, selected_kind: str
) -> list[LedgerKindLink]:
    """The type switches keep the year and the month received, never `settled`."""
    links: list[LedgerKindLink] = []
    for value, label in LEDGER_KIND_FILTERS:
        parameters: dict[str, str] = {"year": str(fiscal_year)}
        if received_month is not None:
            parameters["month"] = str(received_month)
        if value:
            parameters["type"] = value
        links.append(
            LedgerKindLink(
                value=value,
                label=str(label),
                url=f"?{urlencode(parameters)}",
                is_selected=value == selected_kind,
            )
        )
    return links


def _ledger_response(
    request: ProfessionHttpRequest, *, context: dict[str, object]
) -> HttpResponse:
    """Full page, or the totals and the table alone for the HTMX type switches.

    Restoring history (back button) always gets the full page.
    """
    is_partial = (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-History-Restore-Request") != "true"
    )
    template_name = (
        "accounting/includes/ledger_results.html"
        if is_partial
        else "accounting/ledger_entry_list.html"
    )
    response = render(request, template_name, context)
    patch_vary_headers(response, ("HX-Request",))
    return response


def _target_url(*, student: Student | None, payer: Payer | None) -> str:
    """Where to go back to after working on a payment or a month."""
    if student is not None:
        return reverse("students:student_detail", args=[student.pk])
    if payer is not None:
        return reverse("students:payer_detail", args=[payer.pk])
    return reverse("accounting:ledger_entry_list")


# --- Ledger -----------------------------------------------------------------


def _fiscal_year_selected(*, value: str | None, years: list[int], today: date) -> int:
    if value is not None and value.isdigit() and int(value) in years:
        return int(value)
    return today.year


def _received_month_selected(*, value: str | None) -> int | None:
    """The month number asked for, or None for the whole year."""
    if value is not None and value.isdigit() and 1 <= int(value) <= 12:
        return int(value)
    return None


def _ledger_kind_selected(*, value: str | None) -> selectors.LedgerEntryKind | None:
    """The entry type asked for by the switch, or None for every entry."""
    if value in selectors.LedgerEntryKind.values:
        return selectors.LedgerEntryKind(value)
    return None


def _settled_month_selected(
    *, value: str | None, groups: list[selectors.SettledMonthGroup]
) -> date | None:
    """The lesson month asked for (`YYYY-MM`), if the filter offers it."""
    if value is None:
        return None
    for group in groups:
        for month in group.months:
            if month.strftime("%Y-%m") == value:
                return month
    return None


def _ledger_for_settled_month(
    request: ProfessionHttpRequest,
    *,
    settled_month: date,
    context: dict[str, object],
) -> HttpResponse:
    """Payments settling one lesson month: the fiscal filters are set aside."""
    context["settled_month"] = settled_month
    context["entries"] = selectors.ledger_entry_list_for_settled_month(
        profession=request.profession, settled_month=settled_month
    )
    context["income_total"] = selectors.income_for_settled_month(
        profession=request.profession, settled_month=settled_month
    )
    return _ledger_response(request, context=context)


@profession_required
def ledger_entry_list(request: ProfessionHttpRequest) -> HttpResponse:
    """Income received and expenses paid during a fiscal (calendar) year.

    Two month filters exist and are never combined. « Encaissé en » narrows the
    fiscal year to one calendar month: the month income was received or an
    expense was paid. « Mois réglé » is a lesson-year view: every payment
    allocated to that lesson month, whenever it was received, so the fiscal
    year no longer applies and no expense appears.
    """
    today = timezone.localdate()
    fiscal_years = selectors.fiscal_year_list(
        profession=request.profession, today=today
    )
    fiscal_year = _fiscal_year_selected(
        value=request.GET.get("year"), years=fiscal_years, today=today
    )
    months: list[date] = []
    for month_number in range(1, 13):
        months.append(date(fiscal_year, month_number, 1))
    settled_month_groups = selectors.settled_month_groups(profession=request.profession)
    context: dict[str, object] = {
        "page_title": _("Comptabilité"),
        "page_subtitle": _("Recettes reçues et dépenses payées, par année fiscale"),
        "fiscal_years": fiscal_years,
        "fiscal_year": fiscal_year,
        "months": months,
        "settled_month_groups": settled_month_groups,
        "settled_month": None,
        "selected_month": None,
        "kind_links": [],
        "selected_kind": "",
    }
    settled_month = _settled_month_selected(
        value=request.GET.get("settled"), groups=settled_month_groups
    )
    if settled_month is not None:
        return _ledger_for_settled_month(
            request, settled_month=settled_month, context=context
        )

    received_month = _received_month_selected(value=request.GET.get("month"))
    if received_month is not None:
        context["selected_month"] = date(fiscal_year, received_month, 1)
    kind = _ledger_kind_selected(value=request.GET.get("type"))
    selected_kind = ""
    if kind is not None:
        selected_kind = kind.value
    context["selected_kind"] = selected_kind
    context["kind_links"] = _ledger_kind_links(
        fiscal_year=fiscal_year,
        received_month=received_month,
        selected_kind=selected_kind,
    )
    context["entries"] = selectors.ledger_entry_list(
        profession=request.profession,
        fiscal_year=fiscal_year,
        month=received_month,
        kind=kind,
    )
    context["totals"] = selectors.fiscal_totals(
        profession=request.profession,
        fiscal_year=fiscal_year,
        month=received_month,
    )
    context["fiscal_year_totals"] = selectors.fiscal_totals(
        profession=request.profession, fiscal_year=fiscal_year
    )
    return _ledger_response(request, context=context)


# --- Expense categories (« labels ») ----------------------------------------


@profession_required
def expense_category_list(request: ProfessionHttpRequest) -> HttpResponse:
    context = {
        "page_title": _("Labels de dépense"),
        "page_subtitle": _("Le label d'une dépense dit de quel type elle est"),
        "items": selectors.expense_category_list_items(profession=request.profession),
    }
    return render(request, "accounting/expense_category_list.html", context)


def _expense_category_form_response(
    request: ProfessionHttpRequest, *, category: ExpenseCategory | None
) -> HttpResponse:
    if request.method == "POST":
        form = ExpenseCategoryForm(request.POST)
        if form.is_valid():
            name = form.cleaned_data["name"]
            try:
                if category is None:
                    services.expense_category_create(
                        profession=request.profession, name=name
                    )
                else:
                    services.expense_category_update(category=category, name=name)
            except ValidationError as error:
                add_service_errors(form, error)
            else:
                if category is None:
                    messages.success(request, _("Label créé."))
                else:
                    messages.success(request, _("Label mis à jour."))
                return redirect("accounting:expense_category_list")
    elif category is None:
        form = ExpenseCategoryForm()
    else:
        form = ExpenseCategoryForm.for_category(category)
    context = {
        "page_title": _("Nouveau label") if category is None else category.name,
        "page_subtitle": (
            _("Labels de dépense") if category is None else _("Modifier le label")
        ),
        "form": form,
    }
    return render(request, "accounting/expense_category_form.html", context)


@profession_required
def expense_category_create(request: ProfessionHttpRequest) -> HttpResponse:
    return _expense_category_form_response(request, category=None)


@profession_required
def expense_category_update(
    request: ProfessionHttpRequest, category_id: int
) -> HttpResponse:
    category = selectors.expense_category_get(
        profession=request.profession, category_id=category_id
    )
    return _expense_category_form_response(request, category=category)


@profession_required
@require_POST
def expense_category_archive_toggle(
    request: ProfessionHttpRequest, category_id: int
) -> HttpResponse:
    category = selectors.expense_category_get(
        profession=request.profession, category_id=category_id
    )
    if category.is_archived:
        services.expense_category_unarchive(category=category)
        messages.success(request, _("Label réactivé."))
    else:
        services.expense_category_archive(category=category)
        messages.success(request, _("Label archivé."))
    return redirect("accounting:expense_category_list")


@profession_required
@require_POST
def expense_category_delete(
    request: ProfessionHttpRequest, category_id: int
) -> HttpResponse:
    category = selectors.expense_category_get(
        profession=request.profession, category_id=category_id
    )
    try:
        services.expense_category_delete(category=category)
    except ValidationError as error:
        for message in error.messages:
            messages.error(request, message)
    else:
        messages.success(request, _("Label supprimé."))
    return redirect("accounting:expense_category_list")


# --- Expenses ---------------------------------------------------------------


def _expense_category_selected(
    *, value: str | None, categories: QuerySet[ExpenseCategory]
) -> ExpenseCategory | None:
    """The label asked for by the filter, if it belongs to the profession."""
    if value is None or not value.isdigit():
        return None
    return categories.filter(pk=int(value)).first()


def _category_total(
    *, totals: list[selectors.ExpenseCategoryTotal], category: ExpenseCategory
) -> Decimal:
    for total in totals:
        if total.category == category:
            return total.total
    return selectors.ZERO


def _expense_list_url(*, fiscal_year: int) -> str:
    """The expense list opened on the year an expense belongs to."""
    return f"{reverse('accounting:expense_list')}?year={fiscal_year}"


@profession_required
def expense_list(request: ProfessionHttpRequest) -> HttpResponse:
    """Expenses of a fiscal (calendar) year, by the day they were paid, with
    the total of each label."""
    today = timezone.localdate()
    fiscal_years = selectors.fiscal_year_list(
        profession=request.profession, today=today
    )
    fiscal_year = _fiscal_year_selected(
        value=request.GET.get("year"), years=fiscal_years, today=today
    )
    categories = selectors.expense_category_list(profession=request.profession)
    selected_category = _expense_category_selected(
        value=request.GET.get("category"), categories=categories
    )
    category_totals = selectors.expense_totals_by_category(
        profession=request.profession, fiscal_year=fiscal_year
    )
    fiscal_year_expense_total = selectors.expense_total_for_fiscal_year(
        profession=request.profession, fiscal_year=fiscal_year
    )
    if selected_category is None:
        expense_total = fiscal_year_expense_total
    else:
        expense_total = _category_total(
            totals=category_totals, category=selected_category
        )
    context = {
        "page_title": _("Dépenses"),
        "page_subtitle": _("Dépenses de l'activité, par année fiscale et par label"),
        "fiscal_years": fiscal_years,
        "fiscal_year": fiscal_year,
        "categories": categories,
        "has_categories": categories.exists(),
        "selected_category": selected_category,
        "expenses": selectors.expense_list(
            profession=request.profession,
            fiscal_year=fiscal_year,
            category=selected_category,
        ),
        "expense_total": expense_total,
        "fiscal_year_expense_total": fiscal_year_expense_total,
        "category_totals": category_totals,
        "due_occurrences": selectors.recurring_expense_due_list(
            profession=request.profession, today=today
        ),
    }
    return render(request, "accounting/expense_list.html", context)


def _expense_form_response(
    request: ProfessionHttpRequest, *, expense: Expense | None
) -> HttpResponse:
    profession = request.profession
    current_category = expense.category if expense is not None else None
    if request.method == "POST":
        form = ExpenseForm.for_profession(
            profession, data=request.POST, current_category=current_category
        )
        if form.is_valid():
            fields = form.cleaned_data
            try:
                if expense is None:
                    saved = services.expense_create(
                        profession=profession,
                        category=fields["category"],
                        paid_on=fields["paid_on"],
                        amount=fields["amount"],
                        method=fields["method"],
                        description=fields["description"],
                        notes=fields["notes"],
                    )
                else:
                    saved = services.expense_update(
                        expense=expense,
                        category=fields["category"],
                        paid_on=fields["paid_on"],
                        amount=fields["amount"],
                        method=fields["method"],
                        description=fields["description"],
                        notes=fields["notes"],
                    )
            except ValidationError as error:
                add_service_errors(form, error)
            else:
                messages.success(request, _("Dépense enregistrée."))
                return redirect(_expense_list_url(fiscal_year=saved.fiscal_year))
    elif expense is None:
        form = ExpenseForm.for_profession(
            profession, initial={"paid_on": timezone.localdate()}
        )
    else:
        form = ExpenseForm.for_expense(expense)
    has_categories = selectors.expense_category_choice_list(
        profession=profession, include=current_category
    ).exists()
    if expense is None:
        cancel_url = reverse("accounting:expense_list")
    else:
        cancel_url = _expense_list_url(fiscal_year=expense.fiscal_year)
    context = {
        "page_title": _("Nouvelle dépense") if expense is None else expense.description,
        "page_subtitle": _("Dépenses") if expense is None else _("Modifier la dépense"),
        "form": form,
        "has_categories": has_categories,
        "cancel_url": cancel_url,
    }
    return render(request, "accounting/expense_form.html", context)


@profession_required
def expense_create(request: ProfessionHttpRequest) -> HttpResponse:
    return _expense_form_response(request, expense=None)


@profession_required
def expense_update(request: ProfessionHttpRequest, expense_id: int) -> HttpResponse:
    expense = selectors.expense_get(
        profession=request.profession, expense_id=expense_id
    )
    return _expense_form_response(request, expense=expense)


@profession_required
def expense_delete(request: ProfessionHttpRequest, expense_id: int) -> HttpResponse:
    """Confirmation page, then deletion of an expense."""
    expense = selectors.expense_get(
        profession=request.profession, expense_id=expense_id
    )
    back_url = _expense_list_url(fiscal_year=expense.fiscal_year)
    if request.method == "POST":
        services.expense_delete(expense=expense)
        messages.success(request, _("Dépense supprimée."))
        return redirect(back_url)
    context = {
        "page_title": _("Supprimer la dépense"),
        "page_subtitle": _("Dépenses"),
        "expense": expense,
        "cancel_url": back_url,
    }
    return render(request, "accounting/expense_confirm_delete.html", context)


# --- Recurring expenses -----------------------------------------------------


@profession_required
def recurring_expense_list(request: ProfessionHttpRequest) -> HttpResponse:
    """Recurring expenses with their next occurrence and what they cost a year."""
    profession = request.profession
    context = {
        "page_title": _("Dépenses périodiques"),
        "page_subtitle": _("Loyers, abonnements et autres dépenses qui reviennent"),
        "items": selectors.recurring_expense_list_items(
            profession=profession, today=timezone.localdate()
        ),
        "yearly_total": selectors.recurring_expense_yearly_total(profession=profession),
    }
    return render(request, "accounting/recurring_expense_list.html", context)


def _recurring_expense_form_response(
    request: ProfessionHttpRequest, *, recurring_expense: RecurringExpense | None
) -> HttpResponse:
    profession = request.profession
    is_update = recurring_expense is not None
    current_category = (
        recurring_expense.category if recurring_expense is not None else None
    )
    if request.method == "POST":
        form = RecurringExpenseForm.for_profession(
            profession,
            data=request.POST,
            current_category=current_category,
            is_update=is_update,
        )
        if form.is_valid():
            fields = form.cleaned_data
            try:
                if recurring_expense is None:
                    services.recurring_expense_create(
                        profession=profession,
                        category=fields["category"],
                        description=fields["description"],
                        amount=fields["amount"],
                        method=fields["method"],
                        frequency=fields["frequency"],
                        first_due_on=fields["next_due_on"],
                        ends_on=fields["ends_on"],
                        notes=fields["notes"],
                    )
                else:
                    services.recurring_expense_update(
                        recurring_expense=recurring_expense,
                        category=fields["category"],
                        description=fields["description"],
                        amount=fields["amount"],
                        method=fields["method"],
                        frequency=fields["frequency"],
                        next_due_on=fields["next_due_on"],
                        ends_on=fields["ends_on"],
                        notes=fields["notes"],
                    )
            except ValidationError as error:
                add_service_errors(form, error)
            else:
                messages.success(request, _("Dépense périodique enregistrée."))
                return redirect("accounting:recurring_expense_list")
    elif recurring_expense is None:
        form = RecurringExpenseForm.for_profession(
            profession, initial={"next_due_on": timezone.localdate()}
        )
    else:
        form = RecurringExpenseForm.for_recurring_expense(recurring_expense)
    has_categories = selectors.expense_category_choice_list(
        profession=profession, include=current_category
    ).exists()
    context = {
        "page_title": (
            _("Nouvelle dépense périodique")
            if recurring_expense is None
            else recurring_expense.description
        ),
        "page_subtitle": (
            _("Dépenses périodiques")
            if recurring_expense is None
            else _("Modifier la dépense périodique")
        ),
        "form": form,
        "has_categories": has_categories,
    }
    return render(request, "accounting/recurring_expense_form.html", context)


@profession_required
def recurring_expense_create(request: ProfessionHttpRequest) -> HttpResponse:
    return _recurring_expense_form_response(request, recurring_expense=None)


@profession_required
def recurring_expense_update(
    request: ProfessionHttpRequest, recurring_expense_id: int
) -> HttpResponse:
    recurring_expense = selectors.recurring_expense_get(
        profession=request.profession, recurring_expense_id=recurring_expense_id
    )
    return _recurring_expense_form_response(
        request, recurring_expense=recurring_expense
    )


@profession_required
@require_POST
def recurring_expense_delete(
    request: ProfessionHttpRequest, recurring_expense_id: int
) -> HttpResponse:
    recurring_expense = selectors.recurring_expense_get(
        profession=request.profession, recurring_expense_id=recurring_expense_id
    )
    try:
        services.recurring_expense_delete(recurring_expense=recurring_expense)
    except ValidationError as error:
        for message in error.messages:
            messages.error(request, message)
    else:
        messages.success(request, _("Dépense périodique supprimée."))
    return redirect("accounting:recurring_expense_list")


def _posted_due_on(request: ProfessionHttpRequest) -> date | None:
    """The occurrence a POST-only button was shown for, if it can be read."""
    form = OccurrenceReferenceForm(request.POST)
    if not form.is_valid():
        return None
    due_on: date = form.cleaned_data["due_on"]
    return due_on


@profession_required
@require_POST
def recurring_expense_occurrence_record(
    request: ProfessionHttpRequest, recurring_expense_id: int
) -> HttpResponse:
    """Record an occurrence as planned: paid on its due date, for the amount
    and by the method of the recurring expense."""
    recurring_expense = selectors.recurring_expense_get(
        profession=request.profession, recurring_expense_id=recurring_expense_id
    )
    due_on = _posted_due_on(request)
    if due_on is None:
        messages.error(request, _("Cette échéance n'a pas pu être retrouvée."))
        return redirect("accounting:expense_list")
    try:
        expense = services.recurring_expense_occurrence_record(
            recurring_expense=recurring_expense,
            due_on=due_on,
            today=timezone.localdate(),
            paid_on=due_on,
            amount=recurring_expense.amount,
            method=PaymentMethod(recurring_expense.method),
            notes="",
        )
    except ValidationError as error:
        for message in error.messages:
            messages.error(request, message)
        return redirect("accounting:expense_list")
    messages.success(request, _("Dépense enregistrée."))
    return redirect(_expense_list_url(fiscal_year=expense.fiscal_year))


@profession_required
def recurring_expense_occurrence_adjust(
    request: ProfessionHttpRequest, recurring_expense_id: int
) -> HttpResponse:
    """Record an occurrence after correcting the day, the amount or the method."""
    recurring_expense = selectors.recurring_expense_get(
        profession=request.profession, recurring_expense_id=recurring_expense_id
    )
    today = timezone.localdate()
    if request.method == "POST":
        form = RecurringExpenseOccurrenceForm(request.POST)
        if form.is_valid():
            fields = form.cleaned_data
            try:
                expense = services.recurring_expense_occurrence_record(
                    recurring_expense=recurring_expense,
                    due_on=fields["due_on"],
                    today=today,
                    paid_on=fields["paid_on"],
                    amount=fields["amount"],
                    method=fields["method"],
                    notes=fields["notes"],
                )
            except ValidationError as error:
                add_service_errors(form, error)
            else:
                messages.success(request, _("Dépense enregistrée."))
                return redirect(_expense_list_url(fiscal_year=expense.fiscal_year))
    else:
        due_dates = selectors.recurring_expense_due_dates(
            recurring_expense=recurring_expense, today=today
        )
        if not due_dates:
            messages.error(request, _("Aucune échéance n'est à enregistrer."))
            return redirect("accounting:expense_list")
        form = RecurringExpenseOccurrenceForm.for_occurrence(
            recurring_expense=recurring_expense, due_on=due_dates[0]
        )
    context = {
        "page_title": recurring_expense.description,
        "page_subtitle": _("Enregistrer une échéance"),
        "form": form,
        "recurring_expense": recurring_expense,
    }
    return render(request, "accounting/recurring_expense_occurrence_form.html", context)


@profession_required
@require_POST
def recurring_expense_occurrences_record_all(
    request: ProfessionHttpRequest, recurring_expense_id: int
) -> HttpResponse:
    """Record every occurrence fallen due of a recurring expense, as planned."""
    recurring_expense = selectors.recurring_expense_get(
        profession=request.profession, recurring_expense_id=recurring_expense_id
    )
    due_on = _posted_due_on(request)
    if due_on is None:
        messages.error(request, _("Cette échéance n'a pas pu être retrouvée."))
        return redirect("accounting:expense_list")
    try:
        expenses = services.recurring_expense_occurrences_record_all(
            recurring_expense=recurring_expense,
            due_on=due_on,
            today=timezone.localdate(),
        )
    except ValidationError as error:
        for message in error.messages:
            messages.error(request, message)
        return redirect("accounting:expense_list")
    expense_count = len(expenses)
    success_message = ngettext(
        "%(count)d dépense enregistrée.",
        "%(count)d dépenses enregistrées.",
        expense_count,
    ) % {"count": expense_count}
    messages.success(request, success_message)
    # The most recent expense decides which fiscal year the list opens on.
    return redirect(_expense_list_url(fiscal_year=expenses[-1].fiscal_year))


@profession_required
@require_POST
def recurring_expense_occurrence_skip(
    request: ProfessionHttpRequest, recurring_expense_id: int
) -> HttpResponse:
    """Skip an occurrence that was not paid."""
    recurring_expense = selectors.recurring_expense_get(
        profession=request.profession, recurring_expense_id=recurring_expense_id
    )
    due_on = _posted_due_on(request)
    if due_on is None:
        messages.error(request, _("Cette échéance n'a pas pu être retrouvée."))
        return redirect("accounting:expense_list")
    try:
        services.recurring_expense_occurrence_skip(
            recurring_expense=recurring_expense,
            due_on=due_on,
            today=timezone.localdate(),
        )
    except ValidationError as error:
        for message in error.messages:
            messages.error(request, message)
    else:
        messages.success(request, _("Échéance ignorée."))
    return redirect("accounting:expense_list")


# --- Monthly payments -------------------------------------------------------


@dataclass(frozen=True)
class AllocationRow:
    """A line of the allocation table: a month owed and its amount input."""

    month: AllocatableMonth
    field: forms.BoundField
    is_arrear: bool


def _proposal_token(
    *, student: Student | None, payer: Payer | None, amount: Decimal, received_on: date
) -> str:
    """Identifies what an allocation was proposed for.

    Posted back with the allocation: when the payer, the amount or the date
    changed in the meantime, the shares on screen are stale and a new proposal
    is shown instead of saving.
    """
    student_id = student.pk if student is not None else ""
    payer_id = payer.pk if payer is not None else ""
    return f"{student_id}|{payer_id}|{amount}|{received_on.isoformat()}"


def _allocation_rows(
    *,
    months: list[AllocatableMonth],
    allocation_form: AllocationForm,
    student: Student | None,
    payer: Payer | None,
    received_on: date,
) -> list[AllocationRow]:
    target = selectors.payment_target(student=student, payer=payer)
    lesson_year = selectors.lesson_year_for_payment(
        profession=target.profession, received_on=received_on
    )
    rows: list[AllocationRow] = []
    for month in months:
        is_arrear = (
            lesson_year is not None
            and month.expected_payment.month < lesson_year.first_month
        )
        field = allocation_form[AllocationForm.field_name(month.expected_payment)]
        rows.append(AllocationRow(month=month, field=field, is_arrear=is_arrear))
    return rows


def _proposal_initial(proposal: AllocationProposal) -> dict[str, object]:
    initial: dict[str, object] = {}
    for share in proposal.shares:
        initial[AllocationForm.field_name(share.expected_payment)] = share.amount
    return initial


def _payment_form_response(
    request: ProfessionHttpRequest, *, payment: Payment | None
) -> HttpResponse:
    """Create or correct a monthly payment, in two steps on a single page.

    The payment is entered first; the months still owed are then shown with
    the proposed allocation, which the user confirms or corrects by saving.
    """
    profession = request.profession
    allocation_form: AllocationForm | None = None
    proposal: AllocationProposal | None = None
    rows: list[AllocationRow] = []
    token = ""
    is_proposal_refreshed = False
    cancel_url = reverse("accounting:ledger_entry_list")
    if payment is not None:
        cancel_url = _target_url(student=payment.student, payer=payment.payer)

    is_from_bank = payment is not None and payment.is_from_bank
    if request.method == "POST":
        form = PaymentForm.for_profession(profession, data=request.POST)
        if payment is not None and is_from_bank:
            bank_facts_lock(form, payment)
        if form.is_valid():
            student: Student | None = form.cleaned_data["student"]
            payer: Payer | None = form.cleaned_data["payer"]
            amount: Decimal = form.cleaned_data["amount"]
            received_on: date = form.cleaned_data["received_on"]
            months = selectors.allocatable_month_list(
                student=student, payer=payer, exclude_payment=payment
            )
            token = _proposal_token(
                student=student, payer=payer, amount=amount, received_on=received_on
            )
            wants_save = request.POST.get("action") == ACTION_SAVE
            is_token_current = request.POST.get("proposed_for") == token
            if wants_save and is_token_current:
                allocation_form = AllocationForm.for_months(months, data=request.POST)
                if allocation_form.is_valid():
                    allocations = allocation_form.allocation_inputs(months)
                    try:
                        if payment is None:
                            services.payment_create(
                                profession=profession,
                                received_on=received_on,
                                amount=amount,
                                method=form.cleaned_data["method"],
                                notes=form.cleaned_data["notes"],
                                allocations=allocations,
                                student=student,
                                payer=payer,
                            )
                        else:
                            services.payment_update(
                                payment=payment,
                                received_on=received_on,
                                amount=amount,
                                method=form.cleaned_data["method"],
                                notes=form.cleaned_data["notes"],
                                allocations=allocations,
                                student=student,
                                payer=payer,
                            )
                    except ValidationError as error:
                        add_service_errors(form, error)
                    else:
                        messages.success(request, _("Paiement enregistré."))
                        return redirect(_target_url(student=student, payer=payer))
            else:
                is_proposal_refreshed = wants_save
                proposal = selectors.payment_allocation_propose(
                    amount=amount,
                    received_on=received_on,
                    student=student,
                    payer=payer,
                    exclude_payment=payment,
                )
                allocation_form = AllocationForm.for_months(
                    months, initial=_proposal_initial(proposal)
                )
            rows = _allocation_rows(
                months=months,
                allocation_form=allocation_form,
                student=student,
                payer=payer,
                received_on=received_on,
            )
    elif payment is not None:
        form = PaymentForm.for_payment(payment)
        if is_from_bank:
            bank_facts_lock(form, payment)
        months = selectors.allocatable_month_list(
            student=payment.student, payer=payment.payer, exclude_payment=payment
        )
        initial: dict[str, object] = {}
        for allocation in payment.allocations.all():
            field_name = AllocationForm.field_name(allocation.expected_payment)
            initial[field_name] = allocation.amount
        allocation_form = AllocationForm.for_months(months, initial=initial)
        token = _proposal_token(
            student=payment.student,
            payer=payment.payer,
            amount=payment.amount,
            received_on=payment.received_on,
        )
        rows = _allocation_rows(
            months=months,
            allocation_form=allocation_form,
            student=payment.student,
            payer=payment.payer,
            received_on=payment.received_on,
        )
    else:
        initial_payment: dict[str, object] = {
            "received_on": timezone.localdate(),
            "method": PaymentMethod.BANK_TRANSFER,
        }
        student_id = request.GET.get("student", "")
        payer_id = request.GET.get("payer", "")
        if student_id.isdigit():
            initial_student = student_get(
                profession=profession, student_id=int(student_id)
            )
            initial_payment["student"] = initial_student
            cancel_url = _target_url(student=initial_student, payer=None)
        elif payer_id.isdigit():
            initial_payer = payer_get(profession=profession, payer_id=int(payer_id))
            initial_payment["payer"] = initial_payer
            cancel_url = _target_url(student=None, payer=initial_payer)
        form = PaymentForm.for_profession(profession, initial=initial_payment)

    context = {
        "page_title": _("Paiement") if payment else _("Nouveau paiement"),
        "page_subtitle": _("Mensualité d'un élève ou d'une formule famille"),
        "form": form,
        "allocation_form": allocation_form,
        "allocation_rows": rows,
        "proposal": proposal,
        "proposed_for": token,
        "is_proposal_refreshed": is_proposal_refreshed,
        "action_save": ACTION_SAVE,
        "cancel_url": cancel_url,
        "is_from_bank": is_from_bank,
    }
    return render(request, "accounting/payment_form.html", context)


@profession_required
def payment_create(request: ProfessionHttpRequest) -> HttpResponse:
    return _payment_form_response(request, payment=None)


@profession_required
def payment_update(request: ProfessionHttpRequest, payment_id: int) -> HttpResponse:
    payment = selectors.payment_get(
        profession=request.profession, payment_id=payment_id
    )
    if payment.is_one_off:
        return redirect("accounting:one_off_income_update", payment_id=payment.pk)
    return _payment_form_response(request, payment=payment)


@profession_required
def payment_delete(request: ProfessionHttpRequest, payment_id: int) -> HttpResponse:
    """Confirmation page, then deletion of a payment or a one-off income."""
    payment = selectors.payment_get(
        profession=request.profession, payment_id=payment_id
    )
    back_url = _target_url(student=payment.student, payer=payment.payer)
    if request.method == "POST":
        services.payment_delete(payment=payment)
        messages.success(request, _("Paiement supprimé."))
        return redirect(back_url)
    context = {
        "page_title": _("Supprimer le paiement"),
        "page_subtitle": _("Comptabilité"),
        "payment": payment,
        "cancel_url": back_url,
    }
    return render(request, "accounting/payment_confirm_delete.html", context)


# --- One-off income ---------------------------------------------------------


def _one_off_income_response(
    request: ProfessionHttpRequest, *, payment: Payment | None
) -> HttpResponse:
    profession = request.profession
    cancel_url = reverse("accounting:ledger_entry_list")
    if payment is not None:
        cancel_url = _target_url(student=payment.student, payer=None)
    is_from_bank = payment is not None and payment.is_from_bank
    if request.method == "POST":
        form = OneOffIncomeForm.for_profession(profession, data=request.POST)
        if payment is not None and is_from_bank:
            bank_facts_lock(form, payment)
        if form.is_valid():
            student: Student | None = form.cleaned_data["student"]
            try:
                if payment is None:
                    services.one_off_income_create(
                        profession=profession,
                        received_on=form.cleaned_data["received_on"],
                        amount=form.cleaned_data["amount"],
                        method=form.cleaned_data["method"],
                        label=form.cleaned_data["label"],
                        notes=form.cleaned_data["notes"],
                        student=student,
                    )
                else:
                    services.one_off_income_update(
                        payment=payment,
                        received_on=form.cleaned_data["received_on"],
                        amount=form.cleaned_data["amount"],
                        method=form.cleaned_data["method"],
                        label=form.cleaned_data["label"],
                        notes=form.cleaned_data["notes"],
                        student=student,
                    )
            except ValidationError as error:
                add_service_errors(form, error)
            else:
                messages.success(request, _("Recette ponctuelle enregistrée."))
                return redirect(_target_url(student=student, payer=None))
    elif payment is not None:
        form = OneOffIncomeForm.for_payment(payment)
        if is_from_bank:
            bank_facts_lock(form, payment)
    else:
        initial: dict[str, object] = {
            "received_on": timezone.localdate(),
            "method": PaymentMethod.BANK_TRANSFER,
        }
        student_id = request.GET.get("student", "")
        if student_id.isdigit():
            initial_student = student_get(
                profession=profession, student_id=int(student_id)
            )
            initial["student"] = initial_student
            cancel_url = _target_url(student=initial_student, payer=None)
        form = OneOffIncomeForm.for_profession(profession, initial=initial)
    context = {
        "page_title": _("Recette ponctuelle"),
        "page_subtitle": _("Cours à la carte, bon cadeau"),
        "form": form,
        "intro": (
            _(
                "Cette recette vient du relevé bancaire : sa date et son montant "
                "ne se modifient pas."
            )
            if is_from_bank
            else _(
                "Une recette ponctuelle n'est attribuée à aucun mois : elle ne "
                "solde ni mensualité ni arriéré."
            )
        ),
        "submit_label": _("Enregistrer"),
        "cancel_url": cancel_url,
    }
    return render(request, "form_page.html", context)


@profession_required
def one_off_income_create(request: ProfessionHttpRequest) -> HttpResponse:
    return _one_off_income_response(request, payment=None)


@profession_required
def one_off_income_update(
    request: ProfessionHttpRequest, payment_id: int
) -> HttpResponse:
    payment = selectors.payment_get(
        profession=request.profession, payment_id=payment_id
    )
    if not payment.is_one_off:
        raise Http404
    return _one_off_income_response(request, payment=payment)


# --- Expected payments ------------------------------------------------------


def _expected_payment_back_url(expected_payment: ExpectedPayment) -> str:
    return _target_url(student=expected_payment.student, payer=expected_payment.payer)


def _expected_payment_title(expected_payment: ExpectedPayment) -> str:
    return f"{expected_payment.target} · {expected_payment.month:%m.%Y}"


@profession_required
def expected_payment_cancel(
    request: ProfessionHttpRequest, expected_payment_id: int
) -> HttpResponse:
    expected_payment = selectors.expected_payment_get(
        profession=request.profession, expected_payment_id=expected_payment_id
    )
    back_url = _expected_payment_back_url(expected_payment)
    if request.method == "POST":
        form = ExpectedPaymentCancelForm(request.POST)
        if form.is_valid():
            try:
                services.expected_payment_cancel(
                    expected_payment=expected_payment,
                    reason=form.cleaned_data["reason"],
                )
            except ValidationError as error:
                add_service_errors(form, error)
            else:
                messages.success(request, _("Mois annulé."))
                return redirect(back_url)
    else:
        form = ExpectedPaymentCancelForm()
    context = {
        "page_title": _expected_payment_title(expected_payment),
        "page_subtitle": _("Annuler le mois"),
        "form": form,
        "intro": _(
            "Un mois annulé n'est plus dû et n'entre plus dans l'attribution des "
            "paiements. Il reste visible et peut être rétabli."
        ),
        "submit_label": _("Annuler le mois"),
        "cancel_url": back_url,
    }
    return render(request, "form_page.html", context)


@profession_required
@require_POST
def expected_payment_restore(
    request: ProfessionHttpRequest, expected_payment_id: int
) -> HttpResponse:
    expected_payment = selectors.expected_payment_get(
        profession=request.profession, expected_payment_id=expected_payment_id
    )
    back_url = _expected_payment_back_url(expected_payment)
    try:
        services.expected_payment_restore(expected_payment=expected_payment)
    except ValidationError as error:
        for message in error.messages:
            messages.error(request, message)
    else:
        messages.success(request, _("Mois rétabli."))
    return redirect(back_url)


@profession_required
def expected_payment_amount_update(
    request: ProfessionHttpRequest, expected_payment_id: int
) -> HttpResponse:
    expected_payment = selectors.expected_payment_get(
        profession=request.profession, expected_payment_id=expected_payment_id
    )
    back_url = _expected_payment_back_url(expected_payment)
    if request.method == "POST":
        form = ExpectedPaymentAmountForm(request.POST)
        if form.is_valid():
            try:
                services.expected_payment_amount_update(
                    expected_payment=expected_payment,
                    amount=form.cleaned_data["amount"],
                )
            except ValidationError as error:
                add_service_errors(form, error)
            else:
                messages.success(request, _("Montant attendu modifié."))
                return redirect(back_url)
    else:
        form = ExpectedPaymentAmountForm(initial={"amount": expected_payment.amount})
    context = {
        "page_title": _expected_payment_title(expected_payment),
        "page_subtitle": _("Modifier le montant attendu"),
        "form": form,
        "intro": _(
            "Un montant modifié à la main n'est plus recalculé automatiquement, "
            "même si la formule change."
        ),
        "submit_label": _("Enregistrer"),
        "cancel_url": back_url,
    }
    return render(request, "form_page.html", context)
