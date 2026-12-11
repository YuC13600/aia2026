"""以 Claude Opus 5.5 辨識食物照片，估計每道菜的份量與營養素。

API 呼叫、憑證與錯誤處理在 ``core.llm``。
"""

from __future__ import annotations

import base64
import io
import json
import logging
from typing import Any, TypedDict

from PIL import Image, ImageOps, UnidentifiedImageError

from . import catalog, llm
from .llm import MessagesAPI

logger = logging.getLogger(__name__)

MODEL = llm.MODEL
# Opus 5.5 預設 effort 即為 medium；明確寫出，之後要調整速度/準確度時只改這裡
EFFORT = "medium"
# 圖片 token 數約為 寬×高÷750：長邊 1568 px 約 2,400 tokens，1024 px 約 1,000 tokens，費用少六成。
# eval/ 的準確度評估使用 640×480 的照片，1024 仍高於評估時的解析度。瀏覽器上傳前也會先縮到這個尺寸。
MAX_IMAGE_SIDE = 1024
JPEG_QUALITY = 85

SYSTEM_PROMPT = (
    "你是營養記錄 App 的食物辨識模型，使用者多在台灣。"
    "請辨識照片中每一道食物或飲料，以照片中看得到的實際份量估計重量（公克）、熱量（kcal）、"
    "蛋白質、碳水化合物與脂肪（公克）。"
    "菜名用台灣常用的繁體中文說法，desc 用 12 字以內列出主要食材或做法。"
    "看得到的醬料、沾醬、飲料也要列出。confidence 是你對這道菜辨識正確的把握（0–100）。"
    "如果照片裡沒有食物，items 回傳空陣列。"
)

_ITEM_FIELDS = ("name", "desc", "grams", "kcal", "protein", "carbs", "fat", "confidence")
OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["items"],
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": list(_ITEM_FIELDS),
                "properties": {
                    "name": {"type": "string"},
                    "desc": {"type": "string"},
                    "grams": {"type": "number"},
                    "kcal": {"type": "number"},
                    "protein": {"type": "number"},
                    "carbs": {"type": "number"},
                    "fat": {"type": "number"},
                    "confidence": {"type": "integer"},
                },
            },
        }
    },
}


class RecognizedFood(TypedDict):
    """一道辨識出的食物（整數化後，直接給模板與飲食紀錄使用）。"""

    name: str
    desc: str
    grams: int
    kcal: int
    protein: int
    carbs: int
    fat: int
    confidence: int


class RecognitionError(llm.AIServiceError):
    """辨識失敗；``str(e)`` 是可以直接顯示給使用者的中文訊息。"""


def prepare_image(image_bytes: bytes, max_side: int = MAX_IMAGE_SIDE) -> bytes:
    """依 EXIF 轉正、縮小並轉成 JPEG。不是圖片時丟出 RecognitionError。"""
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            img = ImageOps.exif_transpose(img)
            img = img.convert("RGB")
            img.thumbnail((max_side, max_side))
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=JPEG_QUALITY)
            return out.getvalue()
    except (UnidentifiedImageError, OSError) as e:
        raise RecognitionError("無法讀取這張照片，請改用 JPG 或 PNG 格式") from e


def _to_int(value: Any) -> int:
    try:
        return max(0, round(float(value)))
    except (TypeError, ValueError):
        return 0


def _parse_items(text: str) -> list[RecognizedFood]:
    data = json.loads(text)
    items: list[RecognizedFood] = []
    for raw in data.get("items", []):
        name = str(raw.get("name", "")).strip()
        if not name:
            continue
        items.append({
            "name": name[:40],
            "desc": str(raw.get("desc", "")).strip()[:80],
            "grams": _to_int(raw.get("grams")),
            "kcal": _to_int(raw.get("kcal")),
            "protein": _to_int(raw.get("protein")),
            "carbs": _to_int(raw.get("carbs")),
            "fat": _to_int(raw.get("fat")),
            "confidence": min(100, _to_int(raw.get("confidence"))),
        })
    return items


