# DAKA

「人工智慧及其應用」第七組期末專案。以 **Django 網站**實作（非原生 App），介面以手機操作為優先設計。

支援帳號密碼註冊登入，所有紀錄依使用者與日期存在資料庫（開發用 SQLite）。食物拍照辨識與 AI 營養師都已串接 Claude Opus 5.5 API。

## 帳號與訪客模式

- **訪客**：未登入時先到歡迎頁（`/accounts/welcome/`），按「以訪客試用」才建立訪客帳號並填入展示資料（挑戰第 12 天、已超標、連勝加成中），避免爬蟲連線就產生帳號。訪客綁在瀏覽器 cookie，清掉就找不回來；可在「我的」頁面重設展示資料。
- **正式帳號**：`/accounts/signup/` 註冊，之後先填個人資料（性別、出生年、身高、體重、目標體重、活動量），系統算出每日目標後才進入首頁。註冊會建立全新帳號，不沿用訪客的展示資料。
- **每日目標**：Mifflin-St Jeor 公式算基礎代謝 × 活動係數，減重 −500 kcal、增重 +300 kcal，下限男 1500／女 1200 kcal；蛋白質 1.6 g/kg、脂肪 25% 熱量、其餘為碳水；飲水 35 ml/kg。可在進階設定自訂熱量目標。
- **忘記密碼**：登入頁的「忘記密碼？」→ 輸入帳號，系統產生 6 位數驗證碼送到開發者的 Discord 頻道；開發者確認是本人後告知驗證碼，使用者輸入驗證碼並自行設定新密碼（開發者看不到密碼）。驗證碼 30 分鐘有效、最多錯 5 次；每個帳號每小時最多申請 3 次、每個 IP 10 次。
  - Webhook 網址放在專案根目錄的 `discord_webhook.url`（已列入 `.gitignore`，建議 `chmod 600`），或環境變數 `DISCORD_WEBHOOK_URL`。不要寫進程式碼。
  - 也可以由管理員到 `/admin/` 直接替使用者設定新密碼。
- **每日結算**：每天第一次開網站時結算前幾天。一天有 2 個以上任務沒領取就扣 50 金幣（扣到 0 為止）；有「放縱餐補救券」時自動抵用一張、不扣金幣。連續 3 天達標後任務獎勵 2 倍。
- **歷史紀錄**：飲食頁點上方日期可查看過去 60 天的紀錄。
- **清除過期訪客**：每次有人按「以訪客試用」時會自動刪除 7 天未使用的訪客；也可以手動執行 `uv run manage.py purge_guests --days 7`（`--dry-run` 只顯示數量）。
- **刪除帳號**：「我的」頁面可刪除帳號與所有紀錄（會員需輸入密碼）。
- **登入保護**：同一帳號＋IP 連續輸錯 5 次密碼，鎖定 15 分鐘（django-axes）。
- **註冊**需勾選同意 `/legal/` 的隱私權政策與使用條款（含 AI 免責聲明）。
- **管理後台**：`uv run manage.py createsuperuser` 後到 `/admin/`。

## 技術

