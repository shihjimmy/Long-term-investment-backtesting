"""每日精要推播：report.json 有新的一天就送 Web Push 給使用者的手機（主畫面 App）。

設定只有一個 GitHub Secret：PUSH_CONFIG，內容是網站「開啟通知」產生的訂閱碼：
  {"sub": {endpoint, keys:{p256dh, auth}}, "vapid": "<VAPID 私鑰 base64url>"}，或多組的 list。
金鑰在手機瀏覽器裡產生，只存在這個 Secret，不會出現在 repo 或對話裡。
用法：python scripts/notify.py [--test]
"""
import json, os, sys
from pathlib import Path

SITE = "https://shihjimmy.github.io/Long-term-investment-backtesting/"


def payload(report, test=False):
    if test:
        return {"title": "通知測試成功", "body": "之後每天早上精要寫好就會通知你。", "url": SITE + "?tab=7#report"}
    s = (report.get("summary") or [""])[0]
    return {"title": report.get("title") or "今日總經精要", "body": (s[:110] + "…") if len(s) > 110 else s,
            "url": SITE + "?tab=7#report"}


def main(argv):
    test = "--test" in argv
    raw = os.environ.get("PUSH_CONFIG", "").strip()
    if not raw:
        print("PUSH_CONFIG 沒設定，略過推播"); return 0
    cfgs = json.loads(raw)
    cfgs = cfgs if isinstance(cfgs, list) else [cfgs]
    rep_p, st_p = Path("report.json"), Path("notified.json")
    report = json.loads(rep_p.read_text(encoding="utf-8")) if rep_p.exists() else {}
    state = json.loads(st_p.read_text(encoding="utf-8")) if st_p.exists() else {}
    if not test:
        key = report.get("generatedAt") or report.get("date")
        if not key or key == state.get("key", state.get("date")):
            print("沒有新的精要，不推播"); return 0
    from pywebpush import webpush, WebPushException
    data = json.dumps(payload(report, test), ensure_ascii=False)
    sent = 0
    for c in cfgs:
        try:
            webpush(subscription_info=c["sub"], data=data, vapid_private_key=c["vapid"],
                    vapid_claims={"sub": "mailto:noreply@github.com"}, ttl=12 * 3600)
            sent += 1
        except WebPushException as e:
            code = getattr(e.response, "status_code", None)
            print("推播失敗", code, "（404/410 代表訂閱失效，請在網站重新開啟通知並更新 PUSH_CONFIG）", file=sys.stderr)
    print(f"推播送出 {sent}/{len(cfgs)}")
    if sent and not test:
        st_p.write_text(json.dumps({"key": report.get("generatedAt") or report.get("date"), "date": report.get("date")}), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
