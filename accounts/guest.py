"""訪客模式：沒登入的人自動取得一個訪客帳號，讓所有功能都走同一套資料庫邏輯。"""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps

from django.contrib import messages
from django.contrib.auth import login
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone

from core import services

View = Callable[..., HttpResponse]


def _redirect(request: HttpRequest, url: str) -> HttpResponse:
    """HTMX 請求要用 HX-Redirect 才會整頁跳轉。"""
    if request.headers.get("HX-Request"):
        response = HttpResponse(status=204)
        response["HX-Redirect"] = url
        return response
    return redirect(url)


def _touch_guest(request: HttpRequest) -> None:
    """訪客每天第一次使用時更新 last_login，purge_guests 才不會刪掉仍在使用的訪客。"""
    user = request.user
    now = timezone.now()
    if user.last_login is None or timezone.localdate(user.last_login) < timezone.localdate(now):
        user.last_login = now
        user.save(update_fields=["last_login"])


SETTLED_SESSION_KEY = "settled_on"


def _settle(request: HttpRequest) -> None:
    """每天第一次使用時結算前幾天的任務，有扣金幣或用掉補救券就顯示提示。"""
    today = services.today().isoformat()
    if request.session.get(SETTLED_SESSION_KEY) == today:
        return
    for settlement in services.settle(request.user, services.today()):
        msg = services.settlement_message(settlement)
        if msg is not None:
            text, is_warning = msg
            messages.add_message(request, messages.ERROR if is_warning else messages.INFO, text)
    for bet in services.resolve_bets(request.user, services.today()):
        if bet.winner_id is None:
            messages.info(request, f"熱量對賭 {bet.code} 平手，押注已退還")
        elif bet.winner_id == request.user.pk:
            messages.success(request, f"熱量對賭 {bet.code} 你贏了！🏆 +{bet.stake * 2} 金幣")
        else:
            messages.info(request, f"熱量對賭 {bet.code} 這次輸了，下次再挑戰！")
    request.session[SETTLED_SESSION_KEY] = today


def ensure_user(view: View) -> View:
    """確保 request.user 存在：
    - 未登入：導向歡迎頁（可註冊、登入或以訪客試用）。
    - 正式會員但個人資料未完成：導向個人資料設定頁。
    """

    @wraps(view)
    def wrapper(request: HttpRequest, *args: object, **kwargs: object) -> HttpResponse:
        if not request.user.is_authenticated:
            # 不自動建立訪客：爬蟲和監控服務每次連線都會建立一個帳號。改由歡迎頁的按鈕建立
            return _redirect(request, reverse("accounts:welcome"))
        else:
            profile = services.get_profile(request.user)
            if profile.is_guest:
                _touch_guest(request)
            elif not profile.is_complete:
                return _redirect(request, reverse("accounts:profile") + "?setup=1")
        _settle(request)
        return view(request, *args, **kwargs)

    return wrapper


def start_guest(request: HttpRequest) -> None:
    """建立訪客帳號（含展示資料）並登入。"""
    user = services.create_guest()
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
