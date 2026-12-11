"""固定的內建資料與純計算函式（不碰資料庫）。

包含食物資料庫、智慧替換對照、商城項目、每日任務定義、補救方案與 AI 營養師的罐頭回覆。
"""

from __future__ import annotations

import random
from datetime import datetime
from typing import Any, Literal, TypedDict

Light = Literal["green", "yellow", "red"]
QuestKind = Literal["meals", "burn", "water", "manual"]

SLOT_LABELS: dict[str, str] = {"breakfast": "早餐", "lunch": "午餐", "dinner": "晚餐", "snack": "點心"}
MAIN_SLOTS: tuple[str, ...] = ("breakfast", "lunch", "dinner")
BURN_GOAL_KCAL = 400
MAX_UNFINISHED = 1      # 系統可驗證的任務最多 1 個未完成仍算「達標日」；2 個以上就扣金幣
PENALTY_COINS = 50      # 未達標扣除的金幣
STREAK_FOR_BONUS = 3    # 連續 3 個達標日後，任務獎勵 2 倍
CHEAT_PASS = "cheat_pass"  # 放縱餐補救券：未達標時自動抵用，不扣金幣
HISTORY_DAYS = 60       # 最多往回查看與結算幾天


class Food(TypedDict):
    """一份食物的營養資料。grams 為 0 表示未知。"""

    name: str
    desc: str
    kcal: int
    protein: int
    carbs: int
    fat: int


class QuestDef(TypedDict):
    id: str
    title: str
    subtitle: str
    reward: int
    kind: QuestKind


class ShopItem(TypedDict):
    id: str
    title: str
    desc: str
    price: int
    emoji: str


class RecoveryPlan(TypedDict):
    id: str
    title: str
    saving: str
    points: list[str]
    emoji: str


