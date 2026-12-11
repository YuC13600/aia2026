"""手動新增餐點、份量調整、預先規劃菜單、AI 文字估算。"""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from . import catalog, recognizer, services
from .models import MealEntry, ScanRecord
from .test_recognizer import ITEMS, FakeMessages
from .tests import make_member

BENTO = catalog.FOOD_DB["fried_chicken_bento"]  # 950 kcal


class CatalogDataTests(SimpleTestCase):
    def test_every_food_is_categorized_and_consistent(self) -> None:
        listed = [k for keys in catalog.FOOD_CATEGORIES.values() for k in keys]
        self.assertEqual(sorted(listed), sorted(catalog.FOOD_DB))
        for key, food in catalog.FOOD_DB.items():
            estimate = food["protein"] * 4 + food["carbs"] * 4 + food["fat"] * 9
            self.assertLessEqual(abs(estimate - food["kcal"]), max(40, food["kcal"] * 0.15), key)


class PortionAndPlanTests(TestCase):
    def setUp(self) -> None:
        self.user = make_member()
        self.today = services.today()

    def test_portion_scales_from_base_without_drift(self) -> None:
        meal = services.add_meal(self.user, self.today, BENTO, "lunch", MealEntry.Source.MANUAL, portion=1.5)
        self.assertEqual(meal.kcal, 1425)
        for p in (0.75, 1.25, 0.5, 2.0, 1.0):
            meal = services.set_meal_portion(self.user, meal.id, p)
        self.assertEqual((meal.kcal, meal.protein, meal.fat), (950, 38, 40))
        self.assertIsNone(services.set_meal_portion(self.user, meal.id, 3.0))  # 不在選項內

    def test_planned_meals_do_not_count_until_eaten(self) -> None:
        meal = services.add_meal(self.user, self.today, BENTO, "lunch", MealEntry.Source.MANUAL, planned=True)
        self.assertEqual(services.nutrition_summary(self.user, self.today)["kcal"], 0)
        self.assertEqual(services.planned_kcal(self.user, self.today), 950)
        services.mark_meal_eaten(self.user, meal.id)
        self.assertEqual(services.nutrition_summary(self.user, self.today)["kcal"], 950)
        self.assertEqual(services.planned_kcal(self.user, self.today), 0)

    def test_future_plan_cannot_be_marked_eaten(self) -> None:
        tomorrow = self.today + timedelta(days=1)
        meal = services.add_meal(self.user, tomorrow, BENTO, "lunch", MealEntry.Source.MANUAL, planned=True)
        self.assertIsNone(services.mark_meal_eaten(self.user, meal.id))

    def test_meals_quest_ignores_planned(self) -> None:
        for slot in catalog.MAIN_SLOTS:
            services.add_meal(self.user, self.today, BENTO, slot, MealEntry.Source.MANUAL, planned=True)
        meals_quest = next(q for q in catalog.QUESTS if q["kind"] == "meals")
        self.assertEqual(services.quest_progress(self.user, self.today, meals_quest), ("0/3", False))

    def test_swap_keeps_portion_and_plan(self) -> None:
        meal = services.add_meal(self.user, self.today, BENTO, "lunch", MealEntry.Source.MANUAL, "fried_chicken_bento", planned=True, portion=0.5)
        new = services.apply_swap(self.user, meal.id)
        self.assertEqual((new.planned, new.portion, new.kcal), (True, 0.5, 325))


