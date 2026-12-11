"""註冊與個人資料表單。"""

from __future__ import annotations

from typing import Any

from django import forms
from django.contrib.auth.forms import UserCreationForm

from .models import Profile

INPUT_CSS = (
    "h-12 w-full rounded-2xl bg-zinc-800 px-4 text-base text-zinc-100 ring-1 ring-white/5 "
    "placeholder:text-zinc-500 focus:outline-none focus:ring-2 focus:ring-lime-400"
)


def style_fields(form: forms.BaseForm) -> None:
    """替所有輸入欄位加上一致的樣式；單選按鈕另外在模板處理。"""
    for field in form.fields.values():
        if not isinstance(field.widget, forms.RadioSelect):
            field.widget.attrs.setdefault("class", INPUT_CSS)


class SignupForm(UserCreationForm):
    agree = forms.BooleanField(
        label="我已閱讀並同意隱私權政策與使用條款，了解 AI 建議僅供參考",
        error_messages={"required": "請先同意隱私權政策與使用條款"},
    )

    class Meta(UserCreationForm.Meta):
        fields = ("username",)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["username"].help_text = "最多 150 字，可用英文字母、數字與 @ . + - _"
        self.fields["username"].widget.attrs.update({"autocapitalize": "none", "autocomplete": "username"})
        style_fields(self)


class ProfileForm(forms.ModelForm):
    """個人資料。性別、出生年、身高、體重、目標體重為必填（計算熱量目標需要）。"""

    REQUIRED = ("sex", "birth_year", "height_cm", "weight_kg", "target_weight_kg")

    class Meta:
        model = Profile
        fields = (
            "nickname", "sex", "birth_year", "height_cm", "weight_kg", "target_weight_kg",
            "activity_level", "challenge_start", "challenge_days", "calorie_goal_override",
        )
        widgets = {
            "sex": forms.RadioSelect(attrs={"class": "peer sr-only"}),
            "challenge_start": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "birth_year": forms.NumberInput(attrs={"inputmode": "numeric", "placeholder": "例如 2004"}),
            "height_cm": forms.NumberInput(attrs={"inputmode": "decimal", "step": "0.1"}),
            "weight_kg": forms.NumberInput(attrs={"inputmode": "decimal", "step": "0.1"}),
            "target_weight_kg": forms.NumberInput(attrs={"inputmode": "decimal", "step": "0.1"}),
            "challenge_days": forms.NumberInput(attrs={"inputmode": "numeric"}),
            "calorie_goal_override": forms.NumberInput(attrs={"inputmode": "numeric", "placeholder": "留空＝自動計算"}),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        for name in self.REQUIRED:
            self.fields[name].required = True
        self.fields["sex"].choices = Profile.Sex.choices  # 移除空白選項
        style_fields(self)


class ResetRequestForm(forms.Form):
    username = forms.CharField(label="帳號", max_length=150)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["username"].widget.attrs.update({"autocapitalize": "none", "autocomplete": "username"})
        style_fields(self)


class ResetConfirmForm(forms.Form):
    """帳號與驗證碼；新密碼由 SetPasswordForm 另外驗證（沿用 Django 的密碼強度規則）。"""

    username = forms.CharField(label="帳號", max_length=150)
    code = forms.CharField(label="驗證碼", max_length=6, min_length=6)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["username"].widget.attrs.update({"autocapitalize": "none", "autocomplete": "username"})
        self.fields["code"].widget.attrs.update({"inputmode": "numeric", "autocomplete": "one-time-code", "placeholder": "6 位數字"})
        style_fields(self)


class DeleteAccountForm(forms.Form):
    """刪除帳號前再次輸入密碼確認。"""

    password = forms.CharField(label="目前的密碼", widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))

    def __init__(self, user: Any, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.user = user
        style_fields(self)

    def clean_password(self) -> str:
        password = self.cleaned_data["password"]
        if not self.user.check_password(password):
            raise forms.ValidationError("密碼錯誤")
        return password
