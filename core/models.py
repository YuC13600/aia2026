"""每日飲食、活動、任務與金幣紀錄。所有紀錄都依使用者與日期保存。"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

User = settings.AUTH_USER_MODEL


class MealEntry(models.Model):
    """一筆飲食紀錄（一道菜）。營養素在加入時複製保存，之後改食物資料庫也不影響歷史。"""

    class Slot(models.TextChoices):
        BREAKFAST = "breakfast", "早餐"
        LUNCH = "lunch", "午餐"
        DINNER = "dinner", "晚餐"
        SNACK = "snack", "點心"

    class Source(models.TextChoices):
        AI = "ai", "AI 辨識"
        DEMO = "demo", "範例資料"
        SWAP = "swap", "AI 智慧替換"
        MANUAL = "manual", "手動新增"
        AI_TEXT = "ai_text", "AI 估算"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="meals")
    date = models.DateField(default=timezone.localdate, db_index=True)
    slot = models.CharField(max_length=10, choices=Slot.choices)
    name = models.CharField(max_length=40)
    desc = models.CharField(max_length=80, blank=True)
    grams = models.PositiveIntegerField(default=0)
    kcal = models.PositiveIntegerField()
    protein = models.PositiveIntegerField(default=0)
    carbs = models.PositiveIntegerField(default=0)
    fat = models.PositiveIntegerField(default=0)
    source = models.CharField(max_length=10, choices=Source.choices)
    food_key = models.CharField(max_length=40, blank=True, help_text="對應內建食物資料庫的代號（可用於智慧替換）")
    planned = models.BooleanField("計畫中", default=False, help_text="預先規劃、還沒吃的餐點；不列入營養統計與任務")
    portion = models.FloatField("份量倍數", default=1.0)
    base = models.JSONField(default=dict, blank=True, help_text="1 份的重量與營養素，調整份量時由此重新計算")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "created_at"]
        verbose_name = verbose_name_plural = "飲食紀錄"

    def __str__(self) -> str:
        return f"{self.date} {self.get_slot_display()} {self.name}"

    NUTRIENTS = ("grams", "kcal", "protein", "carbs", "fat")

    def set_portion(self, portion: float) -> None:
        """依 1 份的數值重新計算（不從目前數值連乘，避免反覆調整時四捨五入誤差累積）。"""
        if not self.base:
            self.base = {k: getattr(self, k) / (self.portion or 1) for k in self.NUTRIENTS}
        self.portion = portion
        for k in self.NUTRIENTS:
            setattr(self, k, max(0, round(float(self.base.get(k, 0)) * portion)))


class DailyActivity(models.Model):
    """每人每天一筆：飲水、步數與運動消耗。"""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="activities")
    date = models.DateField(default=timezone.localdate)
    water_ml = models.PositiveIntegerField(default=0)
    steps = models.PositiveIntegerField(default=0)
    active_kcal = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "date"], name="unique_activity_per_day")]
        verbose_name = verbose_name_plural = "每日活動"

    def __str__(self) -> str:
        return f"{self.date} 水 {self.water_ml} ml / {self.steps} 步"


class PeriodRecord(models.Model):
    """月經開始日（生理期智慧調節模式）。"""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="periods")
    start = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-start"]
        constraints = [models.UniqueConstraint(fields=["user", "start"], name="unique_period_start")]
        verbose_name = verbose_name_plural = "生理期紀錄"


class WorkoutEntry(models.Model):
    """一筆運動紀錄。DailyActivity.active_kcal 是當天所有紀錄的合計。"""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="workouts")
    date = models.DateField(default=timezone.localdate, db_index=True)
    kind = models.CharField(max_length=20, help_text="catalog.EXERCISES 的代號")
    name = models.CharField(max_length=20)
    minutes = models.PositiveSmallIntegerField()
    kcal = models.PositiveIntegerField()
    from_plan = models.BooleanField(default=False, help_text="由教練課表「完成並記錄」加入")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "created_at"]
        verbose_name = verbose_name_plural = "運動紀錄"

    def __str__(self) -> str:
        return f"{self.date} {self.name} {self.minutes} 分鐘"


class QuestClaim(models.Model):
    """已領取的每日任務獎勵。同一天同一任務只能領一次。"""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="quest_claims")
    date = models.DateField(default=timezone.localdate)
    quest_id = models.CharField(max_length=40)
    coins = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "date", "quest_id"], name="unique_quest_claim_per_day")]
        verbose_name = verbose_name_plural = "任務領取"


class CoinTransaction(models.Model):
    """金幣異動紀錄。餘額 = 所有 amount 的總和，正數為獲得、負數為花費或扣除。"""

    class Kind(models.TextChoices):
        QUEST = "quest", "任務獎勵"
        REDEEM = "redeem", "商城兌換"
        PENALTY = "penalty", "未達標扣除"
        BONUS = "bonus", "初始贈送"
        BET = "bet", "對賭押注"
        BET_WIN = "bet_win", "對賭獎金"
        BET_REFUND = "bet_refund", "對賭退還"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="coin_transactions")
    amount = models.IntegerField()
    kind = models.CharField(max_length=10, choices=Kind.choices)
    note = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = verbose_name_plural = "金幣紀錄"


class Redemption(models.Model):
    """商城兌換紀錄。消耗型項目（放縱餐補救券）用掉時記錄 used_on。"""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="redemptions")
    item_id = models.CharField(max_length=40)
    price = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    used_on = models.DateField(null=True, blank=True, help_text="補救券抵用的日期；未使用為空")

    class Meta:
        verbose_name = verbose_name_plural = "兌換紀錄"


class CustomPlan(models.Model):
    """「專屬客製菜單」兌換後產生的 7 天菜單。days 格式：[{"day": 1, "meals": [{slot, name, desc, kcal, ...}], "kcal": n}]"""

    class Source(models.TextChoices):
        AI = "ai", "AI 產生"
        DEMO = "demo", "範例菜單"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="custom_plans")
    redemption = models.OneToOneField(Redemption, on_delete=models.CASCADE, related_name="custom_plan")
    days = models.JSONField()
    calorie_goal = models.PositiveIntegerField()
    source = models.CharField(max_length=10, choices=Source.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = verbose_name_plural = "客製菜單"


class CoachPlanSet(models.Model):
    """AI 營養師為某天產生的補救／加分方案。當天攝取熱量改變時重新產生。"""

    class Source(models.TextChoices):
        AI = "ai", "AI 產生"
        PRESET = "preset", "預設方案"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="plan_sets")
    date = models.DateField(default=timezone.localdate)
    kcal = models.PositiveIntegerField(help_text="產生方案時的當日攝取熱量")
    plans = models.JSONField(help_text="RecoveryPlan 清單")
    source = models.CharField(max_length=10, choices=Source.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "date"], name="unique_plan_set_per_day")]
        verbose_name = verbose_name_plural = "AI 補救方案"


class RecoveryPlanChoice(models.Model):
    """使用者某天選擇的補救方案；選了之後當天會多一個對應任務。plan 保存選擇當下的方案內容。"""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="plan_choices")
    date = models.DateField(default=timezone.localdate)
    plan_id = models.CharField(max_length=40)
    plan = models.JSONField(default=dict)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "date"], name="unique_plan_per_day")]
        verbose_name = verbose_name_plural = "補救方案選擇"


class ChatMessage(models.Model):
    """與 AI 營養師的對話。"""

    class Role(models.TextChoices):
        USER = "user", "使用者"
        BOT = "bot", "AI 營養師"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="chat_messages")
    role = models.CharField(max_length=4, choices=Role.choices)
    text = models.TextField(max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        verbose_name = verbose_name_plural = "AI 營養師對話"


class DailySettlement(models.Model):
    """每日結算結果。每人每天一筆，於隔天第一次使用時產生。

    未完成任務數 > MAX_UNFINISHED 視為未達標：有補救券就自動抵用，否則扣金幣。
    連勝天數也以這裡的 passed 計算。
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="settlements")
    date = models.DateField()
    unfinished = models.PositiveSmallIntegerField()
    passed = models.BooleanField()
    penalty = models.PositiveIntegerField(default=0)
    used_pass = models.BooleanField(default=False)
    protected = models.BooleanField(default=False, help_text="生理期保護：未完成任務也不扣金幣、不中斷連勝")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date"]
        constraints = [models.UniqueConstraint(fields=["user", "date"], name="unique_settlement_per_day")]
        verbose_name = verbose_name_plural = "每日結算"

    def __str__(self) -> str:
        return f"{self.date} {'達標' if self.passed else '未達標'}"


