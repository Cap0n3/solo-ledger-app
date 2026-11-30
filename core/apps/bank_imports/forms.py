from decimal import Decimal
from typing import Self

from django import forms
from django.core.files.uploadedfile import UploadedFile
from django.http import QueryDict
from django.utils.translation import gettext_lazy as _

from core.apps.accounts.models import Profession
from core.apps.students.models import Payer, Student
from core.apps.students.selectors import payer_list, student_list
from core.utils.forms import validate_rounded_to_five_centimes
from core.utils.money import ROUNDING_STEP

from .models import BankTransaction
from .services import MatchLine

STATEMENT_MAX_BYTES = 2 * 1024 * 1024
# A transfer rarely covers more than a few students.
MATCH_LINE_COUNT = 3
STUDENT_PREFIX = "student"
PAYER_PREFIX = "payer"


class BankStatementUploadForm(forms.Form):
    """The statement file exported from the bank."""

    statement = forms.FileField(
        label=_("Fichier du relevé (CSV)"),
        help_text=_(
            "L'export des mouvements de votre compte. Seuls les crédits sont "
            "retenus ; le fichier lui-même n'est pas conservé."
        ),
        widget=forms.ClearableFileInput(
            attrs={"class": "form-control", "accept": ".csv,text/csv"}
        ),
    )

    def clean_statement(self) -> UploadedFile[bytes]:
        statement: UploadedFile[bytes] = self.cleaned_data["statement"]
        if statement.size is not None and statement.size > STATEMENT_MAX_BYTES:
            raise forms.ValidationError(
                _("Ce fichier est trop volumineux (2 Mo au plus)."),
                code="statement_too_large",
            )
        return statement


def target_value(target: Student | Payer) -> str:
    """The value of a student or a payer in the target select."""
    prefix = STUDENT_PREFIX if isinstance(target, Student) else PAYER_PREFIX
    return f"{prefix}:{target.pk}"


class PaymentMatchForm(forms.Form):
    """Who a bank transaction pays for: one line per payment to create.

    Every line names a student or a payer and an amount; empty lines are left
    out. The choices come from the profession, so a foreign id is a field
    error.
    """

    remember_name = forms.BooleanField(
        label=_("Retenir ce nom pour les prochains imports"),
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    alias_name = forms.CharField(
        label=_("Nom de l'expéditeur"),
        required=False,
        max_length=150,
        help_text=_(
            "Tel qu'il apparaît sur le virement, sans l'adresse. Il s'ajoutera aux "
            "noms de référence de l'élève ou de son payeur."
        ),
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )

    @classmethod
    def for_profession(
        cls,
        profession: Profession,
        *,
        data: QueryDict | None = None,
        initial: dict[str, object] | None = None,
    ) -> Self:
        form = cls(data=data, initial=initial)
        students = list(student_list(profession=profession))
        payers = list(payer_list(profession=profession))
        form._targets = {}
        student_choices: list[tuple[str, str]] = []
        for student in students:
            value = target_value(student)
            form._targets[value] = student
            student_choices.append((value, student.full_name))
        payer_choices: list[tuple[str, str]] = []
        for payer in payers:
            value = target_value(payer)
            form._targets[value] = payer
            payer_choices.append((value, payer.name))
        choices: list[tuple[str, object]] = [("", _("Choisir"))]
        if student_choices:
            choices.append((str(_("Élèves")), student_choices))
        if payer_choices:
            choices.append((str(_("Payeurs (formule famille)")), payer_choices))
        for index in range(MATCH_LINE_COUNT):
            form.fields[cls.target_field(index)] = forms.ChoiceField(
                label=_("Élève ou payeur"),
                required=False,
                choices=choices,
                widget=forms.Select(attrs={"class": "form-select"}),
            )
            form.fields[cls.amount_field(index)] = forms.DecimalField(
                label=_("Montant (CHF)"),
                required=False,
                max_digits=10,
                decimal_places=2,
                min_value=ROUNDING_STEP,
                validators=[validate_rounded_to_five_centimes],
                widget=forms.NumberInput(
                    attrs={"class": "form-control", "step": str(ROUNDING_STEP)}
                ),
            )
        return form

    _targets: dict[str, Student | Payer]

    @staticmethod
    def target_field(index: int) -> str:
        return f"target_{index}"

    @staticmethod
    def amount_field(index: int) -> str:
        return f"amount_{index}"

    def line_fields(self) -> list[tuple[forms.BoundField, forms.BoundField]]:
        """The select and the amount of each line, for the template."""
        pairs: list[tuple[forms.BoundField, forms.BoundField]] = []
        for index in range(MATCH_LINE_COUNT):
            target = self[self.target_field(index)]
            amount = self[self.amount_field(index)]
            pairs.append((target, amount))
        return pairs

    def clean(self) -> dict[str, object] | None:
        cleaned_data = super().clean()
        if cleaned_data is None:
            return None
        lines: list[MatchLine] = []
        for index in range(MATCH_LINE_COUNT):
            target_name = self.target_field(index)
            amount_name = self.amount_field(index)
            if target_name in self.errors or amount_name in self.errors:
                continue
            value: str = cleaned_data.get(target_name) or ""
            amount: Decimal | None = cleaned_data.get(amount_name)
            if not value and amount is None:
                continue
            if not value:
                self.add_error(target_name, _("Choisissez un élève ou un payeur."))
                continue
            if amount is None:
                self.add_error(amount_name, _("Indiquez le montant."))
                continue
            target = self._targets[value]
            if isinstance(target, Student):
                lines.append(MatchLine(student=target, amount=amount))
            else:
                lines.append(MatchLine(payer=target, amount=amount))
        if not lines and not self.errors:
            raise forms.ValidationError(
                _("Indiquez au moins un élève ou un payeur."), code="match_without_line"
            )
        cleaned_data["lines"] = lines
        wants_alias = bool(cleaned_data.get("remember_name"))
        alias_name: str = cleaned_data.get("alias_name") or ""
        if wants_alias and not alias_name.strip():
            self.add_error("alias_name", _("Indiquez le nom à retenir."))
        cleaned_data["alias_to_remember"] = alias_name.strip() if wants_alias else ""
        return cleaned_data


class BankOneOffIncomeForm(forms.Form):
    """A credit recorded as a one-off income: a label and, if any, a student."""

    label = forms.CharField(
        label=_("Libellé"),
        max_length=200,
        help_text=_("Par exemple « Bon cadeau » ou « Cours à la carte »."),
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    student = forms.ModelChoiceField(
        queryset=Student.objects.none(),
        label=_("Élève"),
        required=False,
        empty_label=_("Aucun"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    @classmethod
    def for_profession(
        cls, profession: Profession, *, data: QueryDict | None = None
    ) -> Self:
        form = cls(data=data, prefix="one_off")
        student_field = form.fields["student"]
        if isinstance(student_field, forms.ModelChoiceField):
            student_field.queryset = student_list(profession=profession)
        return form


def sender_name_guess(bank_transaction: BankTransaction) -> str:
    """The first two words of the sender, usually the name before the address."""
    words = bank_transaction.sender_text.split()
    return " ".join(words[:2])
