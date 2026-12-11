"""recognizer 模組的測試：以假 API 取代真正的 Claude 呼叫，不會產生費用。"""

from __future__ import annotations

import io
import json
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
from django.test import SimpleTestCase
from PIL import Image

from . import recognizer


def _png(size: tuple[int, int] = (3000, 2000)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 120, 40)).save(buf, format="PNG")
    return buf.getvalue()


class FakeMessages:
    """記錄呼叫參數並回傳預先設定的回應（或丟出例外）。"""

    def __init__(self, text: str = "", stop_reason: str = "end_turn", error: Exception | None = None) -> None:
        self.text, self.stop_reason, self.error = text, stop_reason, error
        self.kwargs: dict[str, Any] = {}

    def create(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        if self.error:
            raise self.error
        return SimpleNamespace(
            stop_reason=self.stop_reason,
            content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=self.text)],
        )


def _api_error(cls: type[anthropic.APIStatusError], status: int, message: str = "error") -> anthropic.APIStatusError:
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls(message, response=httpx2.Response(status, request=req), body=None)


ITEMS = {"items": [
    {"name": "滷肉飯", "desc": "滷肉、白飯", "grams": 300.4, "kcal": 649.6, "protein": 20, "carbs": 85, "fat": 25, "confidence": 92},
    {"name": "  ", "desc": "", "grams": 0, "kcal": 0, "protein": 0, "carbs": 0, "fat": 0, "confidence": 0},
    {"name": "燙青菜", "desc": "地瓜葉", "grams": 100, "kcal": -5, "protein": 3, "carbs": 4, "fat": 1, "confidence": 150},
]}


class RecognizeTests(SimpleTestCase):
    def test_parses_and_cleans_items(self) -> None:
        api = FakeMessages(json.dumps(ITEMS, ensure_ascii=False))
        items = recognizer.recognize(_png(), messages_api=api)
        self.assertEqual([i["name"] for i in items], ["滷肉飯", "燙青菜"])  # 空白名稱被略過
        self.assertEqual(items[0]["kcal"], 650)
        self.assertEqual(items[1]["kcal"], 0)            # 負數歸零
        self.assertEqual(items[1]["confidence"], 100)    # 上限 100

    def test_request_shape(self) -> None:
        api = FakeMessages(json.dumps({"items": []}))
        recognizer.recognize(_png(), messages_api=api)
        kw = api.kwargs
        self.assertEqual(kw["model"], "claude-opus-5-5")
        self.assertEqual(kw["fallbacks"], "default")
        self.assertEqual(kw["output_config"]["format"]["type"], "json_schema")
        image = kw["messages"][0]["content"][0]
        self.assertEqual(image["source"]["media_type"], "image/jpeg")

    def test_image_is_resized(self) -> None:
        out = recognizer.prepare_image(_png((4000, 3000)))
        with Image.open(io.BytesIO(out)) as img:
            self.assertEqual(img.format, "JPEG")
            self.assertLessEqual(max(img.size), recognizer.MAX_IMAGE_SIDE)

    def test_invalid_image(self) -> None:
        with self.assertRaisesMessage(recognizer.RecognitionError, "無法讀取"):
            recognizer.recognize(b"not an image", messages_api=FakeMessages())

    def test_refusal(self) -> None:
        with self.assertRaises(recognizer.RecognitionError):
            recognizer.recognize(_png(), messages_api=FakeMessages(stop_reason="refusal"))

    def test_bad_json(self) -> None:
        with self.assertRaisesMessage(recognizer.RecognitionError, "格式錯誤"):
            recognizer.recognize(_png(), messages_api=FakeMessages("not json"))

    def test_api_errors_become_friendly_messages(self) -> None:
        cases: list[tuple[Exception, str]] = [
            (TypeError("Could not resolve authentication method. Expected one of api_key"), "金鑰無效"),
            (_api_error(anthropic.AuthenticationError, 401), "金鑰無效"),
            (_api_error(anthropic.RateLimitError, 429), "稍等"),
            (_api_error(anthropic.BadRequestError, 400, "Your credit balance is too low"), "額度不足"),
            (_api_error(anthropic.InternalServerError, 500), "暫時無法使用"),
        ]
        for error, expected in cases:
            with self.subTest(error=type(error).__name__):
                with self.assertRaisesMessage(recognizer.RecognitionError, expected):
                    recognizer.recognize(_png(), messages_api=FakeMessages(error=error))
