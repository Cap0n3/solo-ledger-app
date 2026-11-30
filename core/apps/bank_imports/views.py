from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django.views.decorators.http import require_POST

from core.apps.accounting.selectors import payment_get
from core.apps.accounts.decorators import profession_required
from core.apps.accounts.types import ProfessionHttpRequest
from core.utils.forms import add_service_errors

from . import selectors, services
from .forms import (
    BankOneOffIncomeForm,
    BankStatementUploadForm,
    PaymentMatchForm,
    sender_name_guess,
    target_value,
)
from .models import BankTransaction
from .selectors import BankTransactionStatus

ACTION_MATCH = "match"
ACTION_ONE_OFF = "one_off"


def _transaction_list_url(*, status: BankTransactionStatus) -> str:
    return f"{reverse('bank_imports:bank_transaction_list')}?status={status.value}"


def _status_selected(*, value: str | None) -> BankTransactionStatus:
    if value in BankTransactionStatus.values:
        return BankTransactionStatus(value)
    return BankTransactionStatus.TO_VERIFY


def _statement_list_response(
    request: ProfessionHttpRequest, *, form: BankStatementUploadForm
) -> HttpResponse:
    context = {
        "page_title": _("Import bancaire"),
        "page_subtitle": _("Import des relevés CSV et vérification des transactions"),
        "form": form,
        "statements": selectors.bank_statement_list(profession=request.profession),
        "counts": selectors.bank_transaction_status_counts(
            profession=request.profession
        ),
    }
    return render(request, "bank_imports/bank_statement_list.html", context)


def _import_summary(result: services.BankStatementImportResult) -> str:
    """One sentence saying what the import did with the file.

    Counts at zero are left out, so the sentence only names what happened.
    """
    counted_parts = (
        (
            result.matched_count,
            ngettext(
                "%(count)d paiement attribué automatiquement",
                "%(count)d paiements attribués automatiquement",
                result.matched_count,
            ),
        ),
        (
            result.to_verify_count,
            ngettext(
                "%(count)d transaction à vérifier",
                "%(count)d transactions à vérifier",
                result.to_verify_count,
            ),
        ),
        (
            result.non_professional_count,
            ngettext(
                "%(count)d crédit non professionnel",
                "%(count)d crédits non professionnels",
                result.non_professional_count,
            ),
        ),
        (
            result.ignored_debit_count,
            ngettext(
                "%(count)d débit ignoré",
                "%(count)d débits ignorés",
                result.ignored_debit_count,
            ),
        ),
        (
            result.duplicate_count,
            ngettext(
                "%(count)d transaction déjà importée",
                "%(count)d transactions déjà importées",
                result.duplicate_count,
            ),
        ),
    )
    parts: list[str] = []
    for count, text in counted_parts:
        if count > 0:
            parts.append(text % {"count": count})
    if not parts:
        return str(_("Relevé importé. Il ne contenait aucune transaction."))
    return str(_("Relevé importé. ")) + ", ".join(parts) + "."


@profession_required
def bank_statement_list(request: ProfessionHttpRequest) -> HttpResponse:
    """Upload a statement and see the ones already imported."""
    if request.method != "POST":
        return _statement_list_response(request, form=BankStatementUploadForm())
    form = BankStatementUploadForm(request.POST, request.FILES)
    if form.is_valid():
        statement_file = form.cleaned_data["statement"]
        try:
            result = services.bank_statement_import(
                profession=request.profession,
                file_name=statement_file.name or "",
                content=statement_file.read(),
            )
        except ValidationError as error:
            add_service_errors(form, error)
        else:
            messages.success(request, _import_summary(result))
            return redirect(
                _transaction_list_url(status=BankTransactionStatus.TO_VERIFY)
            )
    return _statement_list_response(request, form=form)


@profession_required
def bank_transaction_list(request: ProfessionHttpRequest) -> HttpResponse:
    """Bank transactions in one status: to verify, matched or non-professional."""
    status = _status_selected(value=request.GET.get("status"))
    counts = selectors.bank_transaction_status_counts(profession=request.profession)
    tabs = (
        (BankTransactionStatus.TO_VERIFY, _("À vérifier"), counts.to_verify),
        (BankTransactionStatus.MATCHED, _("Attribuées"), counts.matched),
        (
            BankTransactionStatus.NON_PROFESSIONAL,
            _("Non professionnelles"),
            counts.non_professional,
        ),
    )
    context = {
        "page_title": _("Transactions bancaires"),
        "page_subtitle": _("Crédits importés depuis vos relevés"),
        "status": status,
        "tabs": tabs,
        "transactions": selectors.bank_transaction_list(
            profession=request.profession, status=status
        ),
    }
    return render(request, "bank_imports/bank_transaction_list.html", context)


def _match_form_initial(
    *, bank_transaction: BankTransaction, analysis: selectors.TransactionAnalysis
) -> dict[str, object]:
    """The first line proposes the recognised target for the whole amount."""
    initial: dict[str, object] = {
        PaymentMatchForm.amount_field(0): bank_transaction.rounded_amount,
        "alias_name": sender_name_guess(bank_transaction),
    }
    target = analysis.single_target
    if target is not None:
        initial[PaymentMatchForm.target_field(0)] = target_value(target)
    return initial


