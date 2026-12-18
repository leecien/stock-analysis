# 串接設定（API 金鑰、每小時排程、App 連線）

整套系統已經可以在「沒有任何金鑰」的情況下運作。以下步驟可以分開做，做完一步就多一項功能。

## 上線檢查清單（照順序做一次）

- [ ] Settings → Secrets and variables → Actions → Variables 新增 `PIPELINE_ENABLED` = `true`
- [ ] Actions →「每小時 AI 分析」→ Run workflow 手動跑一次，確認成功（綠燈）
- [ ] 確認 `data` 分支出現新 commit，`public/latest.json` 的 `updated_at` 是剛才的時間
- [ ] App → 設定 → 資料來源選 **GitHub**（公開 repo 不需要 Token）→ 測試連線顯示「資料格式正確」→ 儲存
- [ ] App 總覽頁不再顯示「示範資料」橫幅，卡片有真實更新時間
- [ ] 手機允許 App 通知權限，並把 App 加入電池最佳化白名單（設定 → 電池 → 背景使用限制 → 不受限制），否則背景警示可能被系統延後
- [ ] （選用）照第 3～5 步接上 AI 金鑰，手動勾「強制執行深度分析」跑一次驗證

注意：GitHub 排程在 repo 長時間沒有活動時可能被自動停用（Actions 頁面會顯示停用提示，重新啟用即可）；排程時間也可能因 GitHub 壅塞延後幾分鐘，屬正常現象。

## 1. 開啟每小時自動分析（免費）

1. GitHub repo → **Settings → Secrets and variables → Actions → Variables** 分頁
2. 按 **New repository variable**：名稱 `PIPELINE_ENABLED`，值 `true`
3. 之後每小時會自動執行。也可以到 **Actions → 每小時 AI 分析 → Run workflow** 手動執行

第一次執行會建立 20 年歷史事件庫（約 1～3 分鐘），結果存到 `data` 分支。
沒有 AI 金鑰時使用模擬 AI，股價和新聞都是真實資料。

## 2. App 連線到後端

**公開 repo（目前的狀態）不需要 Token**：App 直接讀公開的 data 分支。設定頁選 **GitHub**、Token 留空即可。

**私人 repo 才需要 Token**（一組「只能讀這個 repo」的唯讀 Token）：

1. GitHub 右上角頭像 → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**
2. Repository access 選 **Only select repositories** → `stock-analysis`
3. Permissions → Repository permissions → **Contents：Read-only**
4. 產生後複製 Token
5. App → 右上角 ⚙️ 設定 → 資料來源選 **GitHub** → 貼上 Token → **測試連線** → **儲存**

⚠️ Fine-grained Token 會到期（最長 1 年）。到期後 App 會顯示「Token 無效或已到期（401）」，照上面步驟重新產生一組貼上即可；Token 只存在手機的安全儲存裡，不會上傳。

## 3. 接上 Claude（主要 AI，付費）

1. 到 <https://console.anthropic.com> 註冊並儲值（先 US$10～20）
2. **API Keys → Create Key**，複製金鑰
3. GitHub repo → **Settings → Secrets and variables → Actions → Secrets → New repository secret**
   - 名稱：`ANTHROPIC_API_KEY`
   - 值：貼上金鑰
4. 到 Actions 手動執行一次「每小時 AI 分析」，勾選「重建 20 年歷史事件庫」，讓 AI 標註歷史漲跌原因

⚠️ 金鑰只放在 GitHub Secrets，不要貼到聊天或寫進程式碼。

使用的模型（可在 `config/settings.yaml` 修改）：

| 用途 | 模型 | 頻率 |
|---|---|---|
| 新聞抽取、每小時報告 | `claude-haiku-5-5` | 每小時 |
| 深度分析、歷史事件標註 | `claude-sonnet-5-5` | 每天 2 次 |

## 4. 接上 Gemini（交叉比對，免費額度）

1. 到 <https://aistudio.google.com> → **Get API key**
2. GitHub Secrets 新增 `GEMINI_API_KEY`
3. 到 <https://ai.google.dev/gemini-api/docs/models> 確認目前可用的模型名稱，必要時修改 `config/settings.yaml` 的 `gemini.fast_model / deep_model`

## 5. 接上 ChatGPT（交叉驗證）

程式已經設定好：只要 GitHub Secrets 有 `OPENAI_API_KEY`，每天 08:00、22:00 的深度分析就會多一家 ChatGPT，
和 Claude、Gemini 各自獨立分析、各自預測，再比對意見一致度與事後準確率。