FOOD_DB: dict[str, Food] = {
    "greek_yogurt": {"name": "希臘優格碗", "desc": "希臘優格、莓果、燕麥脆片、奇亞籽", "kcal": 420, "protein": 22, "carbs": 52, "fat": 12},
    "fried_chicken_bento": {"name": "炸雞腿便當", "desc": "炸雞腿、白飯、三樣配菜", "kcal": 950, "protein": 38, "carbs": 110, "fat": 40},
    "grilled_chicken_bento": {"name": "烤雞腿便當（少飯）", "desc": "去皮烤雞腿、半碗飯、燙青菜", "kcal": 650, "protein": 42, "carbs": 70, "fat": 18},
    "bubble_tea": {"name": "珍珠奶茶（全糖）", "desc": "大杯、全糖、正常冰", "kcal": 550, "protein": 4, "carbs": 95, "fat": 16},
    "green_tea": {"name": "無糖綠茶", "desc": "大杯、無糖", "kcal": 0, "protein": 0, "carbs": 0, "fat": 0},
    "chicken_quinoa": {"name": "雞胸藜麥沙拉", "desc": "舒肥雞胸、藜麥、酪梨、綜合生菜", "kcal": 480, "protein": 40, "carbs": 38, "fat": 18},
    "salmon_salad": {"name": "鮭魚沙拉", "desc": "烤鮭魚、花椰菜、地瓜", "kcal": 430, "protein": 32, "carbs": 30, "fat": 20},
    "braised_pork_rice": {"name": "滷肉飯（大）", "desc": "滷肉飯、滷蛋", "kcal": 720, "protein": 22, "carbs": 90, "fat": 30},
    "beef_noodle": {"name": "紅燒牛肉麵", "desc": "牛腱、麵條、湯頭", "kcal": 680, "protein": 35, "carbs": 80, "fat": 22},
    "clear_beef_noodle": {"name": "清燉牛肉湯（少麵）", "desc": "牛腱、蔬菜、半份麵", "kcal": 450, "protein": 34, "carbs": 40, "fat": 14},
    "salt_chicken": {"name": "鹽酥雞", "desc": "鹽酥雞、四季豆、甜不辣", "kcal": 850, "protein": 35, "carbs": 55, "fat": 55},
    "boiled_veg": {"name": "燙青菜＋滷豆腐", "desc": "地瓜葉、滷豆腐", "kcal": 220, "protein": 14, "carbs": 12, "fat": 12},
    "egg_sandwich": {"name": "蛋餅＋無糖豆漿", "desc": "原味蛋餅、無糖豆漿", "kcal": 380, "protein": 18, "carbs": 42, "fat": 14},
    "banana": {"name": "香蕉", "desc": "中型一根", "kcal": 105, "protein": 1, "carbs": 27, "fat": 0},
    # ---- 以下為手動新增用的常見食物（一般份量的估計值，僅供參考）----
    "danbing": {"name": "原味蛋餅", "desc": "早餐店一份", "kcal": 250, "protein": 9, "carbs": 28, "fat": 11},
    "ham_toast": {"name": "火腿蛋吐司", "desc": "早餐店一份", "kcal": 330, "protein": 14, "carbs": 32, "fat": 16},
    "rice_ball": {"name": "傳統飯糰", "desc": "油條、肉鬆、菜脯", "kcal": 520, "protein": 12, "carbs": 75, "fat": 19},
    "soy_milk": {"name": "無糖豆漿", "desc": "中杯 450 ml", "kcal": 150, "protein": 15, "carbs": 6, "fat": 7},
    "oatmeal": {"name": "燕麥粥", "desc": "燕麥 40 g＋牛奶", "kcal": 260, "protein": 11, "carbs": 36, "fat": 8},
    "tea_egg": {"name": "茶葉蛋", "desc": "一顆", "kcal": 75, "protein": 7, "carbs": 1, "fat": 5},
    "sweet_potato": {"name": "烤地瓜", "desc": "中型一條約 200 g", "kcal": 230, "protein": 3, "carbs": 52, "fat": 0},
    "chicken_breast": {"name": "即食雞胸肉", "desc": "一包約 100 g", "kcal": 120, "protein": 24, "carbs": 1, "fat": 2},
    "rice_bowl": {"name": "白飯", "desc": "一碗約 200 g", "kcal": 280, "protein": 5, "carbs": 62, "fat": 1},
    "pork_chop_bento": {"name": "排骨便當", "desc": "炸排骨、白飯、三樣配菜", "kcal": 900, "protein": 36, "carbs": 105, "fat": 36},
    "chicken_rice": {"name": "雞肉飯", "desc": "小碗", "kcal": 380, "protein": 15, "carbs": 58, "fat": 9},
    "fried_rice": {"name": "蛋炒飯", "desc": "一盤", "kcal": 650, "protein": 16, "carbs": 85, "fat": 26},
    "dumplings": {"name": "水餃（10 顆）", "desc": "豬肉高麗菜", "kcal": 550, "protein": 22, "carbs": 60, "fat": 24},
    "potstickers": {"name": "鍋貼（10 顆）", "desc": "豬肉韭菜", "kcal": 700, "protein": 22, "carbs": 62, "fat": 40},
    "sesame_noodle": {"name": "麻醬麵", "desc": "一碗", "kcal": 520, "protein": 15, "carbs": 70, "fat": 20},
    "oyster_omelette": {"name": "蚵仔煎", "desc": "一份", "kcal": 450, "protein": 14, "carbs": 45, "fat": 24},
    "chicken_cutlet": {"name": "炸雞排", "desc": "一片", "kcal": 650, "protein": 40, "carbs": 30, "fat": 40},
    "hot_pot": {"name": "小火鍋", "desc": "肉片、火鍋料、蔬菜（不含飯麵）", "kcal": 700, "protein": 40, "carbs": 35, "fat": 42},
    "convenience_salad": {"name": "超商沙拉", "desc": "生菜、雞蛋、玉米（醬另計）", "kcal": 150, "protein": 9, "carbs": 15, "fat": 6},
    "onigiri": {"name": "超商飯糰", "desc": "鮪魚或鮭魚一顆", "kcal": 220, "protein": 6, "carbs": 38, "fat": 5},
    "sandwich": {"name": "超商三明治", "desc": "火腿蛋一份", "kcal": 300, "protein": 12, "carbs": 30, "fat": 14},
    "latte": {"name": "拿鐵", "desc": "大杯、全脂鮮奶", "kcal": 220, "protein": 11, "carbs": 17, "fat": 12},
    "black_coffee": {"name": "黑咖啡", "desc": "大杯", "kcal": 10, "protein": 1, "carbs": 1, "fat": 0},
    "half_sugar_milk_tea": {"name": "奶茶（半糖）", "desc": "大杯", "kcal": 330, "protein": 3, "carbs": 55, "fat": 11},
    "soda": {"name": "含糖汽水", "desc": "一罐 330 ml", "kcal": 140, "protein": 0, "carbs": 36, "fat": 0},
    "apple": {"name": "蘋果", "desc": "中型一顆", "kcal": 95, "protein": 0, "carbs": 25, "fat": 0},
    "guava": {"name": "芭樂", "desc": "中型一顆", "kcal": 110, "protein": 4, "carbs": 23, "fat": 1},
    "nuts": {"name": "綜合堅果", "desc": "一小包約 25 g", "kcal": 150, "protein": 5, "carbs": 5, "fat": 13},
    "chips": {"name": "洋芋片", "desc": "一小包約 40 g", "kcal": 220, "protein": 3, "carbs": 21, "fat": 14},
    "cake": {"name": "蛋糕", "desc": "一片", "kcal": 380, "protein": 5, "carbs": 45, "fat": 20},
}

