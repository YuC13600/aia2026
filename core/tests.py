"""每日紀錄、任務金幣與頁面互動測試。執行：``uv run manage.py test``"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Profile

from . import catalog, recognizer, services, views
from .models import CoinTransaction, DailySettlement, MealEntry, QuestClaim, Redemption, ScanRecord

D = date(2026, 12, 4)


def make_member(username: str = "amy") -> object:
    """建立個人資料已填好的正式會員。"""
    user = get_user_model().objects.create_user(username=username, password="pw-Secret-123")
    Profile.objects.create(
        user=user, sex="F", birth_year=2004, height_cm=163, weight_kg=62, target_weight_kg=55,
        activity_level="moderate", challenge_start=D,
    )
    return user


class CatalogTests(SimpleTestCase):
    def test_pct_is_clamped(self) -> None:
        self.assertEqual(catalog.pct(50, 100), 50)
        self.assertEqual(catalog.pct(300, 100), 100)
        self.assertEqual(catalog.pct(5, 0), 0)

    def test_light_thresholds(self) -> None:
        self.assertEqual(catalog.light_for(300), "green")
        self.assertEqual(catalog.light_for(600), "yellow")
        self.assertEqual(catalog.light_for(900), "red")

    def test_fake_recognize_is_deterministic(self) -> None:
        self.assertEqual(catalog.fake_recognize(42), catalog.fake_recognize(42))
        self.assertIn("key", catalog.fake_recognize(42)[0])


class ServiceTests(TestCase):
    def setUp(self) -> None:
        self.user = make_member()

    def test_meals_are_stored_per_date(self) -> None:
        services.add_meal(self.user, D, catalog.FOOD_DB["banana"], "snack", "demo", "banana")
        services.add_meal(self.user, D - timedelta(days=1), catalog.FOOD_DB["bubble_tea"], "snack", "demo", "bubble_tea")
        self.assertEqual(services.nutrition_summary(self.user, D)["kcal"], 105)
        self.assertEqual(services.nutrition_summary(self.user, D - timedelta(days=1))["kcal"], 550)

    def test_summary_uses_profile_goal(self) -> None:
        self.assertEqual(services.nutrition_summary(self.user, D)["goal"], self.user.profile.calorie_goal)

    def test_users_cannot_touch_each_others_meals(self) -> None:
        other = make_member("bob")
        meal = services.add_meal(other, D, catalog.FOOD_DB["banana"], "snack", "demo")
        self.assertFalse(services.delete_meal(self.user, meal.pk))
        self.assertTrue(MealEntry.objects.filter(pk=meal.pk).exists())

    def test_swap_replaces_meal(self) -> None:
        meal = services.add_meal(self.user, D, catalog.FOOD_DB["bubble_tea"], "snack", "demo", "bubble_tea")
        self.assertEqual(services.best_swap(self.user, D)["saving"], 550)
        new = services.apply_swap(self.user, meal.pk)
        assert new is not None
        self.assertEqual(new.food_key, "green_tea")
        self.assertEqual(services.nutrition_summary(self.user, D)["kcal"], 0)

    def test_claim_requires_done_and_only_once(self) -> None:
        self.assertEqual(services.claim_quest(self.user, D, "water"), 0)  # 還沒喝夠
        services.add_water(self.user, D, ml=5000)
        self.assertEqual(services.claim_quest(self.user, D, "water"), 25)
        self.assertEqual(services.claim_quest(self.user, D, "water"), 0)
        self.assertEqual(services.coin_balance(self.user), 25)

    def test_streak_doubles_reward(self) -> None:
        for days_ago in (1, 2, 3):
            DailySettlement.objects.create(user=self.user, date=D - timedelta(days=days_ago), unfinished=0, passed=True)
        DailySettlement.objects.create(user=self.user, date=D - timedelta(days=5), unfinished=4, passed=False)
        self.assertEqual(services.streak_days(self.user, D), 3)
        services.add_water(self.user, D, ml=5000)
        self.assertEqual(services.claim_quest(self.user, D, "water"), 50)  # 可驗證的任務加倍
        self.assertEqual(services.claim_quest(self.user, D, "sleep"), 10)  # 自行回報的任務不加倍

    def test_streak_breaks_on_failed_day(self) -> None:
        DailySettlement.objects.create(user=self.user, date=D - timedelta(days=1), unfinished=3, passed=False)
        DailySettlement.objects.create(user=self.user, date=D - timedelta(days=2), unfinished=0, passed=True)
        self.assertEqual(services.streak_days(self.user, D), 0)

    def test_redeem_checks_balance(self) -> None:
        self.assertIsNone(services.redeem(self.user, "cheat_pass"))
        CoinTransaction.objects.create(user=self.user, amount=600, kind="bonus")
        self.assertIsNotNone(services.redeem(self.user, "cheat_pass"))
        self.assertEqual(services.coin_balance(self.user), 100)
        self.assertEqual(services.owned_counts(self.user), {"cheat_pass": 1})

    def test_plan_adds_quest(self) -> None:
        services.choose_plan(self.user, D, "evening_jog")
        self.assertIn("plan_evening_jog", [q["id"] for q in services.quests_for(self.user, D)])

    def test_guest_seed_matches_demo_story(self) -> None:
        guest = services.create_guest()
        prof = Profile.objects.get(user=guest)
        self.assertTrue(prof.is_guest)
        d = services.today()
        self.assertEqual(prof.challenge_day(d), services.GUEST_CHALLENGE_DAY)
        self.assertEqual(services.coin_balance(guest), services.GUEST_START_COINS)
        self.assertTrue(services.has_streak_bonus(guest, d))
        self.assertGreater(services.nutrition_summary(guest, d)["over"], 0)  # 一開始就超標，才能示範補救計畫

    def test_reset_guest(self) -> None:
        guest = services.create_guest()
        services.add_water(guest, services.today(), 250)
        services.reset_guest(guest)
        self.assertEqual(services.get_activity(guest, services.today()).water_ml, 1250)
        self.assertEqual(services.coin_balance(guest), services.GUEST_START_COINS)


class SettlementTests(TestCase):
    """每日結算：未完成 2 個以上任務扣 50 金幣，有補救券先抵用。"""

    def setUp(self) -> None:
        self.user = make_member()
        # 註冊與挑戰都從 3 天前開始，才有日子可以結算
        start = D - timedelta(days=3)
        get_user_model().objects.filter(pk=self.user.pk).update(date_joined=timezone.make_aware(datetime.combine(start, time(9))))
        Profile.objects.filter(user=self.user).update(challenge_start=start)
        self.user.refresh_from_db()
        CoinTransaction.objects.create(user=self.user, amount=120, kind="bonus")

    def claim_all_but(self, d: date, skip: int) -> None:
        for q in catalog.QUESTS[: len(catalog.QUESTS) - skip]:
            QuestClaim.objects.create(user=self.user, date=d, quest_id=q["id"], coins=0)

    def test_settles_each_past_day_once(self) -> None:
        self.claim_all_but(D - timedelta(days=3), skip=0)  # 達標
        self.claim_all_but(D - timedelta(days=2), skip=1)  # 只差 1 個，仍達標
        # D-1 完全沒做 → 扣 50
        results = services.settle(self.user, D)
        self.assertEqual([r.passed for r in results], [True, True, False])
        self.assertEqual(results[-1].penalty, 50)
        self.assertEqual(services.coin_balance(self.user), 70)
        self.assertEqual(services.settle(self.user, D), [])  # 不會重複結算
        self.assertEqual(services.coin_balance(self.user), 70)

    def test_does_not_settle_today_or_before_signup(self) -> None:
        dates = [r.date for r in services.settle(self.user, D)]
        self.assertEqual(dates, [D - timedelta(days=3), D - timedelta(days=2), D - timedelta(days=1)])

    def test_cheat_pass_is_used_instead_of_coins(self) -> None:
        Redemption.objects.create(user=self.user, item_id="cheat_pass", price=500)
        results = services.settle(self.user, D)
        self.assertEqual([r.used_pass for r in results], [True, False, False])
        self.assertEqual(results[1].penalty, 50)
        self.assertEqual(services.owned_counts(self.user), {})  # 補救券已用完
        self.assertEqual(services.coin_balance(self.user), 20)

    def test_balance_never_goes_negative(self) -> None:
        services.settle(self.user, D)
        self.assertEqual(services.coin_balance(self.user), 0)
        self.assertEqual(sum(s.penalty for s in DailySettlement.objects.all()), 120)

    def test_penalty_shown_once_on_next_visit(self) -> None:
        self.client.force_login(self.user)
        with patch.object(services, "today", return_value=D):
            response = self.client.get(reverse("core:home"))
            self.assertContains(response, "扣除 50 金幣")
            self.assertNotContains(self.client.get(reverse("core:home")), "扣除 50 金幣")
            self.assertContains(self.client.get(reverse("core:quests")), "昨天有 3 個任務未完成，扣除 20 金幣")


@override_settings(COACH_BACKEND="demo")
class GuestViewTests(TestCase):
    """按下「以訪客試用」後成為訪客，所有功能都能用（AI 除外）。"""

    def setUp(self) -> None:
        views.FAKE_AI_LATENCY = 0
        self.client.post(reverse("accounts:guest_start"))

    def test_guest_is_created_only_by_button(self) -> None:
        anon = self.client_class()
        for path in ("core:home", "core:meals", "core:coach"):
            self.assertRedirects(anon.get(reverse(path)), reverse("accounts:welcome"))
        self.assertEqual(anon.post(reverse("core:add_water"), headers={"HX-Request": "true"})["HX-Redirect"], reverse("accounts:welcome"))
        self.assertEqual(Profile.objects.filter(is_guest=True).count(), 1)  # 只有 setUp 按按鈕建立的那一個
        response = self.client.get(reverse("core:home"))
        self.assertContains(response, "訪客模式")
        self.assertContains(response, "第 <span class=\"text-lime-400\">12</span>")
        self.client.get(reverse("core:meals"))
        self.assertEqual(Profile.objects.filter(is_guest=True).count(), 1)  # 同一個訪客

    def test_all_pages_render(self) -> None:
        for name in ("home", "meals", "scan", "quests", "coach"):
            self.assertEqual(self.client.get(reverse(f"core:{name}")).status_code, 200, name)

    def test_water_updates_activity(self) -> None:
        self.client.get(reverse("core:home"))
        response = self.client.post(reverse("core:add_water"))
        self.assertContains(response, "1500 <span")

    def test_post_only_endpoints(self) -> None:
        self.assertEqual(self.client.get(reverse("core:add_water")).status_code, 405)

    def test_claim_updates_coins_out_of_band(self) -> None:
        self.client.get(reverse("core:home"))
        response = self.client.post(reverse("core:claim", args=["sleep"]))
        self.assertContains(response, 'id="coin-count"')
        self.assertContains(response, str(services.GUEST_START_COINS + 10))  # 自行回報的任務不加倍

    def test_swap_meal(self) -> None:
        self.client.get(reverse("core:home"))
        tea = MealEntry.objects.get(food_key="bubble_tea")
        response = self.client.post(reverse("core:swap_meal", args=[tea.pk]))
        self.assertContains(response, "無糖綠茶")

    def test_guest_reset(self) -> None:
        self.client.get(reverse("core:home"))
        self.client.post(reverse("core:add_water"))
        self.client.post(reverse("accounts:reset_guest"))
        self.assertEqual(services.get_activity(Profile.objects.get().user, services.today()).water_ml, 1250)

    @override_settings(FOOD_RECOGNIZER="demo")
    def test_scan_demo_mode_then_add_selected(self) -> None:
        photo = SimpleUploadedFile("food.jpg", b"x" * 100, content_type="image/jpeg")
        response = self.client.post(reverse("core:scan_analyze"), {"photo": photo})
        self.assertContains(response, "範例資料")
        before = MealEntry.objects.count()
        response = self.client.post(reverse("core:scan_add"), {"slot": "dinner", "item": ["0"]})
        self.assertContains(response, "晚餐")
        self.assertEqual(MealEntry.objects.count(), before + 1)
        self.assertEqual(MealEntry.objects.latest("created_at").source, "demo")

    def test_sample_button_never_calls_api(self) -> None:
        with patch.object(recognizer, "recognize") as mocked:
            response = self.client.post(reverse("core:scan_analyze"), {"sample": "1"})
        mocked.assert_not_called()
        self.assertContains(response, "範例資料")

    def test_scan_add_requires_selection(self) -> None:
        self.client.post(reverse("core:scan_analyze"), {"sample": "1"})
        response = self.client.post(reverse("core:scan_add"), {"slot": "lunch"})
        self.assertContains(response, "請至少勾選一道菜")

    def test_scan_rejects_non_image(self) -> None:
        doc = SimpleUploadedFile("a.txt", b"hello", content_type="text/plain")
        self.assertContains(self.client.post(reverse("core:scan_analyze"), {"photo": doc}), "請上傳圖片檔")

    def test_coach_ask_is_saved(self) -> None:
        response = self.client.post(reverse("core:coach_ask"), {"message": "手搖飲怎麼點"})
        self.assertContains(response, "微糖")
        self.assertContains(self.client.get(reverse("core:coach")), "手搖飲怎麼點")

    def test_coach_plan_adds_quest(self) -> None:
        self.client.post(reverse("core:coach_plan"), {"plan": "evening_jog"})
        self.assertContains(self.client.get(reverse("core:quests")), "晚間慢跑 25 分鐘")


@override_settings(COACH_BACKEND="demo")
class MemberViewTests(TestCase):
    def test_incomplete_profile_redirects_to_setup(self) -> None:
        user = get_user_model().objects.create_user(username="new", password="pw-Secret-123")
        Profile.objects.create(user=user)
        self.client.force_login(user)
        response = self.client.get(reverse("core:home"))
        self.assertRedirects(response, reverse("accounts:profile") + "?setup=1")
        htmx = self.client.post(reverse("core:add_water"), headers={"HX-Request": "true"})
        self.assertEqual(htmx["HX-Redirect"], reverse("accounts:profile") + "?setup=1")

    def test_meals_history(self) -> None:
        user = make_member()
        self.client.force_login(user)
        yesterday = services.today() - timedelta(days=1)
        services.add_meal(user, yesterday, catalog.FOOD_DB["banana"], "snack", "demo")
        response = self.client.get(reverse("core:meals") + f"?d={yesterday.isoformat()}")
        self.assertContains(response, "香蕉")
        self.assertContains(response, "回到今天")
        self.assertNotContains(self.client.get(reverse("core:meals")), "香蕉")
        # 未來或格式錯誤的日期一律回到今天
        for bad in ("2999-01-01", "nope"):
            self.assertNotContains(self.client.get(reverse("core:meals") + f"?d={bad}"), "回到今天")

    def test_member_sees_own_data_without_guest_banner(self) -> None:
        user = make_member()
        self.client.force_login(user)
        response = self.client.get(reverse("core:home"))
        self.assertNotContains(response, "訪客模式")
        self.assertContains(response, f"/ {user.profile.calorie_goal} kcal")


@override_settings(FOOD_RECOGNIZER="claude", COACH_BACKEND="demo")
class ScanAccessTests(TestCase):
    """AI 拍照辨識只給會員，且每天有上限；訪客上傳照片得到範例結果。"""

    def setUp(self) -> None:
        views.FAKE_AI_LATENCY = 0

    def photo(self) -> SimpleUploadedFile:
        return SimpleUploadedFile("food.jpg", b"x" * 100, content_type="image/jpeg")

    def test_scan_uses_recognizer(self) -> None:
        self.client.force_login(make_member())
        fake = [{"name": "牛肉麵", "desc": "", "grams": 600, "kcal": 680, "protein": 35, "carbs": 80, "fat": 22, "confidence": 90}]
        photo = SimpleUploadedFile("food.jpg", b"x" * 100, content_type="image/jpeg")
        with patch.object(recognizer, "recognize", return_value=fake) as mocked:
            response = self.client.post(reverse("core:scan_analyze"), {"photo": photo})
        mocked.assert_called_once()
        self.assertContains(response, "牛肉麵")
        self.client.post(reverse("core:scan_add"), {"slot": "lunch", "item": ["0"]})
        meal = MealEntry.objects.get(name="牛肉麵")
        self.assertEqual((meal.source, meal.grams), ("ai", 600))

    def test_scan_shows_recognition_error(self) -> None:
        self.client.force_login(make_member())
        photo = SimpleUploadedFile("food.jpg", b"x" * 100, content_type="image/jpeg")
        with patch.object(recognizer, "recognize", side_effect=recognizer.RecognitionError("AI 服務暫時無法使用")):
            response = self.client.post(reverse("core:scan_analyze"), {"photo": photo})
        self.assertContains(response, "AI 服務暫時無法使用")

    def test_guest_photo_gets_sample_result_without_api(self) -> None:
        self.client.post(reverse("accounts:guest_start"))
        with patch.object(recognizer, "recognize") as mocked:
            response = self.client.post(reverse("core:scan_analyze"), {"photo": self.photo()})
        mocked.assert_not_called()
        self.assertContains(response, "範例資料")
        self.assertContains(response, "註冊會員")
        self.assertContains(self.client.get(reverse("core:scan")), "訪客模式會顯示範例結果")

    def test_member_scans_are_counted_and_limited(self) -> None:
        user = make_member()
        self.client.force_login(user)
        fake = [{"name": "香蕉", "desc": "", "grams": 120, "kcal": 105, "protein": 1, "carbs": 27, "fat": 0, "confidence": 95}]
        with patch.object(recognizer, "recognize", return_value=fake):
            response = self.client.post(reverse("core:scan_analyze"), {"photo": self.photo()})
        self.assertContains(response, f"今天還可以 AI 辨識 {services.SCAN_DAILY_LIMIT - 1} 次")
        ScanRecord.objects.bulk_create([ScanRecord(user=user)] * (services.SCAN_DAILY_LIMIT - 1))
        with patch.object(recognizer, "recognize") as mocked:
            response = self.client.post(reverse("core:scan_analyze"), {"photo": self.photo()})
        mocked.assert_not_called()
        self.assertContains(response, "今天的 AI 辨識已達")
        # 範例照片不受上限影響
        self.assertContains(self.client.post(reverse("core:scan_analyze"), {"sample": "1"}), "範例資料")

    def test_failed_scan_is_not_counted(self) -> None:
        user = make_member()
        self.client.force_login(user)
        with patch.object(recognizer, "recognize", side_effect=recognizer.RecognitionError("暫時無法使用")):
            self.client.post(reverse("core:scan_analyze"), {"photo": self.photo()})
        self.assertEqual(services.scans_today(user, services.today()), 0)


class SelfReportQuestTests(TestCase):
    """自行回報的任務（睡眠、補救方案）不列入每日結算，避免用它們逃過扣金幣。"""

    def test_manual_quests_do_not_count_for_settlement(self) -> None:
        user = make_member()
        services.claim_quest(user, D, "sleep")
        services.choose_plan(user, D, "evening_jog")
        services.claim_quest(user, D, "plan_evening_jog")
        self.assertEqual(services.unfinished_count(user, D), 3)  # 三個可驗證任務都還沒做
