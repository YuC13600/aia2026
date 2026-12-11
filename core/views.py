"""頁面與 HTMX 互動端點。

頁面（GET）回傳完整 HTML；以 ``hx-post`` 呼叫的端點只回傳要替換的片段，
必要時附帶 ``hx-swap-oob`` 片段同步更新頁面其他區塊（例如金幣數）。
所有 view 都經過 ``ensure_user``，因此 request.user 一定存在（正式會員或訪客）。
"""

from __future__ import annotations

import time
from datetime import date, timedelta
from typing import Any

from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from accounts.guest import ensure_user

from . import catalog, recognizer, services
from .models import PeriodRecord, MealEntry, ScanRecord

# 展示模式讓「AI 分析中…」的載入動畫看得到；測試時設為 0
FAKE_AI_LATENCY = 0.8
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
SCAN_SESSION_KEY = "last_scan"  # 最近一次辨識結果，等使用者勾選；屬暫存資料，放 session 即可


def _meals_ctx(request: HttpRequest, d: date | None = None) -> dict[str, Any]:
    today = services.today()
    d = d or today
    return {
        "day": d,
        "is_today": d == today,
        "is_future": d > today,
        "can_eat": d <= today,
        "summary": services.nutrition_summary(request.user, d),
        "planned_kcal": services.planned_kcal(request.user, d),
        "groups": services.meals_by_slot(request.user, d),
        "swap": services.best_swap(request.user, d),
        "portions": catalog.PORTION_LABELS,
        "ai_enabled": services.scan_ai_enabled(request.user),
    }


def _parse_day(raw: str | None, *, allow_future: bool = False) -> date:
    """解析網址上的 ?d=YYYY-MM-DD；格式錯誤或超過可查範圍時回傳今天。

    allow_future=True 時可以是未來 catalog.PLAN_DAYS 天內（預先規劃菜單）。
    """
    today = services.today()
    try:
        d = date.fromisoformat(raw or "")
    except ValueError:
        return today
    latest = today + timedelta(days=catalog.PLAN_DAYS if allow_future else 0)
    return d if today - timedelta(days=catalog.HISTORY_DAYS) <= d <= latest else today


def _meals_url(d: date) -> str:
    url = reverse("core:meals")
    return url if d == services.today() else f"{url}?d={d.isoformat()}"


def _activity_ctx(request: HttpRequest) -> dict[str, Any]:
    state = services.day_state(request.user, services.today())
    return {"state": state, **state}


# --------------------------------------------------------------------------
# 頁面
# --------------------------------------------------------------------------


@require_GET
@ensure_user
def home(request: HttpRequest) -> HttpResponse:
    ctx = {**_activity_ctx(request), "nav": "home", "summary": services.nutrition_summary(request.user, services.today())}
    return render(request, "core/home.html", ctx)


@require_GET
@ensure_user
def meals(request: HttpRequest) -> HttpResponse:
    """飲食紀錄；?d=YYYY-MM-DD 查看過去的日子。上方顯示所選日期所在的那一週。"""
    today = services.today()
    d = _parse_day(request.GET.get("d"), allow_future=True)
    monday = d - timedelta(days=d.weekday())
    oldest = today - timedelta(days=catalog.HISTORY_DAYS)
    latest = today + timedelta(days=catalog.PLAN_DAYS)
    week = []
    for i in range(7):
        day = monday + timedelta(days=i)
        week.append({
            "label": "一二三四五六日"[i], "day": day.day, "iso": day.isoformat(),
            "selected": day == d, "today": day == today, "enabled": oldest <= day <= latest, "future": day > today,
        })
    ctx = {
        **_meals_ctx(request, d), "nav": "meals", "week": week,
        "plan_days": catalog.PLAN_DAYS,
        "prev_week": (monday - timedelta(days=1)).isoformat() if monday - timedelta(days=1) >= oldest else None,
        "next_week": (monday + timedelta(days=7)).isoformat() if monday + timedelta(days=7) <= latest else None,
    }
    return render(request, "core/meals.html", ctx)


@require_GET
@ensure_user
def scan(request: HttpRequest) -> HttpResponse:
    """拍照辨識食物；?mode=menu 時為「菜單掃描避雷針」。"""
    d = services.today()
    is_menu = request.GET.get("mode") == "menu"
    kind = ScanRecord.Kind.MENU if is_menu else ScanRecord.Kind.PHOTO
    ctx = {
        "nav": "scan",
        "mode": "menu" if is_menu else "food",
        "max_side": recognizer.MENU_MAX_IMAGE_SIDE if is_menu else recognizer.MAX_IMAGE_SIDE,
        "analyze_url": reverse("core:menu_analyze" if is_menu else "core:scan_analyze"),
        "is_member": services.is_member(request.user),
        "ai_enabled": services.scan_ai_enabled(request.user),
        "scans_left": services.scans_left(request.user, d, kind),
        "scan_limit": services.AI_DAILY_LIMITS[kind],
        "budget": services.remaining_budget(request.user, d),
    }
    return render(request, "core/scan.html", ctx)


