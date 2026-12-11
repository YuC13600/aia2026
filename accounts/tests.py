"""帳號、個人資料與目標計算測試。"""

from __future__ import annotations

import io
from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from core import services

from .models import Profile


def profile(**kwargs: object) -> Profile:
    data: dict[str, object] = {
        "sex": "M", "birth_year": 2001, "height_cm": 175, "weight_kg": 80, "target_weight_kg": 70,
        "activity_level": "sedentary",
    }
    data.update(kwargs)
    return Profile(**data)


@patch("accounts.models.timezone.localdate", return_value=date(2026, 12, 4))
class GoalCalculationTests(SimpleTestCase):
    def test_mifflin_st_jeor_male(self, _today: object) -> None:
        # 10×80 + 6.25×175 − 5×25 + 5 = 1773.75
        self.assertAlmostEqual(profile().bmr() or 0, 1773.75)

    def test_mifflin_st_jeor_female(self, _today: object) -> None:
        # 10×60 + 6.25×160 − 5×25 − 161 = 1314
        self.assertAlmostEqual(profile(sex="F", weight_kg=60, height_cm=160).bmr() or 0, 1314)

    def test_deficit_when_losing_weight(self, _today: object) -> None:
        p = profile()  # TDEE = 1773.75 × 1.2 = 2128.5，減 500
        self.assertEqual(p.suggested_calorie_goal(), 1630)

    def test_surplus_and_maintenance(self, _today: object) -> None:
        self.assertEqual(profile(target_weight_kg=85).suggested_calorie_goal(), 2430)
        self.assertEqual(profile(target_weight_kg=80).suggested_calorie_goal(), 2130)

    def test_minimum_goal(self, _today: object) -> None:
        tiny = profile(sex="F", weight_kg=40, height_cm=145, birth_year=1960, target_weight_kg=38)
        self.assertEqual(tiny.suggested_calorie_goal(), 1200)

    def test_override_wins(self, _today: object) -> None:
        self.assertEqual(profile(calorie_goal_override=1800).calorie_goal, 1800)

    def test_incomplete_profile_falls_back(self, _today: object) -> None:
        p = Profile()
        self.assertFalse(p.is_complete)
        self.assertIsNone(p.bmr())
        self.assertEqual(p.calorie_goal, 2000)

    def test_macros_add_up(self, _today: object) -> None:
        p = profile()
        m = p.macro_goals()
        self.assertEqual(m["protein"], 128)  # 1.6 g × 80 kg
        total = m["protein"] * 4 + m["carbs"] * 4 + m["fat"] * 9
        self.assertLess(abs(total - p.calorie_goal), 10)

    def test_challenge_day_is_clamped(self, _today: object) -> None:
        p = profile(challenge_start=date(2026, 12, 4), challenge_days=30)
        self.assertEqual(p.challenge_day(date(2026, 12, 4)), 1)
        self.assertEqual(p.challenge_day(date(2026, 12, 15)), 12)
        self.assertEqual(p.challenge_day(date(2027, 3, 1)), 30)
        self.assertEqual(p.challenge_day(date(2026, 11, 1)), 1)