class MealAddViewTests(TestCase):
    def setUp(self) -> None:
        self.user = make_member()
        self.client.force_login(self.user)
        self.today = services.today()

    def test_meals_page_allows_planning_days(self) -> None:
        ahead = self.today + timedelta(days=catalog.PLAN_DAYS)
        self.assertContains(self.client.get(reverse("core:meals"), {"d": ahead.isoformat()}), "正在規劃")
        too_far = self.today + timedelta(days=catalog.PLAN_DAYS + 1)
        self.assertNotContains(self.client.get(reverse("core:meals"), {"d": too_far.isoformat()}), "正在規劃")

    def test_add_page_renders(self) -> None:
        response = self.client.get(reverse("core:meal_add"), {"slot": "dinner"})
        self.assertContains(response, "炸雞腿便當")
        self.assertContains(response, "AI 估算熱量")

    def test_add_catalog_food_with_portion(self) -> None:
        response = self.client.post(reverse("core:meal_add"), {"mode": "catalog", "food": "bubble_tea", "slot": "snack", "planned": "0", "portion": "0.5", "d": self.today.isoformat()})
        self.assertRedirects(response, reverse("core:meals"))
        meal = MealEntry.objects.get()
        self.assertEqual((meal.slot, meal.kcal, meal.planned, meal.source, meal.food_key), ("snack", 275, False, "manual", "bubble_tea"))

    def test_future_day_is_always_planned(self) -> None:
        tomorrow = self.today + timedelta(days=1)
        self.client.post(reverse("core:meal_add"), {"mode": "catalog", "food": "apple", "slot": "snack", "planned": "0", "d": tomorrow.isoformat()})
        self.assertTrue(MealEntry.objects.get().planned)

    def test_custom_food_validation(self) -> None:
        url = reverse("core:meal_add")
        self.client.post(url, {"mode": "custom", "name": "咖哩飯", "kcal": "abc", "slot": "dinner"})
        self.assertFalse(MealEntry.objects.exists())
        self.client.post(url, {"mode": "custom", "name": "咖哩飯", "kcal": "720", "protein": "", "slot": "dinner"})
        meal = MealEntry.objects.get()
        self.assertEqual((meal.name, meal.kcal, meal.protein), ("咖哩飯", 720, 0))

    def test_portion_and_eat_endpoints(self) -> None:
        meal = services.add_meal(self.user, self.today, BENTO, "lunch", MealEntry.Source.MANUAL, planned=True)
        response = self.client.post(reverse("core:meal_portion", args=[meal.id]), {"portion": "0.5"})
        self.assertContains(response, "已改為 ½ 份")
        response = self.client.post(reverse("core:meal_eat", args=[meal.id]))
        self.assertContains(response, "已記錄吃了")
        meal.refresh_from_db()
        self.assertEqual((meal.kcal, meal.planned), (475, False))

    def test_estimate_flow_uses_text_quota_only(self) -> None:
        fake = [{"name": "牛肉麵", "desc": "大碗", "grams": 700, "kcal": 750, "protein": 38, "carbs": 85, "fat": 25, "confidence": 80},
                {"name": "滷蛋", "desc": "一顆", "grams": 55, "kcal": 80, "protein": 7, "carbs": 1, "fat": 5, "confidence": 90}]
        with patch.object(recognizer, "estimate_from_text", return_value=fake):
            response = self.client.post(reverse("core:meal_estimate"), {"text": "大碗牛肉麵加滷蛋"})
        self.assertContains(response, "牛肉麵")
        # 沒勾選：保留結果可以重新勾選
        self.assertContains(self.client.post(reverse("core:meal_add"), {"mode": "estimate", "slot": "lunch"}), "請至少勾選")
        response = self.client.post(reverse("core:meal_add"), {"mode": "estimate", "item": ["1"], "slot": "lunch", "planned": "0"}, headers={"HX-Request": "true"})
        self.assertEqual(response["HX-Redirect"], reverse("core:meals"))
        meal = MealEntry.objects.get()
        self.assertEqual((meal.name, meal.source), ("滷蛋", "ai_text"))
        self.assertEqual(services.scans_left(self.user, self.today, ScanRecord.Kind.TEXT), services.TEXT_DAILY_LIMIT - 1)
        self.assertEqual(services.scans_left(self.user, self.today), services.SCAN_DAILY_LIMIT)  # 照片額度不受影響

    def test_guest_cannot_estimate(self) -> None:
        guest_client = self.client_class()
        guest_client.post(reverse("accounts:guest_start"))
        with patch.object(recognizer, "estimate_from_text") as mocked:
            response = guest_client.post(reverse("core:meal_estimate"), {"text": "牛肉麵"})
        mocked.assert_not_called()
        self.assertContains(response, "限會員")


class EstimateFromTextTests(SimpleTestCase):
    def test_parses_items_and_sends_text_only(self) -> None:
        api = FakeMessages(json.dumps(ITEMS, ensure_ascii=False))
        items = recognizer.estimate_from_text("  滷肉飯\n加燙青菜 ", messages_api=api)
        self.assertEqual([i["name"] for i in items], ["滷肉飯", "燙青菜"])
        self.assertEqual(api.kwargs["messages"][0]["content"], "我吃了：滷肉飯 加燙青菜")
        self.assertEqual(api.kwargs["output_config"]["effort"], "low")

    def test_empty_text_rejected_without_calling_api(self) -> None:
        api = FakeMessages()
        with self.assertRaisesMessage(recognizer.RecognitionError, "請輸入"):
            recognizer.estimate_from_text("   ", messages_api=api)
        self.assertEqual(api.kwargs, {})


SWAP_JSON = {"options": [
    {"name": "烤雞腿便當（少飯）", "desc": "去皮、半碗飯", "grams": 450, "kcal": 620.4, "protein": 42, "carbs": 65, "fat": 18, "reason": "少 330 kcal、蛋白質更高"},
    {"name": "  ", "desc": "", "grams": 0, "kcal": 0, "protein": 0, "carbs": 0, "fat": 0, "reason": ""},
    {"name": "雞胸肉便當", "desc": "水煮雞胸", "grams": 400, "kcal": 520, "protein": 45, "carbs": 55, "fat": 10, "reason": "低脂高蛋白"},
    {"name": "第三個", "desc": "", "grams": 1, "kcal": 1, "protein": 0, "carbs": 0, "fat": 0, "reason": "多餘"},
]}


