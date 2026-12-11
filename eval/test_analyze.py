"""評分腳本的單元測試。執行：uv run python -m unittest discover eval"""

from __future__ import annotations

import unittest

from analyze import matches, score_dish, summarize, tokens
from fetch_data import candidate_ids, parse_metadata

GT = {
    "photo": "photo01", "dish_id": "dish_1", "kcal": 400.0, "mass": 200.0, "protein": 20.0, "carbs": 40.0, "fat": 10.0,
    "ingredients": [
        {"name": "brown rice", "grams": 120.0, "kcal": 130.0},
        {"name": "chicken breast", "grams": 70.0, "kcal": 115.0},
        {"name": "olive oil", "grams": 5.0, "kcal": 44.0},
    ],
}


class MatchingTests(unittest.TestCase):
    def test_tokens_strip_modifiers_and_plurals(self) -> None:
        self.assertEqual(tokens("Roasted Cherry Tomatoes"), {"cherry", "tomato"})
        self.assertEqual(tokens("mixed berries"), {"berry"})

    def test_matches_shared_keyword(self) -> None:
        self.assertTrue(matches("brown rice", "fried rice with egg"))
        self.assertFalse(matches("orange", "tangerine"))  # 同義詞需人工複核


class ScoringTests(unittest.TestCase):
    def test_score_dish(self) -> None:
        pred = {"items": [
            {"name_en": "white rice", "grams": 150, "kcal": 200, "protein": 4, "carbs": 44, "fat": 0},
            {"name_en": "tofu", "grams": 100, "kcal": 300, "protein": 16, "carbs": 6, "fat": 10},
        ], "total": {"grams": 250, "kcal": 500, "protein": 20, "carbs": 50, "fat": 10}}
        row = score_dish(GT, pred)
        self.assertAlmostEqual(row["ape"]["kcal"], 0.25)
        self.assertAlmostEqual(row["signed"]["grams"], 0.25)
        self.assertEqual(row["recall"], 0.5)            # 米飯認出、雞胸漏掉；橄欖油 < 10 g 不計
        self.assertEqual(row["missed"], ["chicken breast"])
        self.assertEqual(row["precision"], 0.5)         # tofu 對不上
        self.assertAlmostEqual(row["mass_recall"], 120 / 190)

    def test_total_falls_back_to_item_sum(self) -> None:
        pred = {"items": [{"name_en": "rice", "grams": 100, "kcal": 130, "protein": 2, "carbs": 28, "fat": 0}]}
        self.assertEqual(score_dish(GT, pred)["pred"]["kcal"], 130)

    def test_summarize(self) -> None:
        pred = {"items": [{"name_en": "rice", "grams": 200, "kcal": 400, "protein": 20, "carbs": 40, "fat": 10}]}
        s = summarize([score_dish(GT, pred)])
        self.assertEqual(s["totals"]["kcal"]["MAPE"], 0)
        self.assertEqual(s["totals"]["kcal"]["within_20pct"], 1)


class FetchTests(unittest.TestCase):
    CSV = (
        "dish_a,300,150,10,30,20,ingr_1,rice,100,130,0.3,28,2.7,ingr_2,egg,50,70,5,0.5,6\n"
        "dish_b,50,40,1,5,2,ingr_1,lettuce,40,6,0.1,1,0.5\n"
    )

    def test_parse_metadata(self) -> None:
        dishes = parse_metadata(self.CSV)
        self.assertEqual(dishes["dish_a"]["kcal"], 300)
        self.assertEqual([i["name"] for i in dishes["dish_a"]["ingredients"]], ["rice", "egg"])

    def test_candidate_ids_filters_small_dishes(self) -> None:
        self.assertEqual(candidate_ids(parse_metadata(self.CSV), {"dish_a", "dish_b"}), ["dish_a"])


if __name__ == "__main__":
    unittest.main()
