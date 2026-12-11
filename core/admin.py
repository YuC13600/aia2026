from django.contrib import admin

from .models import ChatMessage, CoinTransaction, DailyActivity, DailySettlement, MealEntry, QuestClaim, RecoveryPlanChoice, Redemption, ScanRecord


@admin.register(MealEntry)
class MealEntryAdmin(admin.ModelAdmin):
    list_display = ("user", "date", "slot", "name", "kcal", "source")
    list_filter = ("source", "slot", "date")
    search_fields = ("user__username", "name")


@admin.register(CoinTransaction)
class CoinTransactionAdmin(admin.ModelAdmin):
    list_display = ("user", "amount", "kind", "note", "created_at")
    list_filter = ("kind",)


admin.site.register([ScanRecord, DailySettlement, DailyActivity, QuestClaim, Redemption, RecoveryPlanChoice, ChatMessage])