class ScanRecord(models.Model):
    """一次成功的 AI 食物辨識（呼叫 Claude API），用來計算每日辨識上限與費用。"""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="scan_records")
    class Kind(models.TextChoices):
        PHOTO = "photo", "照片辨識"
        TEXT = "text", "文字估算"
        MENU = "menu", "菜單掃描"
        SWAP = "swap", "替換建議"

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    items = models.PositiveSmallIntegerField(default=0, help_text="辨識出的菜色數")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.PHOTO)

    class Meta:
        verbose_name = verbose_name_plural = "AI 辨識紀錄"


class CalorieBet(models.Model):
    """「熱量對賭」雙人挑戰：雙方押相同金幣，期間每天熱量達標率高的人拿走全部。"""

    class Status(models.TextChoices):
        PENDING = "pending", "等待對手加入"
        ACTIVE = "active", "進行中"
        FINISHED = "finished", "已結束"
        CANCELLED = "cancelled", "已取消"

    code = models.CharField(max_length=6, unique=True)
    creator = models.ForeignKey(User, on_delete=models.CASCADE, related_name="bets_created")
    opponent = models.ForeignKey(User, on_delete=models.CASCADE, related_name="bets_joined", null=True, blank=True)
    stake = models.PositiveIntegerField()
    days = models.PositiveSmallIntegerField()
    start = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    creator_score = models.PositiveSmallIntegerField(default=0)
    opponent_score = models.PositiveSmallIntegerField(default=0)
    winner = models.ForeignKey(User, on_delete=models.SET_NULL, related_name="bets_won", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = verbose_name_plural = "熱量對賭"

    @property
    def end(self):  # type: ignore[no-untyped-def]
        from datetime import timedelta
        return self.start + timedelta(days=self.days - 1) if self.start else None
