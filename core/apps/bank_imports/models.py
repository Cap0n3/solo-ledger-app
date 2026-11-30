from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from core.apps.accounts.models import ProfessionOwnedModel
from core.utils.money import round_to_five_centimes


class BankStatement(ProfessionOwnedModel):
    """One import of a bank statement file (« relevé bancaire »).

    The file itself is not kept: only the credits it brought are stored, as
    `BankTransaction`s. Debits are never stored; `ignored_debit_count` says how
    many the import left out, and `duplicate_count` how many credits were
    already known from an earlier import.
    """

    file_name = models.CharField(_("nom du fichier"), max_length=255)
    period_start = models.DateField(_("début de la période"))
    period_end = models.DateField(_("fin de la période"))
    ignored_debit_count = models.PositiveIntegerField(_("débits ignorés"), default=0)
    duplicate_count = models.PositiveIntegerField(_("déjà importées"), default=0)
    imported_at = models.DateTimeField(_("importé le"), auto_now_add=True)

    class Meta:
        verbose_name = _("relevé bancaire")
        verbose_name_plural = _("relevés bancaires")
        ordering = ("-imported_at", "-pk")

    def __str__(self) -> str:
        return f"{self.period_start:%d.%m.%Y} - {self.period_end:%d.%m.%Y}"


class BankTransaction(ProfessionOwnedModel):
    """A credit read from a bank statement (« transaction bancaire »).

    `amount` is the exact amount of the bank and, with `booked_on` and
    `notification_text`, identifies the transaction when a statement is
    imported again. The payments created from it carry `rounded_amount`.

    The status is derived, never stored: non-professional when the flag is
    set, matched when payments are linked to it (`Payment.bank_transaction`),
    to verify otherwise. Deleting a payment therefore sends its transaction
    back to the list to verify.
    """

    statement = models.ForeignKey(
        BankStatement,
        on_delete=models.PROTECT,
        related_name="transactions",
        verbose_name=_("relevé bancaire"),
    )
    booked_on = models.DateField(_("date"))
    amount = models.DecimalField(
        _("montant"),
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    notification_text = models.TextField(_("texte de notification"))
    sender_text = models.TextField(_("expéditeur"), blank=True)
    communication = models.TextField(_("communication"), blank=True)
    is_non_professional = models.BooleanField(_("non professionnel"), default=False)
    is_auto_matched = models.BooleanField(_("attribué automatiquement"), default=False)
    created_at = models.DateTimeField(_("créée le"), auto_now_add=True)

    class Meta:
        verbose_name = _("transaction bancaire")
        verbose_name_plural = _("transactions bancaires")
        ordering = ("-booked_on", "-pk")
        indexes = (
            models.Index(
                fields=("profession", "booked_on", "amount"),
                name="bank_transaction_identity",
            ),
        )

    def __str__(self) -> str:
        return f"{self.booked_on:%d.%m.%Y} ({self.amount})"

    @property
    def rounded_amount(self) -> Decimal:
        """What the payments created from the transaction add up to."""
        return round_to_five_centimes(self.amount)

    def clean(self) -> None:
        is_statement_foreign = (
            self.statement_id is not None
            and self.statement.profession_id != self.profession_id
        )
        if is_statement_foreign:
            raise ValidationError(
                {
                    "statement": ValidationError(
                        _("Le relevé n'appartient pas à cette activité."),
                        code="statement_profession_mismatch",
                    )
                }
            )
