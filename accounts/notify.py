"""以 Discord webhook 通知開發者（目前用於忘記密碼的驗證碼）。

Webhook 網址等同密碼：放在環境變數 ``DISCORD_WEBHOOK_URL`` 或專案根目錄的 ``discord_webhook.url``
（``settings.DISCORD_WEBHOOK_FILE``，已列入 .gitignore），不寫進程式碼。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)

TIMEOUT = 5.0  # 秒
# Discord 會擋掉沒有 User-Agent 的請求
USER_AGENT = "aia2026-app/1.0"


def webhook_url() -> str | None:
    """環境變數優先，其次是 webhook 檔；都沒有時回傳 None。"""
    url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if url:
        return url
    path = getattr(settings, "DISCORD_WEBHOOK_FILE", None)
    if path is None:
        return None
    try:
        return Path(path).read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        return None
    except OSError as e:
        logger.error("無法讀取 Discord webhook 檔：%s", e)
        return None


def send_discord(content: str) -> bool:
    """送出一則 Discord 訊息，成功回傳 True。

    ``allowed_mentions`` 設為空，避免使用者名稱裡的 @everyone 之類文字真的通知到頻道成員。
    """
    url = webhook_url()
    if url is None:
        logger.error("未設定 Discord webhook，無法送出通知")
        return False
    body = json.dumps({"content": content[:1900], "allowed_mentions": {"parse": []}}).encode()
    request = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return 200 <= response.status < 300
    except (urllib.error.URLError, TimeoutError) as e:
        logger.error("Discord 通知失敗：%s", e)
        return False


class DiscordErrorHandler(logging.Handler):
    """把伺服器錯誤（500）送到開發者的 Discord，方便上線後第一時間知道。

    - 只送摘要（路徑、例外類型與訊息），不送 request 內容或環境變數，避免洩漏個資或金鑰。
    - 同一種錯誤 10 分鐘內只送一次，每小時最多 20 則，避免洗版。
    - 在背景執行緒送出，不拖慢出錯的那個請求。
    """

    SAME_ERROR_INTERVAL = 600.0
    MAX_PER_HOUR = 20

    def __init__(self) -> None:
        super().__init__()
        self._last_sent: dict[str, float] = {}
        self._recent: list[float] = []
        self._lock = threading.Lock()

    def _allowed(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            self._recent = [t for t in self._recent if now - t < 3600]
            if len(self._recent) >= self.MAX_PER_HOUR or now - self._last_sent.get(key, -1e9) < self.SAME_ERROR_INTERVAL:
                return False
            self._recent.append(now)
            self._last_sent[key] = now
            return True

    def emit(self, record: logging.LogRecord) -> None:
        try:
            request = getattr(record, "request", None)
            path = getattr(request, "path", "?")
            exc = record.exc_info[1] if record.exc_info else None
            summary = f"{type(exc).__name__}: {exc}" if exc else record.getMessage()
            key = f"{path}|{type(exc).__name__ if exc else record.getMessage()[:80]}"
            if not self._allowed(key):
                return
            content = f"🚨 **伺服器錯誤**\n路徑：`{path}`\n```\n{summary[:800]}\n```"
            threading.Thread(target=send_discord, args=(content,), daemon=True).start()
        except Exception:  # noqa: BLE001 - logging handler 不可以讓錯誤處理本身再出錯
            self.handleError(record)
