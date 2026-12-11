# 食物辨識準確率評估

用 [Nutrition5k](https://github.com/google-research-datasets/Nutrition5k)（Google Research，CC BY 4.0）的
20 盤餐點照片，測試模型辨識「食物種類」與估計「份量／熱量」的準確度。
每盤都有實際秤重的食材重量與營養素，作為標準答案。

## 檔案

| 路徑 | 內容 |
|---|---|
| `fetch_data.py` | 下載並固定抽樣 20 盤照片，產生 `data/ground_truth.json` |
| `analyze.py` | 比較模型預測與標準答案，輸出誤差與辨識指標 |
| `test_analyze.py` | 評分邏輯的單元測試 |
| `prompt.md` | 給模型的盲測提示詞 |
| `data/ground_truth.json` | 20 盤的實測總量與食材清單（`photo01`～`photo20`） |
| `data/images/` | 照片（約 8 MB，未納入版控，用 `fetch_data.py` 下載） |
| `results/haiku-5-5-predictions.json` | Haiku 5.5 的原始預測 |
| `results/haiku-5-5-analysis.json` | Haiku 5.5 逐盤與彙總的評分結果 |
| `results/opus-5-5-predictions.json` | Opus 5.5 的原始預測 |
| `results/opus-5-5-analysis.json` | Opus 5.5 逐盤與彙總的評分結果 |

## 重現

```zsh
uv run python eval/fetch_data.py                                    # 下載照片
uv run python eval/analyze.py results/haiku-5-5-predictions.json    # 評分
uv run python -m unittest discover eval                             # 測試
```

測試其他模型：用 `prompt.md` 的提示詞產生同格式的 JSON，放到 `results/<模型>-predictions.json` 後執行 `analyze.py`。

## 結果摘要（2026-12-04，n = 20，同一組照片與提示詞）

### 份量與營養素（整盤總量）

| 項目 | 平均誤差 Haiku → Opus | 誤差中位數 | 誤差在 ±20% 內 | 平均偏差 |
|---|---|---|---|---|
| 熱量 | 45% → **30%** | 35% → 23% | 25% → 40% | +24% → +12% |
| 重量 | 59% → **25%** | 51% → 26% | 25% → 40% | +44% → +19% |
| 蛋白質 | 52% → **29%** | 44% → 20% | 30% → 50% | +29% → +15% |
| 碳水 | 83% → **48%** | 51% → 36% | 20% → 20% | +66% → +33% |
| 脂肪 | 44% → 47% | 32% → 38% | 25% → 20% | +5% → +6% |

熱量平均絕對誤差：Haiku 161 kcal，Opus 102 kcal。逐盤比較，熱量估計有 16/20 盤、重量估計有 18/20 盤 Opus 較準。

### 食材辨識（實測 >= 10 g 的主要食材）

| 指標 | Haiku 5.5 | Opus 5.5 |
|---|---|---|
| 召回率（自動比對） | 59% | 68% |
| 召回率（依重量加權） | 73% | 81% |
| 精確率 | 66% | 77% |
| 召回率（人工複核） | 約 73% | 約 78% |

自動比對不認同義詞。人工複核時，兩個模型採用同一套寬鬆標準，把 tangerine/orange、strawberries/berries、
fish fillet/salmon、cured pork/bacon、greens/lettuce、chia pudding/yogurt+milk、potato/yam 等算作正確。

### 兩個模型都犯的錯

- photo13：杏仁 119 g 都大幅低估（Opus 估 634 kcal、Haiku 487 kcal，實際 1,051 kcal）。高熱量密度的小份食物很難從照片判斷份量。
- photo18：份量偏少的拼盤都高估約兩倍。
- photo09、photo10：肉類種類（火雞培根、豬肉、魚）都認錯，photo10 的哈密瓜也都沒認出來。
- 拌在裡面的食材（扁豆、美乃滋、橄欖油）兩者幾乎都漏掉。

## 限制

- 只有 20 盤，數字的不確定性很大，只能看出大方向。
- 照片是美國自助餐廳的餐點，不代表台灣食物的表現。
- 兩次測試都透過 Claude Code 的子代理執行，系統提示詞與看圖方式和正式串 API 不同，結果僅供參考。
- 人工複核的召回率是主觀判斷。

## 網站辨識程式的 effort 比較（2026-12-10）

用網站實際的辨識程式（`core/recognizer.py`：繁中提示詞、結構化輸出、圖片縮到長邊 1024 px）
直接呼叫 API 跑同樣 20 張照片，比較 `effort: low` 與 `medium`。執行方式：

```zsh
uv run python eval/run_recognizer.py --effort low      # 會實際呼叫 API，20 張約 0.2 美元
uv run python eval/analyze.py results/recognizer-effort-low-predictions.json
```

| 指標 | low | medium |
|---|---|---|
| 熱量 MAPE／中位數 | 34%／22% | 33%／19% |
| 熱量在 ±20% 內 | 9/20 | 11/20 |
| 熱量平均偏差 | +19% | +18% |
| 重量 MAPE／平均偏差 | 34%／+28% | 33%／+26% |
| 蛋白質／碳水／脂肪 MAPE | 52%／48%／55% | 50%／49%／55% |
| 平均回應時間 | 3.5 秒 | 3.8 秒 |
| 平均輸出 tokens | 244 | 284 |
| 每張費用 | 約 0.0092 美元 | 約 0.0100 美元 |

- 兩種設定的準確度幾乎相同，列出的菜色也幾乎一樣（逐盤清單見 `results/recognizer-effort-*-analysis.json`）；
  medium 在 ±20% 內多 2 盤，但 20 盤的樣本差距在誤差範圍內。
- low 只省約 8% 費用、0.3 秒，**網站維持 medium**。
- 菜名只有中文，`analyze.py` 不會自動比對食材種類（召回率／精確率顯示為空）。
- 與前面子代理版本的 Opus 結果相比，網站版本的重量與蛋白質高估較多（重量偏差 +26% vs +19%、蛋白質 +33% vs +15%），
  可能與提示詞要求「依台灣份量估計」有關，但 20 盤的樣本不足以確定。

### 拿掉「使用者多在台灣」的比較（2026-12-10）

把 `SYSTEM_PROMPT` 開頭的「使用者多在台灣」刪除（菜名用台灣說法的要求保留），其他設定不變（medium）：

| 指標 | 原提示詞 | 拿掉台灣 |
|---|---|---|
| 熱量 MAPE／中位數 | 33%／19% | 34%／18% |
| 熱量在 ±20% 內 | 11/20 | 11/20 |
| 熱量平均偏差 | +18% | +21% |
| 重量 MAPE／平均偏差 | 33%／+26% | 35%／+29% |
| 蛋白質平均偏差 | +33% | +38% |

- 沒有改善，逐盤比較新版較準 8 盤、較差 9 盤，差異在隨機波動範圍內：這句話不是高估的原因。
- 子代理版本高估較少，較可能的原因是它的提示詞寫明「每張都是自助餐廳的一個餐盤或碗（俯拍）」，
  等於提供了容器大小的參考；同時 20 張照片在同一個對話中判斷，可以互相校正。
  這兩點都是評估資料特有的條件，網站使用者的照片沒有，所以**網站版本的數字才是實際使用時的參考值**。
- 比較後已改回原提示詞（保留「使用者多在台灣」）：在這組美式餐點上拿掉沒有好處，保留則可能有助於辨識台灣菜色。
