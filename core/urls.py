from django.urls import path

from . import views

app_name = "core"

urlpatterns = [
    path("", views.home, name="home"),
    path("meals/", views.meals, name="meals"),
    path("meals/<int:meal_id>/delete/", views.delete_meal, name="delete_meal"),
    path("meals/<int:meal_id>/swap/", views.swap_meal, name="swap_meal"),
    path("meals/<int:meal_id>/portion/", views.meal_portion, name="meal_portion"),
    path("meals/<int:meal_id>/eat/", views.meal_eat, name="meal_eat"),
    path("meals/<int:meal_id>/swap/ai/", views.meal_swap_ai, name="meal_swap_ai"),
    path("meals/<int:meal_id>/swap/ai/apply/", views.meal_swap_apply, name="meal_swap_apply"),
    path("meals/add/", views.meal_add, name="meal_add"),
    path("meals/estimate/", views.meal_estimate, name="meal_estimate"),
    path("scan/", views.scan, name="scan"),
    path("scan/analyze/", views.scan_analyze, name="scan_analyze"),
    path("scan/add/", views.scan_add, name="scan_add"),
    path("scan/menu/", views.menu_analyze, name="menu_analyze"),
    path("quests/", views.quests, name="quests"),
    path("quests/<str:quest_id>/claim/", views.claim, name="claim"),
    path("shop/<str:item_id>/redeem/", views.shop_redeem, name="redeem"),
    path("rewards/", views.rewards, name="rewards"),
    path("cycle/", views.cycle, name="cycle"),
    path("bets/", views.bets, name="bets"),
    path("coach/", views.coach, name="coach"),
    path("coach/ask/", views.coach_ask, name="coach_ask"),
    path("coach/plan/", views.coach_plan, name="coach_plan"),
    path("coach/plans/", views.coach_plans, name="coach_plans"),
    path("activity/water/", views.add_water, name="add_water"),
    path("workout/", views.workout, name="workout"),
]