class AuthFlowTests(TestCase):
    def test_signup_then_setup_profile(self) -> None:
        response = self.client.post(reverse("accounts:signup"), {
            "username": "amy", "password1": "pw-Secret-123", "password2": "pw-Secret-123", "agree": "on",
        })
        self.assertRedirects(response, reverse("accounts:profile") + "?setup=1")
        user = get_user_model().objects.get(username="amy")
        self.assertFalse(user.profile.is_guest)
        self.assertEqual(services.coin_balance(user), 0)  # 全新帳號，不帶展示資料

        response = self.client.post(reverse("accounts:profile") + "?setup=1", {
            "sex": "F", "birth_year": 2004, "height_cm": 163, "weight_kg": 62, "target_weight_kg": 55,
            "activity_level": "moderate", "challenge_start": "2026-12-04", "challenge_days": 30,
        })
        self.assertRedirects(response, reverse("core:home"))
        user.profile.refresh_from_db()
        self.assertTrue(user.profile.is_complete)

    def test_profile_requires_body_data(self) -> None:
        user = get_user_model().objects.create_user(username="amy", password="pw-Secret-123")
        Profile.objects.create(user=user)
        self.client.force_login(user)
        response = self.client.post(reverse("accounts:profile"), {"activity_level": "light", "challenge_days": 30, "challenge_start": "2026-12-04"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors["height_cm"])

    def test_preview_does_not_save(self) -> None:
        user = get_user_model().objects.create_user(username="amy", password="pw-Secret-123")
        Profile.objects.create(user=user)
        self.client.force_login(user)
        response = self.client.post(reverse("accounts:profile_preview"), {
            "sex": "M", "birth_year": 2001, "height_cm": 175, "weight_kg": 80, "target_weight_kg": 70,
            "activity_level": "sedentary", "challenge_days": 30, "challenge_start": "2026-12-04",
        })
        self.assertContains(response, "kcal")
        user.profile.refresh_from_db()
        self.assertIsNone(user.profile.weight_kg)

    def test_login_logout(self) -> None:
        get_user_model().objects.create_user(username="amy", password="pw-Secret-123")
        response = self.client.post(reverse("accounts:login"), {"username": "amy", "password": "pw-Secret-123"})
        self.assertEqual(response.status_code, 302)
        self.client.post(reverse("accounts:logout"))
        # 登出後再進首頁會回到歡迎頁
        self.assertRedirects(self.client.get(reverse("core:home")), reverse("accounts:welcome"))

    def test_wrong_password_shows_error(self) -> None:
        get_user_model().objects.create_user(username="amy", password="pw-Secret-123")
        response = self.client.post(reverse("accounts:login"), {"username": "amy", "password": "nope"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].non_field_errors())

    def test_password_change(self) -> None:
        user = get_user_model().objects.create_user(username="amy", password="pw-Secret-123")
        self.client.force_login(user)
        response = self.client.post(reverse("accounts:password_change"), {
            "old_password": "pw-Secret-123", "new_password1": "new-Secret-456", "new_password2": "new-Secret-456",
        })
        self.assertRedirects(response, reverse("accounts:profile"), fetch_redirect_response=False)
        user.refresh_from_db()
        self.assertTrue(user.check_password("new-Secret-456"))

    def test_member_cannot_use_guest_reset(self) -> None:
        user = get_user_model().objects.create_user(username="amy", password="pw-Secret-123")
        Profile.objects.create(user=user)
        services.add_water(user, services.today(), 500)
        self.client.force_login(user)
        self.client.post(reverse("accounts:reset_guest"))
        self.assertEqual(services.get_activity(user, services.today()).water_ml, 500)

    def test_account_pages_render(self) -> None:
        for name in ("login", "signup"):
            self.assertEqual(self.client.get(reverse(f"accounts:{name}")).status_code, 200)


class PurgeGuestsTests(TestCase):
    def test_purges_only_stale_guests(self) -> None:
        stale, fresh = services.create_guest(), services.create_guest()
        member = get_user_model().objects.create_user(username="amy", password="pw-Secret-123")
        Profile.objects.create(user=member)
        old = timezone.now() - timedelta(days=30)
        get_user_model().objects.filter(pk__in=[stale.pk, member.pk]).update(last_login=old)
        get_user_model().objects.filter(pk=fresh.pk).update(last_login=timezone.now())
        call_command("purge_guests", "--days", "7", stdout=io.StringIO())
        remaining = set(get_user_model().objects.values_list("pk", flat=True))
        self.assertEqual(remaining, {fresh.pk, member.pk})


class PasswordResetTests(TestCase):
    """忘記密碼：驗證碼送到 Discord（測試中以 mock 取代，不會真的送出）。"""

    def setUp(self) -> None:
        self.user = get_user_model().objects.create_user(username="amy", password="old-Secret-123")
        Profile.objects.create(user=self.user)
        self.sent: list[str] = []
        patcher = patch("accounts.notify.send_discord", side_effect=lambda content: self.sent.append(content) or True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def request_code(self, username: str = "amy") -> str:
        self.client.post(reverse("accounts:reset_request"), {"username": username})
        import re
        match = re.search(r"\*\*(\d{6})\*\*", self.sent[-1])
        assert match
        return match.group(1)

    def confirm(self, code: str, password: str = "new-Secret-456", username: str = "amy") -> object:
        return self.client.post(reverse("accounts:reset_confirm"), {
            "username": username, "code": code, "new_password1": password, "new_password2": password,
        })

    def test_full_flow(self) -> None:
        code = self.request_code()
        self.assertIn("`amy`", self.sent[0])
        response = self.confirm(code)
        self.assertRedirects(response, reverse("accounts:login"), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("new-Secret-456"))
        # 同一組驗證碼不能再用
        self.assertContains(self.confirm(code, "another-Secret-789"), "帳號或驗證碼錯誤")

    def test_code_is_not_stored_in_plain_text(self) -> None:
        code = self.request_code()
        from .models import PasswordResetCode
        self.assertNotIn(code, PasswordResetCode.objects.get().code_hash)

    def test_unknown_user_and_guest_get_no_code(self) -> None:
        guest = services.create_guest()
        for name in ("nobody", guest.username):
            response = self.client.post(reverse("accounts:reset_request"), {"username": name})
            self.assertRedirects(response, reverse("accounts:reset_confirm"))  # 畫面與帳號存在時相同
        self.assertEqual(self.sent, [])

    def test_wrong_code_attempts_are_limited(self) -> None:
        code = self.request_code()
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(4):
            self.assertContains(self.confirm(wrong), "驗證碼錯誤")
        self.assertContains(self.confirm(wrong), "輸入錯誤太多次")
        self.assertContains(self.confirm(code), "輸入錯誤太多次")  # 正確的也不再接受

    def test_expired_code(self) -> None:
        code = self.request_code()
        from .models import PasswordResetCode
        PasswordResetCode.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertContains(self.confirm(code), "已過期")

    def test_new_request_invalidates_old_code(self) -> None:
        old = self.request_code()
        new = self.request_code()
        if old != new:
            self.assertContains(self.confirm(old), "驗證碼錯誤")
        self.assertRedirects(self.confirm(new), reverse("accounts:login"), fetch_redirect_response=False)

    def test_request_rate_limit(self) -> None:
        for _ in range(3):
            self.request_code()
        response = self.client.post(reverse("accounts:reset_request"), {"username": "amy"})
        self.assertContains(response, "申請次數太多")
        self.assertEqual(len(self.sent), 3)

    def test_weak_password_keeps_code_valid(self) -> None:
        code = self.request_code()
        self.assertContains(self.confirm(code, "123"), "密碼")
        self.assertRedirects(self.confirm(code), reverse("accounts:login"), fetch_redirect_response=False)

    def test_discord_failure_is_reported(self) -> None:
        with patch("accounts.notify.send_discord", return_value=False):
            response = self.client.post(reverse("accounts:reset_request"), {"username": "amy"})
        self.assertContains(response, "目前無法送出申請")
        from .models import PasswordResetCode
        self.assertFalse(PasswordResetCode.objects.exists())

    def test_login_page_links_to_reset(self) -> None:
        self.assertContains(self.client.get(reverse("accounts:login")), reverse("accounts:reset_request"))


class NotifyTests(SimpleTestCase):
    def test_payload_blocks_mentions(self) -> None:
        from . import notify
        captured = {}

        class Resp:
            status = 204
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake_urlopen(req, timeout):  # type: ignore[no-untyped-def]
            captured["body"] = req.data
            captured["ua"] = req.get_header("User-agent")
            return Resp()

        with patch.dict("os.environ", {"DISCORD_WEBHOOK_URL": "https://example.invalid/hook"}), \
                patch("urllib.request.urlopen", fake_urlopen):
            self.assertTrue(notify.send_discord("@everyone hi"))
        import json
        body = json.loads(captured["body"])
        self.assertEqual(body["allowed_mentions"], {"parse": []})
        self.assertTrue(captured["ua"])


class LaunchReadinessTests(TestCase):
    """上線前補上的功能：註冊同意、刪除帳號、登入鎖定、歡迎頁、法律頁、錯誤頁。"""

    def make_user(self, username: str = "amy") -> object:
        user = get_user_model().objects.create_user(username=username, password="pw-Secret-123")
        Profile.objects.create(user=user, sex="F", birth_year=2004, height_cm=163, weight_kg=62, target_weight_kg=55)
        return user

    def test_signup_requires_consent(self) -> None:
        response = self.client.post(reverse("accounts:signup"), {
            "username": "amy", "password1": "pw-Secret-123", "password2": "pw-Secret-123",
        })
        self.assertContains(response, "請先同意")
        self.assertFalse(get_user_model().objects.exists())

    def test_member_delete_requires_password(self) -> None:
        user = self.make_user()
        services.add_water(user, services.today(), 500)
        self.client.force_login(user)
        self.assertContains(self.client.post(reverse("accounts:delete_account"), {"password": "wrong"}), "密碼錯誤")
        response = self.client.post(reverse("accounts:delete_account"), {"password": "pw-Secret-123"})
        self.assertRedirects(response, reverse("accounts:welcome"))
        self.assertFalse(get_user_model().objects.filter(username="amy").exists())
        from core.models import DailyActivity
        self.assertFalse(DailyActivity.objects.exists())  # 紀錄一併刪除

    def test_guest_can_delete_without_password(self) -> None:
        self.client.post(reverse("accounts:guest_start"))
        self.client.post(reverse("accounts:delete_account"))
        self.assertFalse(Profile.objects.exists())

    def test_login_lockout_after_five_failures(self) -> None:
        self.make_user()
        for _ in range(5):
            self.client.post(reverse("accounts:login"), {"username": "amy", "password": "wrong"})
        response = self.client.post(reverse("accounts:login"), {"username": "amy", "password": "pw-Secret-123"})
        self.assertContains(response, "暫時無法登入", status_code=429)
        # 其他帳號不受影響
        self.make_user("bob")
        self.assertEqual(self.client.post(reverse("accounts:login"), {"username": "bob", "password": "pw-Secret-123"}).status_code, 302)

    def test_guest_start_purges_stale_guests(self) -> None:
        old = services.create_guest()
        get_user_model().objects.filter(pk=old.pk).update(last_login=timezone.now() - timedelta(days=8))
        self.client.post(reverse("accounts:guest_start"))
        self.assertFalse(get_user_model().objects.filter(pk=old.pk).exists())
        self.assertEqual(Profile.objects.filter(is_guest=True).count(), 1)

    def test_public_pages(self) -> None:
        self.assertContains(self.client.get(reverse("accounts:welcome")), "以訪客試用")
        self.assertContains(self.client.get(reverse("legal")), "Anthropic")
        robots = self.client.get("/robots.txt")
        self.assertEqual(robots["Content-Type"], "text/plain")
        self.assertContains(robots, "Disallow: /")

    def test_custom_error_pages(self) -> None:
        from django.template.loader import render_to_string
        self.assertIn("系統發生錯誤", render_to_string("500.html"))
        with self.settings(DEBUG=False):
            self.assertContains(self.client.get("/no-such-page/"), "找不到這個頁面", status_code=404)


class ClientIpTests(TestCase):
    """只有明確信任 Cloudflare 時，才採用 CF-Connecting-IP。"""

    def test_header_ignored_by_default(self) -> None:
        from django.test import RequestFactory
        from accounts.net import client_ip
        request = RequestFactory().get("/", HTTP_CF_CONNECTING_IP="203.0.113.9", REMOTE_ADDR="127.0.0.1")
        self.assertEqual(client_ip(request), "127.0.0.1")
        with self.settings(TRUST_CF_CONNECTING_IP=True):
            self.assertEqual(client_ip(request), "203.0.113.9")
            self.assertEqual(client_ip(RequestFactory().get("/", REMOTE_ADDR="127.0.0.1")), "127.0.0.1")

    def test_lockout_is_per_real_ip_behind_tunnel(self) -> None:
        user = get_user_model().objects.create_user(username="amy", password="pw-Secret-123")
        Profile.objects.create(user=user, sex="F", birth_year=2004, height_cm=163, weight_kg=62, target_weight_kg=55)
        with self.settings(TRUST_CF_CONNECTING_IP=True):
            for _ in range(5):
                self.client.post(reverse("accounts:login"), {"username": "amy", "password": "x"}, HTTP_CF_CONNECTING_IP="198.51.100.1")
            # 攻擊者被鎖，同帳號從另一個真實 IP 仍可登入
            self.assertEqual(self.client.post(reverse("accounts:login"), {"username": "amy", "password": "pw-Secret-123"}, HTTP_CF_CONNECTING_IP="198.51.100.1").status_code, 429)
            self.assertEqual(self.client_class().post(reverse("accounts:login"), {"username": "amy", "password": "pw-Secret-123"}, HTTP_CF_CONNECTING_IP="198.51.100.2").status_code, 302)
