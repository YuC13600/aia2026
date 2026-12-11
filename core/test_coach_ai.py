"""AI 營養師測試：以假 API 取代 Claude，不會產生費用。"""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

import anthropic
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from accounts.models import Profile

from . import catalog, coach_ai, services
from .models import ChatMessage, CoachPlanSet
from .test_recognizer import FakeMessages, _api_error


def snapshot(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "date": "2026-12-05", "day": 12, "total_days": 30, "streak": 3,
        "profile": {"complete": True, "sex": "女", "age": 22, "height_cm": 163, "weight_kg": 62,
                    "target_weight_kg": 55, "activity": "中度（每週運動 3–5 天）"},
        "summary": {"kcal": 1920, "goal": 1620, "left": -300, "over": 300,
                    "macros": [{"label": "蛋白質", "value": 64, "goal": 99}]},
        "steps": 8320, "active_kcal": 312, "water_ml": 1250, "water_goal": 2200,
        "meals": [{"slot": "點心", "name": "珍珠奶茶（全糖）", "kcal": 550}],
        "chosen_plan": "",
    }
    data.update(overrides)
    return data


PLANS = {"plans": [
    {"title": "晚餐改吃鮭魚沙拉", "saving_kcal": 250, "points": ["高蛋白", "Omega-3", "飽足感", "多的會被截掉"], "emoji": "🥗"},
    {"title": "  ", "saving_kcal": 100, "points": [], "emoji": ""},
    {"title": "飯後快走 40 分鐘", "saving_kcal": -20, "points": ["提升代謝"], "emoji": ""},
    {"title": "第三個方案不會出現", "saving_kcal": 100, "points": [], "emoji": "x"},
]}


class ContextTests(SimpleTestCase):
    def test_context_contains_key_numbers(self) -> None:
        text = coach_ai.build_context(snapshot())
        for expected in ("超標 300 kcal", "目標 1620 kcal", "珍珠奶茶（全糖）", "1250/2200 ml", "連續達標 3 天", "62 kg"):
            self.assertIn(expected, text)

    def test_incomplete_profile(self) -> None:
        text = coach_ai.build_context(snapshot(profile={"complete": False}, meals=[]))
        self.assertIn("尚未填寫", text)
        self.assertIn("尚未記錄", text)

    def test_history_starts_with_user_and_alternates(self) -> None:
        history: list[coach_ai.ChatTurn] = [
            {"role": "bot", "text": "嗨！"},
            {"role": "user", "text": "Q1"}, {"role": "bot", "text": "A1"},
            {"role": "user", "text": "Q2"},  # 上次 AI 失敗沒有回覆
        ]
        msgs = coach_ai._history_messages(history, "Q3")
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant", "user"])
        self.assertEqual(msgs[-1]["content"], "Q2\nQ3")

    def test_history_is_trimmed(self) -> None:
        history: list[coach_ai.ChatTurn] = [{"role": "user" if i % 2 == 0 else "bot", "text": str(i)} for i in range(40)]
        msgs = coach_ai._history_messages(history, "now")
        self.assertLessEqual(len(msgs), coach_ai.HISTORY_MESSAGES + 1)
        self.assertEqual(msgs[0]["role"], "user")


class ChatTests(SimpleTestCase):
    def test_request_shape(self) -> None:
        api = FakeMessages("今天還可以多喝水 💧")
        reply = coach_ai.chat(snapshot(), [], "怎麼喝水", messages_api=api)
        self.assertEqual(reply, "今天還可以多喝水 💧")
        kw = api.kwargs
        self.assertEqual(kw["model"], "claude-opus-5-5")
        self.assertEqual(kw["fallbacks"], "default")
        self.assertEqual(kw["output_config"], {"effort": "low"})
        self.assertNotIn("thinking", kw)  # Opus 5.5 一律開啟思考，以 effort 控制
        self.assertIn("超標 300 kcal", kw["system"])
        self.assertEqual(kw["messages"], [{"role": "user", "content": "怎麼喝水"}])

    def test_refusal_and_empty(self) -> None:
        with self.assertRaises(coach_ai.CoachError):
            coach_ai.chat(snapshot(), [], "x", messages_api=FakeMessages("", stop_reason="refusal"))
        with self.assertRaises(coach_ai.CoachError):
            coach_ai.chat(snapshot(), [], "x", messages_api=FakeMessages("   "))

    def test_api_errors_become_friendly(self) -> None:
        err = _api_error(anthropic.BadRequestError, 400, "Your credit balance is too low")
        with self.assertRaisesMessage(coach_ai.CoachError, "額度不足"):
            coach_ai.chat(snapshot(), [], "x", messages_api=FakeMessages(error=err))