class SwapOptionsTests(TestCase):
    def test_parses_two_options_with_meal_context(self) -> None:
        from . import coach_ai
        api = FakeMessages(json.dumps(SWAP_JSON, ensure_ascii=False))
        snapshot = services.coach_snapshot(make_member(), services.today())
        meal = {"slot": "午餐", "name": "炸雞腿便當", "desc": "", "kcal": 950, "protein": 38, "carbs": 110, "fat": 40}
        options = coach_ai.swap_options(snapshot, meal, messages_api=api)
        self.assertEqual([o["name"] for o in options], ["烤雞腿便當（少飯）", "雞胸肉便當"])
        self.assertEqual(options[0]["kcal"], 620)
        self.assertIn("炸雞腿便當", api.kwargs["messages"][0]["content"])
        self.assertEqual(api.kwargs["output_config"]["effort"], "low")


class SwapViewTests(TestCase):
    OPTIONS = [{"name": "烤雞腿便當", "desc": "少飯", "reason": "少 300 kcal", "grams": 450, "kcal": 620, "protein": 42, "carbs": 65, "fat": 18},
               {"name": "雞胸便當", "desc": "", "reason": "低脂", "grams": 400, "kcal": 520, "protein": 45, "carbs": 55, "fat": 10}]

    def setUp(self) -> None:
        self.user = make_member()
        self.client.force_login(self.user)
        # AI 辨識加入的餐點沒有 food_key，原本的固定替換表無法處理
        self.meal = services.add_meal(self.user, services.today(), BENTO, "lunch", MealEntry.Source.AI, planned=True)

    def test_suggest_then_apply(self) -> None:
        from . import coach_ai
        with patch.object(coach_ai, "swap_options", return_value=self.OPTIONS) as mocked:
            response = self.client.post(reverse("core:meal_swap_ai", args=[self.meal.id]))
        mocked.assert_called_once()
        self.assertContains(response, "雞胸便當")
        response = self.client.post(reverse("core:meal_swap_apply", args=[self.meal.id]), {"option": "1"})
        self.assertContains(response, "已替換為「雞胸便當」")
        new = MealEntry.objects.get()
        self.assertEqual((new.name, new.kcal, new.slot, new.planned, new.source), ("雞胸便當", 520, "lunch", True, "swap"))
        self.assertEqual(services.scans_left(self.user, services.today(), ScanRecord.Kind.SWAP), services.SWAP_DAILY_LIMIT - 1)

    def test_apply_rejects_options_for_other_meal(self) -> None:
        from . import coach_ai
        other = services.add_meal(self.user, services.today(), BENTO, "dinner", MealEntry.Source.AI)
        with patch.object(coach_ai, "swap_options", return_value=self.OPTIONS):
            self.client.post(reverse("core:meal_swap_ai", args=[self.meal.id]))
        response = self.client.post(reverse("core:meal_swap_apply", args=[other.id]), {"option": "0"})
        self.assertContains(response, "已過期")
        self.assertEqual(MealEntry.objects.filter(name="炸雞腿便當").count(), 2)

    def test_ai_error_is_shown(self) -> None:
        from . import coach_ai
        with patch.object(coach_ai, "swap_options", side_effect=coach_ai.CoachError("AI 服務暫時無法使用")):
            response = self.client.post(reverse("core:meal_swap_ai", args=[self.meal.id]))
        self.assertContains(response, "AI 服務暫時無法使用")
        self.assertEqual(services.scans_left(self.user, services.today(), ScanRecord.Kind.SWAP), services.SWAP_DAILY_LIMIT)

    def test_guest_has_no_ai_swap(self) -> None:
        from . import coach_ai
        guest = self.client_class()
        guest.post(reverse("accounts:guest_start"))
        self.assertNotContains(guest.get(reverse("core:meals")), "AI 建議更健康的替代")
        guest_meal = MealEntry.objects.filter(user__profile__is_guest=True).first()
        with patch.object(coach_ai, "swap_options") as mocked:
            response = guest.post(reverse("core:meal_swap_ai", args=[guest_meal.id]))
        mocked.assert_not_called()
        self.assertContains(response, "限會員")


