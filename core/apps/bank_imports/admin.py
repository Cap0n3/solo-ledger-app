from django.contrib import admin

from .models import BankStatement, BankTransaction


@admin.register(BankStatement)
class BankStatementAdmin(admin.ModelAdmin[BankStatement]):
    list_display = ("imported_at", "profession", "period_start", "period_end")
    list_filter = ("profession",)


@admin.register(BankTransaction)
class BankTransactionAdmin(admin.ModelAdmin[BankTransaction]):
    list_display = ("booked_on", "amount", "is_non_professional", "is_auto_matched")
    list_filter = ("profession", "is_non_professional", "is_auto_matched")
