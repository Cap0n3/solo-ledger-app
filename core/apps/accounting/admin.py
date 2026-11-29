from django.contrib import admin

from .models import (
    ExpectedPayment,
    Expense,
    ExpenseCategory,
    Payment,
    PaymentAllocation,
    RecurringExpense,
)


@admin.register(ExpectedPayment)
class ExpectedPaymentAdmin(admin.ModelAdmin[ExpectedPayment]):
    list_display = ("month", "student", "payer", "amount", "is_cancelled", "is_due")
    list_filter = ("profession", "is_cancelled", "is_due")


class PaymentAllocationInline(admin.TabularInline[PaymentAllocation, Payment]):
    model = PaymentAllocation
    extra = 0


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin[Payment]):
    list_display = ("received_on", "kind", "student", "payer", "amount", "method")
    list_filter = ("profession", "kind", "method")
    inlines = (PaymentAllocationInline,)


@admin.register(ExpenseCategory)
class ExpenseCategoryAdmin(admin.ModelAdmin[ExpenseCategory]):
    list_display = ("name", "profession", "is_archived")
    list_filter = ("profession", "is_archived")


@admin.register(Expense)
class ExpenseAdmin(admin.ModelAdmin[Expense]):
    list_display = ("paid_on", "description", "category", "amount", "method")
    list_filter = ("profession", "category", "method")


@admin.register(RecurringExpense)
class RecurringExpenseAdmin(admin.ModelAdmin[RecurringExpense]):
    list_display = ("description", "category", "amount", "frequency", "next_due_on")
    list_filter = ("profession", "frequency", "category")