MENU_JSON = {
    "dishes": [
        {"name": "雞腿便當", "price": "110", "note": "炸", "kcal": 950, "protein": 38, "carbs": 110, "fat": 40, "light": "red"},
        {"name": "燙青菜", "price": "", "note": "", "kcal": 80, "protein": 3, "carbs": 8, "fat": 4, "light": "green"},
        {"name": "滷蛋", "price": "15", "note": "", "kcal": 80, "protein": 7, "carbs": 2, "fat": 5, "light": "blue"},
        {"name": " ", "price": "", "note": "", "kcal": 0, "protein": 0, "carbs": 0, "fat": 0, "light": "green"},
    ],
    "combo": [1, 2, 2, 9, -1],
    "reason": "清淡高蛋白",
}


class MenuScanTests(TestCase):
    def setUp(self) -> None:
        from . import views
        views.FAKE_AI_LATENCY = 0
        self.user = make_member()
        self.client.force_login(self.user)

    def test_parse_menu_cleans_output(self) -> None:
        result = recognizer.parse_menu(json.dumps(MENU_JSON, ensure_ascii=False))
        self.assertEqual([d["name"] for d in result["dishes"]], ["雞腿便當", "燙青菜", "滷蛋"])
        self.assertEqual(result["dishes"][2]["light"], "green")  # 無效燈號改用熱量分級
        self.assertEqual(result["combo"], [1, 2])  # 去除重複與超出範圍的索引

    def test_scan_menu_sends_budget_and_high_res_image(self) -> None:
        from PIL import Image
        from .test_recognizer import _png
        api = FakeMessages(json.dumps(MENU_JSON, ensure_ascii=False))
        recognizer.scan_menu(_png((4000, 3000)), "今天還剩 500 kcal", messages_api=api)
        content = api.kwargs["messages"][0]["content"]
        self.assertIn("今天還剩 500 kcal", content[1]["text"])
        import base64, io
        with Image.open(io.BytesIO(base64.b64decode(content[0]["source"]["data"]))) as img:
            self.assertEqual(max(img.size), recognizer.MENU_MAX_IMAGE_SIDE)

    def test_remaining_budget_counts_planned_meals(self) -> None:
        today = services.today()
        goal = services.nutrition_summary(self.user, today)["goal"]
        services.add_meal(self.user, today, BENTO, "lunch", MealEntry.Source.MANUAL)
        services.add_meal(self.user, today, catalog.FOOD_DB["apple"], "snack", MealEntry.Source.MANUAL, planned=True)
        self.assertEqual(services.remaining_budget(self.user, today)["kcal"], goal - 950 - 95)

    def test_member_menu_scan_then_add_combo(self) -> None:
        from django.core.files.uploadedfile import SimpleUploadedFile
        photo = SimpleUploadedFile("menu.jpg", b"x" * 100, content_type="image/jpeg")
        parsed = recognizer.parse_menu(json.dumps(MENU_JSON, ensure_ascii=False))
        with patch.object(recognizer, "scan_menu", return_value=parsed) as mocked:
            response = self.client.post(reverse("core:menu_analyze"), {"photo": photo})
        self.assertIn("kcal 的額度", mocked.call_args.args[1])
        self.assertContains(response, "推薦這樣點")
        self.assertContains(response, "高熱量地雷")
        response = self.client.post(reverse("core:meal_add"), {"mode": "menu", "item": ["1", "2"], "slot": "dinner", "planned": "1"}, headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 204)
        meals = MealEntry.objects.order_by("id")
        self.assertEqual([(m.name, m.planned, m.source) for m in meals], [("燙青菜", True, "ai"), ("滷蛋", True, "ai")])
        self.assertEqual(services.scans_left(self.user, services.today(), ScanRecord.Kind.MENU), services.MENU_DAILY_LIMIT - 1)
        self.assertEqual(services.scans_left(self.user, services.today()), services.SCAN_DAILY_LIMIT)

    def test_guest_gets_sample_menu_without_api(self) -> None:
        guest = self.client_class()
        guest.post(reverse("accounts:guest_start"))
        self.assertContains(guest.get(reverse("core:scan"), {"mode": "menu"}), "菜單掃描避雷針")
        with patch.object(recognizer, "scan_menu") as mocked:
            response = guest.post(reverse("core:menu_analyze"), {"sample": "1"})
        mocked.assert_not_called()
        self.assertContains(response, "範例資料")
        self.assertContains(response, "燙青菜")

    def test_demo_combo_stays_within_budget(self) -> None:
        for budget in (900, 400, 150):
            result = catalog.demo_menu(budget)
            total = sum(result["dishes"][i]["kcal"] for i in result["combo"])
            self.assertLessEqual(total, budget)
            self.assertTrue(all(result["dishes"][i]["light"] != "red" for i in result["combo"]))
        self.assertTrue(catalog.demo_menu(-100)["combo"])  # 超標時仍推薦清淡的
