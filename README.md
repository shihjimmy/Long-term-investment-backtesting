# 正二＋現金 定期定額回測

手機打開：**https://shihjimmy.github.io/Long-term-investment-backtesting/**

比較 0050 定期定額、正二 70%＋現金 30%（偏離 ±10 個百分點才再平衡）、正二 100% 與自訂比例；
另有蒙地卡羅「未來模擬」（列出最差、一般、最好的可能結果，以及最慘、最好的那條未來是用哪幾年歷史拼成的）和「本月操作」計算器。可在手機瀏覽器選「加入主畫面」當 App 用，離線也能開。

- 價格：Yahoo Finance 月線（0050 還原股價、00631L 收盤、加權指數），資料至 2026-12-07。
- 1997–2015 的正二為校準模型推算，樣本外誤差約每年 6%，只能當方向參考。
- 只用月底價格，實際最大回落通常更深。
- 歷史回測，不代表未來。

## 自動更新（最新行情、總經數據、新聞）

`.github/workflows/update.yml` 每天自動執行 `scripts/update_data.py`：
- 台北 14:40（週一到週五，台股收盤後）、以及每天 08:17、12:17、18:17、22:17 更新。
- 產生 `data.json`（回測用月資料）、`macro.json`（最新行情＋美國總經數據）、`news.json`（新聞標題與連結）。
- 網頁打開時自動讀最新資料；抓不到就用內建資料。

**一次性設定**：Settings → Pages → Build and deployment → Source 選 **GitHub Actions**。
之後到 Actions 分頁可以手動按「Run workflow」立刻更新一次。

資料來源：Yahoo Finance（行情）、FRED（美國總經）、Google 新聞 RSS（只顯示標題與連結）。僅供個人學習使用。