# 手動新增頁的分類（依顯示順序）
FOOD_CATEGORIES: dict[str, list[str]] = {
    "早餐": ["danbing", "egg_sandwich", "ham_toast", "rice_ball", "soy_milk", "oatmeal", "greek_yogurt", "tea_egg"],
    "便當與主食": ["fried_chicken_bento", "grilled_chicken_bento", "pork_chop_bento", "braised_pork_rice", "chicken_rice",
                "fried_rice", "rice_bowl", "beef_noodle", "clear_beef_noodle", "sesame_noodle", "dumplings", "potstickers", "hot_pot"],
    "輕食與超商": ["chicken_quinoa", "salmon_salad", "convenience_salad", "onigiri", "sandwich", "chicken_breast", "sweet_potato", "boiled_veg"],
    "小吃與點心": ["salt_chicken", "chicken_cutlet", "oyster_omelette", "chips", "cake", "nuts"],
    "飲料": ["bubble_tea", "half_sugar_milk_tea", "latte", "black_coffee", "green_tea", "soda"],
    "水果": ["banana", "apple", "guava"],
}
PORTIONS: tuple[float, ...] = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)
PORTION_LABELS: dict[float, str] = {0.5: "½", 0.75: "¾", 1.0: "1", 1.25: "1¼", 1.5: "1½", 2.0: "2"}
PLAN_DAYS = 7  # 最多可以預先規劃幾天後的菜單

# AI 智慧替換：高熱量餐點 -> 較健康的替代選項
SWAPS: dict[str, str] = {
    "fried_chicken_bento": "grilled_chicken_bento",
    "bubble_tea": "green_tea",
    "braised_pork_rice": "boiled_veg",
    "beef_noodle": "clear_beef_noodle",
    "salt_chicken": "chicken_quinoa",
}

# 「試試範例照片」與展示模式隨機挑選的辨識結果
SCAN_COMBOS: list[list[str]] = [
    ["chicken_quinoa"], ["salmon_salad"], ["braised_pork_rice", "boiled_veg"],
    ["beef_noodle"], ["salt_chicken", "bubble_tea"], ["egg_sandwich", "banana"],
]

QUESTS: list[QuestDef] = [
    {"id": "meals", "title": "記錄三餐", "subtitle": "養成健康飲食習慣", "reward": 50, "kind": "meals"},
    {"id": "burn", "title": f"消耗 {BURN_GOAL_KCAL} kcal", "subtitle": "任何運動都算數", "reward": 50, "kind": "burn"},
    {"id": "water", "title": "喝足今日水量", "subtitle": "保持水分充足", "reward": 25, "kind": "water"},
    {"id": "sleep", "title": "睡滿 7 小時", "subtitle": "自行回報，誠實最重要", "reward": 10, "kind": "manual"},
]
# 系統能用紀錄驗證的任務種類；每日結算只看這些。手動回報的任務無法驗證，不列入結算、獎勵較少且不加倍
VERIFIED_KINDS: tuple[QuestKind, ...] = ("meals", "burn", "water")
PLAN_QUEST_REWARD = 20

SHOP_ITEMS: list[ShopItem] = [
    {"id": "cheat_pass", "title": "放縱餐補救券", "desc": "未達標時自動抵用，不扣金幣", "price": 500, "emoji": "🍔"},
    {"id": "chef_recipe", "title": "主廚健康食譜", "desc": "解鎖 10 道低卡私房菜", "price": 800, "emoji": "👨‍🍳"},
    {"id": "custom_plan", "title": "專屬客製菜單", "desc": "AI 依體質規劃 7 天菜單", "price": 1200, "emoji": "📋"},
]