MENU_SESSION_KEY = "menu_result"


@require_POST
@ensure_user
def menu_analyze(request: HttpRequest) -> HttpResponse:
    """菜單掃描避雷針：標示紅黃綠燈，並推薦符合今日剩餘熱量的套餐。"""
    photo = request.FILES.get("photo")
    is_sample = bool(request.POST.get("sample"))
    if photo is None and not is_sample:
        return render(request, "core/partials/scan_error.html", {"error": "沒有收到照片，請再試一次"})
    if photo is not None:
        if photo.size is None or photo.size > MAX_UPLOAD_BYTES:
            return render(request, "core/partials/scan_error.html", {"error": "照片太大了，請小於 15 MB"})
        if not (photo.content_type or "").startswith("image/"):
            return render(request, "core/partials/scan_error.html", {"error": "請上傳圖片檔"})

    d = services.today()
    budget = services.remaining_budget(request.user, d)
    use_ai = photo is not None and services.scan_ai_enabled(request.user)
    if use_ai and services.scans_left(request.user, d, ScanRecord.Kind.MENU) <= 0:
        return render(request, "core/partials/scan_error.html", {
            "error": f"今天的菜單掃描已達 {services.MENU_DAILY_LIMIT} 次，明天再來吧！也可以先用範例菜單試試",
        })
    if use_ai:
        assert photo is not None
        try:
            result: dict[str, Any] = dict(recognizer.scan_menu(photo.read(), budget["text"]))
        except recognizer.RecognitionError as e:
            return render(request, "core/partials/scan_error.html", {"error": str(e)})
        services.record_scan(request.user, len(result["dishes"]), ScanRecord.Kind.MENU)
    else:
        time.sleep(FAKE_AI_LATENCY)
        result = catalog.demo_menu(budget["kcal"])
    if not result["dishes"]:
        return render(request, "core/partials/scan_error.html", {"error": "看不出這是菜單，請拍清楚一點、讓菜名在畫面中再試一次"})

    dishes = [{**dish, "index": i, "in_combo": i in result["combo"]} for i, dish in enumerate(result["dishes"])]
    request.session[MENU_SESSION_KEY] = {"dishes": result["dishes"], "source": MealEntry.Source.AI if use_ai else MealEntry.Source.DEMO}
    combo = [dishes[i] for i in result["combo"]]
    ctx = {
        "groups": [(light, label, [x for x in dishes if x["light"] == light])
                   for light, label in (("green", "推薦"), ("yellow", "適量"), ("red", "高熱量地雷"))],
        "combo": combo,
        "combo_kcal": sum(x["kcal"] for x in combo),
        "combo_protein": sum(x["protein"] for x in combo),
        "reason": result["reason"],
        "budget": budget,
        "slots": catalog.SLOT_LABELS,
        "default_slot": catalog.default_slot(),
        "is_demo": not use_ai,
        "guest_photo": photo is not None and not services.is_member(request.user),
        "scans_left": services.scans_left(request.user, d, ScanRecord.Kind.MENU) if use_ai else None,
    }
    return render(request, "core/partials/menu_result.html", ctx)


@require_GET
@ensure_user
def quests(request: HttpRequest) -> HttpResponse:
    d = services.today()
    ctx = {
        "nav": "quests",
        "state": services.day_state(request.user, d),
        "quests": services.quest_views(request.user, d),
        "shop": catalog.SHOP_ITEMS,
        "owned": services.owned_counts(request.user),
        "unfinished": services.unfinished_count(request.user, d),
        "max_unfinished": catalog.MAX_UNFINISHED,
        "penalty": catalog.PENALTY_COINS,
        "passes": services.owned_counts(request.user).get(catalog.CHEAT_PASS, 0),
        "yesterday": services.last_settlement(request.user, d),
    }
    return render(request, "core/quests.html", ctx)


@require_GET
@ensure_user
def coach(request: HttpRequest) -> HttpResponse:
    """AI 營養師頁。方案還沒產生時先顯示載入中，再由 HTMX 呼叫 coach_plans 取得（避免整頁等 AI）。"""
    d = services.today()
    chosen = services.chosen_plan(request.user, d)
    plans = None
    if chosen is None:
        ai = services.coach_enabled(request.user)
        plans = services.cached_plans(request.user, d) if ai else services.plans_for(request.user, d)[0]
    ctx = {
        "nav": "coach",
        "summary": services.nutrition_summary(request.user, d),
        "plans": plans,
        "chosen": chosen,
        "chat": services.chat_history(request.user),
        "suggestions": catalog.COACH_SUGGESTIONS,
        "ai_enabled": services.coach_enabled(request.user),
        "is_member": services.is_member(request.user),
    }
    return render(request, "core/coach.html", ctx)


