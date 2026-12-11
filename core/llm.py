"""Claude API 共用設定：建立 client、送出請求、把 API 錯誤轉成可以顯示給使用者的中文訊息。

憑證來源（依優先順序）：環境變數 ``ANTHROPIC_API_KEY``、專案根目錄的 ``api.key`` 檔
（``settings.ANTHROPIC_API_KEY_FILE``，已列入 .gitignore）、``ant auth login`` 的登入設定。
程式碼中不存放任何金鑰。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Protocol

import anthropic
from django.conf import settings

logger = logging.getLogger(__name__)

MODEL = "claude-opus-5-5"
REQUEST_TIMEOUT = 90.0  # 秒
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AIServiceError(Exception):
    """呼叫 AI 失敗；``str(e)`` 是可以直接顯示給使用者的中文訊息。"""


class MessagesAPI(Protocol):
    """``client.beta.messages`` 的最小介面，測試時用假物件取代。"""

    def create(self, **kwargs: Any) -> Any: ...


_client: anthropic.Anthropic | None = None


def read_key_file(path: Path | None) -> str | None:
    """讀取金鑰檔（去除空白與換行）；檔案不存在或是空的時回傳 None。"""
    if path is None:
        return None
    try:
        key = Path(path).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    except OSError as e:
        logger.error("無法讀取金鑰檔 %s：%s", path, e)
        return None
    return key or None


def default_messages_api() -> MessagesAPI:
    """延遲建立 client，讓沒有設定憑證時網站其他頁面仍可正常運作。"""
    global _client
    if _client is None:
        kwargs: dict[str, Any] = {"timeout": REQUEST_TIMEOUT}
        if not os.environ.get("ANTHROPIC_API_KEY"):
            key = read_key_file(getattr(settings, "ANTHROPIC_API_KEY_FILE", None))
            if key is not None:
                kwargs["api_key"] = key
        _client = anthropic.Anthropic(**kwargs)
    return _client.beta.messages


def create(
    api: MessagesAPI | None,
    *,
    error_cls: type[AIServiceError] = AIServiceError,
    bad_request_message: str = "這個請求無法處理，請換個說法再試",
    **kwargs: Any,
) -> Any:
    """送出 Messages API 請求並開啟伺服器端備援（被安全分類器拒絕時自動改用備援模型）。

    Args:
        api: 測試時注入的假 API；正式執行時傳 None。
        error_cls: 失敗時丟出的例外類別（AIServiceError 的子類別）。
        bad_request_message: 400 錯誤（額度不足以外）時顯示的訊息。
        **kwargs: 直接傳給 ``messages.create`` 的參數。

    Raises:
        error_cls: 任何 API 或連線錯誤，訊息為中文。
    """
    api = api or default_messages_api()
    try:
        return api.create(model=MODEL, betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
    except TypeError as e:
        # SDK 找不到任何憑證時丟出 TypeError；其他 TypeError 是程式錯誤，照常往上拋
        if "authentication method" not in str(e):
            raise
        logger.error("未設定 Anthropic 憑證：%s", e)
        raise error_cls("AI 服務尚未設定或金鑰無效，請聯絡管理員") from e
    except anthropic.AuthenticationError as e:
        logger.error("Anthropic 憑證錯誤：%s", e)
        raise error_cls("AI 服務尚未設定或金鑰無效，請聯絡管理員") from e
    except anthropic.PermissionDeniedError as e:
        logger.error("Anthropic 權限不足：%s", e)
        raise error_cls("AI 服務帳號權限不足，請聯絡管理員") from e
    except anthropic.RateLimitError as e:
        logger.warning("Anthropic 速率限制：%s", e)
        raise error_cls("使用人數較多，請稍等一下再試") from e
    except anthropic.BadRequestError as e:
        logger.error("Anthropic 請求錯誤：%s", e)
        raise error_cls("AI 服務額度不足，請聯絡管理員" if "credit balance" in str(e) else bad_request_message) from e
    except anthropic.APIStatusError as e:
        logger.error("Anthropic API 錯誤 %s：%s", e.status_code, e)
        raise error_cls("AI 服務暫時無法使用，請稍後再試") from e
    except anthropic.APIConnectionError as e:
        logger.error("無法連線 Anthropic：%s", e)
        raise error_cls("無法連線到 AI 服務，請檢查網路") from e


def response_text(response: Any) -> str:
    """取出回應中的文字（略過 thinking 區塊）。"""
    return "".join(b.text for b in response.content if b.type == "text").strip()
