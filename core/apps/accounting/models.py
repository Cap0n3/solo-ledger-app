from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from core.apps.accounts.models import ProfessionOwnedModel
from core.apps.students.models import Payer, Plan, Student
from core.utils.months import validate_month_start


class PaymentMethod(models.TextChoices):
    """Fixed list of payment methods; it is not editable in the application."""

    BANK_TRANSFER = "bank_transfer", _("Virement bancaire")
    TWINT = "twint", _("TWINT")
    CASH = "cash", _("Espèces")
    OTHER = "other", _("Autre")


class ExpectedPayment(ProfessionOwnedModel):
    """The amount expected for one billed month from a student or a payer.

    Created automatically from the monthly plan in effect. `amount` is a
    snapshot: changing the plan's price never rewrites it. Whether the month is
    paid, partially paid, unpaid or late is computed from its allocations and
    the payment due day; only the cancellation is stored. `is_due` turns false
    when the month is kept (paid, cancelled or edited by hand) although the
    student's dates, pauses or plan no longer make it due.
    """

    student = models.ForeignKey(
        Student,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="expected_payments",
        verbose_name=_("élève"),
    )
    payer = models.ForeignKey(
        Payer,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="expected_payments",
        verbose_name=_("payeur"),
    )
    plan = models.ForeignKey(
        Plan,
        on_delete=models.PROTECT,
        related_name="expected_payments",
        verbose_name=_("formule"),
    )
    month = models.DateField(_("mois"), validators=[validate_month_start])
    amount = models.DecimalField(
        _("montant attendu"),
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0"))],
    )
    is_amount_manual = models.BooleanField(
        _("montant modifié à la main"), default=False
    )
    is_cancelled = models.BooleanField(_("annulé"), default=False)
    cancellation_reason = models.CharField(
        _("motif d'annulation"), max_length=200, blank=True
    )
    is_due = models.BooleanField(_("dû"), default=True)
    created_at = models.DateTimeField(_("créé le"), auto_now_add=True)

    class Meta:
        verbose_name = _("paiement attendu")
        verbose_name_plural = _("paiements attendus")
        ordering = ("month", "pk")
        constraints = (
            models.CheckConstraint(
                condition=(
                    Q(student__isnull=False, payer__isnull=True)
                    | Q(student__isnull=True, payer__isnull=False)
                ),
                name="expected_payment_single_target",
                violation_error_message=_(
                    "Un paiement attendu concerne soit un élève, soit un payeur."
                ),
            ),
            models.UniqueConstraint(
                fields=("student", "month"),
                condition=Q(student__isnull=False),
                name="unique_student_expected_payment_per_month",
            ),
            models.UniqueConstraint(
                fields=("payer", "month"),
                condition=Q(payer__isnull=False),
                name="unique_payer_expected_payment_per_month",
            ),
        )

    def __str__(self) -> str:
        return f"{self.month:%m.%Y} ({self.amount})"

    @property
    def target(self) -> Student | Payer:
        if self.student is not None:
            return self.student
        if self.payer is not None:
            return self.payer
        raise ValueError("An expected payment must have a student or a payer.")

    @property
    def due_date(self) -> date:
        return self.profession.payment_due_date(self.month)

    def clean(self) -> None:
        has_student = self.student_id is not None
        has_payer = self.payer_id is not None
        if has_student == has_payer:
            raise ValidationError(
                _("Un paiement attendu concerne soit un élève, soit un payeur."),
                code="single_target",
            )
        errors: dict[str, ValidationError] = {}
        target_field = "student" if has_student else "payer"
        if self.target.profession_id != self.profession_id:
            errors[target_field] = ValidationError(
                _("La cible n'appartient pas à cette activité."),
                code="target_profession_mismatch",
            )
        if self.plan_id is not None and self.plan.profession_id != self.profession_id:
            errors["plan"] = ValidationError(
                _("La formule n'appartient pas à cette activité."),
                code="plan_profession_mismatch",
            )
        if errors:
            raise ValidationError(errors)