@require_GET
@ensure_user
def coach_plans(request: HttpRequest) -> HttpResponse:
    """產生（或讀取快取的）今日方案，回傳方案選擇片段。"""
    plans, notice = services.plans_for(request.user, services.today())
    ctx: dict[str, Any] = {"plans": plans}
    if notice:
        ctx.update(toast=notice, toast_error=True)
    return render(request, "core/partials/plan_options.html", ctx)


# --------------------------------------------------------------------------
# 首頁快捷操作
# --------------------------------------------------------------------------


@require_POST
@ensure_user
def add_water(request: HttpRequest) -> HttpResponse:
    services.add_water(request.user, services.today())
    return render(request, "core/partials/activity.html", {**_activity_ctx(request), "toast": "已記錄 250 ml 💧"})


@ensure_user
def workout(request: HttpRequest) -> HttpResponse:
    """運動紀錄與健身教練：記錄運動、輸入步數、依性別與目標的每週課表。"""
    d = services.today()
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "log":
            kind = request.POST.get("kind", "")
            try:
                minutes = int(request.POST.get("custom_minutes") or request.POST.get("minutes", ""))
            except ValueError:
                minutes = 0
            if kind not in catalog.EXERCISES or not 1 <= minutes <= 300:
                messages.error(request, "請選擇運動種類，時間要在 1 到 300 分鐘之間")
            else:
                entry = services.log_exercise(request.user, d, kind, minutes)
                messages.success(request, f"已記錄{entry.name} {entry.minutes} 分鐘 🔥 +{entry.kcal} kcal")
        elif action == "plan":
            entries = services.complete_training(request.user, d)
            if entries:
                messages.success(request, f"完成今天的課表 💪 +{sum(e.kcal for e in entries)} kcal")
            else:
                messages.error(request, "今天的課表已經記錄過了")
        elif action == "steps":
            try:
                steps = int(request.POST.get("steps", ""))
            except ValueError:
                steps = -1
            if steps < 0:
                messages.error(request, "請輸入步數")
            else:
                services.set_steps(request.user, d, steps)
                messages.success(request, f"已更新今日步數：{steps:,} 步")
        elif action == "delete":
            try:
                ok = services.delete_workout(request.user, int(request.POST.get("workout", "")))
            except ValueError:
                ok = False
            messages.success(request, "已刪除") if ok else messages.error(request, "找不到這筆紀錄")
        else:
            return HttpResponseBadRequest("invalid")
        return redirect("core:workout")

    week = services.training_week(request.user, d)
    state = services.day_state(request.user, d)
    ctx = {
        "nav": "home", "state": state, "week": week, "today_plan": week["days"][d.weekday()],
        "training_done": services.training_done(request.user, d),
        "workouts": services.workouts_for(request.user, d),
        "exercises": catalog.EXERCISES, "minutes_options": catalog.WORKOUT_MINUTES,
        "weight": services.get_profile(request.user).weight_kg or services.DEFAULT_WEIGHT_KG,
        "burn_goal": catalog.BURN_GOAL_KCAL,
    }
    return render(request, "core/workout.html", ctx)


# --------------------------------------------------------------------------
# 飲食
# --------------------------------------------------------------------------


@require_POST
@ensure_user
def delete_meal(request: HttpRequest, meal_id: int) -> HttpResponse:
    d = services.delete_meal(request.user, meal_id)
    return render(request, "core/partials/meals_body.html", {**_meals_ctx(request, d), "toast": "已刪除" if d else "找不到這筆紀錄"})


@require_POST
@ensure_user
def meal_portion(request: HttpRequest, meal_id: int) -> HttpResponse:
    try:
        portion = float(request.POST.get("portion", ""))
    except ValueError:
        return HttpResponseBadRequest("invalid")
    meal = services.set_meal_portion(request.user, meal_id, portion)
    toast = f"已改為 {catalog.PORTION_LABELS[portion]} 份" if meal else "無法調整份量"
    return render(request, "core/partials/meals_body.html", {**_meals_ctx(request, meal.date if meal else None), "toast": toast})


@require_POST
@ensure_user
def meal_eat(request: HttpRequest, meal_id: int) -> HttpResponse:
    meal = services.mark_meal_eaten(request.user, meal_id)
    toast = f"已記錄吃了「{meal.name}」" if meal else "無法標記這筆餐點"
    return render(request, "core/partials/meals_body.html", {**_meals_ctx(request, meal.date if meal else None), "toast": toast})


