"""女性生理期智慧調節模式。"""

from __future__ import annotations

from datetime import timedelta

from django.test import TestCase
from django.urls import reverse

from accounts.models import Profile

from . import catalog, coach_ai, services
from .models import CoinTransaction, DailySettlement, PeriodRecord
from .tests import make_member


class CycleStatusTests(TestCase):
    def setUp(self) -> None:
        self.user = make_member()  # 女性
        Profile.objects.filter(user=self.user).update(cycle_mode=True, cycle_length=28, period_length=5)
        self.user.profile.refresh_from_db()
        self.d = services.today()

    def start_ago(self, days: int) -> None:
        services.record_period(self.user, self.d - timedelta(days=days))

    def test_off_or_no_record_returns_none(self) -> None:
        self.assertIsNone(services.cycle_status(self.user, self.d))
        self.start_ago(2)
        Profile.objects.filter(user=self.user).update(cycle_mode=False)
        self.user.profile.refresh_from_db()
        self.assertIsNone(services.cycle_status(self.user, self.d))

    def test_phases(self) -> None:
        expected = {0: "menstrual", 4: "menstrual", 5: "follicular", 13: "ovulation", 17: "luteal", 21: "late_luteal", 27: "late_luteal"}
        for ago, phase in expected.items():
            PeriodRecord.objects.all().delete()
            self.start_ago(ago)
            status = services.cycle_status(self.user, self.d)
            self.assertEqual(status["phase"], phase, ago)
            self.assertEqual(status["day"], ago + 1)

    def test_overdue_wraps_and_average_length(self) -> None:
        self.start_ago(30)  # 超過 28 天還沒記錄 → 推算為新週期第 3 天
        self.assertEqual(services.cycle_status(self.user, self.d)["day"], 3)
        self.start_ago(60)  # 兩筆間隔 30 天 → 以 30 天為週期
        self.assertEqual(services.cycle_length_for(self.user), 30)

    def test_male_never_has_status(self) -> None:
        Profile.objects.filter(user=self.user).update(sex="M")
        self.user.profile.refresh_from_db()
        self.start_ago(1)
        self.assertIsNone(services.cycle_status(self.user, self.d))

    def test_relaxed_adjustments(self) -> None:
        base_carbs = services.nutrition_summary(self.user, self.d)["macros"]
        self.start_ago(1)
        summary = services.nutrition_summary(self.user, self.d)
        self.assertTrue(summary["cycle_relaxed"])
        carbs = next(m for m in summary["macros"] if m["key"] == "carbs")
        base = next(m for m in base_carbs if m["key"] == "carbs")
        self.assertEqual(carbs["goal"], round(base["goal"] * 1.2))
        self.assertEqual(services.burn_goal(self.user, self.d), catalog.CYCLE_BURN_GOAL_KCAL)
        today_plan = services.training_week(self.user, self.d)["days"][self.d.weekday()]
        self.assertEqual(today_plan["key"], "gentle")
        self.assertIn("生理週期", coach_ai.build_context(services.coach_snapshot(self.user, self.d)))

    def test_settlement_protected_and_streak_kept(self) -> None:
        CoinTransaction.objects.create(user=self.user, amount=500, kind=CoinTransaction.Kind.BONUS, note="測試")
        yesterday = self.d - timedelta(days=1)
        services.record_period(self.user, yesterday - timedelta(days=1))
        settlement = services._settle_day(self.user, yesterday)
        self.assertFalse(settlement.passed)
        self.assertTrue(settlement.protected)
        self.assertEqual(settlement.penalty, 0)
        self.assertEqual(services.coin_balance(self.user), 500)
        self.assertEqual(services.streak_days(self.user, self.d), 1)
        self.assertIn("生理期保護", services.settlement_message(settlement)[0])

    def test_follicular_day_still_penalized(self) -> None:
        CoinTransaction.objects.create(user=self.user, amount=500, kind=CoinTransaction.Kind.BONUS, note="測試")
        yesterday = self.d - timedelta(days=1)
        services.record_period(self.user, yesterday - timedelta(days=8))
        settlement = services._settle_day(self.user, yesterday)
        self.assertFalse(settlement.protected)
        self.assertEqual(settlement.penalty, catalog.PENALTY_COINS)


class CycleViewTests(TestCase):
    def setUp(self) -> None:
        self.user = make_member()
        self.client.force_login(self.user)
        self.url = reverse("core:cycle")

    def test_enable_record_and_home_chip(self) -> None:
        self.client.post(self.url, {"action": "settings", "cycle_mode": "on", "cycle_length": "30", "period_length": "6"})
        profile = Profile.objects.get(user=self.user)
        self.assertEqual((profile.cycle_mode, profile.cycle_length, profile.period_length), (True, 30, 6))
        start = services.today() - timedelta(days=2)
        self.client.post(self.url, {"action": "record", "start": start.isoformat()})
        self.assertTrue(PeriodRecord.objects.filter(start=start).exists())
        self.assertContains(self.client.get(self.url), "經期")
        self.assertContains(self.client.get(reverse("core:home")), "週期第 3 天")

    def test_invalid_settings(self) -> None:
        response = self.client.post(self.url, {"action": "settings", "cycle_mode": "on", "cycle_length": "50", "period_length": "5"}, follow=True)
        self.assertContains(response, "21–40")
        self.assertFalse(Profile.objects.get(user=self.user).cycle_mode)

    def test_male_cannot_enable(self) -> None:
        Profile.objects.filter(user=self.user).update(sex="M")
        self.client.post(self.url, {"action": "settings", "cycle_mode": "on", "cycle_length": "28", "period_length": "5"})
        self.assertFalse(Profile.objects.get(user=self.user).cycle_mode)
        self.assertContains(self.client.get(self.url), "性別設為女性")

    def test_delete_only_own_record(self) -> None:
        other = make_member("other")
        record = services.record_period(other, services.today())
        self.client.post(self.url, {"action": "delete", "record": str(record.id)})
        self.assertTrue(PeriodRecord.objects.filter(pk=record.pk).exists())
