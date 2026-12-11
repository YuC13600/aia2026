"""使用者個人資料與每日目標計算。"""

from __future__ import annotations

from datetime import date

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


class Profile(models.Model):
    """每位使用者（含訪客）一筆。身體資料用來計算每日熱量與營養素目標。"""

    class Sex(models.TextChoices):
        MALE = "M", "男"
        FEMALE = "F", "女"

    class Activity(models.TextChoices):
        SEDENTARY = "sedentary", "久坐（幾乎不運動）"
        LIGHT = "light", "輕度（每週運動 1–3 天）"
        MODERATE = "moderate", "中度（每週運動 3–5 天）"
        ACTIVE = "active", "高度（每週運動 6–7 天）"
        VERY_ACTIVE = "very_active", "非常高（勞力工作或一天兩練）"

    # 活動係數（TDEE = BMR × 係數）
    ACTIVITY_FACTORS: dict[str, float] = {
        "sedentary": 1.2, "light": 1.375, "moderate": 1.55, "active": 1.725, "very_active": 1.9,
    }
    DEFICIT_KCAL = 500   # 減重：每日少吃約 500 kcal（約每週 0.5 kg）
    SURPLUS_KCAL = 300   # 增重：每日多吃約 300 kcal
    MIN_KCAL = {"M": 1500, "F": 1200}  # 熱量目標下限，避免建議過低
    PROTEIN_PER_KG = 1.6  # 減脂期間保留肌肉的常見建議量（g/kg）
    FAT_RATIO = 0.25      # 脂肪占總熱量比例
    WATER_ML_PER_KG = 35
    STEP_GOAL = 10_000

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
    is_guest = models.BooleanField("訪客", default=False)
    nickname = models.CharField("暱稱", max_length=20, blank=True)
    sex = models.CharField("性別", max_length=1, choices=Sex.choices, blank=True)
    birth_year = models.PositiveSmallIntegerField(
        "出生年（西元）", null=True, blank=True,
        validators=[MinValueValidator(1920), MaxValueValidator(2020)],
    )
    height_cm = models.FloatField("身高（cm）", null=True, blank=True, validators=[MinValueValidator(100), MaxValueValidator(250)])
    weight_kg = models.FloatField("目前體重（kg）", null=True, blank=True, validators=[MinValueValidator(25), MaxValueValidator(300)])
    target_weight_kg = models.FloatField("目標體重（kg）", null=True, blank=True, validators=[MinValueValidator(25), MaxValueValidator(300)])
    activity_level = models.CharField("活動量", max_length=20, choices=Activity.choices, default=Activity.LIGHT)
    challenge_start = models.DateField("挑戰開始日", default=timezone.localdate)
    challenge_days = models.PositiveSmallIntegerField("挑戰天數", default=30, validators=[MinValueValidator(7), MaxValueValidator(365)])
    calorie_goal_override = models.PositiveSmallIntegerField(
        "自訂每日熱量目標（kcal）", null=True, blank=True,
        validators=[MinValueValidator(800), MaxValueValidator(5000)],
        help_text="留空則依身體資料自動計算",
    )
    # 女性生理期智慧調節模式
    cycle_mode = models.BooleanField("生理期智慧調節", default=False)
    cycle_length = models.PositiveSmallIntegerField("週期天數", default=28, validators=[MinValueValidator(21), MaxValueValidator(40)])
    period_length = models.PositiveSmallIntegerField("經期天數", default=5, validators=[MinValueValidator(2), MaxValueValidator(10)])
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "個人資料"
        verbose_name_plural = "個人資料"

    def __str__(self) -> str:
        return f"{self.display_name}（{'訪客' if self.is_guest else '會員'}）"

    # ---- 狀態 ----------------------------------------------------------

    @property
    def display_name(self) -> str:
        return self.nickname or ("訪客" if self.is_guest else self.user.get_username())

    @property
    def is_complete(self) -> bool:
        """計算目標所需的欄位是否都已填寫。"""
        return all(v is not None and v != "" for v in (
            self.sex, self.birth_year, self.height_cm, self.weight_kg, self.target_weight_kg,
        ))

    def age(self, on: date | None = None) -> int | None:
        if self.birth_year is None:
            return None
        return (on or timezone.localdate()).year - self.birth_year

    def challenge_day(self, on: date | None = None) -> int:
        """今天是挑戰第幾天（1 起算，最多到 challenge_days）。"""
        days = ((on or timezone.localdate()) - self.challenge_start).days + 1
        return max(1, min(self.challenge_days, days))

    # ---- 目標計算 ------------------------------------------------------

    def bmr(self) -> float | None:
        """基礎代謝率，Mifflin-St Jeor 公式。"""
        age = self.age()
        if not self.is_complete or age is None:
            return None
        assert self.weight_kg is not None and self.height_cm is not None
        base = 10 * self.weight_kg + 6.25 * self.height_cm - 5 * age
        return base + (5 if self.sex == self.Sex.MALE else -161)

    def tdee(self) -> float | None:
        """每日總消耗熱量。"""
        bmr = self.bmr()
        return None if bmr is None else bmr * self.ACTIVITY_FACTORS[self.activity_level]

    @property
    def goal_direction(self) -> str:
        """lose（減重）、gain（增重）或 maintain（維持），依目標體重判斷；資料不完整時視為減重。"""
        if self.weight_kg is None or self.target_weight_kg is None:
            return "lose"
        if self.target_weight_kg < self.weight_kg:
            return "lose"
        return "gain" if self.target_weight_kg > self.weight_kg else "maintain"

    def suggested_calorie_goal(self) -> int | None:
        """依目標體重調整後的建議熱量，四捨五入到 10 kcal。"""
        tdee = self.tdee()
        if tdee is None:
            return None
        direction = self.goal_direction
        goal = tdee - self.DEFICIT_KCAL if direction == "lose" else tdee + self.SURPLUS_KCAL if direction == "gain" else tdee
        goal = max(goal, self.MIN_KCAL.get(self.sex, 1200))
        return int(round(goal / 10) * 10)

    @property
    def calorie_goal(self) -> int:
        """實際使用的每日熱量目標：自訂值優先，否則用建議值，資料不完整時用 2000。"""
        return self.calorie_goal_override or self.suggested_calorie_goal() or 2000

    def macro_goals(self) -> dict[str, int]:
        """三大營養素目標（公克）：蛋白質依體重，脂肪依比例，其餘給碳水。"""
        kcal = self.calorie_goal
        protein = round(self.PROTEIN_PER_KG * (self.weight_kg or 60))
        fat = round(kcal * self.FAT_RATIO / 9)
        carbs = max(0, round((kcal - protein * 4 - fat * 9) / 4))
        return {"protein": protein, "carbs": carbs, "fat": fat}

    @property
    def water_goal_ml(self) -> int:
        return int(round(self.WATER_ML_PER_KG * (self.weight_kg or 60) / 100) * 100)


class PasswordResetCode(models.Model):
    """忘記密碼的驗證碼。驗證碼只存雜湊值，明碼只會送到開發者的 Discord 頻道。"""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reset_codes")
    code_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0, help_text="輸入錯誤的次數")
    used_at = models.DateTimeField(null=True, blank=True)
    requested_ip = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = verbose_name_plural = "密碼重設驗證碼"