class PlanTests(SimpleTestCase):
    def test_parses_and_cleans_plans(self) -> None:
        api = FakeMessages(json.dumps(PLANS, ensure_ascii=False))
        plans = coach_ai.recovery_plans(snapshot(), messages_api=api)
        self.assertEqual([p["id"] for p in plans], ["ai1", "ai2"])
        self.assertEqual(plans[0]["saving"], "-250 kcal")
        self.assertEqual(len(plans[0]["points"]), 3)
        self.assertEqual(plans[1]["saving"], "-0 kcal")  # 負數歸零
        self.assertEqual(plans[1]["emoji"], "✨")
        self.assertEqual(api.kwargs["output_config"]["format"]["type"], "json_schema")

    def test_bad_output(self) -> None:
        for api in (FakeMessages("not json"), FakeMessages('{"plans": []}'), FakeMessages("", stop_reason="max_tokens")):
            with self.assertRaises(coach_ai.CoachError):
                coach_ai.recovery_plans(snapshot(), messages_api=api)


@override_settings(COACH_BACKEND="claude")
class CoachServiceTests(TestCase):
    def setUp(self) -> None:
        self.user = get_user_model().objects.create_user(username="amy", password="pw-Secret-123")
        Profile.objects.create(user=self.user, sex="F", birth_year=2004, height_cm=163, weight_kg=62, target_weight_kg=55)
        self.d = services.today()

    def test_ai_reply_is_saved_with_history(self) -> None:
        with patch.object(coach_ai, "chat", return_value="AI 回覆") as chat:
            services.ask_coach(self.user, self.d, "第一題")
            msgs, notice = services.ask_coach(self.user, self.d, "第二題")
        self.assertIsNone(notice)
        self.assertEqual([m.text for m in msgs], ["第二題", "AI 回覆"])
        history = chat.call_args.args[1]
        self.assertEqual([h["text"] for h in history], ["第一題", "AI 回覆"])

    def test_falls_back_to_canned_reply(self) -> None:
        with patch.object(coach_ai, "chat", side_effect=coach_ai.CoachError("AI 服務暫時無法使用")):
            msgs, notice = services.ask_coach(self.user, self.d, "手搖飲怎麼點")
        self.assertIn("微糖", msgs[1].text)
        self.assertIn("AI 服務暫時無法使用", notice or "")

    def test_daily_limit(self) -> None:
        ChatMessage.objects.bulk_create([ChatMessage(user=self.user, role="user", text="q")] * services.COACH_DAILY_LIMIT)
        with patch.object(coach_ai, "chat") as chat:
            _, notice = services.ask_coach(self.user, self.d, "再一題")
        chat.assert_not_called()
        self.assertIn("已達", notice or "")

    def test_plans_are_cached_until_kcal_changes(self) -> None:
        ai_plans = [{"id": "ai1", "title": "晚餐換沙拉", "saving": "-200 kcal", "points": [], "emoji": "🥗"}]
        with patch.object(coach_ai, "recovery_plans", return_value=ai_plans) as gen:
            self.assertEqual(services.plans_for(self.user, self.d)[0], ai_plans)
            services.plans_for(self.user, self.d)
            self.assertEqual(gen.call_count, 1)
            services.add_meal(self.user, self.d, catalog.FOOD_DB["banana"], "snack", "demo")
            self.assertIsNone(services.cached_plans(self.user, self.d))
            services.plans_for(self.user, self.d)
            self.assertEqual(gen.call_count, 2)

    def test_failed_plans_use_presets_without_caching(self) -> None:
        with patch.object(coach_ai, "recovery_plans", side_effect=coach_ai.CoachError("無法連線")):
            plans, notice = services.plans_for(self.user, self.d)
        self.assertEqual(plans, catalog.RECOVERY_PLANS)
        self.assertIn("無法連線", notice or "")
        self.assertFalse(CoachPlanSet.objects.exists())

    def test_choose_ai_plan_creates_quest_with_snapshot(self) -> None:
        ai_plans = [{"id": "ai1", "title": "晚餐換沙拉", "saving": "-200 kcal", "points": [], "emoji": "🥗"}]
        with patch.object(coach_ai, "recovery_plans", return_value=ai_plans):
            services.plans_for(self.user, self.d)
        services.choose_plan(self.user, self.d, "ai1")
        CoachPlanSet.objects.all().delete()  # 方案快取消失也不影響已選擇的內容
        self.assertEqual(services.chosen_plan(self.user, self.d)["title"], "晚餐換沙拉")
        self.assertIn("晚餐換沙拉", [q["title"] for q in services.quests_for(self.user, self.d)])
        self.assertIsNone(services.choose_plan(self.user, self.d, "nope"))

    def test_snapshot_reflects_today(self) -> None:
        services.add_meal(self.user, self.d, catalog.FOOD_DB["bubble_tea"], "snack", "demo")
        services.add_meal(self.user, self.d - timedelta(days=1), catalog.FOOD_DB["banana"], "snack", "demo")
        snap = services.coach_snapshot(self.user, self.d)
        self.assertEqual([m["name"] for m in snap["meals"]], ["珍珠奶茶（全糖）"])
        self.assertEqual(snap["profile"]["sex"], "女")


