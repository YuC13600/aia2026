"""下載 Nutrition5k 的 20 盤測試照片，並產生標準答案檔。

抽樣方式（固定，可重現）：
1. 只取官方 RGB 測試集（rgb_test_ids.txt）裡、熱量 >= 80 kcal 且重量 >= 50 g 的餐點。
2. 依 dish_id 排序後以 random.Random(2026) 洗牌。
3. 依序下載俯拍照片，跳過沒有照片的餐點，取前 20 盤。
4. 照片改名為 photo01.png ~ photo20.png 放在 data/images/，盲測時模型看不到 dish_id。

用法：uv run python eval/fetch_data.py
資料集授權：Nutrition5k（Google Research），CC BY 4.0。
"""

from __future__ import annotations

import csv
import io
import json
import random
import urllib.error
import urllib.request
from pathlib import Path
from typing import TypedDict

BASE_URL = "https://storage.googleapis.com/nutrition5k_dataset/nutrition5k_dataset"
METADATA_URL = f"{BASE_URL}/metadata/dish_metadata_cafe1.csv"
TEST_IDS_URL = f"{BASE_URL}/dish_ids/splits/rgb_test_ids.txt"
IMAGE_URL = BASE_URL + "/imagery/realsense_overhead/{dish_id}/rgb.png"

SEED = 2026
SAMPLE_SIZE = 20
MIN_KCAL = 80.0
MIN_MASS = 50.0
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

EVAL_DIR = Path(__file__).resolve().parent
DATA_DIR = EVAL_DIR / "data"
IMAGE_DIR = DATA_DIR / "images"


class Ingredient(TypedDict):
    name: str
    grams: float
    kcal: float


class Dish(TypedDict):
    dish_id: str
    kcal: float
    mass: float
    fat: float
    carbs: float
    protein: float
    ingredients: list[Ingredient]


def _get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as resp:
        return resp.read()


def parse_metadata(text: str) -> dict[str, Dish]:
    """解析 dish_metadata CSV：前 6 欄為整盤總量，之後每 7 欄一項食材。"""
    dishes: dict[str, Dish] = {}
    for row in csv.reader(io.StringIO(text)):
        kcal, mass, fat, carbs, protein = map(float, row[1:6])
        rest = row[6:]
        ingredients: list[Ingredient] = [
            {"name": rest[i + 1], "grams": float(rest[i + 2]), "kcal": float(rest[i + 3])}
            for i in range(0, len(rest) - 6, 7)
        ]
        dishes[row[0]] = {
            "dish_id": row[0], "kcal": kcal, "mass": mass, "fat": fat,
            "carbs": carbs, "protein": protein, "ingredients": ingredients,
        }
    return dishes


def candidate_ids(dishes: dict[str, Dish], test_ids: set[str]) -> list[str]:
    """依固定條件與亂數種子排出候選順序。"""
    pool = sorted(
        did for did, d in dishes.items()
        if did in test_ids and d["kcal"] >= MIN_KCAL and d["mass"] >= MIN_MASS
    )
    random.Random(SEED).shuffle(pool)
    return pool


def main() -> None:
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    print("下載 metadata …")
    dishes = parse_metadata(_get(METADATA_URL).decode())
    test_ids = {line.strip() for line in _get(TEST_IDS_URL).decode().splitlines() if line.strip()}

    selected: list[dict[str, object]] = []
    for dish_id in candidate_ids(dishes, test_ids):
        if len(selected) >= SAMPLE_SIZE:
            break
        try:
            png = _get(IMAGE_URL.format(dish_id=dish_id))
        except urllib.error.HTTPError as e:
            print(f"  跳過 {dish_id}（HTTP {e.code}）")
            continue
        if not png.startswith(PNG_MAGIC):
            print(f"  跳過 {dish_id}（不是 PNG）")
            continue
        photo = f"photo{len(selected) + 1:02d}"
        (IMAGE_DIR / f"{photo}.png").write_bytes(png)
        selected.append({"photo": photo, **dishes[dish_id]})
        print(f"  {photo} ← {dish_id}")

    out = DATA_DIR / "ground_truth.json"
    out.write_text(json.dumps(selected, ensure_ascii=False, indent=1))
    print(f"完成：{len(selected)} 張照片 → {IMAGE_DIR}，標準答案 → {out}")


if __name__ == "__main__":
    main()