@profession_required
def bank_transaction_verify(
    request: ProfessionHttpRequest, bank_transaction_id: int
) -> HttpResponse:
    """Decide what a bank transaction is: one or several student payments, a
    one-off income, or nothing professional."""
    profession = request.profession
    bank_transaction = selectors.bank_transaction_get(
        profession=profession, bank_transaction_id=bank_transaction_id
    )
    status = selectors.bank_transaction_status(bank_transaction=bank_transaction)
    if status == BankTransactionStatus.MATCHED:
        messages.info(request, _("Cette transaction est déjà attribuée."))
        return redirect(_transaction_list_url(status=BankTransactionStatus.MATCHED))
    analysis = selectors.bank_transaction_analysis(bank_transaction=bank_transaction)
    match_initial = _match_form_initial(
        bank_transaction=bank_transaction, analysis=analysis
    )
    match_form = PaymentMatchForm.for_profession(profession, initial=match_initial)
    one_off_form = BankOneOffIncomeForm.for_profession(profession)
    action = request.POST.get("action") if request.method == "POST" else None
    if action == ACTION_MATCH:
        match_form = PaymentMatchForm.for_profession(profession, data=request.POST)
        if match_form.is_valid():
            try:
                payments = services.payment_match_confirm(
                    bank_transaction=bank_transaction,
                    lines=match_form.cleaned_data["lines"],
                    alias_name=match_form.cleaned_data["alias_to_remember"],
                )
            except ValidationError as error:
                add_service_errors(match_form, error)
            else:
                success_message = ngettext(
                    "%(count)d paiement enregistré.",
                    "%(count)d paiements enregistrés.",
                    len(payments),
                ) % {"count": len(payments)}
                messages.success(request, success_message)
                return redirect(
                    _transaction_list_url(status=BankTransactionStatus.TO_VERIFY)
                )
    elif action == ACTION_ONE_OFF:
        one_off_form = BankOneOffIncomeForm.for_profession(
            profession, data=request.POST
        )
        if one_off_form.is_valid():
            try:
                services.bank_transaction_record_one_off(
                    bank_transaction=bank_transaction,
                    label=one_off_form.cleaned_data["label"],
                    student=one_off_form.cleaned_data["student"],
                )
            except ValidationError as error:
                add_service_errors(one_off_form, error)
            else:
                messages.success(request, _("Recette ponctuelle enregistrée."))
                return redirect(
                    _transaction_list_url(status=BankTransactionStatus.TO_VERIFY)
                )
    context = {
        "page_title": _("Vérifier une transaction"),
        "page_subtitle": _("Import bancaire"),
        "bank_transaction": bank_transaction,
        "status": status,
        "analysis": analysis,
        "match_form": match_form,
        "one_off_form": one_off_form,
        "action_match": ACTION_MATCH,
        "action_one_off": ACTION_ONE_OFF,
        "back_url": _transaction_list_url(status=status),
    }
    return render(request, "bank_imports/bank_transaction_verify.html", context)


@profession_required
@require_POST
def payment_match_link(
    request: ProfessionHttpRequest, bank_transaction_id: int, payment_id: int
) -> HttpResponse:
    """« C'est ce paiement »: link a payment entered by hand, create nothing."""
    bank_transaction = selectors.bank_transaction_get(
        profession=request.profession, bank_transaction_id=bank_transaction_id
    )
    payment = payment_get(profession=request.profession, payment_id=payment_id)
    try:
        services.payment_match_link(bank_transaction=bank_transaction, payment=payment)
    except ValidationError as error:
        for message in error.messages:
            messages.error(request, message)
        return redirect(
            "bank_imports:bank_transaction_verify",
            bank_transaction_id=bank_transaction.pk,
        )
    messages.success(request, _("Transaction reliée au paiement existant."))
    return redirect(_transaction_list_url(status=BankTransactionStatus.TO_VERIFY))


@profession_required
@require_POST
def payment_match_unlink(
    request: ProfessionHttpRequest, payment_id: int
) -> HttpResponse:
    """Detach a payment from its bank transaction, which waits again."""
    payment = payment_get(profession=request.profession, payment_id=payment_id)
    services.payment_match_unlink(payment=payment)
    messages.success(
        request,
        _("Paiement détaché. La transaction est de nouveau à vérifier."),
    )
    return redirect(_transaction_list_url(status=BankTransactionStatus.TO_VERIFY))


@profession_required
@require_POST
def bank_transaction_mark_non_professional(
    request: ProfessionHttpRequest, bank_transaction_id: int
) -> HttpResponse:
    bank_transaction = selectors.bank_transaction_get(
        profession=request.profession, bank_transaction_id=bank_transaction_id
    )
    try:
        services.bank_transaction_mark_non_professional(
            bank_transaction=bank_transaction
        )
    except ValidationError as error:
        for message in error.messages:
            messages.error(request, message)
    else:
        messages.success(request, _("Transaction classée non professionnelle."))
    return redirect(_transaction_list_url(status=BankTransactionStatus.TO_VERIFY))


@profession_required
@require_POST
def bank_transaction_mark_professional(
    request: ProfessionHttpRequest, bank_transaction_id: int
) -> HttpResponse:
    """Bring a non-professional credit back and open it for verification."""
    bank_transaction = selectors.bank_transaction_get(
        profession=request.profession, bank_transaction_id=bank_transaction_id
    )
    services.bank_transaction_mark_professional(bank_transaction=bank_transaction)
    return redirect(
        "bank_imports:bank_transaction_verify", bank_transaction_id=bank_transaction.pk
    )