ESTIMATE_SESSION_KEY = "estimate_result"


def _add_options(request: HttpRequest) -> tuple[date, str, bool, float]:
    """新增餐點表單共用的選項：日期、餐別、是否為計畫、份量。未來的日期一律是計畫。"""
    d = _parse_day(request.POST.get("d") or request.GET.get("d"), allow_future=True)
    slot = request.POST.get("slot") or request.GET.get("slot") or catalog.default_slot()
    if slot not in catalog.SLOT_LABELS:
        slot = catalog.default_slot()
    planned = d > services.today() or request.POST.get("planned") == "1"
    try:
        portion = float(request.POST.get("portion", "1"))
    except ValueError:
        portion = 1.0
    return d, slot, planned, portion if portion in catalog.PORTIONS else 1.0


@ensure_user
def meal_add(request: HttpRequest) -> HttpResponse:
    """手動新增餐點：常見食物、AI 文字估算或自訂熱量。"""
    d, slot, planned, portion = _add_options(request)
    if request.method == "POST":
        mode = request.POST.get("mode", "")
        source = MealEntry.Source.MANUAL
        if mode == "catalog":
            key = request.POST.get("food", "")
            if key not in catalog.FOOD_DB:
                return HttpResponseBadRequest("invalid")
            foods: list[tuple[dict[str, Any], str]] = [(dict(catalog.FOOD_DB[key]), key)]
        elif mode == "custom":
            form_food, error = _custom_food(request)
            if error:
                messages.error(request, error)
                return redirect(f"{reverse('core:meal_add')}?d={d.isoformat()}&slot={slot}&tab=custom")
            foods = [(form_food, "")]
        elif mode == "menu":
            stored = request.session.get(MENU_SESSION_KEY) or {}
            try:
                picked = {int(i) for i in request.POST.getlist("item")}
            except ValueError:
                return HttpResponseBadRequest("invalid")
            foods = [(f, "") for i, f in enumerate(stored.get("dishes", [])) if i in picked]
            source = stored.get("source", MealEntry.Source.DEMO)
            if not foods:
                return render(request, "core/partials/scan_error.html", {"error": "請至少勾選一道菜"})
        elif mode == "estimate":
            estimated = request.session.get(ESTIMATE_SESSION_KEY) or []
            try:
                picked = {int(i) for i in request.POST.getlist("item")}
            except ValueError:
                return HttpResponseBadRequest("invalid")
            foods = [(f, "") for i, f in enumerate(estimated) if i in picked]
            source = MealEntry.Source.AI_TEXT
            if not foods:
                return render(request, "core/partials/scan_error.html", {"error": "請至少勾選一道菜"})
        else:
            return HttpResponseBadRequest("invalid")
        for food, key in foods:
            services.add_meal(request.user, d, food, slot, source, key, planned=planned, portion=portion if mode in ("catalog", "custom") else 1.0)
        request.session.pop(ESTIMATE_SESSION_KEY if mode == "estimate" else MENU_SESSION_KEY, None)
        names = "、".join(f["name"] for f, _ in foods)
        messages.success(request, f"已{'加入計畫' if planned else '記錄'}：{names}")
        if request.headers.get("HX-Request"):
            response = HttpResponse(status=204)
            response["HX-Redirect"] = _meals_url(d)
            return response
        return redirect(_meals_url(d))

    tab = request.GET.get("tab", "catalog")
    ctx = {
        "nav": "meals", "day": d, "slot": slot, "is_future": d > services.today(),
        "tab": tab if tab in ("catalog", "ai", "custom") else "catalog",
        "tab_labels": [("catalog", "常見食物"), ("ai", "AI 估算"), ("custom", "自訂")],
        "custom_fields": [("kcal", "熱量（kcal）", True), ("protein", "蛋白質（g）", False), ("carbs", "碳水（g）", False), ("fat", "脂肪（g）", False)],
        "slots": catalog.SLOT_LABELS, "portions": catalog.PORTION_LABELS,
        "categories": [(name, [{"key": k, **catalog.FOOD_DB[k]} for k in keys]) for name, keys in catalog.FOOD_CATEGORIES.items()],
        "ai_enabled": services.scan_ai_enabled(request.user),
        "is_member": services.is_member(request.user),
        "text_left": services.scans_left(request.user, services.today(), ScanRecord.Kind.TEXT),
    }
    return render(request, "core/meal_add.html", ctx)


