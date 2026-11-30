"""Factories rooted on `profession`: pass `profession=` together with any
related instance (`statement=`) so every record shares it."""

import datetime
from decimal import Decimal

import factory
from factory.django import DjangoModelFactory

from core.apps.accounts.tests.factories import ProfessionFactory
from core.apps.bank_imports.models import BankStatement, BankTransaction


class BankStatementFactory(DjangoModelFactory[BankStatement]):
    class Meta:
        model = BankStatement

    profession = factory.SubFactory(ProfessionFactory)
    file_name = "statement.csv"
    period_start = datetime.date(2026, 8, 1)
    period_end = datetime.date(2026, 10, 21)


class BankTransactionFactory(DjangoModelFactory[BankTransaction]):
    class Meta:
        model = BankTransaction

    profession = factory.SubFactory(ProfessionFactory)
    statement = factory.SubFactory(
        BankStatementFactory, profession=factory.SelfAttribute("..profession")
    )
    booked_on = datetime.date(2026, 10, 2)
    amount = Decimal("280.00")
    sender_text = "TESTEUR ALICE RUE DU TEST 1 1200 TESTVILLE"
    communication = ""
    notification_text = factory.LazyAttribute(
        lambda transaction: (
            f"CRÉDIT DONNEUR D'ORDRE: {transaction.sender_text} "
            f"COMMUNICATIONS: {transaction.communication}"
        )
    )
