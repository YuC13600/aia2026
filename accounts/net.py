"""取得使用者的真實 IP。

經由 Cloudflare Tunnel 連進來的請求，REMOTE_ADDR 都是本機的 cloudflared（127.0.0.1），
真實 IP 在 Cloudflare 加上的 ``CF-Connecting-IP`` 標頭。這個標頭任何人都能偽造，
所以只有設定 ``TRUST_CF_CONNECTING_IP``（網站只聽 127.0.0.1、只能經由 tunnel 連入）時才採用。
"""

from __future__ import annotations

from django.conf import settings
from django.http import HttpRequest


def client_ip(request: HttpRequest) -> str | None:
    """登入鎖定（django-axes）與重設密碼次數限制共用。"""
    if getattr(settings, "TRUST_CF_CONNECTING_IP", False):
        cf_ip = request.META.get("HTTP_CF_CONNECTING_IP", "").strip()
        if cf_ip:
            return cf_ip
    return request.META.get("REMOTE_ADDR")