RECOVERY_PLANS: list[RecoveryPlan] = [
    {"id": "swap_dinner", "title": "晚餐換成鮭魚沙拉", "saving": "-250 kcal", "points": ["高蛋白", "富含 Omega-3", "飽足感持久"], "emoji": "🥗"},
    {"id": "evening_jog", "title": "晚間慢跑 25 分鐘", "saving": "-250~300 kcal", "points": ["提升代謝", "改善心情", "幫助睡眠"], "emoji": "🏃"},
]

COACH_GREETING = "嗨！我是你的 AI 營養師 🌱 有任何飲食問題都可以問我。"
COACH_SUGGESTIONS: list[str] = ["外食怎麼吃？", "想吃宵夜怎麼辦", "蛋白質要吃多少？", "手搖飲怎麼點"]


def pct(value: float, goal: float) -> int:
    """回傳 0–100 的整數百分比，給進度條使用。"""
    if goal <= 0:
        return 0
    return max(0, min(100, round(value / goal * 100)))


def light_for(kcal: int) -> Light:
    """紅綠燈：依單份熱量分級。"""
    if kcal < 500:
        return "green"
    if kcal < 750:
        return "yellow"
    return "red"


def default_slot(now: datetime | None = None) -> str:
    """依目前時間猜測餐別，掃描後預設帶入。"""
    hour = (now or datetime.now()).hour
    if hour < 10:
        return "breakfast"
    if hour < 15:
        return "lunch"
    if hour < 21:
        return "dinner"
    return "snack"


def fake_recognize(seed: int) -> list[dict[str, object]]:
    """假的食物辨識：依 seed 挑出一組固定結果（格式與 recognizer.recognize 相同，另加 key）。"""
    combo = random.Random(seed).choice(SCAN_COMBOS)
    return [
        {**FOOD_DB[key], "key": key, "grams": 0, "confidence": random.Random(seed + len(key)).randint(86, 98)}
        for key in combo
    ]


def coach_reply(message: str, kcal: int, goal: int, water_ml: int, water_goal: int) -> str:
    """依關鍵字回傳預先寫好的回覆，模擬 AI 營養師。"""
    left = goal - kcal
    rules: list[tuple[tuple[str, ...], str]] = [
        (("蛋白", "protein"), "蛋白質建議每公斤體重 1.2–1.6 g。今天可以多補充雞胸肉、豆腐、無糖豆漿或希臘優格 💪"),
        (("宵夜", "消夜", "餓"), "嘴饞時可以選無糖豆漿、茶葉蛋或一份水果，熱量都在 150 kcal 以內，比鹽酥雞友善很多 🙂"),
        (("外食", "便當", "餐廳", "菜單"), "外食小技巧：飯減半、選烤或滷取代炸、多點一份燙青菜。也可以用「拍照」記錄，我幫你標紅綠燈！"),
        (("飲料", "奶茶", "手搖"), "手搖飲建議改微糖或無糖、去珍珠，一杯就能少 200–300 kcal 🧋"),
        (("運動", "跑", "健身"), "快走 30 分鐘約消耗 150 kcal、慢跑 25 分鐘約 250 kcal。完成後記得到首頁記錄運動，還能領金幣！"),
        (("水", "喝"), f"你今天已經喝了 {water_ml} ml，目標是 {water_goal} ml。每小時喝一杯就很容易達標 💧"),
    ]
    lowered = message.lower()
    for keywords, reply in rules:
        if any(k in lowered for k in keywords):
            return reply
    if left >= 0:
        return f"今天已攝取 {kcal} kcal，還剩 {left} kcal 的額度。晚餐可以選高蛋白、多蔬菜的組合喔！"
    return f"今天已超出目標 {-left} kcal，別擔心！可以參考上方的補救計畫，或晚上多走 20 分鐘 🚶"


# ---- 菜單掃描避雷針：訪客與展示模式的範例菜單 ---------------------------------

