"""運動紀錄、步數輸入與健身教練課表。"""

from __future__ import annotations

from datetime import timedelta

from django.test import TestCase
from django.urls import reverse

from accounts.models import Profile

from . import catalog, services
from .models import DailyActivity, WorkoutEntry
from .tests import make_member


class TrainingPlanTests(TestCase):
    def test_every_sex_goal_has_a_full_week(self) -> None:
        for (sex, goal), days in catalog.TRAINING_WEEKS.items():
            self.assertEqual(len(days), 7, (sex, goal))
            self.assertTrue(all(d in catalog.TRAINING_DAYS for d in days))
        for day in catalog.TRAINING_DAYS.values():
            self.assertTrue(all(kind in catalog.EXERCISES for kind, _ in day["items"]))

    def test_week_depends_on_sex_goal_and_activity(self) -> None:
        user = make_member()  # 女性、減重
        profile = user.profile
        female_lose = services.training_week(user)
        self.assertEqual((female_lose["sex"], female_lose["goal"]), ("F", "lose"))
        Profile.objects.filter(pk=profile.pk).update(sex="M", target_weight_kg=70)
        user.profile.refresh_from_db()
        male_gain = services.training_week(user)
        self.assertEqual((male_gain["sex"], male_gain["goal"]), ("M", "gain"))
        self.assertNotEqual([d["key"] for d in female_lose["days"]], [d["key"] for d in male_gain["days"]])
        # 久坐者從較短的時間開始
        Profile.objects.filter(pk=profile.pk).update(activity_level="sedentary")
        user.profile.refresh_from_db()
        short = services.training_week(user)
        self.assertLess(sum(d["minutes"] for d in short["days"]), sum(d["minutes"] for d in male_gain["days"]))


class WorkoutServiceTests(TestCase):
    def setUp(self) -> None:
        self.user = make_member()  # 62 kg
        self.d = services.today()

    def test_kcal_from_met_and_weight(self) -> None:
        entry = services.log_exercise(self.user, self.d, "jog", 30)
        self.assertEqual(entry.kcal, round(8.0 * 62 * 0.5))
        self.assertEqual(services.get_activity(self.user, self.d).active_kcal, entry.kcal)

    def test_delete_recomputes_total(self) -> None:
        a = services.log_exercise(self.user, self.d, "walk", 30)
        b = services.log_exercise(self.user, self.d, "yoga", 20)
        services.delete_workout(self.user, a.id)
        self.assertEqual(services.get_activity(self.user, self.d).active_kcal, b.kcal)
        self.assertFalse(services.delete_workout(self.user, a.id))

    def test_invalid_input_rejected(self) -> None:
        with self.assertRaises(ValueError):
            services.log_exercise(self.user, self.d, "flying", 30)
        with self.assertRaises(ValueError):
            services.log_exercise(self.user, self.d, "walk", 0)

    def test_complete_training_once_per_day(self) -> None:
        plan = services.training_week(self.user)["days"][self.d.weekday()]
        entries = services.complete_training(self.user, self.d)
        self.assertEqual(len(entries), len(plan["items"]))
        self.assertEqual(services.complete_training(self.user, self.d), [])

    def test_burn_quest_uses_logged_workouts(self) -> None:
        burn = next(q for q in catalog.QUESTS if q["kind"] == "burn")
        services.log_exercise(self.user, self.d, "jog", 60)  # 約 496 kcal
        self.assertTrue(services.quest_progress(self.user, self.d, burn)[1])


class WorkoutViewTests(TestCase):
    def setUp(self) -> None:
        self.user = make_member()
        self.client.force_login(self.user)
        self.url = reverse("core:workout")

    def test_page_renders_today_plan(self) -> None:
        response = self.client.get(self.url)
        plan = services.training_week(self.user)["days"][services.today().weekday()]
        self.assertContains(response, plan["title"])
        self.assertContains(response, "本週課表")

    def test_log_custom_minutes_and_delete(self) -> None:
        self.client.post(self.url, {"action": "log", "kind": "swim", "minutes": "30", "custom_minutes": "25"})
        entry = WorkoutEntry.objects.get()
        self.assertEqual((entry.name, entry.minutes), ("游泳", 25))
        self.client.post(self.url, {"action": "delete", "workout": str(entry.id)})
        self.assertFalse(WorkoutEntry.objects.exists())

    def test_invalid_log_shows_error(self) -> None:
        response = self.client.post(self.url, {"action": "log", "kind": "swim", "minutes": "999"}, follow=True)
        self.assertContains(response, "1 到 300 分鐘")
        self.assertFalse(WorkoutEntry.objects.exists())

    def test_steps_and_plan(self) -> None:
        self.client.post(self.url, {"action": "steps", "steps": "6543"})
        self.assertEqual(DailyActivity.objects.get().steps, 6543)
        response = self.client.post(self.url, {"action": "plan"}, follow=True)
        if services.training_week(self.user)["days"][services.today().weekday()]["items"]:
            self.assertContains(response, "完成今天的課表")
            self.assertContains(response, "今天的課表已完成")

    def test_guest_seed_has_workouts(self) -> None:
        guest = self.client_class()
        guest.post(reverse("accounts:guest_start"))
        guest_user = Profile.objects.get(is_guest=True).user
        total = sum(w.kcal for w in WorkoutEntry.objects.filter(user=guest_user))
        self.assertEqual(services.get_activity(guest_user, services.today()).active_kcal, total)
        self.assertContains(guest.get(self.url), "今天的運動")