def _custom_food(request: HttpRequest) -> tuple[dict[str, Any], str]:
    """讀取自訂餐點欄位，回傳 (食物, 錯誤訊息)。蛋白質、碳水、脂肪可留空。"""
    name = request.POST.get("name", "").strip()
    if not name:
        return {}, "請輸入餐點名稱"
    values: dict[str, int] = {}
    for field, label, required in (("kcal", "熱量", True), ("protein", "蛋白質", False), ("carbs", "碳水", False), ("fat", "脂肪", False)):
        raw = request.POST.get(field, "").strip()
        if not raw:
            if required:
                return {}, f"請輸入{label}"
            values[field] = 0
            continue
        try:
            value = round(float(raw))
        except ValueError:
            return {}, f"{label}請輸入數字"
        if not 0 <= value <= 5000:
            return {}, f"{label}的數字不合理"
        values[field] = value
    return {"name": name[:40], "desc": request.POST.get("desc", "").strip()[:80], **values}, ""


@require_POST
@ensure_user
def meal_estimate(request: HttpRequest) -> HttpResponse:
    """AI 依文字描述估算營養素（會員限定），回傳可勾選的結果。"""
    if not services.scan_ai_enabled(request.user):
        return render(request, "core/partials/scan_error.html", {"error": "AI 估算限會員使用，請註冊後再試"})
    today = services.today()
    if services.scans_left(request.user, today, ScanRecord.Kind.TEXT) <= 0:
        return render(request, "core/partials/scan_error.html", {
            "error": f"今天的 AI 估算已達 {services.TEXT_DAILY_LIMIT} 次，可以改從常見食物選擇或自訂熱量",
        })
    try:
        items = [dict(i) for i in recognizer.estimate_from_text(request.POST.get("text", ""))]
    except recognizer.RecognitionError as e:
        return render(request, "core/partials/scan_error.html", {"error": str(e)})
    services.record_scan(request.user, len(items), ScanRecord.Kind.TEXT)
    if not items:
        return render(request, "core/partials/scan_error.html", {"error": "看不出是什麼食物，請換個說法，例如「大碗牛肉麵」"})
    request.session[ESTIMATE_SESSION_KEY] = items
    return render(request, "core/partials/estimate_result.html", {
        "items": [{**i, "light": catalog.light_for(int(i["kcal"]))} for i in items],
        "total_kcal": sum(int(i["kcal"]) for i in items),
        "text_left": services.scans_left(request.user, today, ScanRecord.Kind.TEXT),
    })


SWAP_SESSION_KEY = "swap_options"


@require_POST
@ensure_user
def meal_swap_ai(request: HttpRequest, meal_id: int) -> HttpResponse:
    """AI 替換建議：回傳 2 個選項，暫存在 session 等使用者選。"""
    options, error = services.ai_swap_options(request.user, meal_id)
    if error:
        return render(request, "core/partials/swap_options.html", {"error": error, "meal_id": meal_id})
    request.session[SWAP_SESSION_KEY] = {"meal_id": meal_id, "options": options}
    return render(request, "core/partials/swap_options.html", {"options": options, "meal_id": meal_id})


@require_POST
@ensure_user
def meal_swap_apply(request: HttpRequest, meal_id: int) -> HttpResponse:
    stored = request.session.get(SWAP_SESSION_KEY) or {}
    try:
        index = int(request.POST.get("option", ""))
        food = stored["options"][index] if stored.get("meal_id") == meal_id else None
    except (ValueError, IndexError, KeyError):
        food = None
    new_meal = services.apply_food_swap(request.user, meal_id, food) if food else None
    if new_meal:
        request.session.pop(SWAP_SESSION_KEY, None)
    toast = f"已替換為「{new_meal.name}」✨" if new_meal else "替換建議已過期，請重新產生"
    return render(request, "core/partials/meals_body.html", {**_meals_ctx(request, new_meal.date if new_meal else None), "toast": toast})


@require_POST
@ensure_user
def swap_meal(request: HttpRequest, meal_id: int) -> HttpResponse:
    new_meal = services.apply_swap(request.user, meal_id)
    toast = f"已替換為「{new_meal.name}」✨" if new_meal else "找不到可替換的餐點"
    d = new_meal.date if new_meal else None
    return render(request, "core/partials/meals_body.html", {**_meals_ctx(request, d), "toast": toast})