1. 到 <https://platform.openai.com> 用帳號登入（ChatGPT Plus 訂閱不能給程式用，API 要另外儲值）
2. **Settings → Billing**：儲值 US$5～10；在 **Limits** 設每月上限，避免超支
3. **API keys → Create new secret key**，複製金鑰
4. GitHub repo → **Settings → Secrets and variables → Actions → New repository secret**：名稱 `OPENAI_API_KEY`
5. 到 <https://openai.com/api/pricing/> 確認目前最便宜的 mini / nano 模型名稱與價格，
   和 `config/settings.yaml` 的 `openai.deep_model`、`pricing` 不同時請更新（價格只影響 App 顯示的花費統計）
6. Actions → 每小時 AI 分析 → Run workflow，勾選「強制執行深度分析」測試一次

驗證結果在 App：
- 總覽 → AI 深度分析：每家 AI 一個分頁，最下方有「各家 AI 意見一致度」
- 大盤卡與自選股：顯示每家 AI 的偏多 / 中性 / 偏空
- AI 預測準確率與花費：每家 AI 各自的答對率（預測 5 個交易日後到期才會開始累積）

## 預算控管

`config/settings.yaml` 的 `budget`：

- `monthly_twd: 600`：每月預算（台幣）
- 花費到 85% → 暫停深度分析
- 花費到 100% → 全部改用模擬 AI，不再花錢

App 的「AI 預測準確率與花費」頁面可以看到本月花費。另外，Claude API 是預先儲值制，儲值多少最多就只會用多少。

## 修改自選股和產業主題

- 自選股：`config/watchlist.yaml`（目前 App 內不能增刪自選股，改這個檔案後等下一次排程生效）
- 產業主題、關鍵字、代表個股：`config/themes.yaml`
- 歷史重大事件：`data/seed/major_events.yaml`

改完 commit 到 main，下一次排程就會套用。

## 正式簽章金鑰（正式分發前必做）

APK 目前使用 repo 內固定的除錯金鑰簽章（`app/android/app/ci-debug.keystore`），好處是每次更新都能直接覆蓋安裝。
但 repo 是公開的，**任何人都能用同一把金鑰簽出同 applicationId 的 APK，冒充本 App 覆蓋安裝並繼承 App 資料**。
只在自己手機上用、且只從自己 repo 的 Releases 下載，風險有限；要分享給別人之前，請換成自己的金鑰：

1. 在自己電腦產生金鑰（需要 JDK 的 keytool）：
   `keytool -genkeypair -v -keystore release.keystore -alias stockai -keyalg RSA -keysize 2048 -validity 10000`
   設定兩組密碼（keystore 密碼與 key 密碼可相同），並把 `release.keystore` 備份到安全的地方（遺失就無法再更新 App）
2. 把 keystore 轉成 base64：`base64 -w0 release.keystore`（macOS 用 `base64 -i release.keystore`）
3. GitHub Secrets 新增四項：`ANDROID_KEYSTORE_BASE64`（上一步的 base64）、`ANDROID_KEYSTORE_PASSWORD`、`ANDROID_KEY_ALIAS`（上面填的 alias）、`ANDROID_KEY_PASSWORD`
4. 手動觸發一次「編譯 Android APK」，確認 log 顯示「使用正式簽章金鑰」
5. 之後請人把 `ci-debug.keystore` 從 repo 移除、並拿掉 `build.gradle.kts` 的除錯金鑰 fallback，避免日後誤用
6. 換金鑰後第一次更新需要先移除舊版 App 再安裝（簽章不同不能覆蓋）

## data 分支體積成長（價格快取）

每小時分析的結果以一般 commit 存進 `data` 分支（可回滾上一版資料），歷史會隨時間累積。
其中價格快取（`state/prices_cache/`，每檔股票一個檔案）是體積成長的主要來源，已做兩項減緩：

- 每檔一個檔案：該檔價格沒變的時段（例如台股休市時段的美股時段）不會產生新內容，git 不會新增資料
- 價格數值四捨五入到小數 4 位，縮小每個檔案

仍建議偶爾留意 repo 體積（GitHub 建議 repo 小於 1 GB）。若成長變得明顯，兩個進一步選項（都需要改 workflow 檔，請在瀏覽器或本機改，不要只靠自動化工具）：

1. 把價格快取改存 GitHub Actions cache（`actions/cache`），不進 `data` 分支；代價是 cache 有保存期限與容量上限，被清掉時下一次執行要重新抓一年股價（功能不受影響，只是慢一點）
2. 定期把 `data` 分支歷史壓縮成最近 N 個 commit；代價是超過 N 版的資料無法回滾

目前選擇保留可回滾的一般 commit 加上上述減緩措施，尚未啟用這兩個選項。

## GitHub Actions 用量

公開 repo 的 GitHub Actions 分鐘數免費且不限量；私人 repo 每月有 2,000 分鐘免費額度。
每小時分析每次約 1～2 分鐘，加上偶爾編譯 APK，通常在額度內。
到 **Settings → Billing** 可以查看用量；額度不夠時，可以在 `.github/workflows/pipeline.yml` 把排程改成每 2 小時一次（`7 */2 * * *`）。