SAMPLE_MENU: list[dict[str, Any]] = [
    {"name": "白斬雞腿飯", "price": "110", "desc": "去皮可再減 100 kcal", "kcal": 620, "protein": 38, "carbs": 75, "fat": 18, "light": "yellow"},
    {"name": "排骨飯", "price": "100", "desc": "油炸排骨", "kcal": 880, "protein": 34, "carbs": 100, "fat": 38, "light": "red"},
    {"name": "滷肉飯（小）", "price": "35", "desc": "肥肉比例高", "kcal": 380, "protein": 10, "carbs": 50, "fat": 16, "light": "yellow"},
    {"name": "雞肉飯（小）", "price": "40", "desc": "雞油淋醬，可請店家少淋", "kcal": 360, "protein": 15, "carbs": 55, "fat": 9, "light": "green"},
    {"name": "燙青菜", "price": "40", "desc": "請店家少放肉燥", "kcal": 80, "protein": 3, "carbs": 8, "fat": 4, "light": "green"},
    {"name": "滷蛋", "price": "15", "desc": "", "kcal": 80, "protein": 7, "carbs": 2, "fat": 5, "light": "green"},
    {"name": "滷豆腐", "price": "20", "desc": "植物性蛋白質", "kcal": 110, "protein": 9, "carbs": 4, "fat": 7, "light": "green"},
    {"name": "炸豬排", "price": "60", "desc": "油炸、裹粉", "kcal": 450, "protein": 20, "carbs": 20, "fat": 32, "light": "red"},
    {"name": "貢丸湯", "price": "30", "desc": "", "kcal": 160, "protein": 8, "carbs": 6, "fat": 11, "light": "yellow"},
    {"name": "蛤蜊湯", "price": "50", "desc": "清湯、低脂高蛋白", "kcal": 90, "protein": 12, "carbs": 4, "fat": 2, "light": "green"},
    {"name": "紅茶（大杯，含糖）", "price": "25", "desc": "含糖飲料", "kcal": 220, "protein": 0, "carbs": 55, "fat": 0, "light": "red"},
]


def demo_menu(budget_kcal: int) -> dict[str, Any]:
    """範例菜單結果：綠燈優先、蛋白質多的先選，直到填滿剩餘熱量（最多 4 道）。"""
    dishes = [dict(d) for d in SAMPLE_MENU]
    order = sorted(range(len(dishes)), key=lambda i: ({"green": 0, "yellow": 1, "red": 2}[dishes[i]["light"]], -dishes[i]["protein"]))
    combo: list[int] = []
    total = 0
    for i in order:
        if dishes[i]["light"] == "red" or len(combo) == 4:
            continue
        if total + dishes[i]["kcal"] <= max(budget_kcal, 0):
            combo.append(i)
            total += dishes[i]["kcal"]
    if not combo:  # 今天已經超標：只推薦熱量最低的兩道綠燈餐點
        greens = sorted((i for i, d in enumerate(dishes) if d["light"] == "green"), key=lambda i: dishes[i]["kcal"])
        return {"dishes": dishes, "combo": sorted(greens[:2]), "reason": "今天熱量已經接近或超過目標，建議只點清淡的小菜和湯"}
    return {"dishes": dishes, "combo": sorted(combo), "reason": "以綠燈餐點為主、優先補足蛋白質，並控制在今天剩下的熱量內"}


# ---- 運動與健身教練 ----------------------------------------------------------

class Exercise(TypedDict):
    name: str
    met: float   # 代謝當量；消耗熱量 ≈ MET × 體重(kg) × 時間(小時)，數值參考 Compendium of Physical Activities
    emoji: str


EXERCISES: dict[str, Exercise] = {
    "walk": {"name": "快走", "met": 4.3, "emoji": "🚶"},
    "jog": {"name": "慢跑", "met": 8.0, "emoji": "🏃"},
    "cycle": {"name": "騎腳踏車", "met": 6.8, "emoji": "🚴"},
    "swim": {"name": "游泳", "met": 7.0, "emoji": "🏊"},
    "strength": {"name": "重量訓練", "met": 5.0, "emoji": "🏋️"},
    "hiit": {"name": "HIIT", "met": 8.0, "emoji": "🔥"},
    "jump_rope": {"name": "跳繩", "met": 11.0, "emoji": "🪢"},
    "stairs": {"name": "爬樓梯", "met": 8.0, "emoji": "🪜"},
    "dance": {"name": "有氧舞蹈", "met": 6.5, "emoji": "💃"},
    "basketball": {"name": "籃球", "met": 6.5, "emoji": "🏀"},
    "badminton": {"name": "羽球", "met": 5.5, "emoji": "🏸"},
    "yoga": {"name": "瑜伽伸展", "met": 2.5, "emoji": "🧘"},
}
WORKOUT_MINUTES: tuple[int, ...] = (10, 20, 30, 45, 60)


def exercise_kcal(key: str, minutes: int, weight_kg: float) -> int:
    return round(EXERCISES[key]["met"] * weight_kg * minutes / 60)