@require_POST
@ensure_user
def scan_analyze(request: HttpRequest) -> HttpResponse:
    """辨識照片中的食物，回傳結果片段，並把結果暫存在 session 等使用者勾選。

    - 上傳照片且 FOOD_RECOGNIZER == "claude"：呼叫 Claude Opus 5.5。
    - 「試試範例照片」或 FOOD_RECOGNIZER == "demo"：使用假資料。
    """
    photo = request.FILES.get("photo")
    is_sample = bool(request.POST.get("sample"))
    if photo is None and not is_sample:
        return render(request, "core/partials/scan_error.html", {"error": "沒有收到照片，請再試一次"})
    if photo is not None:
        if photo.size is None or photo.size > MAX_UPLOAD_BYTES:
            return render(request, "core/partials/scan_error.html", {"error": "照片太大了，請小於 15 MB"})
        if not (photo.content_type or "").startswith("image/"):
            return render(request, "core/partials/scan_error.html", {"error": "請上傳圖片檔"})

    # 訪客與展示模式用範例資料；會員上傳照片才呼叫 Claude，且有每日上限
    use_ai = photo is not None and services.scan_ai_enabled(request.user)
    if use_ai and services.scans_left(request.user, services.today()) <= 0:
        return render(request, "core/partials/scan_error.html", {
            "error": f"今天的 AI 辨識已達 {services.SCAN_DAILY_LIMIT} 次，明天再來吧！也可以先用範例照片試試",
        })
    if use_ai:
        assert photo is not None
        try:
            items: list[dict[str, Any]] = [dict(i) for i in recognizer.recognize(photo.read())]
        except recognizer.RecognitionError as e:
            return render(request, "core/partials/scan_error.html", {"error": str(e)})
        services.record_scan(request.user, len(items))
    else:
        seed = photo.size + len(photo.name or "") if photo is not None and photo.size else int(time.time())
        time.sleep(FAKE_AI_LATENCY)
        items = catalog.fake_recognize(seed)

    request.session[SCAN_SESSION_KEY] = {"items": items, "source": MealEntry.Source.AI if use_ai else MealEntry.Source.DEMO}
    if not items:
        return render(request, "core/partials/scan_error.html", {"error": "照片裡找不到食物，請換個角度再拍一次"})
    ctx = {
        "items": [{**i, "light": catalog.light_for(int(i["kcal"]))} for i in items],
        "total_kcal": sum(int(i["kcal"]) for i in items),
        "slots": catalog.SLOT_LABELS,
        "default_slot": catalog.default_slot(),
        "is_demo": not use_ai,
        "guest_photo": photo is not None and not services.is_member(request.user),
        "scans_left": services.scans_left(request.user, services.today()) if use_ai else None,
    }
    return render(request, "core/partials/scan_result.html", ctx)


@require_POST
@ensure_user
def scan_add(request: HttpRequest) -> HttpResponse:
    """把使用者勾選的辨識結果加入今天的飲食紀錄。"""
    scanned = request.session.get(SCAN_SESSION_KEY) or {}
    items: list[dict[str, Any]] = scanned.get("items", [])
    slot = request.POST.get("slot", "")
    try:
        picked = sorted({int(i) for i in request.POST.getlist("item")})
    except ValueError:
        return HttpResponseBadRequest("invalid")
    if slot not in catalog.SLOT_LABELS or not items:
        return HttpResponseBadRequest("invalid")
    chosen = [items[i] for i in picked if 0 <= i < len(items)]
    if not chosen:
        return render(request, "core/partials/scan_error.html", {"error": "請至少勾選一道菜"})
    d = services.today()
    for food in chosen:
        services.add_meal(request.user, d, food, slot, scanned.get("source", MealEntry.Source.DEMO), str(food.get("key", "")))
    del request.session[SCAN_SESSION_KEY]
    ctx = {
        "count": len(chosen),
        "slot_label": catalog.SLOT_LABELS[slot],
        "summary": services.nutrition_summary(request.user, d),
        "toast": f"已加入{catalog.SLOT_LABELS[slot]} ✅",
    }
    return render(request, "core/partials/scan_added.html", ctx)


# --------------------------------------------------------------------------
# 任務與商城
# --------------------------------------------------------------------------


@require_POST
@ensure_user
def claim(request: HttpRequest, quest_id: str) -> HttpResponse:
    d = services.today()
    payout = services.claim_quest(request.user, d, quest_id)
    quest = next((q for q in services.quest_views(request.user, d) if q["id"] == quest_id), None)
    if quest is None:
        return HttpResponseBadRequest("unknown quest")
    toast = f"獲得 {payout} 金幣 🪙" if payout else "任務尚未完成"
    ctx = {"q": quest, "coins": services.coin_balance(request.user), "oob_coins": True, "toast": toast, "toast_error": not payout}
    return render(request, "core/partials/quest_row.html", ctx)


