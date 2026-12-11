from django.contrib import admin

from .models import PasswordResetCode, Profile


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "nickname", "is_guest", "sex", "weight_kg", "target_weight_kg", "calorie_goal", "created_at")
    list_filter = ("is_guest", "sex", "activity_level")
    search_fields = ("user__username", "nickname")


@admin.register(PasswordResetCode)
class PasswordResetCodeAdmin(admin.ModelAdmin):
    list_display = ("user", "created_at", "expires_at", "attempts", "used_at", "requested_ip")
    readonly_fields = ("code_hash",)