class TrainingDay(TypedDict):
    title: str
    items: list[tuple[str, int]]  # (運動代號, 分鐘)
    moves: str                    # 教練說明：動作與組數


TRAINING_DAYS: dict[str, TrainingDay] = {
    "walk": {"title": "有氧快走", "items": [("walk", 40)], "moves": "維持微喘、還能說話的速度，手臂自然擺動"},
    "jog": {"title": "輕鬆慢跑", "items": [("walk", 5), ("jog", 25)], "moves": "先快走 5 分鐘暖身，再慢跑到微喘；跑不動就改快走，不要停下來"},
    "hiit": {"title": "HIIT 燃脂", "items": [("hiit", 20)], "moves": "開合跳、波比跳、登山者、高抬腿，各做 40 秒休息 20 秒，循環 4 輪"},
    "legs_glutes": {"title": "臀腿雕塑", "items": [("strength", 35), ("walk", 15)], "moves": "深蹲 4×12、臀橋 4×15、弓箭步每腳 3×10、側躺抬腿 3×15，最後快走 15 分鐘"},
    "upper": {"title": "上肢訓練", "items": [("strength", 40)], "moves": "伏地挺身 4×10、啞鈴划船 4×12、肩推 3×12、二頭彎舉 3×12、平板支撐 3×45 秒"},
    "lower": {"title": "下肢訓練", "items": [("strength", 40)], "moves": "深蹲 5×8、羅馬尼亞硬舉 4×10、保加利亞分腿蹲每腳 3×10、提踵 3×20"},
    "full_body": {"title": "全身肌力", "items": [("strength", 35)], "moves": "高腳杯深蹲 3×12、伏地挺身 3×10、啞鈴划船 3×12、臀橋 3×15、捲腹 3×15"},
    "dance": {"title": "有氧舞蹈", "items": [("dance", 30)], "moves": "跟著影片跳，保持流汗、心跳加快"},
    "cycle": {"title": "戶外騎車", "items": [("cycle", 40)], "moves": "平路穩定踩踏，或騎去買菜、上課也算"},
    "yoga": {"title": "伸展恢復", "items": [("yoga", 30)], "moves": "伸展髖部、大腿後側與肩頸，配合深呼吸放鬆"},
    "rest": {"title": "休息日", "items": [], "moves": "讓肌肉恢復；可以散步 20 分鐘，今晚睡滿 7 小時"},
}

# 每週課表（週一到週日），依性別與目標：女性偏臀腿與有氧，男性為上下肢分化；增重以重訓為主、減重加入較多有氧
TRAINING_WEEKS: dict[tuple[str, str], list[str]] = {
    ("F", "lose"): ["legs_glutes", "walk", "full_body", "dance", "legs_glutes", "jog", "yoga"],
    ("F", "maintain"): ["full_body", "walk", "legs_glutes", "yoga", "dance", "cycle", "rest"],
    ("F", "gain"): ["legs_glutes", "upper", "yoga", "lower", "full_body", "walk", "rest"],
    ("M", "lose"): ["upper", "jog", "lower", "hiit", "full_body", "cycle", "rest"],
    ("M", "maintain"): ["upper", "jog", "lower", "yoga", "full_body", "cycle", "rest"],
    ("M", "gain"): ["upper", "lower", "rest", "upper", "lower", "walk", "rest"],
}
COACH_TIPS: dict[str, str] = {
    "lose": "減脂期間重訓和有氧都要做：重訓保住肌肉，有氧多消耗熱量。每週瘦 0.5 kg 左右最剛好。",
    "maintain": "維持期以養成習慣為主，每週至少 150 分鐘中等強度運動，再加 2 次肌力訓練。",
    "gain": "增肌以重訓為主、有氧少量即可。訓練後 1 小時內補充蛋白質，睡眠要充足。",
}
# 活動量低的人從較短的時間開始
MINUTES_SCALE: dict[str, float] = {"sedentary": 0.7, "light": 0.85}


# ---- 商城：主廚健康食譜、專屬客製菜單 -----------------------------------------

CHEF_RECIPE = "chef_recipe"
CUSTOM_PLAN = "custom_plan"


class Recipe(TypedDict):
    key: str
    name: str
    desc: str
    minutes: int
    kcal: int
    protein: int
    carbs: int
    fat: int
    ingredients: list[str]
    steps: list[str]