@require_POST
@ensure_user
def shop_redeem(request: HttpRequest, item_id: str) -> HttpResponse:
    if item_id == catalog.CHEF_RECIPE and services.has_recipes(request.user):
        response = HttpResponse(status=204)
        response["HX-Redirect"] = reverse("core:rewards")
        return response
    item = services.redeem(request.user, item_id)
    if item is None:
        toast, error = "金幣不足，再完成幾個任務吧！", True
    elif item["id"] in (catalog.CHEF_RECIPE, catalog.CUSTOM_PLAN):
        # 內容型獎勵：兌換後直接帶到獎勵頁
        messages.success(request, f"已兌換「{item['title']}」🎉")
        response = HttpResponse(status=204)
        response["HX-Redirect"] = reverse("core:rewards")
        return response
    else:
        toast, error = f"已兌換「{item['title']}」🎉", False
    ctx = {"coins": services.coin_balance(request.user), "toast": toast, "toast_error": error}
    return render(request, "core/partials/coin_update.html", ctx)


def _plan_dates() -> list[tuple[str, str]]:
    """可以加入菜單的日期：今天起 catalog.PLAN_DAYS 天。"""
    today = services.today()
    labels = ["今天", "明天", "後天"]
    out = []
    for i in range(catalog.PLAN_DAYS + 1):
        d = today + timedelta(days=i)
        out.append((d.isoformat(), labels[i] if i < len(labels) else f"{d.month}/{d.day}（週{'一二三四五六日'[d.weekday()]}）"))
    return out


@ensure_user
def rewards(request: HttpRequest) -> HttpResponse:
    """兌換的獎勵：主廚健康食譜、專屬客製菜單。"""
    if request.method == "POST":
        action = request.POST.get("action", "")
        d = _parse_day(request.POST.get("d"), allow_future=True)
        slot = request.POST.get("slot", "")
        if action == "recipe":
            meal = services.add_recipe_to_plan(request.user, request.POST.get("recipe", ""), d, slot) if slot in catalog.SLOT_LABELS else None
            if meal:
                messages.success(request, f"已把「{meal.name}」加入 {d.month}/{d.day} 的菜單計畫")
                return redirect(_meals_url(d))
            messages.error(request, "無法加入，請先兌換食譜")
        elif action == "generate":
            plan, error = services.generate_custom_plan(request.user)
            messages.success(request, "你的 7 天專屬菜單完成了 📋") if plan else messages.error(request, error)
        elif action == "plan_day":
            try:
                meals = services.add_plan_day(request.user, int(request.POST.get("plan", "")), int(request.POST.get("day", "")), d)
            except ValueError:
                meals = []
            if meals:
                messages.success(request, f"已把 {len(meals)} 道餐點加入 {d.month}/{d.day} 的菜單計畫")
                return redirect(_meals_url(d))
            messages.error(request, "無法加入這天的菜單")
        else:
            return HttpResponseBadRequest("invalid")
        return redirect("core:rewards")

    ctx = {
        "nav": "quests",
        "has_recipes": services.has_recipes(request.user),
        "recipes": catalog.RECIPES,
        "plan": services.latest_custom_plan(request.user),
        "plan_credits": services.plan_credits(request.user),
        "plan_dates": _plan_dates(),
        "slots": catalog.SLOT_LABELS,
        "default_slot": catalog.default_slot(),
        "ai_enabled": services.scan_ai_enabled(request.user),
        "shop": {i["id"]: i for i in catalog.SHOP_ITEMS},
    }
    return render(request, "core/rewards.html", ctx)


@ensure_user
def cycle(request: HttpRequest) -> HttpResponse:
    """女性生理期智慧調節：開關模式、記錄經期開始日、查看目前階段。"""
    profile = services.get_profile(request.user)
    d = services.today()
    if request.method == "POST":
        action = request.POST.get("action", "")
        if profile.sex != "F":
            messages.error(request, "此功能僅提供個人資料性別為女性的使用者")
        elif action == "settings":
            try:
                cycle_length = int(request.POST.get("cycle_length", ""))
                period_length = int(request.POST.get("period_length", ""))
            except ValueError:
                cycle_length = period_length = 0
            if not (21 <= cycle_length <= 40 and 2 <= period_length <= 10):
                messages.error(request, "週期請填 21–40 天，經期請填 2–10 天")
            else:
                profile.cycle_mode = request.POST.get("cycle_mode") == "on"
                profile.cycle_length, profile.period_length = cycle_length, period_length
                profile.save(update_fields=["cycle_mode", "cycle_length", "period_length"])
                messages.success(request, "已開啟生理期智慧調節 🌸" if profile.cycle_mode else "已關閉生理期智慧調節")
        elif action == "record":
            start = _parse_day(request.POST.get("start"))
            if start < d - timedelta(days=catalog.HISTORY_DAYS):
                messages.error(request, "日期太早了")
            else:
                services.record_period(request.user, start)
                messages.success(request, f"已記錄 {start.month}/{start.day} 經期開始")
        elif action == "delete":
            try:
                deleted, _ = PeriodRecord.objects.filter(user=request.user, pk=int(request.POST.get("record", ""))).delete()
            except ValueError:
                deleted = 0
            messages.success(request, "已刪除") if deleted else messages.error(request, "找不到這筆紀錄")
        else:
            return HttpResponseBadRequest("invalid")
        return redirect("core:cycle")

    status = services.cycle_status(request.user, d)
    goals = profile.macro_goals()
    ctx = {
        "nav": "home", "profile": profile, "status": status,
        "records": PeriodRecord.objects.filter(user=request.user)[:6],
        "today_iso": d.isoformat(),
        "carb_goal": goals["carbs"], "carb_relaxed": round(goals["carbs"] * (1 + catalog.CYCLE_CARB_BONUS)),
        "burn_goal": catalog.BURN_GOAL_KCAL, "gentle_burn_goal": catalog.CYCLE_BURN_GOAL_KCAL,
    }
    return render(request, "core/cycle.html", ctx)


