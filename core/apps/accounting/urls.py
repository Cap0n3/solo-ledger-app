from django.urls import path

from . import views

app_name = "accounting"

urlpatterns = [
    path("", views.ledger_entry_list, name="ledger_entry_list"),
    path("payments/new/", views.payment_create, name="payment_create"),
    path(
        "payments/<int:payment_id>/edit/", views.payment_update, name="payment_update"
    ),
    path(
        "payments/<int:payment_id>/delete/",
        views.payment_delete,
        name="payment_delete",
    ),
    path("income/new/", views.one_off_income_create, name="one_off_income_create"),
    path(
        "income/<int:payment_id>/edit/",
        views.one_off_income_update,
        name="one_off_income_update",
    ),
    path(
        "expected-payments/<int:expected_payment_id>/cancel/",
        views.expected_payment_cancel,
        name="expected_payment_cancel",
    ),
    path(
        "expected-payments/<int:expected_payment_id>/restore/",
        views.expected_payment_restore,
        name="expected_payment_restore",
    ),
    path(
        "expected-payments/<int:expected_payment_id>/amount/",
        views.expected_payment_amount_update,
        name="expected_payment_amount_update",
    ),
    path("expenses/", views.expense_list, name="expense_list"),
    path("expenses/new/", views.expense_create, name="expense_create"),
    path(
        "expenses/<int:expense_id>/edit/", views.expense_update, name="expense_update"
    ),
    path(
        "expenses/<int:expense_id>/delete/",
        views.expense_delete,
        name="expense_delete",
    ),
    path(
        "expenses/categories/",
        views.expense_category_list,
        name="expense_category_list",
    ),
    path(
        "expenses/categories/new/",
        views.expense_category_create,
        name="expense_category_create",
    ),
    path(
        "expenses/categories/<int:category_id>/edit/",
        views.expense_category_update,
        name="expense_category_update",
    ),
    path(
        "expenses/categories/<int:category_id>/archive/",
        views.expense_category_archive_toggle,
        name="expense_category_archive_toggle",
    ),
    path(
        "expenses/categories/<int:category_id>/delete/",
        views.expense_category_delete,
        name="expense_category_delete",
    ),
    path(
        "expenses/recurring/",
        views.recurring_expense_list,
        name="recurring_expense_list",
    ),
    path(
        "expenses/recurring/new/",
        views.recurring_expense_create,
        name="recurring_expense_create",
    ),
    path(
        "expenses/recurring/<int:recurring_expense_id>/edit/",
        views.recurring_expense_update,
        name="recurring_expense_update",
    ),
    path(
        "expenses/recurring/<int:recurring_expense_id>/delete/",
        views.recurring_expense_delete,
        name="recurring_expense_delete",
    ),
    path(
        "expenses/recurring/<int:recurring_expense_id>/record/",
        views.recurring_expense_occurrence_record,
        name="recurring_expense_occurrence_record",
    ),
    path(
        "expenses/recurring/<int:recurring_expense_id>/record/adjust/",
        views.recurring_expense_occurrence_adjust,
        name="recurring_expense_occurrence_adjust",
    ),
    path(
        "expenses/recurring/<int:recurring_expense_id>/record-all/",
        views.recurring_expense_occurrences_record_all,
        name="recurring_expense_occurrences_record_all",
    ),
    path(
        "expenses/recurring/<int:recurring_expense_id>/skip/",
        views.recurring_expense_occurrence_skip,
        name="recurring_expense_occurrence_skip",
    ),
]
