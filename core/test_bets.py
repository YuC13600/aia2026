"""「熱量對賭」雙人挑戰。"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from accounts.models import Profile

from . import catalog, services
from .models import CalorieBet, CoinTransaction, MealEntry
from .tests import make_member


def coins(user: object, amount: int = 1000) -> None:
    CoinTransaction.objects.create(user=user, amount=amount, kind=CoinTransaction.Kind.BONUS, note="測試")


def eat(user: object, d: object, kcal: int) -> None:
    MealEntry.objects.create(user=user, date=d, slot="lunch", name="測試餐", kcal=kcal, protein=0, carbs=0, fat=0)


class BetServiceTests(TestCase):
    def setUp(self) -> None:
        self.a, self.b = make_member("amy"), make_member("bob")
        coins(self.a)
        coins(self.b)
        self.d = services.today()

    def start(self, days: int = 3) -> CalorieBet:
        bet, _ = services.create_bet(self.a, 200, days)
        services.join_bet(self.b, bet.code.lower())  # 邀請碼不分大小寫
        bet.refresh_from_db()
        return bet

    def test_escrow_and_start_tomorrow(self) -> None:
        bet = self.start()
        self.assertEqual((bet.status, bet.start), ("active", self.d + timedelta(days=1)))
        self.assertEqual((services.coin_balance(self.a), services.coin_balance(self.b)), (800, 800))

    def test_rejections(self) -> None:
        self.assertEqual(services.create_bet(self.a, 999, 3)[1], "請選擇押注金額與天數")
        self.assertIn("金幣不足", services.create_bet(make_member("poor"), 100, 3)[1])
        bet, _ = services.create_bet(self.a, 500, 3)
        self.assertIn("自己", services.join_bet(self.a, bet.code)[1])
        poor = make_member("carl")
        self.assertIn("500", services.join_bet(poor, bet.code)[1])
        self.assertIn("找不到", services.join_bet(self.b, "ZZZZZZ")[1])

    def test_guest_cannot_bet(self) -> None:
        guest = make_member("guest")
        Profile.objects.filter(user=guest).update(is_guest=True)
        coins(guest)
        self.assertIn("註冊", services.create_bet(guest, 100, 3)[1])

    def test_cancel_refunds(self) -> None:
        bet, _ = services.create_bet(self.a, 200, 3)
        self.assertFalse(services.cancel_bet(self.b, bet.id))
        self.assertTrue(services.cancel_bet(self.a, bet.id))
        self.assertEqual(services.coin_balance(self.a), 1000)
        self.assertIn("找不到", services.join_bet(self.b, bet.code)[1])

    def test_winner_takes_pot(self) -> None:
        bet = self.start(3)
        goal_a = services.get_profile(self.a).calorie_goal
        for i in range(3):
            day = bet.start + timedelta(days=i)
            eat(self.a, day, goal_a - 100)          # 3 天都達標
            eat(self.b, day, goal_a * 2 if i else goal_a - 100)  # 只有第 1 天達標
        after = bet.end + timedelta(days=1)
        self.assertEqual(services.resolve_bets(self.b, bet.end), [])  # 還沒結束
        [resolved] = services.resolve_bets(self.b, after)
        self.assertEqual((resolved.creator_score, resolved.opponent_score, resolved.winner), (3, 1, self.a))
        self.assertEqual((services.coin_balance(self.a), services.coin_balance(self.b)), (1200, 800))
        self.assertEqual(services.resolve_bets(self.a, after), [])  # 不會重複發獎金

    def test_tie_refunds_and_extremes_dont_count(self) -> None:
        bet = self.start(3)
        eat(self.a, bet.start, 100)  # 低於目標 50%：不算達標
        services.resolve_bets(self.a, bet.end + timedelta(days=1))
        bet.refresh_from_db()
        self.assertEqual((bet.creator_score, bet.opponent_score, bet.winner), (0, 0, None))
        self.assertEqual((services.coin_balance(self.a), services.coin_balance(self.b)), (1000, 1000))

    def test_expired_invite_cancelled(self) -> None:
        bet, _ = services.create_bet(self.a, 100, 3)
        later = self.d + timedelta(days=catalog.BET_PENDING_DAYS + 1)
        services.resolve_bets(self.a, later)
        bet.refresh_from_db()
        self.assertEqual(bet.status, "cancelled")
        self.assertEqual(services.coin_balance(self.a), 1000)


class BetViewTests(TestCase):
    def setUp(self) -> None:
        self.a, self.b = make_member("amy"), make_member("bob")
        coins(self.a)
        coins(self.b)
        self.url = reverse("core:bets")

    def test_create_share_join_flow(self) -> None:
        self.client.force_login(self.a)
        response = self.client.post(self.url, {"action": "create", "stake": "100", "days": "7"}, follow=True)
        bet = CalorieBet.objects.get()
        self.assertContains(response, bet.code)
        self.assertContains(response, f"?code={bet.code}")
        other = self.client_class()
        other.force_login(self.b)
        self.assertContains(other.get(self.url + f"?code={bet.code}"), f'value="{bet.code}"')
        response = other.post(self.url, {"action": "join", "code": bet.code}, follow=True)
        self.assertContains(response, "加入成功")
        self.assertContains(response, "vs")

    def test_guest_sees_signup(self) -> None:
        self.client.post(reverse("accounts:guest_start"))
        response = self.client.get(self.url)
        self.assertContains(response, "只開放給會員")
        self.assertNotContains(response, "發起並押注")

    def test_result_message_on_next_visit(self) -> None:
        bet, _ = services.create_bet(self.a, 100, 3)
        bet, _ = services.join_bet(self.b, bet.code)
        eat(self.a, bet.start, services.get_profile(self.a).calorie_goal - 50)
        self.client.force_login(self.a)
        with patch.object(services, "today", return_value=bet.end + timedelta(days=1)):
            response = self.client.get(reverse("core:home"), follow=True)
        self.assertContains(response, "你贏了")
