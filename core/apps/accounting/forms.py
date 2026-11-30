from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Self

from django import forms
from django.http import QueryDict
from django.utils.translation import gettext_lazy as _
from django_stubs_ext import StrOrPromise

from core.apps.accounts.models import Profession
from core.apps.students.models import Payer, Student
from core.apps.students.selectors import payer_list, student_list
from core.utils.forms import validate_rounded_to_five_centimes
from core.utils.money import ROUNDING_STEP

from .models import (
    ExpectedPayment,
    Expense,
    ExpenseCategory,
    Payment,
    PaymentMethod,
    RecurringExpense,
)
from .selectors import AllocatableMonth, expense_category_choice_list
from .services import AllocationInput

# Amounts are rounded to 5 centimes, so the smallest amount is 0.05. The
# browser counts steps from `min`: a minimum of 0.01 with a step of 0.05 only
# accepted 0.01, 0.06, 0.11... and refused 15.00.
MINIMUM_AMOUNT = ROUNDING_STEP


def _amount_field(
    *, label: StrOrPromise, min_value: Decimal = MINIMUM_AMOUNT
) -> forms.DecimalField:
    return forms.DecimalField(
        label=label,
        max_digits=10,
        decimal_places=2,
        min_value=min_value,
        validators=[validate_rounded_to_five_centimes],
        widget=forms.NumberInput(
            attrs={"class": "form-control", "step": str(ROUNDING_STEP)}
        ),
    )


def _date_field(
    *, label: StrOrPromise, required: bool = True, help_text: StrOrPromise = ""
) -> forms.DateField:
    return forms.DateField(
        label=label,
        required=required,
        help_text=help_text,
        widget=forms.DateInput(
            format="%Y-%m-%d", attrs={"class": "form-control", "type": "date"}
        ),
    )


def _method_field() -> forms.ChoiceField:
    return forms.ChoiceField(
        label=_("Mode de paiement"),
        choices=PaymentMethod.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )


def _notes_field() -> forms.CharField:
    return forms.CharField(
        label=_("Notes"),
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )


def bank_facts_lock(form: forms.Form, payment: Payment) -> None:
    """Show the day and the amount of a payment without letting them change.

    Business rule (SPECS « Import et vérification des paiements »): a payment
    that comes from the bank keeps the day and the amount of the statement. A
    disabled field ignores what is posted and keeps its initial value.
    """
    locked_values: dict[str, object] = {
        "received_on": payment.received_on,
        "amount": payment.amount,
    }
    for name, value in locked_values.items():
        field = form.fields[name]
        field.disabled = True
        field.initial = value


