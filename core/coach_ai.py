"""AI 營養師：以 Claude Opus 5.5 回答飲食問題、產生當日補救方案。

每次請求都會附上使用者的個人資料與當天紀錄，讓回答針對個人狀況。
這個模組只負責組 prompt 與解析回應；讀寫資料庫在 ``core.services``。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from typing import Any, TypedDict

from . import catalog, llm
from .llm import MessagesAPI

logger = logging.getLogger(__name__)

# 聊天只需要短回答，effort 用 low 以加快回應；方案需要計算熱量，用 medium
CHAT_EFFORT = "low"
PLAN_EFFORT = "medium"
CHAT_MAX_TOKENS = 2000  # 含思考；回答本身約 100–200 tokens
PLAN_MAX_TOKENS = 8000
HISTORY_MESSAGES = 10  # 帶入最近幾則對話（使用者 + 營養師各算一則）

CHAT_SYSTEM = """你是「DAKA」網站的 AI 營養師，使用者多在台灣，正在進行 30 天的減脂／體態挑戰。

回答原則：
- 使用繁體中文（台灣用語），語氣溫暖、像朋友，可以用一兩個 emoji。
- 回答要短：80 字以內，最多 3 句；需要條列時最多 3 點、每點 15 字以內。先給結論，不要開場白、不要重述問題、不要結尾的鼓勵套話。
- 畫面不支援 Markdown：不要用 **、#、表格；需要條列時每點換行並以「・」開頭。
- 只引用和問題最相關的 1–2 個實際數字（例如剩多少熱量、蛋白質還差多少），不要把今日狀況全部複述一遍。
- 推薦台灣容易買到的食物（便利商店、自助餐、便當店、手搖飲、夜市）。
- 不鼓勵極端節食、催吐、斷食數天或每日低於 1200 kcal 的做法；使用者提到這些時溫和地勸阻。
- 你不是醫師：遇到疾病、懷孕、用藥、飲食疾患或嚴重不適，建議諮詢醫師或營養師。
- 與飲食、運動、體態、作息無關的問題，簡短說明你只能協助這些主題。
"""

PLAN_SYSTEM = """你是「DAKA」網站的 AI 營養師。依使用者今日狀況，設計 2 個「今天剩下的時間就能完成」的方案：
- 今天熱量超標時：設計補救方案，目標是抵銷超出的熱量；saving_kcal 盡量接近超標量但要合理（單一方案最多約 400 kcal）。
- 今天熱量還沒超標時：設計加分方案，幫助使用者守住剩下的額度或多消耗一點。
- 一個方案偏飲食（例如調整還沒吃的那一餐），一個方案偏運動或活動；不要重複使用者已經吃過的調整。
- 運動強度要符合使用者的活動量；不要建議極端節食或過量運動。
- 標題 12 字以內、要具體（含食物名稱或運動時間）；points 為 3 個 6 字以內的好處；emoji 一個。
- 使用繁體中文（台灣用語），推薦台灣容易取得的食物。
"""

PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["plans"],
    "properties": {
        "plans": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title", "saving_kcal", "points", "emoji"],
                "properties": {
                    "title": {"type": "string"},
                    "saving_kcal": {"type": "integer"},
                    "points": {"type": "array", "items": {"type": "string"}},
                    "emoji": {"type": "string"},
                },
            },
        }
    },
}


class CoachError(llm.AIServiceError):
    """AI 營養師呼叫失敗；``str(e)`` 是可以直接顯示給使用者的中文訊息。"""


class ChatTurn(TypedDict):
    role: str  # "user" 或 "bot"
    text: str


def build_context(snapshot: dict[str, Any]) -> str:
    """把 services.coach_snapshot() 的結果整理成給模型看的文字。"""
    p = snapshot["profile"]
    s = snapshot["summary"]
    lines = [
        "## 使用者今日狀況",
        f"- 日期：{snapshot['date']}，挑戰第 {snapshot['day']} / {snapshot['total_days']} 天，連續達標 {snapshot['streak']} 天",
    ]
    if p["complete"]:
        lines.append(
            f"- 個人資料：{p['sex']}，{p['age']} 歲，身高 {p['height_cm']} cm，體重 {p['weight_kg']} kg，"
            f"目標體重 {p['target_weight_kg']} kg，活動量：{p['activity']}"
        )
    else:
        lines.append("- 個人資料：尚未填寫")
    macro_text = "、".join(f"{m['label']} {m['value']}/{m['goal']} g" for m in s["macros"])
    lines.append(f"- 熱量：已攝取 {s['kcal']} kcal，目標 {s['goal']} kcal，" + (f"超標 {s['over']} kcal" if s["over"] else f"剩餘 {s['left']} kcal"))
    lines.append(f"- 營養素：{macro_text}")
    lines.append(
        f"- 活動：步數 {snapshot['steps']}，運動消耗 {snapshot['active_kcal']} kcal，"
        f"飲水 {snapshot['water_ml']}/{snapshot['water_goal']} ml"
    )
    cycle = snapshot.get("cycle")
    if cycle:
        note = "（目前碳水上限放寬 20%、建議舒緩運動，請體諒食慾與疲倦，語氣溫和）" if cycle["relaxed"] else ""
        lines.append(f"- 生理週期：第 {cycle['day']} 天，{cycle['label']}，距離下次經期約 {cycle['days_to_next']} 天{note}")
    if snapshot["meals"]:
        lines.append("- 今日飲食：")
        lines.extend(f"  - {m['slot']}：{m['name']}（{m['kcal']} kcal）" for m in snapshot["meals"])
    else:
        lines.append("- 今日飲食：尚未記錄")
    if snapshot.get("planned"):
        lines.append("- 今天還計畫要吃（尚未吃、未計入熱量）：")
        lines.extend(f"  - {m['slot']}：{m['name']}（{m['kcal']} kcal）" for m in snapshot["planned"])
    if snapshot["chosen_plan"]:
        lines.append(f"- 今天選擇的方案：{snapshot['chosen_plan']}")
    return "\n".join(lines)


def _history_messages(history: Sequence[ChatTurn], message: str) -> list[dict[str, Any]]:
    """把資料庫裡的對話轉成 API 的 messages：從使用者訊息開始、角色交替，最後一則是本次提問。"""
    turns = [t for t in history if t["text"].strip()][-HISTORY_MESSAGES:]
    while turns and turns[0]["role"] != "user":
        turns = turns[1:]
    messages: list[dict[str, Any]] = []
    for t in turns:
        role = "user" if t["role"] == "user" else "assistant"
        if messages and messages[-1]["role"] == role:  # 連續同角色時合併，保持交替
            messages[-1]["content"] += "\n" + t["text"]
        else:
            messages.append({"role": role, "content": t["text"]})
    if messages and messages[-1]["role"] == "user":
        messages[-1]["content"] += "\n" + message
    else:
        messages.append({"role": "user", "content": message})
    return messages


def chat(
    snapshot: dict[str, Any],
    history: Sequence[ChatTurn],
    message: str,
    messages_api: MessagesAPI | None = None,
) -> str:
    """回答使用者的問題。

    Args:
        snapshot: services.coach_snapshot() 的結果。
        history: 之前的對話（舊到新），不含本次提問。
        message: 本次提問。
        messages_api: 測試時注入的假 API。

    Raises:
        CoachError: API 錯誤或模型沒有給出回答。
    """
    response = llm.create(
        messages_api,
        error_cls=CoachError,
        max_tokens=CHAT_MAX_TOKENS,
        system=CHAT_SYSTEM + "\n" + build_context(snapshot),
        output_config={"effort": CHAT_EFFORT},
        messages=_history_messages(history, message),
    )
    if response.stop_reason == "refusal":
        raise CoachError("這個問題我沒辦法回答，換個問題試試看吧")
    text = llm.response_text(response)
    if not text:
        raise CoachError("營養師這次沒有回應，請再問一次")
    return text[:1000]


def recovery_plans(snapshot: dict[str, Any], messages_api: MessagesAPI | None = None) -> list[catalog.RecoveryPlan]:
    """依今日狀況產生 2 個方案（格式與 catalog.RECOVERY_PLANS 相同，id 為 ai1、ai2）。

    Raises:
        CoachError: API 錯誤、拒答或格式錯誤。
    """
    response = llm.create(
        messages_api,
        error_cls=CoachError,
        max_tokens=PLAN_MAX_TOKENS,
        system=PLAN_SYSTEM,
        output_config={"effort": PLAN_EFFORT, "format": {"type": "json_schema", "schema": PLAN_SCHEMA}},
        messages=[{"role": "user", "content": build_context(snapshot) + "\n\n請設計今天的 2 個方案。"}],
    )
    if response.stop_reason in ("refusal", "max_tokens"):
        raise CoachError("目前無法產生方案，請稍後再試")
    text = llm.response_text(response)
    try:
        raw_plans = json.loads(text)["plans"]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        logger.error("無法解析方案輸出：%r", text[:500])
        raise CoachError("方案格式錯誤，請再試一次") from e
    plans: list[catalog.RecoveryPlan] = []
    for raw in raw_plans:
        title = str(raw.get("title", "")).strip()
        if not title:
            continue
        saving = max(0, int(raw.get("saving_kcal") or 0))
        plans.append({
            "id": f"ai{len(plans) + 1}",
            "title": title[:20],
            "saving": f"-{saving} kcal",
            "points": [str(x).strip()[:12] for x in raw.get("points", []) if str(x).strip()][:3],
            "emoji": str(raw.get("emoji", "")).strip()[:4] or "✨",
        })
        if len(plans) == 2:
            break
    if not plans:
        raise CoachError("目前無法產生方案，請稍後再試")
    return plans


SWAP_EFFORT = "low"
SWAP_MAX_TOKENS = 6000

SWAP_SYSTEM = """你是「DAKA」網站的 AI 營養師。使用者想把一道餐點換成更適合目前目標的選擇，請提供 2 個替代方案：
- 依使用者今天剩下的熱量與蛋白質缺口調整；替代方案的熱量要明顯比原本低，或蛋白質明顯比原本高。
- 盡量保留原本餐點的類型與口味（例如便當換便當、手搖飲換手搖飲），而且是台灣容易買到或做到的。
- 數值以一般一份估計：重量（公克）、熱量（kcal）、蛋白質、碳水、脂肪（公克）。
- name 12 字以內、desc 12 字以內寫出份量或做法、reason 15 字以內說明為什麼更好。
- 使用繁體中文（台灣用語）。
"""

SWAP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["options"],
    "properties": {
        "options": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "desc", "grams", "kcal", "protein", "carbs", "fat", "reason"],
                "properties": {
                    "name": {"type": "string"}, "desc": {"type": "string"}, "reason": {"type": "string"},
                    "grams": {"type": "number"}, "kcal": {"type": "number"},
                    "protein": {"type": "number"}, "carbs": {"type": "number"}, "fat": {"type": "number"},
                },
            },
        }
    },
}


class SwapOption(TypedDict):
    name: str
    desc: str
    reason: str
    grams: int
    kcal: int
    protein: int
    carbs: int
    fat: int


def swap_options(
    snapshot: dict[str, Any], meal: dict[str, Any], messages_api: MessagesAPI | None = None,
) -> list[SwapOption]:
    """為一道餐點產生 2 個更健康的替代方案。

    Raises:
        CoachError: API 錯誤、拒答或格式錯誤。
    """
    meal_line = (
        f"想替換的餐點（{meal['slot']}）：{meal['name']}（{meal['desc'] or '一份'}），"
        f"{meal['kcal']} kcal，蛋白質 {meal['protein']} g、碳水 {meal['carbs']} g、脂肪 {meal['fat']} g"
    )
    response = llm.create(
        messages_api,
        error_cls=CoachError,
        max_tokens=SWAP_MAX_TOKENS,
        system=SWAP_SYSTEM,
        output_config={"effort": SWAP_EFFORT, "format": {"type": "json_schema", "schema": SWAP_SCHEMA}},
        messages=[{"role": "user", "content": build_context(snapshot) + "\n\n" + meal_line + "\n\n請提供 2 個替代方案。"}],
    )
    if response.stop_reason in ("refusal", "max_tokens"):
        raise CoachError("目前無法提供替換建議，請稍後再試")
    text = llm.response_text(response)
    try:
        raw_options = json.loads(text)["options"]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        logger.error("無法解析替換建議：%r", text[:500])
        raise CoachError("替換建議格式錯誤，請再試一次") from e

    def to_int(v: Any) -> int:
        try:
            return max(0, round(float(v)))
        except (TypeError, ValueError):
            return 0

    options: list[SwapOption] = []
    for raw in raw_options:
        name = str(raw.get("name", "")).strip()
        if not name:
            continue
        options.append({
            "name": name[:40], "desc": str(raw.get("desc", "")).strip()[:80], "reason": str(raw.get("reason", "")).strip()[:30],
            **{k: to_int(raw.get(k)) for k in ("grams", "kcal", "protein", "carbs", "fat")},  # type: ignore[typeddict-item]
        })
        if len(options) == 2:
            break
    if not options:
        raise CoachError("目前無法提供替換建議，請稍後再試")
    return options


WEEK_PLAN_EFFORT = "medium"
WEEK_PLAN_MAX_TOKENS = 24000

WEEK_PLAN_SYSTEM = """你是「DAKA」網站的 AI 營養師。請依使用者的個人資料與每日目標，規劃接下來 7 天的菜單：
- 每天包含早餐、午餐、晚餐，需要時再加一份點心；每天總熱量接近每日熱量目標（±10%），蛋白質盡量達標。
- 以台灣容易買到或做到的餐點為主（早餐店、便利商店、自助餐、便當、簡單家常菜都可以），7 天之間不要重複太多。
- 每一餐可以由 1 到 3 道食物組成；每道食物以一般一份估計熱量（kcal）、蛋白質、碳水、脂肪（公克）。
- name 12 字以內，desc 12 字以內寫份量或做法。使用繁體中文（台灣用語）。
"""

_SLOTS = ["breakfast", "lunch", "dinner", "snack"]
WEEK_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["days"],
    "properties": {
        "days": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["meals"],
                "properties": {
                    "meals": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["slot", "name", "desc", "kcal", "protein", "carbs", "fat"],
                            "properties": {
                                "slot": {"type": "string", "enum": _SLOTS},
                                "name": {"type": "string"}, "desc": {"type": "string"},
                                "kcal": {"type": "number"}, "protein": {"type": "number"},
                                "carbs": {"type": "number"}, "fat": {"type": "number"},
                            },
                        },
                    }
                },
            },
        }
    },
}


def week_plan(snapshot: dict[str, Any], messages_api: MessagesAPI | None = None) -> list[dict[str, Any]]:
    """產生 7 天菜單（格式同 catalog.demo_plan()）。

    Raises:
        CoachError: API 錯誤、拒答或格式錯誤。
    """
    response = llm.create(
        messages_api,
        error_cls=CoachError,
        max_tokens=WEEK_PLAN_MAX_TOKENS,
        system=WEEK_PLAN_SYSTEM,
        output_config={"effort": WEEK_PLAN_EFFORT, "format": {"type": "json_schema", "schema": WEEK_PLAN_SCHEMA}},
        messages=[{"role": "user", "content": build_context(snapshot) + "\n\n請規劃接下來 7 天的菜單。"}],
    )
    if response.stop_reason in ("refusal", "max_tokens"):
        raise CoachError("目前無法產生菜單，請稍後再試")
    text = llm.response_text(response)
    try:
        raw_days = json.loads(text)["days"]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        logger.error("無法解析菜單輸出：%r", text[:500])
        raise CoachError("菜單格式錯誤，請再試一次") from e

    def to_int(v: Any) -> int:
        try:
            return max(0, round(float(v)))
        except (TypeError, ValueError):
            return 0

    days: list[dict[str, Any]] = []
    for raw in raw_days[:7]:
        meals = []
        for m in raw.get("meals", []):
            name = str(m.get("name", "")).strip()
            if not name or m.get("slot") not in _SLOTS:
                continue
            meals.append({"slot": m["slot"], "name": name[:40], "desc": str(m.get("desc", "")).strip()[:80],
                          **{k: to_int(m.get(k)) for k in ("kcal", "protein", "carbs", "fat")}})
        if meals:
            meals.sort(key=lambda m: _SLOTS.index(m["slot"]))
            days.append({"day": len(days) + 1, "meals": meals, "kcal": sum(m["kcal"] for m in meals)})
    if len(days) < 7:
        raise CoachError("菜單不完整，請再試一次")
    return days
