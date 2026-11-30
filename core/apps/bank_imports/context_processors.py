from django.http import HttpRequest

from core.apps.accounts.context_processors import current_profession

from .selectors import bank_transaction_to_verify_count


def bank_transactions(request: HttpRequest) -> dict[str, int]:
    """How many bank transactions wait for the user: the sidebar figure."""
    profession = current_profession(request)["current_profession"]
    if profession is None:
        return {"bank_transactions_to_verify_count": 0}
    return {
        "bank_transactions_to_verify_count": bank_transaction_to_verify_count(
            profession=profession
        )
    }