@ensure_user
def bets(request: HttpRequest) -> HttpResponse:
    """「熱量對賭」雙人挑戰：發起、用邀請碼加入、查看進度。"""
    d = services.today()
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "create":
            try:
                stake, days = int(request.POST.get("stake", "")), int(request.POST.get("days", ""))
            except ValueError:
                stake = days = 0
            bet, error = services.create_bet(request.user, stake, days)
            messages.success(request, f"已發起對賭！把邀請碼 {bet.code} 傳給朋友") if bet else messages.error(request, error)
        elif action == "join":
            bet, error = services.join_bet(request.user, request.POST.get("code", ""))
            messages.success(request, f"加入成功！{bet.start.month}/{bet.start.day} 開始比賽 🔥") if bet else messages.error(request, error)
        elif action == "cancel":
            try:
                ok = services.cancel_bet(request.user, int(request.POST.get("bet", "")))
            except ValueError:
                ok = False
            messages.success(request, "已取消，押注已退還") if ok else messages.error(request, "無法取消這個對賭")
        else:
            return HttpResponseBadRequest("invalid")
        return redirect("core:bets")

    services.resolve_bets(request.user, d)
    rows = []
    for bet in services.user_bets(request.user):
        me_creator = bet.creator_id == request.user.pk
        other = bet.opponent if me_creator else bet.creator
        progress = services.bet_progress(bet, d) if bet.status == bet.Status.ACTIVE else None
        rows.append({
            "bet": bet,
            "other_name": services.get_profile(other).display_name if other else None,
            "me_key": "creator" if me_creator else "opponent",
            "other_key": "opponent" if me_creator else "creator",
            "progress": progress,
            "my_score": (progress or {}).get("creator" if me_creator else "opponent", bet.creator_score if me_creator else bet.opponent_score),
            "other_score": (progress or {}).get("opponent" if me_creator else "creator", bet.opponent_score if me_creator else bet.creator_score),
            "invite_url": request.build_absolute_uri(reverse("core:bets") + f"?code={bet.code}"),
        })
    ctx = {
        "nav": "quests", "rows": rows, "is_guest": services.get_profile(request.user).is_guest,
        "stakes": catalog.BET_STAKES, "day_options": catalog.BET_DAYS,
        "prefill_code": request.GET.get("code", "")[:6].upper(),
        "goal": services.get_profile(request.user).calorie_goal,
        "min_ratio_pct": round(catalog.BET_MIN_KCAL_RATIO * 100),
        "pending_days": catalog.BET_PENDING_DAYS,
    }
    return render(request, "core/bets.html", ctx)


# --------------------------------------------------------------------------
# AI 營養師
# --------------------------------------------------------------------------


@require_POST
@ensure_user
def coach_ask(request: HttpRequest) -> HttpResponse:
    message = request.POST.get("message", "").strip()[:200]
    if not message:
        return HttpResponse(status=204)
    new_messages, notice = services.ask_coach(request.user, services.today(), message)
    ctx: dict[str, Any] = {"chat_msgs": new_messages}
    if notice:
        ctx.update(toast=notice, toast_error=True)
    return render(request, "core/partials/chat_messages.html", ctx)


@require_POST
@ensure_user
def coach_plan(request: HttpRequest) -> HttpResponse:
    plan = services.choose_plan(request.user, services.today(), request.POST.get("plan", ""))
    if plan is None:
        return render(request, "core/partials/toast.html", {"toast": "請先選擇一個方案", "toast_error": True})
    return render(request, "core/partials/plan_chosen.html", {"plan": plan, "toast": "已加入今日任務 💪"})
