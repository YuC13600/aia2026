"""所有頁面共用的模板變數：金幣餘額與個人資料（頁首使用）。"""

from __future__ import annotations

from typing import Any

from django.http import HttpRequest

from . import services


def nav_status(request: HttpRequest) -> dict[str, Any]:
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    return {"coins": services.coin_balance(user), "me": services.get_profile(user)}