def recognize(
    image_bytes: bytes, messages_api: MessagesAPI | None = None, effort: str = EFFORT,
) -> list[RecognizedFood]:
    """辨識照片中的食物。

    Args:
        image_bytes: 使用者上傳的原始圖片。
        messages_api: 測試時注入的假 API；正式執行時留空。
        effort: 思考程度（low / medium / high），預設 EFFORT；eval 比較設定時使用。

    Raises:
        RecognitionError: 照片無法讀取、API 錯誤或模型拒絕回答。
    """
    jpeg = prepare_image(image_bytes)
    response = llm.create(
        messages_api,
        error_cls=RecognitionError,
        bad_request_message="照片無法辨識，請換一張再試",
        max_tokens=16000,
        system=SYSTEM_PROMPT,
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
        messages=[{
            "role": "user",
            "content": [
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/jpeg",
                    "data": base64.standard_b64encode(jpeg).decode(),
                }},
                {"type": "text", "text": "請辨識這張照片中的食物。"},
            ],
        }],
    )

    if response.stop_reason == "refusal":
        raise RecognitionError("這張照片無法辨識，請換一張再試")
    if response.stop_reason == "max_tokens":
        raise RecognitionError("辨識結果過長，請拍攝範圍小一點再試")
    text = llm.response_text(response)
    try:
        return _parse_items(text)
    except (json.JSONDecodeError, AttributeError) as e:
        logger.error("無法解析模型輸出：%r", text[:500])
        raise RecognitionError("辨識結果格式錯誤，請再試一次") from e


TEXT_EFFORT = "low"  # 文字估算不需要看圖，低思考程度就夠，比較快也便宜
TEXT_MAX_CHARS = 100

TEXT_SYSTEM_PROMPT = (
    "你是營養記錄 App 的營養估算模型，使用者多在台灣。"
    "使用者會用文字描述吃了什麼（例如「大碗牛肉麵加滷蛋」「全家雞胸沙拉」），"
    "請拆成一道道食物或飲料，依描述的份量估計重量（公克）、熱量（kcal）、蛋白質、碳水化合物與脂肪（公克）；"
    "沒有提到份量時，以台灣一般一份的份量估計。"
    "菜名用台灣常用的繁體中文說法，desc 用 12 字以內寫出估計的份量或做法。"
    "confidence 是你對估計數值的把握（0–100）。"
    "如果描述的不是食物或飲料，items 回傳空陣列。"
)


def estimate_from_text(
    text: str, messages_api: MessagesAPI | None = None, effort: str = TEXT_EFFORT,
) -> list[RecognizedFood]:
    """依文字描述估計營養素（手動新增餐點時，不用自己查熱量）。

    Raises:
        RecognitionError: 描述是空的、API 錯誤或模型拒絕回答。
    """
    text = " ".join(text.split())[:TEXT_MAX_CHARS]
    if not text:
        raise RecognitionError("請輸入吃了什麼")
    response = llm.create(
        messages_api,
        error_cls=RecognitionError,
        bad_request_message="無法估算，請換個說法再試",
        max_tokens=8000,
        system=TEXT_SYSTEM_PROMPT,
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
        messages=[{"role": "user", "content": f"我吃了：{text}"}],
    )
    if response.stop_reason == "refusal":
        raise RecognitionError("這個描述無法估算，請換個說法再試")
    if response.stop_reason == "max_tokens":
        raise RecognitionError("描述太長了，請一次輸入一餐")
    raw = llm.response_text(response)
    try:
        return _parse_items(raw)
    except (json.JSONDecodeError, AttributeError) as e:
        logger.error("無法解析模型輸出：%r", raw[:500])
        raise RecognitionError("估算結果格式錯誤，請再試一次") from e



# ---- 菜單掃描避雷針 -----------------------------------------------------------

MENU_MAX_IMAGE_SIDE = 1568  # 菜單文字小，需要比食物照片高的解析度（約 2,400 image tokens）
MENU_EFFORT = "medium"
MENU_MAX_DISHES = 40
LIGHTS = ("green", "yellow", "red")