- Django（以 [uv](https://docs.astral.sh/uv/) 管理環境與套件）
- Django 模板 + Tailwind CSS（預先建置成 `core/static/core/app.css`）+ HTMX（放在 `core/static/core/vendor/`），不依賴外部 CDN
- WhiteNoise 提供靜態檔、django-axes 限制登入嘗試

## 執行

```zsh
uv sync
uv run manage.py migrate        # 建立 / 更新 SQLite 資料表（拉新程式碼後也要跑）
uv run manage.py runserver 0.0.0.0:8000
```

- 電腦：開啟 <http://127.0.0.1:8000>，建議用瀏覽器開發者工具切換成手機尺寸
- 手機：與電腦連同一個 Wi-Fi，開啟 `http://<電腦的區網 IP>:8000`
  （Linux 可用 `hostname -I` 查詢；「拍照」按鈕會直接開啟手機相機）
- 頁首右上角的 ↻ 可重設展示資料

### 修改樣式後重新建置 CSS

模板改了 class，或改了 `assets/app.css` 之後要重新建置（第一次會下載 Tailwind CLI）：

```zsh
TAILWINDCSS_VERSION=v4.1.11 uv run tailwindcss -i assets/app.css -o core/static/core/app.css --minify
```

PowerShell：`$env:TAILWINDCSS_VERSION="v4.1.11"; uv run tailwindcss -i assets/app.css -o core/static/core/app.css --minify`。產生的 `app.css` 要一起 commit。

## 部署（本機 + Cloudflare Tunnel）

網站跑在這台電腦上，gunicorn 只聽 `127.0.0.1:8000`，由 Cloudflare Tunnel 對外提供 HTTPS，不需要開放任何連接埠。

**第一次**（需要一個託管在 Cloudflare 的網域）：

```zsh
cloudflared tunnel login                 # 瀏覽器授權，選擇網域
deploy/init.sh fitness.example.com       # 建立 tunnel、DNS、產生 .env.production（含 SECRET_KEY）
```

**每次上線**：

```zsh
deploy/start.sh      # 備份資料庫 → migrate → collectstatic → gunicorn + tunnel；Ctrl-C 停止
```

- 紀錄：`logs/access.log`、`logs/web.log`、`logs/tunnel.log`
- 備份：每次啟動自動備份到 `backups/`（保留 14 份），也可以手動 `uv run manage.py backup_db`
- `.env.production`、`backups/`、`logs/` 都已加入 `.gitignore`；備份內含個資，權限為 600
- 關掉終端機或電腦，網站就會下線


## 正式環境變數

`deploy/init.sh` 會自動產生以下設定；部署到其他主機時需自行設定。

| 環境變數 | 說明 |
|---|---|
| `DJANGO_DEBUG=0` | **必設**，關閉除錯模式 |
| `DJANGO_SECRET_KEY` | **必設**，沒設定會拒絕啟動。產生：`uv run python -c "import secrets; print(secrets.token_urlsafe(50))"` |
| `DJANGO_ALLOWED_HOSTS` | 網域，逗號分隔 |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | 完整網址，例如 `https://fitness.example.com` |
| `DJANGO_BEHIND_PROXY=1` | Cloudflare Tunnel、nginx 等負責 HTTPS 時設定 |
| `DJANGO_TRUST_CF_IP=1` | 經由 Cloudflare 連入時，用 `CF-Connecting-IP` 當使用者 IP（登入鎖定、重設密碼次數限制需要）。只能在網站只聽 127.0.0.1 時開啟 |
| `ANTHROPIC_API_KEY`、`DISCORD_WEBHOOK_URL` | 部署在本機時沿用 `api.key`、`discord_webhook.url` 檔案即可；部署到其他主機時改用環境變數 |

部署前執行 `uv run manage.py collectstatic --noinput` 與 `uv run manage.py migrate`，並用 `DJANGO_DEBUG=0 ... uv run manage.py check --deploy` 檢查（剩下的 HSTS 子網域／preload 兩個警告依網域決定）。正式環境的 500 錯誤摘要會送到 Discord webhook（同一種錯誤 10 分鐘內只送一次）。

## AI 設定（食物辨識、AI 營養師）

拍照辨識（`core/recognizer.py`）與 AI 營養師（`core/coach_ai.py`）都呼叫 Claude Opus 5.5，共用 `core/llm.py`，需要 Anthropic API 憑證，用量計費在你的
[Claude Console](https://platform.claude.com) 帳號（與 claude.ai 訂閱分開計費）。擇一設定：

- **API 金鑰**：在 <https://platform.claude.com/settings/keys> 建立金鑰，啟動伺服器前設定環境變數
  - zsh：`export ANTHROPIC_API_KEY=...`
  - PowerShell：`$env:ANTHROPIC_API_KEY="..."`
- **金鑰檔**：把金鑰存成專案根目錄的 `api.key`（只放金鑰一行；已列入 `.gitignore`）。建議執行 `chmod 600 api.key`，只有自己能讀
- **`ant` CLI 登入**：安裝 Anthropic CLI 後執行 `ant auth login`，以瀏覽器登入，不需要建立金鑰

優先順序：環境變數 `ANTHROPIC_API_KEY` > `api.key` > `ant auth login`。金鑰絕對不要寫進程式碼或 commit 進 git。

不想連網或花費時（例如課堂展示時網路不穩），改用假資料與預設回覆：

```zsh
FOOD_RECOGNIZER=demo COACH_BACKEND=demo uv run manage.py runserver 0.0.0.0:8000
```

「試試範例照片」按鈕永遠使用假資料，不會呼叫 API。

**AI 營養師**
- 每次提問會附上使用者的個人資料、今日飲食與活動，以及最近 10 則對話，回答針對個人狀況（`effort: low`，回應較快）。
- 補救／加分方案由 AI 依今日紀錄產生，同一天熱量沒變就沿用，不重複呼叫；開啟營養師頁面後才非同步產生，頁面不必等 AI。
- 每人每天最多 30 次 AI 提問（`services.COACH_DAILY_LIMIT`），超過或 AI 無法使用時自動改用預設回覆／預設方案，並跳出提示。
- 費用粗估（Opus 5.5）：一次提問約 0.01–0.03 美元、一次產生方案約 0.02–0.05 美元，以實際帳單為準。
- **AI 只開放給會員**：訪客的營養師使用預設回覆與預設方案，上傳照片得到範例結果，畫面上會提示註冊；不會呼叫 API。
- **AI 每日上限**（會員，`services.AI_DAILY_LIMITS`）：拍照辨識 15、文字估算 30、菜單掃描 5、AI 替換建議 20 次，只計算成功的呼叫；「試試範例照片」不受限制。7 天客製菜單每次兌換產生一次（實測約 0.10 美元、40 秒）。辨識紀錄存在 `ScanRecord`，可在管理後台查看用量。
- 註冊本身沒有驗證（例如 Email 或驗證碼），有心人仍可大量註冊帳號來使用 AI；公開上線前可再考慮註冊驗證或全站總用量上限。辨識準確度的評估見 [`eval/README.md`](eval/README.md)。

## 測試

```zsh
uv run manage.py test
```

## 頁面

| 路徑 | 內容 | 可互動操作 |
|---|---|---|
| `/` | 首頁：挑戰進度、今日熱量、步數、飲水、生理週期提示 | 喝水 +250 ml、前往運動教練 |
| `/meals/` | 我的菜單：營養素、各餐紀錄（`?d=YYYY-MM-DD` 看過去或未來 7 天） | 切換日期、調整份量、標記「吃了」、刪除、替換建議（內建對照或 AI） |
| `/meals/add/` | 新增餐點 | 從 44 種常見食物挑選、手動輸入、AI 文字估算；可加到未來日期當菜單計畫 |
| `/scan/` | AI 食物辨識（Claude Opus 5.5）；`?mode=menu` 菜單掃描避雷針 | 拍照／相簿上傳、勾選要加入的菜；拍餐廳菜單看紅黃綠燈與推薦組合 |
| `/workout/` | 運動與健身教練：依性別、目標、活動量的每週課表 | 記錄運動（種類 × 分鐘，MET 估算消耗）、輸入步數、一鍵完成今日課表 |
| `/quests/` | 每日任務與獎勵商城 | 領取任務金幣（連勝 2 倍）、兌換獎勵 |
| `/rewards/` | 兌換的獎勵：10 道主廚健康食譜、7 天專屬客製菜單（會員由 AI 產生） | 把食譜或某一天的菜單加入菜單計畫 |
| `/bets/` | 熱量對賭雙人挑戰（會員限定） | 發起並押金幣、分享邀請碼、加入、查看每天達標情形 |
| `/cycle/` | 女性生理期智慧調節 | 開關模式、記錄經期；經期與經前 7 天碳水放寬 20%、改舒緩運動、不扣金幣 |
| `/coach/` | AI 營養師：超標分析與補救計畫 | 選擇補救方案（加入任務）、提問對話 |
| `/accounts/profile/` | 我的：個人資料與每日目標 | 即時預覽目標、改密碼、登出；訪客可註冊或重設展示資料 |
| `/accounts/login/`、`/accounts/signup/` | 登入、註冊 | |

**尚未實作**：自拍生成預測體態（需要影像生成服務，Claude 不提供）。

## 專案結構

```
config/                 Django 專案設定
accounts/
  models.py             Profile：個人資料與每日目標計算
  guest.py              ensure_user：未登入導向歡迎頁、未填資料導向設定頁
  views.py, forms.py    註冊、登入、改密碼、個人資料
  management/commands/  purge_guests
core/
  models.py             飲食、每日活動、任務領取、金幣、兌換、補救方案、對話
  catalog.py            內建食物資料庫、任務與商城定義（不碰資料庫）
  services.py           讀寫資料庫的商業邏輯（view 只呼叫這裡）
  llm.py                Claude API 共用設定與錯誤處理
  recognizer.py         以 Claude Opus 5.5 辨識食物照片
  coach_ai.py           AI 營養師：聊天與當日方案
  views.py              頁面與 HTMX 端點
  templatetags/ui.py    {% icon %} SVG 圖示
  templates/core/       頁面模板；partials/ 為 HTMX 回傳的片段
  tests.py, test_recognizer.py, test_coach_ai.py
eval/                   食物辨識準確率評估（Haiku 5.5 / Opus 5.5）
```