RECIPES: list[Recipe] = [
    {"key": "sous_vide_chicken", "name": "蒜香舒肥雞胸", "desc": "電鍋就能做的嫩雞胸", "minutes": 40, "kcal": 210, "protein": 38, "carbs": 3, "fat": 5,
     "ingredients": ["雞胸肉 180 g", "蒜末 1 大匙", "鹽、黑胡椒少許", "橄欖油 1 小匙"],
     "steps": ["雞胸用鹽、胡椒、蒜末抹勻，裝進耐熱夾鏈袋擠出空氣", "電鍋外鍋 1 杯水，袋子放進裝滿熱水的鍋中，按下開關", "跳起後燜 15 分鐘，切片淋少許橄欖油"]},
    {"key": "tomato_egg_tofu", "name": "番茄豆腐炒蛋", "desc": "酸甜下飯的高蛋白家常菜", "minutes": 15, "kcal": 290, "protein": 20, "carbs": 14, "fat": 17,
     "ingredients": ["雞蛋 2 顆", "板豆腐 半盒", "牛番茄 1 顆", "蔥 1 支", "油 1 小匙"],
     "steps": ["番茄切塊、豆腐切丁、蛋打散", "少油炒蛋至半熟盛起", "炒軟番茄加豆腐，倒回蛋拌炒，撒蔥花"]},
    {"key": "konjac_noodle_salad", "name": "蒟蒻涼麵", "desc": "夏天的低卡涼麵", "minutes": 15, "kcal": 230, "protein": 18, "carbs": 18, "fat": 9,
     "ingredients": ["蒟蒻麵 1 包", "小黃瓜絲 半條", "雞胸絲 60 g", "芝麻醬 1 大匙（以水調稀）", "醬油、醋各 1 小匙"],
     "steps": ["蒟蒻麵燙 1 分鐘去鹼味，冰鎮瀝乾", "芝麻醬加醬油、醋與溫水調勻", "鋪上小黃瓜絲與雞胸絲，淋醬拌勻"]},
    {"key": "salmon_broccoli", "name": "烤鮭魚佐花椰菜", "desc": "Omega-3 滿滿的氣炸鍋料理", "minutes": 20, "kcal": 380, "protein": 30, "carbs": 10, "fat": 24,
     "ingredients": ["鮭魚 120 g", "綠花椰菜 150 g", "檸檬 1/4 顆", "鹽、黑胡椒少許"],
     "steps": ["鮭魚撒鹽和胡椒，花椰菜切小朵", "氣炸鍋 180°C 烤 12 分鐘（中途翻面）", "擠上檸檬汁即可"]},
    {"key": "beef_veggie_stirfry", "name": "牛肉時蔬炒", "desc": "補鐵又有飽足感", "minutes": 15, "kcal": 320, "protein": 28, "carbs": 12, "fat": 18,
     "ingredients": ["牛肉片 120 g", "甜椒 半顆", "洋蔥 1/4 顆", "醬油 1 大匙", "油 1 小匙"],
     "steps": ["牛肉片用醬油抓醃 5 分鐘", "少油炒香洋蔥與甜椒", "下牛肉大火快炒至變色即可"]},
    {"key": "oat_egg_pancake", "name": "燕麥香蕉蛋餅", "desc": "不用麵粉的早餐蛋餅", "minutes": 10, "kcal": 300, "protein": 15, "carbs": 38, "fat": 10,
     "ingredients": ["即食燕麥 30 g", "雞蛋 2 顆", "香蕉 半根", "肉桂粉少許"],
     "steps": ["香蕉壓泥，加入燕麥與蛋拌勻", "不沾鍋小火煎 3 分鐘", "翻面再煎 2 分鐘，撒肉桂粉"]},
    {"key": "shrimp_zucchini", "name": "蒜炒蝦仁櫛瓜", "desc": "清爽低脂的海鮮料理", "minutes": 12, "kcal": 210, "protein": 26, "carbs": 8, "fat": 8,
     "ingredients": ["蝦仁 150 g", "櫛瓜 1 條", "蒜片 3 瓣", "鹽少許", "油 1 小匙"],
     "steps": ["櫛瓜切半月片", "蒜片爆香後下蝦仁炒至變色", "加入櫛瓜拌炒 2 分鐘，以鹽調味"]},
    {"key": "chicken_soup", "name": "香菇雞湯", "desc": "暖胃的高蛋白湯品", "minutes": 50, "kcal": 260, "protein": 32, "carbs": 6, "fat": 11,
     "ingredients": ["去皮雞腿肉 150 g", "乾香菇 5 朵", "薑片 3 片", "水 600 ml", "鹽少許"],
     "steps": ["香菇泡軟，雞肉汆燙去血水", "所有材料放入電鍋內鍋", "外鍋 1.5 杯水蒸熟，起鍋前加鹽"]},
    {"key": "greek_yogurt_parfait", "name": "優格燕麥杯", "desc": "隔夜就能吃的早餐", "minutes": 5, "kcal": 280, "protein": 20, "carbs": 34, "fat": 7,
     "ingredients": ["無糖希臘優格 150 g", "燕麥 25 g", "藍莓 50 g", "奇亞籽 1 小匙"],
     "steps": ["杯中依序鋪優格、燕麥、藍莓", "撒上奇亞籽", "冷藏一晚口感更好"]},
    {"key": "tofu_veggie_bowl", "name": "照燒豆腐蔬菜碗", "desc": "植物蛋白的飽足碗", "minutes": 20, "kcal": 410, "protein": 22, "carbs": 45, "fat": 15,
     "ingredients": ["板豆腐 1 盒", "糙米飯 半碗", "毛豆 50 g", "紅蘿蔔絲少許", "醬油、味醂各 1 大匙"],
     "steps": ["豆腐切塊壓乾水分，煎至兩面金黃", "加入醬油與味醂收汁", "鋪在糙米飯上，配毛豆與紅蘿蔔絲"]},
]