MENU_SYSTEM_PROMPT = (
    "你是營養記錄 App 的「菜單掃描避雷針」，使用者多在台灣，正在減脂。"
    "照片是餐廳或店家的菜單。請讀出菜單上的每一道餐點（最多 40 道，飲料也算），"
    "依台灣這類店家一般一份的份量估計熱量（kcal）、蛋白質、碳水化合物與脂肪（公克）。"
    "name 用菜單上的名稱；price 照菜單寫（例如「120」），看不到就留空字串；note 用 12 字以內說明做法或注意事項。"
    "light 依這道餐點對減脂的友善程度標示：green 推薦（高蛋白、少油少糖）、yellow 適量、red 高熱量地雷（油炸、勾芡、含糖飲料、熱量特別高）。"
    "接著從菜單中挑 1 到 4 道組成一頓「符合使用者今天剩餘熱量」的套餐，盡量補足蛋白質；"
    "combo 填這些餐點在 dishes 裡的索引（從 0 開始），reason 用 30 字以內說明為什麼這樣點。"
    "如果照片不是菜單或看不清楚，dishes 回傳空陣列、combo 回傳空陣列。"
)

MENU_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["dishes", "combo", "reason"],
    "properties": {
        "dishes": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "price", "note", "kcal", "protein", "carbs", "fat", "light"],
                "properties": {
                    "name": {"type": "string"}, "price": {"type": "string"}, "note": {"type": "string"},
                    "kcal": {"type": "number"}, "protein": {"type": "number"},
                    "carbs": {"type": "number"}, "fat": {"type": "number"},
                    "light": {"type": "string", "enum": list(LIGHTS)},
                },
            },
        },
        "combo": {"type": "array", "items": {"type": "integer"}},
        "reason": {"type": "string"},
    },
}


class MenuDish(TypedDict):
    name: str
    price: str
    desc: str
    kcal: int
    protein: int
    carbs: int
    fat: int
    light: str


class MenuResult(TypedDict):
    dishes: list[MenuDish]
    combo: list[int]
    reason: str


def parse_menu(text: str) -> MenuResult:
    data = json.loads(text)
    dishes: list[MenuDish] = []
    for raw in data.get("dishes", [])[:MENU_MAX_DISHES]:
        name = str(raw.get("name", "")).strip()
        if not name:
            continue
        kcal = _to_int(raw.get("kcal"))
        light = str(raw.get("light", ""))
        dishes.append({
            "name": name[:40], "price": str(raw.get("price", "")).strip()[:10], "desc": str(raw.get("note", "")).strip()[:80],
            "kcal": kcal, "protein": _to_int(raw.get("protein")), "carbs": _to_int(raw.get("carbs")), "fat": _to_int(raw.get("fat")),
            "light": light if light in LIGHTS else catalog.light_for(kcal),  # 模型給錯時依熱量分級
        })
    combo: list[int] = []
    for i in data.get("combo", []):
        if isinstance(i, int) and 0 <= i < len(dishes) and i not in combo:
            combo.append(i)
    return {"dishes": dishes, "combo": combo[:4], "reason": str(data.get("reason", "")).strip()[:60]}


def scan_menu(
    image_bytes: bytes, budget: str, messages_api: MessagesAPI | None = None, effort: str = MENU_EFFORT,
) -> MenuResult:
    """讀菜單、標示紅黃綠燈，並推薦符合剩餘熱量的套餐。

    Args:
        image_bytes: 菜單照片。
        budget: 使用者今天的剩餘額度說明，例如「今天還剩 650 kcal，蛋白質還差 40 g」。

    Raises:
        RecognitionError: 照片無法讀取、API 錯誤或模型拒絕回答。
    """
    jpeg = prepare_image(image_bytes, MENU_MAX_IMAGE_SIDE)
    response = llm.create(
        messages_api,
        error_cls=RecognitionError,
        bad_request_message="菜單無法辨識，請換一張再試",
        max_tokens=20000,
        system=MENU_SYSTEM_PROMPT,
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": MENU_SCHEMA}},
        messages=[{
            "role": "user",
            "content": [
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/jpeg",
                    "data": base64.standard_b64encode(jpeg).decode(),
                }},
                {"type": "text", "text": f"{budget}。請分析這份菜單並推薦套餐。"},
            ],
        }],
    )
    if response.stop_reason == "refusal":
        raise RecognitionError("這張照片無法辨識，請換一張再試")
    if response.stop_reason == "max_tokens":
        raise RecognitionError("菜單太長了，請分段拍攝再試")
    text = llm.response_text(response)
    try:
        return parse_menu(text)
    except (json.JSONDecodeError, AttributeError) as e:
        logger.error("無法解析菜單輸出：%r", text[:500])
        raise RecognitionError("辨識結果格式錯誤，請再試一次") from e
