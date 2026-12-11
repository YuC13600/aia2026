"""比較模型的食物辨識估計與 Nutrition5k 實測值。

用法：
    uv run python eval/analyze.py results/haiku-5-5-predictions.json
（路徑相對於 eval/ 資料夾；輸出寫到 results/<預測檔名>-analysis.json）

評分方式：
- 份量：整盤總熱量、重量、蛋白質、碳水、脂肪的絕對誤差百分比（APE），
  回報平均（MAPE）、中位數、±20% / ±30% 內比例與平均偏差（正值為高估）。
- 種類：實測 >= 10 g 的食材為「主要食材」。
  召回率 = 被認出的主要食材比例；精確率 = 模型列出的 >= 10 g 項目中，對得上任一實測食材的比例。
  名稱比對只看英文字詞是否有交集（去除烹調方式等修飾詞、簡單去複數），屬於嚴格的自動比對，
  同義詞（例如 tangerine / orange）不算對，需要人工複核。
"""

from __future__ import annotations

import argparse
import json
import re
import statistics as st
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
MIN_GRAMS = 10.0
STOP_WORDS = {
    "mixed", "fresh", "cooked", "raw", "grilled", "roasted", "baked", "steamed", "fried", "sliced",
    "diced", "chopped", "plain", "with", "and", "of", "the", "a", "style", "pieces", "piece", "salad",
}
# (預測檔欄位, 標準答案欄位)
FIELDS: list[tuple[str, str]] = [("kcal", "kcal"), ("grams", "mass"), ("protein", "protein"), ("carbs", "carbs"), ("fat", "fat")]


def tokens(name: str) -> set[str]:
    """把食材名稱轉成比對用的字集合：小寫、去標點與修飾詞、簡單去複數。"""
    out: set[str] = set()
    for w in re.findall(r"[a-z]+", name.lower()):
        if w in STOP_WORDS or len(w) < 3:
            continue
        if w.endswith("ies"):
            w = w[:-3] + "y"
        elif w.endswith("oes"):
            w = w[:-2]
        elif w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.add(w)
    return out


def matches(a: str, b: str) -> bool:
    """兩個食材名稱是否有共同的關鍵字。"""
    return bool(tokens(a) & tokens(b))


def score_dish(gt: dict[str, Any], pred: dict[str, Any]) -> dict[str, Any]:
    """計算單盤的份量誤差與食材召回率／精確率。"""
    items: list[dict[str, Any]] = pred["items"]
    given_total = pred.get("total") or {}
    total = {k: float(given_total.get(k) or sum(float(i.get(k, 0)) for i in items)) for k, _ in FIELDS}

    major = [g for g in gt["ingredients"] if g["grams"] >= MIN_GRAMS]
    pred_major = [i for i in items if float(i.get("grams", 0)) >= MIN_GRAMS]
    # 網站實際的辨識只輸出中文菜名；沒有英文名稱時無法自動比對食材，只評份量
    has_en = all(i.get("name_en") for i in items)
    found = [g for g in major if any(matches(g["name"], i["name_en"]) for i in items)] if has_en else []
    correct = [i for i in pred_major if any(matches(g["name"], i["name_en"]) for g in gt["ingredients"])] if has_en else []

    return {
        "photo": gt["photo"],
        "dish_id": gt["dish_id"],
        "gt": {k2: gt[k2] for _, k2 in FIELDS},
        "pred": total,
        "ape": {k: abs(total[k] - gt[k2]) / gt[k2] for k, k2 in FIELDS if gt[k2] > 0},
        "signed": {k: (total[k] - gt[k2]) / gt[k2] for k, k2 in FIELDS if gt[k2] > 0},
        "gt_major": [f'{g["name"]} {g["grams"]:.0f}g' for g in major],
        "gt_minor": [g["name"] for g in gt["ingredients"] if g["grams"] < MIN_GRAMS],
        "pred_items": [f'{i.get("name_en") or i.get("name_zh")} {float(i["grams"]):.0f}g' for i in items],
        "missed": [g["name"] for g in major if g not in found] if has_en else None,
        "extra": [i["name_en"] for i in pred_major if i not in correct] if has_en else None,
        "recall": len(found) / len(major) if major and has_en else None,
        "mass_recall": sum(g["grams"] for g in found) / sum(g["grams"] for g in major) if major and has_en else None,
        "precision": len(correct) / len(pred_major) if pred_major and has_en else None,
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """彙總所有餐點的誤差與辨識指標。"""
    totals: dict[str, dict[str, float]] = {}
    for k, _ in FIELDS:
        apes = [r["ape"][k] for r in rows if k in r["ape"]]
        signed = [r["signed"][k] for r in rows if k in r["signed"]]
        totals[k] = {
            "MAPE": st.mean(apes),
            "median_APE": st.median(apes),
            "within_20pct": sum(a <= 0.2 for a in apes) / len(apes),
            "within_30pct": sum(a <= 0.3 for a in apes) / len(apes),
            "mean_signed": st.mean(signed),
            "over_count": sum(s > 0 for s in signed),
        }
    totals["kcal"]["MAE"] = st.mean(abs(r["pred"]["kcal"] - r["gt"]["kcal"]) for r in rows)

    def avg(key: str) -> float | None:
        values = [r[key] for r in rows if r[key] is not None]
        return st.mean(values) if values else None

    return {
        "n": len(rows),
        "totals": totals,
        "ingredients": {"recall": avg("recall"), "mass_weighted_recall": avg("mass_recall"), "precision": avg("precision")},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("predictions", type=Path, help="模型預測 JSON（相對於 eval/）")
    parser.add_argument("--ground-truth", type=Path, default=Path("data/ground_truth.json"))
    args = parser.parse_args()

    pred_path = args.predictions if args.predictions.is_absolute() else EVAL_DIR / args.predictions
    gt_path = args.ground_truth if args.ground_truth.is_absolute() else EVAL_DIR / args.ground_truth
    gt_rows: list[dict[str, Any]] = json.loads(gt_path.read_text())
    pred_doc: dict[str, Any] = json.loads(pred_path.read_text())
    preds = {p["photo"]: p for p in pred_doc["predictions"]}

    missing = [g["photo"] for g in gt_rows if g["photo"] not in preds]
    rows = [score_dish(g, preds[g["photo"]]) for g in gt_rows if g["photo"] in preds]
    summary = {"model_id": pred_doc.get("model_id"), "missing": missing, **summarize(rows)}

    out_path = pred_path.with_name(pred_path.stem.removesuffix("-predictions") + "-analysis.json")
    out_path.write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=1))

    print(json.dumps(summary, indent=1, ensure_ascii=False))
    for r in rows:
        prec = "-" if r["precision"] is None else f'{r["precision"]:.2f}'
        recall = "-" if r["recall"] is None else f'{r["recall"]:.2f}'
        print(f'\n== {r["photo"]}  kcal {r["pred"]["kcal"]:.0f} vs {r["gt"]["kcal"]:.0f}'
              f'  mass {r["pred"]["grams"]:.0f} vs {r["gt"]["mass"]:.0f}g  recall {recall} prec {prec}')
        print("  GT major :", "; ".join(r["gt_major"]))
        print("  GT minor :", ", ".join(r["gt_minor"]))
        print("  predicted:", "; ".join(r["pred_items"]))
        print("  missed   :", r["missed"], " extra:", r["extra"])
    print(f"\n結果已寫入 {out_path}")


if __name__ == "__main__":
    main()