class PaymentForm(forms.Form):
    """A monthly payment: who paid, when, how much. Months are chosen below it."""

    student = forms.ModelChoiceField(
        queryset=Student.objects.none(),
        label=_("Élève"),
        required=False,
        empty_label=_("Aucun"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    payer = forms.ModelChoiceField(
        queryset=Payer.objects.none(),
        label=_("Payeur (formule famille)"),
        required=False,
        empty_label=_("Aucun"),
        help_text=_(
            "À choisir à la place de l'élève lorsque le versement règle une "
            "formule famille."
        ),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    received_on = _date_field(label=_("Date de réception"))
    amount = _amount_field(label=_("Montant (CHF)"))
    method = _method_field()
    notes = _notes_field()

    @classmethod
    def for_profession(
        cls,
        profession: Profession,
        *,
        data: QueryDict | None = None,
        initial: dict[str, object] | None = None,
    ) -> Self:
        """A form whose student and payer choices are limited to the profession."""
        form = cls(data=data, initial=initial)
        student_field = form.fields["student"]
        if isinstance(student_field, forms.ModelChoiceField):
            student_field.queryset = student_list(profession=profession)
        payer_field = form.fields["payer"]
        if isinstance(payer_field, forms.ModelChoiceField):
            payer_field.queryset = payer_list(profession=profession)
        return form

    @classmethod
    def for_payment(cls, payment: Payment) -> Self:
        initial: dict[str, object] = {
            "student": payment.student,
            "payer": payment.payer,
            "received_on": payment.received_on,
            "amount": payment.amount,
            "method": payment.method,
            "notes": payment.notes,
        }
        return cls.for_profession(payment.profession, initial=initial)

    def clean_method(self) -> PaymentMethod:
        return PaymentMethod(self.cleaned_data["method"])

    def clean(self) -> dict[str, object] | None:
        cleaned_data = super().clean()
        if cleaned_data is None:
            return None
        has_student = cleaned_data.get("student") is not None
        has_payer = cleaned_data.get("payer") is not None
        if has_student == has_payer and not self.errors:
            raise forms.ValidationError(
                _(
                    "Choisissez un élève, ou un payeur pour une formule famille, "
                    "mais pas les deux : un paiement concerne une seule personne."
                ),
                code="single_target",
            )
        return cleaned_data


class AllocationForm(forms.Form):
    """One optional amount per month still owed by the student or payer."""

    @staticmethod
    def field_name(expected_payment: ExpectedPayment) -> str:
        return f"month_{expected_payment.pk}"

    @classmethod
    def for_months(
        cls,
        months: Sequence[AllocatableMonth],
        *,
        data: QueryDict | None = None,
        initial: dict[str, object] | None = None,
    ) -> Self:
        form = cls(data=data, initial=initial)
        for month in months:
            form.fields[cls.field_name(month.expected_payment)] = forms.DecimalField(
                label=f"{month.expected_payment.month:%m.%Y}",
                required=False,
                max_digits=10,
                decimal_places=2,
                min_value=Decimal("0"),
                max_value=month.remaining,
                widget=forms.NumberInput(
                    attrs={"class": "form-control form-control-sm", "step": "0.05"}
                ),
            )
        return form

    def allocation_inputs(
        self, months: Sequence[AllocatableMonth]
    ) -> list[AllocationInput]:
        """The shares entered by the user, once the form is valid."""
        inputs: list[AllocationInput] = []
        for month in months:
            amount = self.cleaned_data.get(self.field_name(month.expected_payment))
            if amount is None or amount <= Decimal("0"):
                continue
            inputs.append(
                AllocationInput(expected_payment=month.expected_payment, amount=amount)
            )
        return inputs


class OneOffIncomeForm(forms.Form):
    """A one-off income: a single lesson or a gift voucher, entered freely."""

    label = forms.CharField(
        label=_("Libellé"),
        max_length=200,
        help_text=_("Par exemple « Bon cadeau 5 cours » ou « Cours à la carte »."),
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    received_on = _date_field(label=_("Date de réception"))
    amount = _amount_field(label=_("Montant (CHF)"))
    method = _method_field()
    student = forms.ModelChoiceField(
        queryset=Student.objects.none(),
        label=_("Élève"),
        required=False,
        empty_label=_("Aucun"),
        help_text=_(
            "Facultatif. Rattachée à un élève, la recette apparaît sur sa fiche."
        ),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    notes = _notes_field()

    @classmethod
    def for_profession(
        cls,
        profession: Profession,
        *,
        data: QueryDict | None = None,
        initial: dict[str, object] | None = None,
    ) -> Self:
        form = cls(data=data, initial=initial)
        student_field = form.fields["student"]
        if isinstance(student_field, forms.ModelChoiceField):
            student_field.queryset = student_list(profession=profession)
        return form

    @classmethod
    def for_payment(cls, payment: Payment) -> Self:
        initial: dict[str, object] = {
            "label": payment.label,
            "received_on": payment.received_on,
            "amount": payment.amount,
            "method": payment.method,
            "student": payment.student,
            "notes": payment.notes,
        }
        return cls.for_profession(payment.profession, initial=initial)

    def clean_method(self) -> PaymentMethod:
        return PaymentMethod(self.cleaned_data["method"])


class ExpectedPaymentCancelForm(forms.Form):
    reason = forms.CharField(
        label=_("Motif"),
        max_length=200,
        required=False,
        help_text=_("Facultatif, par exemple « accident » ou « absence forcée »."),
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )


class ExpectedPaymentAmountForm(forms.Form):
    amount = _amount_field(label=_("Montant attendu (CHF)"), min_value=Decimal("0"))


class ExpenseCategoryForm(forms.Form):
    """A label of expense (« Informatique », « Publicité »)."""

    name = forms.CharField(
        label=_("Nom du label"),
        max_length=100,
        help_text=_("Par exemple « Informatique », « Publicité » ou « Matériel »."),
        widget=forms.TextInput(attrs={"class": "form-control", "autofocus": True}),
    )

    @classmethod
    def for_category(cls, category: ExpenseCategory) -> Self:
        return cls(initial={"name": category.name})


class ExpenseForm(forms.Form):
    """An expense: what for, under which label, when it was paid, how much, how."""

    description = forms.CharField(
        label=_("Description"),
        max_length=200,
        help_text=_("Par exemple « Abonnement logiciel » ou « Jeu de cordes »."),
        widget=forms.TextInput(attrs={"class": "form-control", "autofocus": True}),
    )
    category = forms.ModelChoiceField(
        queryset=ExpenseCategory.objects.none(),
        label=_("Label"),
        empty_label=_("Choisir un label"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    paid_on = _date_field(label=_("Date de paiement"))
    amount = _amount_field(label=_("Montant (CHF)"))
    method = _method_field()
    notes = _notes_field()

    @classmethod
    def for_profession(
        cls,
        profession: Profession,
        *,
        data: QueryDict | None = None,
        initial: dict[str, object] | None = None,
        current_category: ExpenseCategory | None = None,
    ) -> Self:
        """A form offering the profession's active labels, plus the label the
        expense being edited already carries."""
        form = cls(data=data, initial=initial)
        category_field = form.fields["category"]
        if isinstance(category_field, forms.ModelChoiceField):
            category_field.queryset = expense_category_choice_list(
                profession=profession, include=current_category
            )
        return form

    @classmethod
    def for_expense(cls, expense: Expense) -> Self:
        initial: dict[str, object] = {
            "description": expense.description,
            "category": expense.category,
            "paid_on": expense.paid_on,
            "amount": expense.amount,
            "method": expense.method,
            "notes": expense.notes,
        }
        return cls.for_profession(
            expense.profession, initial=initial, current_category=expense.category
        )

    def clean_method(self) -> PaymentMethod:
        return PaymentMethod(self.cleaned_data["method"])


class RecurringExpenseForm(forms.Form):
    """A recurring expense: what comes back, how often, from when, until when."""

    description = forms.CharField(
        label=_("Description"),
        max_length=200,
        help_text=_("Par exemple « Loyer de la salle » ou « Abonnement logiciel »."),
        widget=forms.TextInput(attrs={"class": "form-control", "autofocus": True}),
    )
    category = forms.ModelChoiceField(
        queryset=ExpenseCategory.objects.none(),
        label=_("Label"),
        empty_label=_("Choisir un label"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    amount = _amount_field(label=_("Montant de chaque échéance (CHF)"))
    method = _method_field()
    frequency = forms.ChoiceField(
        label=_("Périodicité"),
        choices=RecurringExpense.Frequency.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    next_due_on = _date_field(
        label=_("Première échéance"),
        help_text=_(
            "Les échéances suivantes tombent le même jour du mois. Avec une date déjà "
            "passée, toutes les échéances depuis ce jour vous sont proposées."
        ),
    )
    ends_on = _date_field(
        label=_("Date de fin"),
        required=False,
        help_text=_(
            "Laissez vide tant que la dépense continue. Plus aucune échéance n'est "
            "proposée après cette date."
        ),
    )
    notes = _notes_field()

    @classmethod
    def for_profession(
        cls,
        profession: Profession,
        *,
        data: QueryDict | None = None,
        initial: dict[str, object] | None = None,
        current_category: ExpenseCategory | None = None,
        is_update: bool = False,
    ) -> Self:
        """A form offering the profession's active labels, plus the label the
        recurring expense being edited already carries."""
        form = cls(data=data, initial=initial)
        category_field = form.fields["category"]
        if isinstance(category_field, forms.ModelChoiceField):
            category_field.queryset = expense_category_choice_list(
                profession=profession, include=current_category
            )
        if is_update:
            # Once created, the date shown is the oldest occurrence still waiting.
            next_due_on_field = form.fields["next_due_on"]
            next_due_on_field.label = _("Prochaine échéance")
            next_due_on_field.help_text = _(
                "La plus ancienne échéance ni enregistrée ni ignorée. Les suivantes "
                "tombent le même jour du mois."
            )
        return form

    @classmethod
    def for_recurring_expense(cls, recurring_expense: RecurringExpense) -> Self:
        initial: dict[str, object] = {
            "description": recurring_expense.description,
            "category": recurring_expense.category,
            "amount": recurring_expense.amount,
            "method": recurring_expense.method,
            "frequency": recurring_expense.frequency,
            "next_due_on": recurring_expense.next_due_on,
            "ends_on": recurring_expense.ends_on,
            "notes": recurring_expense.notes,
        }
        return cls.for_profession(
            recurring_expense.profession,
            initial=initial,
            current_category=recurring_expense.category,
            is_update=True,
        )

    def clean_method(self) -> PaymentMethod:
        return PaymentMethod(self.cleaned_data["method"])

    def clean_frequency(self) -> RecurringExpense.Frequency:
        return RecurringExpense.Frequency(self.cleaned_data["frequency"])


class OccurrenceReferenceForm(forms.Form):
    """Names the occurrence a button was shown for, so a stale page or a double
    click cannot act on the following one."""

    due_on = forms.DateField(widget=forms.HiddenInput)


class RecurringExpenseOccurrenceForm(OccurrenceReferenceForm):
    """What may differ from the recurring expense when an occurrence is
    recorded: the day it was paid, the amount, the payment method."""

    paid_on = _date_field(label=_("Date de paiement"))
    amount = _amount_field(label=_("Montant (CHF)"))
    method = _method_field()
    notes = _notes_field()

    @classmethod
    def for_occurrence(
        cls, *, recurring_expense: RecurringExpense, due_on: date
    ) -> Self:
        initial: dict[str, object] = {
            "due_on": due_on,
            "paid_on": due_on,
            "amount": recurring_expense.amount,
            "method": recurring_expense.method,
        }
        return cls(initial=initial)

    def clean_method(self) -> PaymentMethod:
        return PaymentMethod(self.cleaned_data["method"])