class Payment(ProfessionOwnedModel):
    """Money actually received (« paiement », « recette »).

    A monthly payment targets exactly one student, or one payer settling a
    family plan, and is allocated to expected months. A one-off income (single
    lesson, gift voucher) carries a free label, may be linked to a student and
    is never allocated to a month. Either way the income belongs to the fiscal
    year of `received_on`.
    """

    class Kind(models.TextChoices):
        MONTHLY = "monthly", _("Mensualité")
        ONE_OFF = "one_off", _("Recette ponctuelle")

    kind = models.CharField(_("type"), max_length=10, choices=Kind)
    student = models.ForeignKey(
        Student,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="payments",
        verbose_name=_("élève"),
    )
    payer = models.ForeignKey(
        Payer,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="payments",
        verbose_name=_("payeur"),
    )
    received_on = models.DateField(_("date de réception"))
    amount = models.DecimalField(
        _("montant"),
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    method = models.CharField(
        _("mode de paiement"), max_length=20, choices=PaymentMethod
    )
    label = models.CharField(_("libellé"), max_length=200, blank=True)
    notes = models.TextField(_("notes"), blank=True)
    # Set when the payment comes from the bank import or was matched with a
    # bank transaction: its day and its amount are then those of the bank.
    bank_transaction = models.ForeignKey(
        "bank_imports.BankTransaction",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="payments",
        verbose_name=_("transaction bancaire"),
    )
    created_at = models.DateTimeField(_("créé le"), auto_now_add=True)

    class Meta:
        verbose_name = _("paiement")
        verbose_name_plural = _("paiements")
        ordering = ("-received_on", "-pk")
        constraints = (
            models.CheckConstraint(
                condition=(
                    Q(kind="monthly", student__isnull=False, payer__isnull=True)
                    | Q(kind="monthly", student__isnull=True, payer__isnull=False)
                    | Q(kind="one_off", payer__isnull=True)
                ),
                name="payment_target_matches_kind",
                violation_error_message=_(
                    "Une mensualité concerne un élève ou un payeur ; une recette "
                    "ponctuelle ne concerne jamais un payeur."
                ),
            ),
        )

    def __str__(self) -> str:
        return f"{self.received_on:%d.%m.%Y} ({self.amount})"

    @property
    def is_one_off(self) -> bool:
        return self.kind == self.Kind.ONE_OFF

    @property
    def is_from_bank(self) -> bool:
        """Whether the day and the amount are those of a bank transaction."""
        return self.bank_transaction_id is not None

    @property
    def fiscal_year(self) -> int:
        """Income belongs to the calendar year in which it was received."""
        return self.received_on.year

    def clean(self) -> None:
        errors: dict[str, ValidationError] = {}
        has_student = self.student_id is not None
        has_payer = self.payer_id is not None
        if self.kind == self.Kind.MONTHLY and has_student == has_payer:
            raise ValidationError(
                _("Une mensualité concerne soit un élève, soit un payeur."),
                code="single_target",
            )
        if self.kind == self.Kind.ONE_OFF:
            if has_payer:
                errors["payer"] = ValidationError(
                    _("Une recette ponctuelle ne concerne jamais un payeur."),
                    code="one_off_with_payer",
                )
            if not self.label.strip():
                errors["label"] = ValidationError(
                    _("Une recette ponctuelle a besoin d'un libellé."),
                    code="one_off_without_label",
                )
        is_student_foreign = (
            self.student is not None
            and self.student.profession_id != self.profession_id
        )
        if is_student_foreign:
            errors["student"] = ValidationError(
                _("L'élève n'appartient pas à cette activité."),
                code="student_profession_mismatch",
            )
        is_payer_foreign = (
            self.payer is not None and self.payer.profession_id != self.profession_id
        )
        if is_payer_foreign and "payer" not in errors:
            errors["payer"] = ValidationError(
                _("Le payeur n'appartient pas à cette activité."),
                code="payer_profession_mismatch",
            )
        bank_transaction = self.bank_transaction
        is_bank_transaction_foreign = (
            bank_transaction is not None
            and bank_transaction.profession_id != self.profession_id
        )
        if is_bank_transaction_foreign:
            errors["bank_transaction"] = ValidationError(
                _("La transaction bancaire n'appartient pas à cette activité."),
                code="bank_transaction_profession_mismatch",
            )
        if errors:
            raise ValidationError(errors)


class PaymentAllocation(models.Model):
    """The share of a payment that settles one expected month.

    Ownership follows the payment: both sides belong to the same profession and
    to the same student or payer, which the payment services enforce.
    """

    payment = models.ForeignKey(
        Payment,
        on_delete=models.CASCADE,
        related_name="allocations",
        verbose_name=_("paiement"),
    )
    expected_payment = models.ForeignKey(
        ExpectedPayment,
        on_delete=models.PROTECT,
        related_name="allocations",
        verbose_name=_("paiement attendu"),
    )
    amount = models.DecimalField(
        _("montant attribué"),
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )

    class Meta:
        verbose_name = _("attribution de paiement")
        verbose_name_plural = _("attributions de paiement")
        ordering = ("expected_payment__month", "pk")
        constraints = (
            models.UniqueConstraint(
                fields=("payment", "expected_payment"),
                name="unique_allocation_per_payment_and_month",
            ),
        )

    def __str__(self) -> str:
        return f"{self.amount} → {self.expected_payment}"


class ExpenseCategory(ProfessionOwnedModel):
    """A label describing what an expense is for (« Informatique », « Publicité »).

    Labels belong to a profession and are managed in the application. A label
    already carried by expenses is archived rather than deleted: it leaves the
    expense form but stays on the old expenses.
    """

    name = models.CharField(_("nom"), max_length=100)
    is_archived = models.BooleanField(_("archivé"), default=False)
    created_at = models.DateTimeField(_("créé le"), auto_now_add=True)

    class Meta:
        verbose_name = _("label de dépense")
        verbose_name_plural = _("labels de dépense")
        ordering = ("is_archived", "name")
        constraints = (
            models.UniqueConstraint(
                fields=("profession", "name"),
                name="unique_expense_category_name_per_profession",
                violation_error_message=_("Un label porte déjà ce nom."),
            ),
        )

    def __str__(self) -> str:
        return self.name


class Expense(ProfessionOwnedModel):
    """Money actually paid out (« dépense »).

    Always entered or confirmed by hand, never created from a bank import. An
    expense belongs to the fiscal year of `paid_on`, the day it was paid.
    `recurring_expense` is set when the expense records an occurrence of a
    recurring expense; the amount stays the one paid that day.
    """

    category = models.ForeignKey(
        ExpenseCategory,
        on_delete=models.PROTECT,
        related_name="expenses",
        verbose_name=_("label"),
    )
    paid_on = models.DateField(_("date de paiement"))
    amount = models.DecimalField(
        _("montant"),
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    method = models.CharField(
        _("mode de paiement"), max_length=20, choices=PaymentMethod
    )
    description = models.CharField(_("description"), max_length=200)
    notes = models.TextField(_("notes"), blank=True)
    recurring_expense = models.ForeignKey(
        "accounting.RecurringExpense",
        on_delete=models.PROTECT,
        related_name="expenses",
        verbose_name=_("dépense périodique"),
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(_("créée le"), auto_now_add=True)

    class Meta:
        verbose_name = _("dépense")
        verbose_name_plural = _("dépenses")
        ordering = ("-paid_on", "-pk")

    def __str__(self) -> str:
        return f"{self.paid_on:%d.%m.%Y} ({self.amount})"

    @property
    def fiscal_year(self) -> int:
        """An expense belongs to the calendar year in which it was paid."""
        return self.paid_on.year

    def clean(self) -> None:
        is_category_foreign = (
            self.category_id is not None
            and self.category.profession_id != self.profession_id
        )
        if is_category_foreign:
            raise ValidationError(
                {
                    "category": ValidationError(
                        _("Le label n'appartient pas à cette activité."),
                        code="category_profession_mismatch",
                    )
                }
            )
        recurring_expense = self.recurring_expense
        is_recurring_expense_foreign = (
            recurring_expense is not None
            and recurring_expense.profession_id != self.profession_id
        )
        if is_recurring_expense_foreign:
            raise ValidationError(
                {
                    "recurring_expense": ValidationError(
                        _("La dépense périodique n'appartient pas à cette activité."),
                        code="recurring_expense_profession_mismatch",
                    )
                }
            )


class RecurringExpense(ProfessionOwnedModel):
    """An expense that comes back at a regular interval (« dépense périodique »).

    A template, never a ledger entry: it only proposes an expense when an
    occurrence falls due, and the expense exists once the user has confirmed
    it. `next_due_on` is the oldest occurrence neither recorded nor skipped;
    recording or skipping it moves the date one interval further.
    """

    class Frequency(models.TextChoices):
        MONTHLY = "monthly", _("Mensuelle")
        QUARTERLY = "quarterly", _("Trimestrielle")
        YEARLY = "yearly", _("Annuelle")

    category = models.ForeignKey(
        ExpenseCategory,
        on_delete=models.PROTECT,
        related_name="recurring_expenses",
        verbose_name=_("label"),
    )
    description = models.CharField(_("description"), max_length=200)
    amount = models.DecimalField(
        _("montant"),
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    method = models.CharField(
        _("mode de paiement"), max_length=20, choices=PaymentMethod
    )
    frequency = models.CharField(_("périodicité"), max_length=20, choices=Frequency)
    # The day of the month the occurrences were set on. Kept apart from
    # `next_due_on` so an occurrence due on the 31st does not drift to the 28th
    # after February.
    due_day = models.PositiveSmallIntegerField(
        _("jour de l'échéance"),
        validators=[MinValueValidator(1), MaxValueValidator(31)],
    )
    next_due_on = models.DateField(_("prochaine échéance"))
    ends_on = models.DateField(_("date de fin"), null=True, blank=True)
    notes = models.TextField(_("notes"), blank=True)
    created_at = models.DateTimeField(_("créée le"), auto_now_add=True)

    class Meta:
        verbose_name = _("dépense périodique")
        verbose_name_plural = _("dépenses périodiques")
        ordering = ("next_due_on", "pk")

    def __str__(self) -> str:
        return f"{self.get_frequency_display()} ({self.amount})"

    @property
    def interval_months(self) -> int:
        """Number of months between two occurrences."""
        if self.frequency == self.Frequency.MONTHLY:
            return 1
        if self.frequency == self.Frequency.QUARTERLY:
            return 3
        return 12

    @property
    def yearly_amount(self) -> Decimal:
        """What the recurring expense costs over twelve months."""
        occurrences_per_year = 12 // self.interval_months
        return self.amount * occurrences_per_year

    @property
    def is_active(self) -> bool:
        """Whether an occurrence is still to come: no end date, or the next
        occurrence does not fall after it."""
        if self.ends_on is None:
            return True
        return self.next_due_on <= self.ends_on

    def clean(self) -> None:
        is_category_foreign = (
            self.category_id is not None
            and self.category.profession_id != self.profession_id
        )
        if is_category_foreign:
            raise ValidationError(
                {
                    "category": ValidationError(
                        _("Le label n'appartient pas à cette activité."),
                        code="category_profession_mismatch",
                    )
                }
            )
