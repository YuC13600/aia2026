"""商城內容型獎勵：主廚健康食譜、專屬客製菜單。"""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from . import catalog, coach_ai, services
from .models import CoinTransaction, CustomPlan, MealEntry, Redemption
from .test_recognizer import FakeMessages
from .tests import make_member


def give_coins(user: object, amount: int = 5000) -> None:
    CoinTransaction.objects.create(user=user, amount=amount, kind=CoinTransaction.Kind.BONUS, note="測試")


class RecipeDataTests(TestCase):
    def test_recipes_complete_and_consistent(self) -> None:
        self.assertEqual(len(catalog.RECIPES), 10)
        self.assertEqual(len({r["key"] for r in catalog.RECIPES}), 10)
        for r in catalog.RECIPES:
            self.assertTrue(r["ingredients"] and r["steps"], r["key"])
            self.assertLessEqual(abs(r["protein"] * 4 + r["carbs"] * 4 + r["fat"] * 9 - r["kcal"]), max(40, r["kcal"] * 0.15), r["key"])


class RecipeRewardTests(TestCase):
    def setUp(self) -> None:
        self.user = make_member()
        self.client.force_login(self.user)
        give_coins(self.user)

    def test_locked_until_redeemed(self) -> None:
        self.assertContains(self.client.get(reverse("core:rewards")), "🔒")
        self.client.post(reverse("core:rewards"), {"action": "recipe", "recipe": "salmon_broccoli", "slot": "dinner"})
        self.assertFalse(MealEntry.objects.exists())

    def test_redeem_then_add_to_plan(self) -> None:
        response = self.client.post(reverse("core:redeem", args=["chef_recipe"]))
        self.assertEqual(response["HX-Redirect"], reverse("core:rewards"))
        self.assertContains(self.client.get(reverse("core:rewards")), "蒜香舒肥雞胸")
        tomorrow = services.today() + timedelta(days=1)
        response = self.client.post(reverse("core:rewards"), {"action": "recipe", "recipe": "salmon_broccoli", "slot": "dinner", "d": tomorrow.isoformat()})
        self.assertRedirects(response, f"{reverse('core:meals')}?d={tomorrow.isoformat()}")
        meal = MealEntry.objects.get()
        self.assertEqual((meal.name, meal.date, meal.planned, meal.kcal), ("烤鮭魚佐花椰菜", tomorrow, True, 380))

    def test_recipes_cannot_be_bought_twice(self) -> None:
        self.client.post(reverse("core:redeem", args=["chef_recipe"]))
        balance = services.coin_balance(self.user)
        self.client.post(reverse("core:redeem", args=["chef_recipe"]))
        self.assertEqual(services.coin_balance(self.user), balance)
        self.assertEqual(Redemption.objects.filter(item_id="chef_recipe").count(), 1)


WEEK = {"days": [
    {"meals": [
        {"slot": "dinner", "name": "鮭魚便當", "desc": "", "kcal": 600, "protein": 35, "carbs": 60, "fat": 20},
        {"slot": "breakfast", "name": "蛋餅", "desc": "", "kcal": 300.4, "protein": 12, "carbs": 35, "fat": 12},
        {"slot": "brunch", "name": "錯的餐別", "desc": "", "kcal": 1, "protein": 0, "carbs": 0, "fat": 0},
    ]} for _ in range(8)
]}


class CustomPlanTests(TestCase):
    def setUp(self) -> None:
        self.user = make_member()
        self.client.force_login(self.user)
        give_coins(self.user)

    def test_week_plan_parsing(self) -> None:
        api = FakeMessages(json.dumps(WEEK, ensure_ascii=False))
        days = coach_ai.week_plan(services.coach_snapshot(self.user, services.today()), messages_api=api)
        self.assertEqual(len(days), 7)
        self.assertEqual([m["name"] for m in days[0]["meals"]], ["蛋餅", "鮭魚便當"])  # 依餐別排序、去除無效餐別
        self.assertEqual(days[0]["kcal"], 900)

    def test_incomplete_week_rejected(self) -> None:
        api = FakeMessages(json.dumps({"days": WEEK["days"][:3]}, ensure_ascii=False))
        with self.assertRaises(coach_ai.CoachError):
            coach_ai.week_plan(services.coach_snapshot(self.user, services.today()), messages_api=api)

    def test_generate_consumes_one_credit_and_adds_day(self) -> None:
        self.assertEqual(self.client.post(reverse("core:redeem", args=["custom_plan"]))["HX-Redirect"], reverse("core:rewards"))
        self.assertEqual(services.plan_credits(self.user), 1)
        days = catalog.demo_plan()
        with patch.object(coach_ai, "week_plan", return_value=days) as mocked:
            self.client.post(reverse("core:rewards"), {"action": "generate"})
        mocked.assert_called_once()
        plan = CustomPlan.objects.get()
        self.assertEqual((plan.source, services.plan_credits(self.user)), ("ai", 0))
        target = services.today() + timedelta(days=2)
        self.client.post(reverse("core:rewards"), {"action": "plan_day", "plan": plan.id, "day": "1", "d": target.isoformat()})
        meals = MealEntry.objects.filter(date=target)
        self.assertEqual(len(meals), len(days[1]["meals"]))
        self.assertTrue(all(m.planned for m in meals))

    def test_ai_failure_keeps_credit(self) -> None:
        self.client.post(reverse("core:redeem", args=["custom_plan"]))
        with patch.object(coach_ai, "week_plan", side_effect=coach_ai.CoachError("AI 服務暫時無法使用")):
            response = self.client.post(reverse("core:rewards"), {"action": "generate"}, follow=True)
        self.assertContains(response, "兌換次數沒有扣除")
        self.assertEqual(services.plan_credits(self.user), 1)

    def test_guest_gets_demo_plan_without_api(self) -> None:
        guest = self.client_class()
        guest.post(reverse("accounts:guest_start"))  # 訪客有 2450 金幣
        guest.post(reverse("core:redeem", args=["custom_plan"]))
        with patch.object(coach_ai, "week_plan") as mocked:
            response = guest.post(reverse("core:rewards"), {"action": "generate"}, follow=True)
        mocked.assert_not_called()
        self.assertContains(response, "範例菜單")
        self.assertContains(response, "第 7 天")

    def test_generate_without_credit(self) -> None:
        response = self.client.post(reverse("core:rewards"), {"action": "generate"}, follow=True)
        self.assertContains(response, "請先到獎勵商城兌換")
