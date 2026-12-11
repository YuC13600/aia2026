"""讀寫資料庫的商業邏輯。view 只呼叫這裡的函式，不直接操作 model。

所有「當天」相關的函式都接收 ``d``（日期），方便之後做歷史紀錄與測試。
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractBaseUser
from django.db import IntegrityError, transaction
from django.db.models import Q, Count, Sum
from django.utils import timezone

from accounts.models import Profile

from . import catalog, coach_ai
from .models import (
    CalorieBet,
    CustomPlan,
    PeriodRecord,
    WorkoutEntry,
    ChatMessage,
    CoachPlanSet,
    CoinTransaction,
    DailyActivity,
    DailySettlement,
    MealEntry,
    QuestClaim,
    RecoveryPlanChoice,
    Redemption,
    ScanRecord,
)

UserT = Any  # django.contrib.auth.models.User；用 Any 避免與自訂 user model 綁定


def today() -> date:
    return timezone.localdate()


def get_profile(user: UserT) -> Profile:
    profile, _ = Profile.objects.get_or_create(user=user)
    return profile


# ---- 活動 ----------------------------------------------------------------


def get_activity(user: UserT, d: date) -> DailyActivity:
    activity, _ = DailyActivity.objects.get_or_create(user=user, date=d)
    return activity


def add_water(user: UserT, d: date, ml: int = 250) -> DailyActivity:
    activity = get_activity(user, d)
    activity.water_ml = min(activity.water_ml + ml, 6000)
    activity.save(update_fields=["water_ml"])
    return activity


DEFAULT_WEIGHT_KG = 60.0  # 個人資料沒填體重時，估算運動消耗用


def _sync_active_kcal(user: UserT, d: date) -> DailyActivity:
    activity = get_activity(user, d)
    activity.active_kcal = WorkoutEntry.objects.filter(user=user, date=d).aggregate(t=Sum("kcal"))["t"] or 0
    activity.save(update_fields=["active_kcal"])
    return activity


def log_exercise(user: UserT, d: date, kind: str, minutes: int, *, from_plan: bool = False) -> WorkoutEntry:
    """記錄一筆運動；消耗熱量 = MET × 體重 × 時間。"""
    if kind not in catalog.EXERCISES:
        raise ValueError(f"unknown exercise: {kind}")
    if not 1 <= minutes <= 300:
        raise ValueError("minutes out of range")
    weight = get_profile(user).weight_kg or DEFAULT_WEIGHT_KG
    entry = WorkoutEntry.objects.create(
        user=user, date=d, kind=kind, name=catalog.EXERCISES[kind]["name"], minutes=minutes,
        kcal=catalog.exercise_kcal(kind, minutes, weight), from_plan=from_plan,
    )
    _sync_active_kcal(user, d)
    return entry


def delete_workout(user: UserT, workout_id: int) -> bool:
    entry = WorkoutEntry.objects.filter(user=user, pk=workout_id).first()
    if entry is None:
        return False
    entry.delete()
    _sync_active_kcal(user, entry.date)
    return True


def set_steps(user: UserT, d: date, steps: int) -> DailyActivity:
    """網站讀不到手機計步，由使用者輸入手機「健康」App 上的步數。"""
    activity = get_activity(user, d)
    activity.steps = max(0, min(steps, 100_000))
    activity.save(update_fields=["steps"])
    return activity


def workouts_for(user: UserT, d: date) -> list[WorkoutEntry]:
    return list(WorkoutEntry.objects.filter(user=user, date=d))


def training_week(user: UserT, d: date | None = None) -> dict[str, Any]:
    """依性別、目標與活動量產生的每週課表（健身教練）。

    開啟生理期模式且 d 在經期或黃體期後段時，當天改為舒緩運動。
    """
    profile = get_profile(user)
    d = d or today()
    gentle_today = cycle_relaxed(user, d)
    sex = profile.sex if profile.sex in ("M", "F") else "F"
    goal = profile.goal_direction
    scale = catalog.MINUTES_SCALE.get(profile.activity_level, 1.0)
    weight = profile.weight_kg or DEFAULT_WEIGHT_KG
    days = []
    for weekday, key in enumerate(catalog.TRAINING_WEEKS[(sex, goal)]):
        template = catalog.TRAINING_DAYS[key]
        if gentle_today and weekday == d.weekday():
            key, template = "gentle", catalog.GENTLE_DAY
        items = []
        for kind, minutes in template["items"]:
            m = max(5, int(round(minutes * scale / 5) * 5))
            items.append({"kind": kind, "name": catalog.EXERCISES[kind]["name"], "minutes": m, "kcal": catalog.exercise_kcal(kind, m, weight)})
        days.append({
            "weekday": weekday, "label": "一二三四五六日"[weekday], "key": key, "title": template["title"], "moves": template["moves"],
            "items": items, "minutes": sum(i["minutes"] for i in items), "kcal": sum(i["kcal"] for i in items),
        })
    return {"sex": sex, "goal": goal, "goal_label": {"lose": "減脂", "maintain": "維持", "gain": "增肌"}[goal],
            "tip": catalog.COACH_TIPS[goal], "days": days}


def complete_training(user: UserT, d: date) -> list[WorkoutEntry]:
    """把當天課表的運動全部記錄起來（同一天只能記錄一次）。"""
    if WorkoutEntry.objects.filter(user=user, date=d, from_plan=True).exists():
        return []
    today_plan = training_week(user, d)["days"][d.weekday()]
    return [log_exercise(user, d, i["kind"], i["minutes"], from_plan=True) for i in today_plan["items"]]


def training_done(user: UserT, d: date) -> bool:
    return WorkoutEntry.objects.filter(user=user, date=d, from_plan=True).exists()


# ---- 女性生理期智慧調節 -------------------------------------------------------


def cycle_length_for(user: UserT) -> int:
    """週期天數：最近幾次紀錄的平均間隔（21–40 天內才採用），否則用個人設定。"""
    starts = list(PeriodRecord.objects.filter(user=user).values_list("start", flat=True)[:7])
    gaps = [(a - b).days for a, b in zip(starts, starts[1:]) if 21 <= (a - b).days <= 40]
    return round(sum(gaps) / len(gaps)) if gaps else get_profile(user).cycle_length


def cycle_status(user: UserT, d: date) -> dict[str, Any] | None:
    """d 這天的生理週期階段；沒開啟模式、不是女性或沒有紀錄時回傳 None。

    relaxed=True 的日子（經期、黃體期後段）會放寬碳水、改舒緩運動，且結算不扣金幣。
    """
    profile = get_profile(user)
    if not profile.cycle_mode or profile.sex != "F":
        return None
    last = PeriodRecord.objects.filter(user=user, start__lte=d).first()
    if last is None:
        return None
    length = cycle_length_for(user)
    elapsed = (d - last.start).days
    day = elapsed % length + 1          # 超過預期還沒來時，以週期推算
    next_start = last.start + timedelta(days=(elapsed // length + 1) * length)
    ovulation = length - 14
    if day <= profile.period_length:
        phase = "menstrual"
    elif day > length - catalog.LATE_LUTEAL_DAYS:
        phase = "late_luteal"
    elif abs(day - ovulation) <= 1:
        phase = "ovulation"
    elif day > ovulation:
        phase = "luteal"
    else:
        phase = "follicular"
    return {
        "phase": phase, "label": catalog.CYCLE_PHASES[phase], "day": day, "length": length,
        "next_start": next_start, "days_to_next": (next_start - d).days,
        "relaxed": phase in ("menstrual", "late_luteal"),
    }


def cycle_relaxed(user: UserT, d: date) -> bool:
    status = cycle_status(user, d)
    return bool(status and status["relaxed"])


def burn_goal(user: UserT, d: date) -> int:
    return catalog.CYCLE_BURN_GOAL_KCAL if cycle_relaxed(user, d) else catalog.BURN_GOAL_KCAL


def record_period(user: UserT, start: date) -> PeriodRecord:
    record, _ = PeriodRecord.objects.get_or_create(user=user, start=start)
    return record


# ---- 飲食 ----------------------------------------------------------------


def meals_for(user: UserT, d: date, *, eaten_only: bool = False) -> list[MealEntry]:
    """d 這天的餐點。eaten_only=True 時排除計畫中（還沒吃）的餐點。"""
    qs = MealEntry.objects.filter(user=user, date=d)
    if eaten_only:
        qs = qs.filter(planned=False)
    return list(qs)


def add_meal(
    user: UserT, d: date, food: Mapping[str, Any], slot: str, source: str, food_key: str = "",
    *, planned: bool = False, portion: float = 1.0,
) -> MealEntry:
    """加入一筆飲食紀錄。food 是「1 份」的數值，需有 name/desc/kcal/protein/carbs/fat，grams 可省略。"""
    if slot not in catalog.SLOT_LABELS:
        raise ValueError(f"unknown slot: {slot}")
    if portion not in catalog.PORTIONS:
        raise ValueError(f"unknown portion: {portion}")
    base = {k: max(0, int(food.get(k) or 0)) for k in MealEntry.NUTRIENTS}
    meal = MealEntry(
        user=user, date=d, slot=slot, source=source, food_key=food_key, planned=planned, base=base,
        name=str(food["name"])[:40], desc=str(food.get("desc", ""))[:80],
    )
    meal.set_portion(portion)
    meal.save()
    return meal


def set_meal_portion(user: UserT, meal_id: int, portion: float) -> MealEntry | None:
    """調整份量（½ 到 2 份），回傳更新後的紀錄。"""
    meal = MealEntry.objects.filter(user=user, pk=meal_id).first()
    if meal is None or portion not in catalog.PORTIONS:
        return None
    meal.set_portion(portion)
    meal.save(update_fields=["portion", "base", *MealEntry.NUTRIENTS])
    return meal


def mark_meal_eaten(user: UserT, meal_id: int) -> MealEntry | None:
    """把計畫中的餐點標記為已吃（只能是今天或以前的日期）。"""
    meal = MealEntry.objects.filter(user=user, pk=meal_id, planned=True, date__lte=today()).first()
    if meal is None:
        return None
    meal.planned = False
    meal.save(update_fields=["planned"])
    return meal


def planned_kcal(user: UserT, d: date) -> int:
    return MealEntry.objects.filter(user=user, date=d, planned=True).aggregate(t=Sum("kcal"))["t"] or 0


def remaining_budget(user: UserT, d: date) -> dict[str, Any]:
    """今天還能吃多少：熱量目標 − 已吃 − 已計畫，以及蛋白質缺口。給菜單掃描推薦套餐用。"""
    summary = nutrition_summary(user, d)
    kcal = summary["goal"] - summary["kcal"] - planned_kcal(user, d)
    protein = next(m for m in summary["macros"] if m["label"] == "蛋白質")
    protein_gap = max(0, protein["goal"] - protein["value"])
    text = f"今天還剩 {kcal} kcal 的額度，蛋白質還差 {protein_gap} g" if kcal > 0 else f"今天熱量已超過目標 {-kcal} kcal，蛋白質還差 {protein_gap} g"
    return {"kcal": kcal, "over": max(0, -kcal), "protein_gap": protein_gap, "text": text}


def delete_meal(user: UserT, meal_id: int) -> date | None:
    """刪除一筆飲食紀錄，回傳該筆的日期（找不到時回傳 None）。"""
    meal = MealEntry.objects.filter(user=user, pk=meal_id).first()
    if meal is None:
        return None
    meal.delete()
    return meal.date


def nutrition_summary(user: UserT, d: date) -> dict[str, Any]:
    """今日熱量、剩餘額度與三大營養素進度。"""
    profile = get_profile(user)
    totals = MealEntry.objects.filter(user=user, date=d, planned=False).aggregate(
        kcal=Sum("kcal"), protein=Sum("protein"), carbs=Sum("carbs"), fat=Sum("fat"),
    )
    t = {k: v or 0 for k, v in totals.items()}
    goal = profile.calorie_goal
    macro_goals = profile.macro_goals()
    relaxed = cycle_relaxed(user, d)
    if relaxed:
        macro_goals["carbs"] = round(macro_goals["carbs"] * (1 + catalog.CYCLE_CARB_BONUS))
    return {
        "kcal": t["kcal"], "goal": goal, "left": goal - t["kcal"], "over": max(0, t["kcal"] - goal),
        "pct": catalog.pct(t["kcal"], goal),
        "cycle_relaxed": relaxed,
        "macros": [
            {"key": key, "label": label, "value": t[key], "goal": macro_goals[key], "pct": catalog.pct(t[key], macro_goals[key]), "color": color}
            for key, label, color in (("protein", "蛋白質", "bg-lime-400"), ("carbs", "碳水", "bg-amber-400"), ("fat", "脂肪", "bg-sky-400"))
        ],
    }


def meals_by_slot(user: UserT, d: date) -> list[dict[str, Any]]:
    """依餐別分組，固定顯示早/午/晚餐，點心有資料才顯示。"""
    meals = meals_for(user, d)
    groups: list[dict[str, Any]] = []
    for slot, label in catalog.SLOT_LABELS.items():
        items = [m for m in meals if m.slot == slot]
        if slot == "snack" and not items:
            continue
        groups.append({"slot": slot, "label": label, "items": items, "kcal": sum(m.kcal for m in items if not m.planned)})
    return groups


def best_swap(user: UserT, d: date) -> dict[str, Any] | None:
    """找出今日可替換且省最多熱量的一餐。"""
    best: dict[str, Any] | None = None
    for meal in meals_for(user, d):
        target_key = catalog.SWAPS.get(meal.food_key)
        if target_key is None:
            continue
        target = catalog.FOOD_DB[target_key]
        saving = meal.kcal - target["kcal"]
        if best is None or saving > best["saving"]:
            best = {"meal": meal, "target": target, "saving": saving}
    return best


def ai_swap_options(user: UserT, meal_id: int) -> tuple[list[dict[str, Any]], str]:
    """AI 替換建議（會員限定），回傳 (選項, 錯誤訊息)。成功時計入每日額度。"""
    meal = MealEntry.objects.filter(user=user, pk=meal_id).first()
    if meal is None:
        return [], "找不到這筆餐點"
    if not scan_ai_enabled(user):
        return [], "AI 替換建議限會員使用"
    if scans_left(user, today(), ScanRecord.Kind.SWAP) <= 0:
        return [], f"今天的 AI 替換建議已達 {SWAP_DAILY_LIMIT} 次，明天再試"
    meal_info = {"slot": meal.get_slot_display(), "name": meal.name, "desc": meal.desc,
                 "kcal": meal.kcal, "protein": meal.protein, "carbs": meal.carbs, "fat": meal.fat}
    try:
        options = coach_ai.swap_options(coach_snapshot(user, meal.date), meal_info)
    except coach_ai.CoachError as e:
        return [], str(e)
    record_scan(user, len(options), ScanRecord.Kind.SWAP)
    return [dict(o) for o in options], ""


def apply_food_swap(user: UserT, meal_id: int, food: Mapping[str, Any]) -> MealEntry | None:
    """把餐點換成指定的食物（AI 替換建議），保留餐別、日期與計畫狀態。"""
    meal = MealEntry.objects.filter(user=user, pk=meal_id).first()
    if meal is None:
        return None
    with transaction.atomic():
        new_meal = add_meal(user, meal.date, food, meal.slot, MealEntry.Source.SWAP, planned=meal.planned)
        meal.delete()
    return new_meal


def apply_swap(user: UserT, meal_id: int) -> MealEntry | None:
    """把指定餐點換成 AI 建議的健康版本，回傳新的紀錄。"""
    meal = MealEntry.objects.filter(user=user, pk=meal_id).first()
    if meal is None or meal.food_key not in catalog.SWAPS:
        return None
    target_key = catalog.SWAPS[meal.food_key]
    with transaction.atomic():
        new_meal = add_meal(
            user, meal.date, catalog.FOOD_DB[target_key], meal.slot, MealEntry.Source.SWAP, target_key,
            planned=meal.planned, portion=meal.portion if meal.portion in catalog.PORTIONS else 1.0,
        )
        meal.delete()
    return new_meal


# ---- 金幣與任務 ------------------------------------------------------------


def coin_balance(user: UserT) -> int:
    return CoinTransaction.objects.filter(user=user).aggregate(total=Sum("amount"))["total"] or 0


def streak_days(user: UserT, d: date) -> int:
    """d 之前連續幾天是「達標日」（依每日結算結果）。"""
    since = d - timedelta(days=catalog.HISTORY_DAYS)
    good_days = set(
        DailySettlement.objects.filter(user=user, date__gte=since, date__lt=d)
        .filter(Q(passed=True) | Q(protected=True)).values_list("date", flat=True)
    )
    streak, cursor = 0, d - timedelta(days=1)
    while cursor in good_days:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def has_streak_bonus(user: UserT, d: date) -> bool:
    return streak_days(user, d) >= catalog.STREAK_FOR_BONUS


def chosen_plan(user: UserT, d: date) -> catalog.RecoveryPlan | None:
    """當天選擇的方案（選擇當下保存的內容）。"""
    choice = RecoveryPlanChoice.objects.filter(user=user, date=d).first()
    if choice is None:
        return None
    if choice.plan:
        return choice.plan  # type: ignore[no-any-return]
    return next((p for p in catalog.RECOVERY_PLANS if p["id"] == choice.plan_id), None)


def quests_for(user: UserT, d: date) -> list[catalog.QuestDef]:
    """當天的任務：固定任務，加上已選補救方案對應的任務。"""
    quests = list(catalog.QUESTS)
    plan = chosen_plan(user, d)
    if plan is not None:
        quests.append({"id": f"plan_{plan['id']}", "title": plan["title"], "subtitle": "AI 補救計畫", "reward": catalog.PLAN_QUEST_REWARD, "kind": "manual"})
    return quests


def quest_progress(user: UserT, d: date, quest: catalog.QuestDef) -> tuple[str, bool]:
    """回傳 (進度文字, 是否已達成)。"""
    match quest["kind"]:
        case "meals":
            logged = MealEntry.objects.filter(user=user, date=d, planned=False, slot__in=catalog.MAIN_SLOTS).values("slot").distinct().count()
            return f"{logged}/3", logged >= 3
        case "burn":
            kcal = get_activity(user, d).active_kcal
            target = burn_goal(user, d)
            return f"{kcal}/{target}", kcal >= target
        case "water":
            water, goal = get_activity(user, d).water_ml, get_profile(user).water_goal_ml
            return f"{water / 1000:.1f}/{goal / 1000:.1f} L", water >= goal
        case _:
            return "自行回報", True


def quest_views(user: UserT, d: date) -> list[dict[str, Any]]:
    claimed = set(QuestClaim.objects.filter(user=user, date=d).values_list("quest_id", flat=True))
    multiplier = 2 if has_streak_bonus(user, d) else 1
    views = []
    for q in quests_for(user, d):
        progress, done = quest_progress(user, d, q)
        verified = q["kind"] in catalog.VERIFIED_KINDS
        views.append({
            **q, "progress": progress, "done": done, "claimed": q["id"] in claimed, "verified": verified,
            # 連勝加倍只給系統可驗證的任務
            "payout": q["reward"] * (multiplier if verified else 1),
        })
    return views


def claim_quest(user: UserT, d: date, quest_id: str) -> int:
    """領取任務獎勵，回傳得到的金幣；未達成、已領取或任務不存在時回傳 0。"""
    view = next((q for q in quest_views(user, d) if q["id"] == quest_id), None)
    if view is None or view["claimed"] or not view["done"]:
        return 0
    try:
        with transaction.atomic():
            QuestClaim.objects.create(user=user, date=d, quest_id=quest_id, coins=view["payout"])
            CoinTransaction.objects.create(user=user, amount=view["payout"], kind=CoinTransaction.Kind.QUEST, note=view["title"])
    except IntegrityError:  # 同時送出兩次時，第二次會撞到唯一限制
        return 0
    return int(view["payout"])


def redeem(user: UserT, item_id: str) -> catalog.ShopItem | None:
    """兌換商城項目；金幣不足或項目不存在時回傳 None。"""
    item = next((i for i in catalog.SHOP_ITEMS if i["id"] == item_id), None)
    if item is None:
        return None
    with transaction.atomic():
        if coin_balance(user) < item["price"]:
            return None
        Redemption.objects.create(user=user, item_id=item_id, price=item["price"])
        CoinTransaction.objects.create(user=user, amount=-item["price"], kind=CoinTransaction.Kind.REDEEM, note=item["title"])
    return item


def owned_counts(user: UserT) -> dict[str, int]:
    """各商城項目持有數量；補救券只計算尚未使用的。"""
    rows = (
        Redemption.objects.filter(user=user).exclude(item_id=catalog.CHEAT_PASS, used_on__isnull=False)
        .values("item_id").annotate(n=Count("id"))
    )
    return {r["item_id"]: r["n"] for r in rows}


def has_recipes(user: UserT) -> bool:
    return Redemption.objects.filter(user=user, item_id=catalog.CHEF_RECIPE).exists()


def recipe(key: str) -> catalog.Recipe | None:
    return next((r for r in catalog.RECIPES if r["key"] == key), None)


def add_recipe_to_plan(user: UserT, key: str, d: date, slot: str) -> MealEntry | None:
    """把食譜加入某天的菜單（未來的日期為計畫，今天預設也是計畫：煮好吃了再按「吃了」）。"""
    r = recipe(key)
    if r is None or not has_recipes(user):
        return None
    return add_meal(user, d, r, slot, MealEntry.Source.MANUAL, planned=True)


def plan_credits(user: UserT) -> int:
    """還沒用來產生菜單的「專屬客製菜單」兌換數。"""
    return Redemption.objects.filter(user=user, item_id=catalog.CUSTOM_PLAN, custom_plan__isnull=True).count()


def latest_custom_plan(user: UserT) -> CustomPlan | None:
    return CustomPlan.objects.filter(user=user).first()


def generate_custom_plan(user: UserT) -> tuple[CustomPlan | None, str]:
    """用掉一次兌換，產生 7 天菜單：會員由 AI 產生，訪客使用範例菜單。回傳 (菜單, 錯誤訊息)。"""
    redemption = Redemption.objects.filter(user=user, item_id=catalog.CUSTOM_PLAN, custom_plan__isnull=True).order_by("created_at").first()
    if redemption is None:
        return None, "請先到獎勵商城兌換「專屬客製菜單」"
    goal = get_profile(user).calorie_goal
    if scan_ai_enabled(user):
        try:
            days = coach_ai.week_plan(coach_snapshot(user, today()))
        except coach_ai.CoachError as e:
            return None, f"{e}（兌換次數沒有扣除）"
        source = CustomPlan.Source.AI
    else:
        days, source = catalog.demo_plan(), CustomPlan.Source.DEMO
    plan = CustomPlan.objects.create(user=user, redemption=redemption, days=days, calorie_goal=goal, source=source)
    return plan, ""


def add_plan_day(user: UserT, plan_id: int, day_index: int, d: date) -> list[MealEntry]:
    """把客製菜單的某一天加入 d 的菜單計畫。"""
    plan = CustomPlan.objects.filter(user=user, pk=plan_id).first()
    if plan is None or not 0 <= day_index < len(plan.days):
        return []
    return [add_meal(user, d, m, m["slot"], MealEntry.Source.MANUAL, planned=True) for m in plan.days[day_index]["meals"]]


# ---- 每日結算 --------------------------------------------------------------


def unfinished_count(user: UserT, d: date) -> int:
    """d 這天還沒完成（領取）的「系統可驗證」任務數；手動回報的任務不列入結算。"""
    quest_ids = {q["id"] for q in quests_for(user, d) if q["kind"] in catalog.VERIFIED_KINDS}
    claimed = set(QuestClaim.objects.filter(user=user, date=d).values_list("quest_id", flat=True))
    return len(quest_ids - claimed)


def _settle_day(user: UserT, d: date) -> DailySettlement | None:
    """結算單一天；已結算過（例如同時有兩個請求）時回傳 None。"""
    unfinished = unfinished_count(user, d)
    passed = unfinished <= catalog.MAX_UNFINISHED
    try:
        with transaction.atomic():
            settlement = DailySettlement.objects.create(user=user, date=d, unfinished=unfinished, passed=passed)
            if not passed and cycle_relaxed(user, d):
                settlement.protected = True
                settlement.save(update_fields=["protected"])
            elif not passed:
                cheat_pass = (
                    Redemption.objects.select_for_update()
                    .filter(user=user, item_id=catalog.CHEAT_PASS, used_on__isnull=True).order_by("created_at").first()
                )
                if cheat_pass is not None:
                    cheat_pass.used_on = d
                    cheat_pass.save(update_fields=["used_on"])
                    settlement.used_pass = True
                else:
                    # 餘額不足時扣到 0 為止，不讓金幣變負數
                    settlement.penalty = min(catalog.PENALTY_COINS, max(0, coin_balance(user)))
                    if settlement.penalty:
                        CoinTransaction.objects.create(
                            user=user, amount=-settlement.penalty, kind=CoinTransaction.Kind.PENALTY, note=f"{d:%m/%d} 未達標",
                        )
                settlement.save(update_fields=["used_pass", "penalty"])
    except IntegrityError:
        return None
    return settlement


def settle(user: UserT, today_: date) -> list[DailySettlement]:
    """結算 today_ 之前所有還沒結算的日子，回傳新產生的結算結果。

    從「挑戰開始日」與「註冊日」較晚者開始；最多往回 HISTORY_DAYS 天。
    """
    profile = get_profile(user)
    start = max(profile.challenge_start, timezone.localdate(user.date_joined), today_ - timedelta(days=catalog.HISTORY_DAYS))
    last = DailySettlement.objects.filter(user=user).order_by("-date").values_list("date", flat=True).first()
    if last is not None:
        start = max(start, last + timedelta(days=1))
    results: list[DailySettlement] = []
    d = start
    while d < today_:
        settlement = _settle_day(user, d)
        if settlement is not None:
            results.append(settlement)
        d += timedelta(days=1)
    return results


def settlement_message(settlement: DailySettlement) -> tuple[str, bool] | None:
    """結算結果要顯示給使用者的訊息 (文字, 是否為警告)；達標或沒扣到金幣時回傳 None。"""
    if settlement.protected:
        return f"{settlement.date:%m/%d} 有任務未完成，生理期保護中，不扣金幣 🌸", False
    if settlement.used_pass:
        return f"{settlement.date:%m/%d} 未達標，已自動使用 1 張補救券 🎟️", False
    if settlement.penalty:
        return f"{settlement.date:%m/%d} 有 {settlement.unfinished} 個任務未完成，扣除 {settlement.penalty} 金幣", True
    return None


def last_settlement(user: UserT, d: date) -> DailySettlement | None:
    return DailySettlement.objects.filter(user=user, date=d - timedelta(days=1)).first()


def choose_plan(user: UserT, d: date, plan_id: str) -> catalog.RecoveryPlan | None:
    """選擇當天的方案（AI 產生的或預設的），之後當天會多一個對應任務。"""
    plan_set = CoachPlanSet.objects.filter(user=user, date=d).first()
    candidates = list(plan_set.plans) if plan_set else []
    plan = next((p for p in candidates + catalog.RECOVERY_PLANS if p["id"] == plan_id), None)
    if plan is None:
        return None
    RecoveryPlanChoice.objects.update_or_create(user=user, date=d, defaults={"plan_id": plan_id, "plan": plan})
    return plan


# ---- AI 營養師 ------------------------------------------------------------


CHAT_HISTORY_LIMIT = 30
COACH_DAILY_LIMIT = 30  # 每人每天最多問幾次 AI，避免費用失控；超過就用預設回覆
SCAN_DAILY_LIMIT = 15   # 每人每天最多幾次 AI 拍照辨識
TEXT_DAILY_LIMIT = 30   # 每人每天最多幾次 AI 文字估算（只有文字，費用約照片的一半以下）
MENU_DAILY_LIMIT = 5   # 每人每天最多幾次 AI 菜單掃描
SWAP_DAILY_LIMIT = 20   # 每人每天最多幾次 AI 替換建議
AI_DAILY_LIMITS: dict[str, int] = {
    ScanRecord.Kind.PHOTO: SCAN_DAILY_LIMIT,
    ScanRecord.Kind.TEXT: TEXT_DAILY_LIMIT,
    ScanRecord.Kind.MENU: MENU_DAILY_LIMIT,
    ScanRecord.Kind.SWAP: SWAP_DAILY_LIMIT,
}


def is_member(user: UserT) -> bool:
    """AI 功能只開放給正式會員；訪客使用預設回覆與範例資料（避免不用註冊就能耗用 API 額度）。"""
    return not get_profile(user).is_guest


def coach_enabled(user: UserT) -> bool:
    """這位使用者的 AI 營養師是否會呼叫 Claude。"""
    return settings.COACH_BACKEND == "claude" and is_member(user)


def scan_ai_enabled(user: UserT) -> bool:
    """這位使用者上傳的照片是否會用 Claude 辨識（不考慮每日上限）。"""
    return settings.FOOD_RECOGNIZER == "claude" and is_member(user)


def scans_today(user: UserT, d: date, kind: str = ScanRecord.Kind.PHOTO) -> int:
    return ScanRecord.objects.filter(user=user, created_at__date=d, kind=kind).count()


def scans_left(user: UserT, d: date, kind: str = ScanRecord.Kind.PHOTO) -> int:
    return max(0, AI_DAILY_LIMITS[kind] - scans_today(user, d, kind))


def record_scan(user: UserT, items: int, kind: str = ScanRecord.Kind.PHOTO) -> None:
    ScanRecord.objects.create(user=user, items=items, kind=kind)


def chat_history(user: UserT) -> list[ChatMessage]:
    messages = list(ChatMessage.objects.filter(user=user).order_by("-created_at", "-id")[:CHAT_HISTORY_LIMIT])
    messages.reverse()
    if not messages:
        messages = [ChatMessage(role=ChatMessage.Role.BOT, text=catalog.COACH_GREETING)]
    return messages


def coach_snapshot(user: UserT, d: date) -> dict[str, Any]:
    """給 AI 營養師的當日狀況（純資料，不含 model 物件）。"""
    profile = get_profile(user)
    activity = get_activity(user, d)
    plan = chosen_plan(user, d)
    return {
        "date": d.isoformat(),
        "day": profile.challenge_day(d),
        "total_days": profile.challenge_days,
        "streak": streak_days(user, d),
        "profile": {
            "complete": profile.is_complete,
            "sex": profile.get_sex_display(),
            "age": profile.age(d),
            "height_cm": profile.height_cm,
            "weight_kg": profile.weight_kg,
            "target_weight_kg": profile.target_weight_kg,
            "activity": profile.get_activity_level_display(),
        },
        "summary": nutrition_summary(user, d),
        "cycle": cycle_status(user, d),
        "steps": activity.steps,
        "active_kcal": activity.active_kcal,
        "water_ml": activity.water_ml,
        "water_goal": profile.water_goal_ml,
        "meals": [{"slot": m.get_slot_display(), "name": m.name, "kcal": m.kcal} for m in meals_for(user, d, eaten_only=True)],
        "planned": [{"slot": m.get_slot_display(), "name": m.name, "kcal": m.kcal} for m in MealEntry.objects.filter(user=user, date=d, planned=True)],
        "chosen_plan": plan["title"] if plan else "",
    }


def _canned_reply(user: UserT, d: date, message: str) -> str:
    summary = nutrition_summary(user, d)
    activity = get_activity(user, d)
    return catalog.coach_reply(message, summary["kcal"], summary["goal"], activity.water_ml, get_profile(user).water_goal_ml)


def questions_today(user: UserT, d: date) -> int:
    return ChatMessage.objects.filter(user=user, role=ChatMessage.Role.USER, created_at__date=d).count()


def ask_coach(user: UserT, d: date, message: str) -> tuple[list[ChatMessage], str | None]:
    """回答提問並存下這一問一答。

    回傳 (新的兩則訊息, 提示)。AI 無法使用或超過每日上限時改用預設回覆，提示會說明原因。
    """
    notice: str | None = None
    if not coach_enabled(user):  # 訪客或展示模式：預設回覆（頁面上已說明，不另外提示）
        reply = _canned_reply(user, d, message)
    elif questions_today(user, d) >= COACH_DAILY_LIMIT:
        reply, notice = _canned_reply(user, d, message), f"今天的 AI 提問已達 {COACH_DAILY_LIMIT} 次，先提供預設建議"
    else:
        history: list[coach_ai.ChatTurn] = [
            {"role": m.role, "text": m.text} for m in ChatMessage.objects.filter(user=user).order_by("-created_at", "-id")[:coach_ai.HISTORY_MESSAGES]
        ][::-1]
        try:
            reply = coach_ai.chat(coach_snapshot(user, d), history, message)
        except coach_ai.CoachError as e:
            reply, notice = _canned_reply(user, d, message), f"{e}（先提供預設建議）"
    new_messages = [
        ChatMessage.objects.create(user=user, role=ChatMessage.Role.USER, text=message),
        ChatMessage.objects.create(user=user, role=ChatMessage.Role.BOT, text=reply),
    ]
    return new_messages, notice


def cached_plans(user: UserT, d: date) -> list[catalog.RecoveryPlan] | None:
    """當天已產生、且熱量沒變過的方案；沒有時回傳 None。"""
    plan_set = CoachPlanSet.objects.filter(user=user, date=d).first()
    if plan_set is None or plan_set.kcal != nutrition_summary(user, d)["kcal"]:
        return None
    return list(plan_set.plans)


def plans_for(user: UserT, d: date) -> tuple[list[catalog.RecoveryPlan], str | None]:
    """取得當天的方案：有快取就用，否則請 AI 產生（失敗時用預設方案且不快取）。

    回傳 (方案, 提示)；提示在改用預設方案時說明原因。
    """
    cached = cached_plans(user, d)
    if cached is not None:
        return cached, None
    if not coach_enabled(user):
        plans, source, notice = list(catalog.RECOVERY_PLANS), CoachPlanSet.Source.PRESET, None
    else:
        try:
            plans, source, notice = coach_ai.recovery_plans(coach_snapshot(user, d)), CoachPlanSet.Source.AI, None
        except coach_ai.CoachError as e:
            return list(catalog.RECOVERY_PLANS), f"{e}（先顯示預設方案）"
    CoachPlanSet.objects.update_or_create(
        user=user, date=d, defaults={"kcal": nutrition_summary(user, d)["kcal"], "plans": plans, "source": source},
    )
    return plans, notice


# ---- 頁面用的彙整 ----------------------------------------------------------


def day_state(user: UserT, d: date) -> dict[str, Any]:
    """首頁、任務頁等模板共用的當日狀態。"""
    profile = get_profile(user)
    activity = get_activity(user, d)
    day = profile.challenge_day(d)
    return {
        "profile": profile,
        "day": day,
        "total_days": profile.challenge_days,
        "days_left": profile.challenge_days - day,
        "challenge_pct": catalog.pct(day, profile.challenge_days),
        "steps": activity.steps,
        "step_goal": Profile.STEP_GOAL,
        "steps_pct": catalog.pct(activity.steps, Profile.STEP_GOAL),
        "active_kcal": activity.active_kcal,
        "burn_goal": burn_goal(user, d),
        "burn_pct": catalog.pct(activity.active_kcal, burn_goal(user, d)),
        "cycle": cycle_status(user, d),
        "water_ml": activity.water_ml,
        "water_goal": profile.water_goal_ml,
        "water_pct": catalog.pct(activity.water_ml, profile.water_goal_ml),
        "streak_bonus": has_streak_bonus(user, d),
    }


# ---- 訪客 -----------------------------------------------------------------


GUEST_PROFILE: dict[str, Any] = {
    "sex": "F", "birth_year": 2004, "height_cm": 163, "weight_kg": 62, "target_weight_kg": 55,
    "activity_level": "moderate",
}
GUEST_RETENTION_DAYS = 7  # 訪客幾天沒使用就刪除（隱私權政策有寫明）
GUEST_START_COINS = 2450
GUEST_CHALLENGE_DAY = 12


def create_guest() -> AbstractBaseUser:
    """建立訪客帳號並填入展示資料。訪客沒有可用的密碼，只能透過 session 登入。"""
    user_model = get_user_model()
    user = user_model.objects.create_user(username=f"guest-{uuid.uuid4().hex[:12]}")
    user.set_unusable_password()
    user.save(update_fields=["password"])
    Profile.objects.create(user=user, is_guest=True, **GUEST_PROFILE)
    seed_guest(user)
    return user


def seed_guest(user: UserT, d: date | None = None) -> None:
    """填入展示資料：挑戰第 12 天、今天吃了三樣、前幾天都有達標（啟動連勝加成）。"""
    d = d or today()
    profile = get_profile(user)
    profile.challenge_start = d - timedelta(days=GUEST_CHALLENGE_DAY - 1)
    profile.save(update_fields=["challenge_start"])

    for key, slot in (("greek_yogurt", "breakfast"), ("fried_chicken_bento", "lunch"), ("bubble_tea", "snack")):
        add_meal(user, d, catalog.FOOD_DB[key], slot, MealEntry.Source.DEMO, key)
    DailyActivity.objects.update_or_create(user=user, date=d, defaults={"water_ml": 1250, "steps": 8320})
    log_exercise(user, d, "walk", 45)
    log_exercise(user, d, "strength", 20)

    earned = 0
    for days_ago in range(1, GUEST_CHALLENGE_DAY):
        past = d - timedelta(days=days_ago)
        for quest in catalog.QUESTS[:3]:
            QuestClaim.objects.create(user=user, date=past, quest_id=quest["id"], coins=quest["reward"])
            earned += quest["reward"]
        DailySettlement.objects.create(user=user, date=past, unfinished=0, passed=True)
    CoinTransaction.objects.create(user=user, amount=earned, kind=CoinTransaction.Kind.QUEST, note="過去任務獎勵（展示資料）")
    CoinTransaction.objects.create(user=user, amount=GUEST_START_COINS - earned, kind=CoinTransaction.Kind.BONUS, note="展示用初始金幣")


def reset_guest(user: UserT) -> None:
    """清空訪客的所有紀錄並重新填入展示資料。"""
    with transaction.atomic():
        for model in (CustomPlan, MealEntry, DailyActivity, WorkoutEntry, QuestClaim, CoinTransaction, Redemption, RecoveryPlanChoice, ChatMessage, DailySettlement, CoachPlanSet, ScanRecord):
            model.objects.filter(user=user).delete()
        seed_guest(user)


def stale_guests(days: int = GUEST_RETENTION_DAYS) -> Any:
    """超過 days 天沒使用的訪客帳號（QuerySet）。"""
    cutoff = timezone.now() - timedelta(days=days)
    return get_user_model().objects.filter(profile__is_guest=True, last_login__lt=cutoff)


def purge_stale_guests(days: int = GUEST_RETENTION_DAYS) -> int:
    """刪除過期訪客與其所有紀錄，回傳刪除的帳號數。"""
    users = stale_guests(days)
    count = users.count()
    if count:
        users.delete()
    return count


# ---- 「熱量對賭」雙人挑戰 ------------------------------------------------------


def bet_day_ok(user: UserT, d: date) -> bool:
    """對賭的達標日：當天吃進的熱量在每日目標的 50%–100% 之間。"""
    s = nutrition_summary(user, d)
    return s["goal"] * catalog.BET_MIN_KCAL_RATIO <= s["kcal"] <= s["goal"]


def bet_progress(bet: CalorieBet, d: date) -> dict[str, Any]:
    """兩人每天是否達標（只算到 d 前一天；今天還沒結束）。"""
    rows = []
    if bet.start:
        for i in range(bet.days):
            day = bet.start + timedelta(days=i)
            done = day < d
            rows.append({
                "date": day, "done": done,
                "creator": bet_day_ok(bet.creator, day) if done else None,
                "opponent": bet_day_ok(bet.opponent, day) if done and bet.opponent else None,
            })
    return {
        "days": rows,
        "creator": sum(1 for r in rows if r["creator"]),
        "opponent": sum(1 for r in rows if r["opponent"]),
    }


def _bet_coin(user: UserT, amount: int, kind: str, note: str) -> None:
    CoinTransaction.objects.create(user=user, amount=amount, kind=kind, note=note)


def create_bet(user: UserT, stake: int, days: int) -> tuple[CalorieBet | None, str]:
    """建立邀請並先扣押注金幣。回傳 (對賭, 錯誤訊息)。"""
    if get_profile(user).is_guest:
        return None, "熱量對賭需要兩個會員帳號，請先註冊"
    if stake not in catalog.BET_STAKES or days not in catalog.BET_DAYS:
        return None, "請選擇押注金額與天數"
    with transaction.atomic():
        if coin_balance(user) < stake:
            return None, "金幣不足，再完成幾個任務吧！"
        for _ in range(10):
            code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
            if not CalorieBet.objects.filter(code=code).exists():
                break
        bet = CalorieBet.objects.create(code=code, creator=user, stake=stake, days=days)
        _bet_coin(user, -stake, CoinTransaction.Kind.BET, f"熱量對賭 {code} 押注")
    return bet, ""


def join_bet(user: UserT, code: str) -> tuple[CalorieBet | None, str]:
    """用邀請碼加入，扣押注金幣，明天開始比賽。"""
    if get_profile(user).is_guest:
        return None, "熱量對賭需要兩個會員帳號，請先註冊"
    with transaction.atomic():
        bet = CalorieBet.objects.select_for_update().filter(code=code.strip().upper()).first()
        if bet is None or bet.status != CalorieBet.Status.PENDING:
            return None, "找不到這個邀請碼，或對賭已經開始"
        if bet.creator_id == user.pk:
            return None, "不能加入自己發起的對賭，把邀請碼傳給朋友吧"
        if coin_balance(user) < bet.stake:
            return None, f"需要 {bet.stake} 金幣才能加入"
        bet.opponent = user
        bet.start = today() + timedelta(days=1)
        bet.status = CalorieBet.Status.ACTIVE
        bet.save(update_fields=["opponent", "start", "status"])
        _bet_coin(user, -bet.stake, CoinTransaction.Kind.BET, f"熱量對賭 {bet.code} 押注")
    return bet, ""


def cancel_bet(user: UserT, bet_id: int) -> bool:
    """發起人取消還沒人加入的邀請，退還金幣。"""
    with transaction.atomic():
        bet = CalorieBet.objects.select_for_update().filter(pk=bet_id, creator=user, status=CalorieBet.Status.PENDING).first()
        if bet is None:
            return False
        bet.status = CalorieBet.Status.CANCELLED
        bet.save(update_fields=["status"])
        _bet_coin(user, bet.stake, CoinTransaction.Kind.BET_REFUND, f"熱量對賭 {bet.code} 取消退還")
    return True


def resolve_bets(user: UserT, d: date) -> list[CalorieBet]:
    """結算 user 參與、已經結束的對賭；並取消過期沒人加入的邀請。回傳這次結算的對賭。"""
    resolved = []
    expired = CalorieBet.objects.filter(
        creator=user, status=CalorieBet.Status.PENDING,
        created_at__date__lt=d - timedelta(days=catalog.BET_PENDING_DAYS),
    ).values_list("pk", flat=True)
    for pk in expired:
        cancel_bet(user, pk)
    candidates = CalorieBet.objects.filter(Q(creator=user) | Q(opponent=user), status=CalorieBet.Status.ACTIVE)
    for pk in [b.pk for b in candidates if b.end and b.end < d]:
        with transaction.atomic():
            bet = CalorieBet.objects.select_for_update().filter(pk=pk, status=CalorieBet.Status.ACTIVE).first()
            if bet is None:
                continue  # 對手剛好同時結算
            progress = bet_progress(bet, d)
            bet.creator_score, bet.opponent_score = progress["creator"], progress["opponent"]
            pot = bet.stake * 2
            if bet.creator_score == bet.opponent_score:
                for u in (bet.creator, bet.opponent):
                    _bet_coin(u, bet.stake, CoinTransaction.Kind.BET_REFUND, f"熱量對賭 {bet.code} 平手退還")
            else:
                bet.winner = bet.creator if bet.creator_score > bet.opponent_score else bet.opponent
                _bet_coin(bet.winner, pot, CoinTransaction.Kind.BET_WIN, f"熱量對賭 {bet.code} 獲勝")
            bet.status = CalorieBet.Status.FINISHED
            bet.save(update_fields=["creator_score", "opponent_score", "winner", "status"])
            resolved.append(bet)
    return resolved


def user_bets(user: UserT) -> list[CalorieBet]:
    return list(
        CalorieBet.objects.filter(Q(creator=user) | Q(opponent=user))
        .select_related("creator__profile", "opponent__profile", "winner")[:10]
    )
