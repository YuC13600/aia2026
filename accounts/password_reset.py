"""忘記密碼：產生驗證碼送給開發者，由開發者確認身分後轉告使用者，使用者再自行設定新密碼。

不是商用專案，因此不寄 Email；開發者全程看不到使用者的密碼。
"""

from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.utils import timezone

from . import notify
from .models import PasswordResetCode

CODE_DIGITS = 6
CODE_TTL = timedelta(minutes=30)
MAX_ATTEMPTS = 5                 # 每組驗證碼最多輸入錯誤幾次
MAX_REQUESTS_PER_USER = 3        # 每個帳號每小時最多申請幾次
MAX_REQUESTS_PER_IP = 10         # 每個 IP 每小時最多申請幾次（避免洗版開發者頻道）
WINDOW = timedelta(hours=1)


class ResetError(Exception):
    """可以直接顯示給使用者的錯誤訊息。"""


def _new_code() -> str:
    return f"{secrets.randbelow(10 ** CODE_DIGITS):0{CODE_DIGITS}d}"


def request_reset(username: str, ip: str | None) -> bool:
    """申請重設密碼。帳號存在且是正式會員時產生驗證碼並通知開發者。

    為了不洩漏帳號是否存在，帳號不存在時也回傳 True（畫面顯示相同訊息）。

    Raises:
        ResetError: 申請太頻繁，或通知送不出去。
    """
    since = timezone.now() - WINDOW
    if ip and PasswordResetCode.objects.filter(requested_ip=ip, created_at__gte=since).count() >= MAX_REQUESTS_PER_IP:
        raise ResetError("申請次數太多，請一小時後再試")
    user = get_user_model().objects.filter(username=username, is_active=True).first()
    if user is None or not user.has_usable_password():  # 不存在或是訪客
        return True
    if PasswordResetCode.objects.filter(user=user, created_at__gte=since).count() >= MAX_REQUESTS_PER_USER:
        raise ResetError("這個帳號申請次數太多，請一小時後再試，或直接聯絡開發者")

    code = _new_code()
    with transaction.atomic():
        # 舊的驗證碼一律作廢，只有最新一組有效
        PasswordResetCode.objects.filter(user=user, used_at__isnull=True).update(used_at=timezone.now())
        reset = PasswordResetCode.objects.create(
            user=user, code_hash=make_password(code), expires_at=timezone.now() + CODE_TTL, requested_ip=ip,
        )
    local = timezone.localtime(reset.created_at)
    sent = notify.send_discord(
        "🔑 **密碼重設申請**\n"
        f"帳號：`{user.get_username()}`\n"
        f"驗證碼：**{code}**（{int(CODE_TTL.total_seconds() // 60)} 分鐘內有效，{local:%m/%d %H:%M} 申請）\n"
        f"來源 IP：{ip or '未知'}\n"
        "請先確認對方是帳號本人，再告知驗證碼。"
    )
    if not sent:
        reset.delete()
        raise ResetError("目前無法送出申請，請直接聯絡開發者")
    return True


def confirm_reset(username: str, code: str) -> Any:
    """檢查驗證碼，正確時回傳使用者（呼叫端再設定新密碼並呼叫 mark_used）。

    Raises:
        ResetError: 帳號或驗證碼錯誤、過期、錯誤次數過多。
    """
    generic = ResetError("帳號或驗證碼錯誤")
    user = get_user_model().objects.filter(username=username, is_active=True).first()
    if user is None:
        raise generic
    reset = PasswordResetCode.objects.filter(user=user, used_at__isnull=True).first()
    if reset is None:
        raise generic
    if reset.expires_at < timezone.now():
        raise ResetError("驗證碼已過期，請重新申請")
    if reset.attempts >= MAX_ATTEMPTS:
        raise ResetError("輸入錯誤太多次，請重新申請驗證碼")
    if not check_password(code.strip(), reset.code_hash):
        PasswordResetCode.objects.filter(pk=reset.pk).update(attempts=reset.attempts + 1)
        left = MAX_ATTEMPTS - reset.attempts - 1
        raise ResetError(f"驗證碼錯誤，還可以再試 {left} 次" if left else "輸入錯誤太多次，請重新申請驗證碼")
    return user


def mark_used(user: Any) -> None:
    PasswordResetCode.objects.filter(user=user, used_at__isnull=True).update(used_at=timezone.now())