# 訪客與展示模式的 7 天客製菜單（以內建食物組成）
DEMO_PLAN: list[dict[str, list[str]]] = [
    {"breakfast": ["egg_sandwich"], "lunch": ["grilled_chicken_bento"], "dinner": ["salmon_salad"]},
    {"breakfast": ["oatmeal", "tea_egg"], "lunch": ["chicken_quinoa"], "dinner": ["clear_beef_noodle"]},
    {"breakfast": ["greek_yogurt"], "lunch": ["chicken_rice", "boiled_veg"], "dinner": ["chicken_breast", "sweet_potato", "convenience_salad"]},
    {"breakfast": ["danbing", "soy_milk"], "lunch": ["dumplings"], "dinner": ["salmon_salad"]},
    {"breakfast": ["sandwich", "black_coffee"], "lunch": ["grilled_chicken_bento"], "dinner": ["boiled_veg", "chicken_breast"]},
    {"breakfast": ["oatmeal", "banana"], "lunch": ["chicken_quinoa"], "dinner": ["hot_pot"]},
    {"breakfast": ["egg_sandwich"], "lunch": ["onigiri", "chicken_breast", "convenience_salad"], "dinner": ["clear_beef_noodle"]},
]


def demo_plan() -> list[dict[str, Any]]:
    """DEMO_PLAN 展開成與 AI 菜單相同的格式。"""
    days = []
    for i, day in enumerate(DEMO_PLAN, start=1):
        meals = [{"slot": slot, **{k: FOOD_DB[key][k] for k in ("name", "desc", "kcal", "protein", "carbs", "fat")}}  # type: ignore[literal-required]
                 for slot, keys in day.items() for key in keys]
        days.append({"day": i, "meals": meals, "kcal": sum(m["kcal"] for m in meals)})
    return days


# ---- 女性生理期智慧調節 -------------------------------------------------------

CYCLE_CARB_BONUS = 0.2       # 經期與黃體期後段：碳水上限放寬 20%
CYCLE_BURN_GOAL_KCAL = 200   # 同期間改為舒緩運動，消耗目標減半
LATE_LUTEAL_DAYS = 7         # 下次月經前幾天視為黃體期後段（經前症候群好發）
CYCLE_PHASES: dict[str, str] = {
    "menstrual": "經期", "follicular": "濾泡期", "ovulation": "排卵期", "luteal": "黃體期", "late_luteal": "黃體期後段",
}
GENTLE_DAY: TrainingDay = {
    "title": "舒緩運動", "items": [("yoga", 20), ("walk", 20)],
    "moves": "生理期與經前容易疲倦、水腫：做溫和的伸展與散步，促進循環就好，不必勉強",
}


# ---- 「熱量對賭」雙人挑戰 ------------------------------------------------------

BET_STAKES = (100, 200, 500)
BET_DAYS = (3, 7)
BET_MIN_KCAL_RATIO = 0.5   # 當天攝取熱量要在目標的 50%–100% 才算達標（避免不記錄或極端節食）
BET_PENDING_DAYS = 3       # 邀請 3 天沒人加入自動取消並退還
