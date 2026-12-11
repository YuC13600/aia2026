"""用網站實際的辨識程式（core.recognizer）跑 eval 照片，輸出 analyze.py 可讀的預測檔。

會實際呼叫 Claude API 並產生費用（20 張約 0.2–0.3 美元）。
用法：
    uv run python eval/run_recognizer.py --effort low
    uv run python eval/analyze.py results/recognizer-effort-low-predictions.json

預測檔額外記錄每張照片的回應時間與 token 用量。菜名只有中文，因此 analyze.py 不會自動比對食材種類。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR.parent))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from core import llm, recognizer  # noqa: E402

PRICE_IN, PRICE_OUT = 4 / 1e6, 20 / 1e6  # Opus 5.5，美元／token


class Recorder:
    """包住真正的 Messages API，記錄回應時間與 token 用量。"""

    def __init__(self) -> None:
        self.api = llm.default_messages_api()
        self.stats: dict[str, Any] = {}

    def create(self, **kwargs: Any) -> Any:
        start = time.perf_counter()
        response = self.api.create(**kwargs)
        self.stats = {
            "secs": round(time.perf_counter() - start, 2),
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
            "model": getattr(response, "model", ""),
        }
        return response


def run_one(photo: str, effort: str) -> dict[str, Any]:
    recorder = Recorder()
    data = (EVAL_DIR / "data/images" / f"{photo}.png").read_bytes()
    try:
        items = recognizer.recognize(data, messages_api=recorder, effort=effort)
        error = None
    except recognizer.RecognitionError as e:
        items, error = [], str(e)
    return {
        "photo": photo,
        "items": [{"name_zh": i["name"], **{k: i[k] for k in ("grams", "kcal", "protein", "carbs", "fat")}} for i in items],
        "error": error,
        "usage": recorder.stats,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--effort", choices=["low", "medium", "high"], required=True)
    parser.add_argument("--workers", type=int, default=4, help="同時送出的請求數")
    parser.add_argument("--label", default="", help="輸出檔名的標籤，例如 prompt-v2（比較提示詞版本時使用）")
    args = parser.parse_args()

    photos = [g["photo"] for g in json.loads((EVAL_DIR / "data/ground_truth.json").read_text())]
    with ThreadPoolExecutor(args.workers) as pool:
        preds = list(pool.map(lambda p: run_one(p, args.effort), photos))

    usages = [p["usage"] for p in preds if p["usage"]]
    cost = sum(u["input_tokens"] * PRICE_IN + u["output_tokens"] * PRICE_OUT for u in usages)
    doc = {
        "model_id": f"{recognizer.MODEL} (effort={args.effort}, core.recognizer)",
        "effort": args.effort,
        "label": args.label,
        "system_prompt": recognizer.SYSTEM_PROMPT,
        "summary_usage": {
            "calls": len(usages),
            "errors": [p["photo"] for p in preds if p["error"]],
            "mean_secs": round(sum(u["secs"] for u in usages) / len(usages), 2) if usages else None,
            "mean_input_tokens": round(sum(u["input_tokens"] for u in usages) / len(usages)) if usages else None,
            "mean_output_tokens": round(sum(u["output_tokens"] for u in usages) / len(usages)) if usages else None,
            "total_cost_usd": round(cost, 4),
        },
        "predictions": preds,
    }
    label = f"-{args.label}" if args.label else ""
    out = EVAL_DIR / "results" / f"recognizer{label}-effort-{args.effort}-predictions.json"
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
    print(json.dumps(doc["summary_usage"], ensure_ascii=False, indent=1))
    print(f"已寫入 {out}")


if __name__ == "__main__":
    main()