@override_settings(COACH_BACKEND="claude")
class CoachViewTests(TestCase):
    def setUp(self) -> None:
        user = get_user_model().objects.create_user(username="amy", password="pw-Secret-123")
        Profile.objects.create(user=user, sex="F", birth_year=2004, height_cm=163, weight_kg=62, target_weight_kg=55)
        self.client.force_login(user)

    def test_page_defers_plan_generation(self) -> None:
        with patch.object(coach_ai, "recovery_plans") as gen:
            response = self.client.get(reverse("core:coach"))
        gen.assert_not_called()
        self.assertContains(response, "AI 正在依你今天的紀錄設計方案")
        self.assertContains(response, "Claude AI")

    def test_plans_endpoint(self) -> None:
        ai_plans = [{"id": "ai1", "title": "晚餐換沙拉", "saving": "-200 kcal", "points": ["高蛋白"], "emoji": "🥗"}]
        with patch.object(coach_ai, "recovery_plans", return_value=ai_plans):
            response = self.client.get(reverse("core:coach_plans"))
        self.assertContains(response, "晚餐換沙拉")
        response = self.client.post(reverse("core:coach_plan"), {"plan": "ai1"})
        self.assertContains(response, "晚餐換沙拉")

    def test_ask_shows_notice_on_failure(self) -> None:
        with patch.object(coach_ai, "chat", side_effect=coach_ai.CoachError("AI 服務暫時無法使用")):
            response = self.client.post(reverse("core:coach_ask"), {"message": "宵夜"})
        self.assertContains(response, "AI 服務暫時無法使用")
        self.assertContains(response, 'id="toast"')


class KeyFileTests(SimpleTestCase):
    """api.key 金鑰檔的讀取（不使用真的金鑰）。"""

    def test_reads_and_strips(self) -> None:
        import tempfile
        from pathlib import Path

        from . import llm

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "api.key"
            self.assertIsNone(llm.read_key_file(path))  # 不存在
            path.write_text("\n", encoding="utf-8")
            self.assertIsNone(llm.read_key_file(path))  # 空檔
            path.write_text("  sk-test-123\n", encoding="utf-8")
            self.assertEqual(llm.read_key_file(path), "sk-test-123")
        self.assertIsNone(llm.read_key_file(None))


@override_settings(COACH_BACKEND="claude")
class GuestCoachTests(TestCase):
    """訪客不會呼叫 AI：使用預設回覆與預設方案。"""

    def test_guest_never_calls_ai(self) -> None:
        self.client.post(reverse("accounts:guest_start"))
        with patch.object(coach_ai, "chat") as chat, patch.object(coach_ai, "recovery_plans") as gen:
            page = self.client.get(reverse("core:coach"))
            response = self.client.post(reverse("core:coach_ask"), {"message": "手搖飲怎麼點"})
        chat.assert_not_called()
        gen.assert_not_called()
        self.assertContains(page, "訪客模式使用預設回覆")
        self.assertNotContains(page, "Claude AI</span>")
        self.assertContains(page, catalog.RECOVERY_PLANS[0]["title"])  # 直接顯示預設方案，不必等 AI
        self.assertContains(response, "微糖")
        self.assertNotContains(response, 'id="toast"')  # 頁面已說明，不另外跳提示
