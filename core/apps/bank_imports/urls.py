from django.urls import path

from . import views

app_name = "bank_imports"

urlpatterns = [
    path("", views.bank_statement_list, name="bank_statement_list"),
    path(
        "transactions/",
        views.bank_transaction_list,
        name="bank_transaction_list",
    ),
    path(
        "transactions/<int:bank_transaction_id>/",
        views.bank_transaction_verify,
        name="bank_transaction_verify",
    ),
    path(
        "transactions/<int:bank_transaction_id>/link/<int:payment_id>/",
        views.payment_match_link,
        name="payment_match_link",
    ),
    path(
        "transactions/<int:bank_transaction_id>/non-professional/",
        views.bank_transaction_mark_non_professional,
        name="bank_transaction_mark_non_professional",
    ),
    path(
        "transactions/<int:bank_transaction_id>/professional/",
        views.bank_transaction_mark_professional,
        name="bank_transaction_mark_professional",
    ),
    path(
        "payments/<int:payment_id>/unlink/",
        views.payment_match_unlink,
        name="payment_match_unlink",
    ),
]
