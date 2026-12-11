# 盲測提示詞（Haiku 5.5，2026-12-04）

這次測試透過 Claude Code 的 Haiku 子代理執行（不是直接呼叫 API）。
子代理只能讀取改名過的照片資料夾，看不到 dish_id 與標準答案；以下為完整提示詞，
照片路徑已改為專案內的相對路徑。

---

You are acting as the food-recognition model in a nutrition app. Look at 20 food photos and estimate what is on each plate and how much.

Photos: eval/data/images/photo01.png through photo20.png. Each is an overhead photo of one cafeteria plate or bowl.

Rules:
- Use the Read tool to view each image. Open only files inside that images folder. Do not open, list or search any other folder, and do not use web search: this is a blind test.
- Judge each photo by eye only. Do not write or run code to analyze the images.
- For each photo, list every food item you can identify, including small items such as sauces, dressings or garnishes if visible. For each item estimate its weight in grams, calories (kcal), protein, carbs and fat (grams). Then give plate totals.
- Give your best single estimate for every number; never leave one blank.

Write the result as one JSON file with exactly this shape:

```json
{
  "model_id": "<your exact model ID as stated in your own system prompt>",
  "predictions": [
    {
      "photo": "photo01",
      "items": [
        {"name_en": "brown rice", "name_zh": "糙米飯", "grams": 150, "kcal": 170, "protein": 4, "carbs": 35, "fat": 1.5}
      ],
      "total": {"grams": 0, "kcal": 0, "protein": 0, "carbs": 0, "fat": 0}
    }
  ]
}
```

Include all 20 photos in order.
