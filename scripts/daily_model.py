"""每日資料 → 網站用的月資料（model.json）。只用 Python 標準函式庫，給 GitHub Actions 每天跑。

做三件事：
1. 抓日資料並快取在 <網站>/daily/：
   - Yahoo Finance 日線：^TWII（加權價格指數）、0050／00631L／00663L／00675L／00685L（還原價 adjclose）
   - 證交所「發行量加權股價報酬指數」（含息，2003-01-02 起），每月一個 API 請求，已抓過的月份不重抓
2. 用日資料算「每天剛好 2 倍」的正二（理論值，不扣任何成本），按月彙總：
   - U[m]   ：加權報酬指數（含息）當月報酬
   - P2[m]  ：每天 2 倍加權報酬指數、連乘到月底的當月報酬（已含每日重設的波動耗損）
   - P2L[m] ：00631L 的追蹤標的版本：2026-05-26 起改用台灣50（0050 還原價加回 0050 費用）
   2003 年以前沒有報酬指數：用加權價格指數＋「2003～2007 年報酬指數比價格指數每年多出的平均幅度」當股息
3. 年度利率（中央銀行統計，年平均）：商業本票 31-90 天次級市場利率（期貨隱含的借錢利率）、
   一年期存款牌告利率（現金定存利率），換成每月一個值

輸出 model.json：網站回測、蒙地卡羅、成本拆解、模型驗證都用它。
"""
import csv, json, math, sys, time, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta, date
from pathlib import Path

UA = {"User-Agent": "Mozilla/5.0 (dca70 personal backtest site; github actions)"}
TPE = timezone(timedelta(hours=8))
START = "1997-07"
ETF_SYMS = {"0050": "0050.TW", "00631L": "00631L.TW", "00663L": "00663L.TW", "00675L": "00675L.TW", "00685L": "00685L.TW"}
FEE0050 = 0.22  # 0050 2025 年總費用率 %：把 0050 還原價還原成「台灣50 含息指數」時加回
L631_SWITCH = "2026-05-26"  # 元大公告 00631L 增持台積電現貨、貼近台灣50 兩倍的日期（科技新報 2026-05-26）
# 中央銀行〈主要利率〉年平均（https://www.cbc.gov.tw/public/data/economic/statistics/key/interest-y.pdf）
# 年: (商業本票31-90天期次級市場利率, 一年期存款牌告利率)；2026 尚無年資料，暫用 2025
RATES = {1997: (6.83, 6.025), 1998: (6.81, 5.44), 1999: (4.88, 5.03), 2000: (4.91, 5.0), 2001: (3.69, 2.41),
         2002: (2.03, 1.86), 2003: (1.05, 1.4), 2004: (0.99, 1.52), 2005: (1.27, 1.99), 2006: (1.54, 2.2),
         2007: (1.9, 2.62), 2008: (1.92, 1.42), 2009: (0.24, 0.89), 2010: (0.38, 1.13), 2011: (0.7, 1.36),
         2012: (0.79, 1.36), 2013: (0.69, 1.36), 2014: (0.62, 1.36), 2015: (0.58, 1.21), 2016: (0.39, 1.04),
         2017: (0.44, 1.04), 2018: (0.49, 1.04), 2019: (0.55, 1.04), 2020: (0.39, 0.77), 2021: (0.26, 0.77),
         2022: (0.82, 1.45), 2023: (1.3, 1.58), 2024: (1.57, 1.7), 2025: (1.52, 1.7)}


def get(url, tries=4):
    last = None
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
                return r.read()
        except Exception as e:
            last = e
            time.sleep(3 + 4 * k)
    raise last


# ---------------- 快取 ----------------
def load_csv(p):
    d = {}
    if p.exists():
        for row in csv.reader(p.open(encoding="utf-8")):
            if len(row) == 2 and row[0][:1].isdigit():
                d[row[0]] = float(row[1])
    return d


def save_csv(p, d):
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "value"])
        for k in sorted(d):
            w.writerow([k, repr(round(d[k], 6))])


def yahoo_daily(sym, field):
    q = urllib.parse.quote(sym)
    # 注意：range=max 會被 Yahoo 自動降成月線，所以用 period1/period2 指定期間才拿得到日線
    p2 = int(time.time()) + 86400
    j = json.loads(get(f"https://query1.finance.yahoo.com/v8/finance/chart/{q}?period1=852076800&period2={p2}&interval=1d&events=div,split"))
    r = j["chart"]["result"][0]
    off = r["meta"].get("gmtoffset", 28800)
    vals = r["indicators"]["adjclose"][0]["adjclose"] if field == "adj" else r["indicators"]["quote"][0]["close"]
    out = {}
    for t, v in zip(r.get("timestamp") or [], vals):
        if v is None or v <= 0:
            continue
        out[datetime.fromtimestamp(t + off, tz=timezone.utc).strftime("%Y-%m-%d")] = float(v)
    return out


def twse_tr_month(y, m):
    j = json.loads(get(f"https://www.twse.com.tw/rwd/zh/TAIEX/MFI94U?date={y}{m:02d}01&response=json"))
    if j.get("stat") != "OK":
        return {}
    out = {}
    for d, v in j.get("data") or []:
        roc, mm, dd = d.strip().split("/")
        out["%04d-%s-%s" % (int(roc) + 1911, mm, dd)] = float(v.replace(",", ""))
    return out


def update_tr(cache, today, max_calls=400):
    """補齊 2003-01 起每個月；已有完整月份就跳過，最近兩個月每天重抓。"""
    have = {k[:7] for k in cache}
    y, m, calls = 2003, 1, 0
    recent = {(today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m"), today.strftime("%Y-%m")}
    while (y, m) <= (today.year, today.month) and calls < max_calls:
        ym = "%04d-%02d" % (y, m)
        if ym not in have or ym in recent:
            try:
                cache.update(twse_tr_month(y, m))
            except Exception as e:
                print("twse tr fail", ym, e, file=sys.stderr)
            calls += 1
            time.sleep(2.2)  # 證交所限流，慢慢抓
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return cache


# ---------------- 計算 ----------------
def month_ends(d):
    """{日期:值} → {月份:(月底日期, 值)}"""
    out = {}
    for k in sorted(d):
        out[k[:7]] = (k, d[k])
    return out


def months(a, b):
    y, m = map(int, a.split("-"))
    o = []
    while "%04d-%02d" % (y, m) <= b:
        o.append("%04d-%02d" % (y, m))
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return o


def check_daily(name, d, lim):
    ks = sorted(d)
    for a, b in zip(ks, ks[1:]):
        r = d[b] / d[a] - 1
        if not (-lim < r < lim):
            raise ValueError(f"{name}: {a}→{b} 日變動 {r:.1%} 不合理")


def build(site):
    site = Path(site)
    dd = site / "daily"
    today = datetime.now(TPE).date()
    tw = load_csv(dd / "twii.csv")
    try:
        fresh = yahoo_daily("^TWII", "close")
        # 整段換新（舊快取可能是錯的月線），抓到的筆數明顯變少才保留舊的
        if len(fresh) > 0.9 * len(tw):
            tw = fresh
    except Exception as e:
        print("yahoo ^TWII fail", e, file=sys.stderr)
    etf = {}
    for k, s in ETF_SYMS.items():
        c = load_csv(dd / f"{k}.csv")
        try:
            fresh = yahoo_daily(s, "adj")
            # 還原價會整段重算（除息、分割後），所以整段換新，不跟舊快取混用
            if len(fresh) > 0.9 * len(c):
                c = fresh
        except Exception as e:
            print("yahoo fail", s, e, file=sys.stderr)
        etf[k] = c
    tr = update_tr(load_csv(dd / "twtr.csv"), today)
    save_csv(dd / "twii.csv", tw)
    save_csv(dd / "twtr.csv", tr)
    for k, c in etf.items():
        save_csv(dd / f"{k}.csv", c)

    tw = {k: v for k, v in tw.items() if k >= "1997-07-01"}
    check_daily("^TWII", tw, 0.115)
    check_daily("報酬指數", tr, 0.115)
    days = sorted(tw)
    if len(days) < 200 * (int(days[-1][:4]) - 1997):
        raise ValueError(f"^TWII 只有 {len(days)} 筆，不像日資料")
    for k, c in etf.items():
        ks = sorted(c)
        if len(ks) < 150 * max(1, (date.fromisoformat(ks[-1]) - date.fromisoformat(ks[0])).days / 365.25):
            raise ValueError(f"{k} 只有 {len(ks)} 筆，不像日資料")
    if not days or days[0][:7] != START:
        raise ValueError(f"^TWII 日線不是從 {START} 開始：{days[:1]}")
    # 2003 以前的股息：用 2003～2007 報酬指數比價格指數每年多出的平均
    a, b = "2003-01-02", max(k for k in tr if k <= "2007-12-31")
    a = min(k for k in tr if k >= a)
    yrs = (date.fromisoformat(b) - date.fromisoformat(a)).days / 365.25
    dy = (math.log(tr[b] / tr[a]) - math.log(tw[b] / tw[a])) / yrs
    t0 = min(tr)
    # 日報酬：含息加權（2003 前＝價格＋每日股息）
    u = {}
    prev = None
    for k in days:
        if prev is not None:
            if k > t0 and prev >= t0 and k in tr and prev in tr:
                u[k] = tr[k] / tr[prev] - 1
            else:
                u[k] = (tw[k] / tw[prev]) * math.exp(dy / 252) - 1
        prev = k
    # 台灣50 含息（0050 還原價＋加回 0050 費用）
    p50 = etf["0050"]
    k50 = sorted(p50)
    t50 = {k50[i]: p50[k50[i]] / p50[k50[i - 1]] * math.exp(FEE0050 / 100 / 252) - 1 for i in range(1, len(k50))}
    last_m = days[-1][:7]
    lab = months(START, last_m)
    U, P2, P2L, RF, DEP, TWP, ND = [], [], [], [], [], [], []
    by_m = {}
    for k, r in u.items():
        by_m.setdefault(k[:7], []).append((k, r))
    twm = month_ends(tw)
    for ym in lab[1:]:
        g = gu = gl = 1.0
        for k, r in sorted(by_m.get(ym, [])):
            g *= 1 + r
            gu *= 1 + 2 * r
            rl = t50.get(k, r) if k >= L631_SWITCH else r
            gl *= 1 + 2 * rl
        U.append(g - 1); P2.append(gu - 1); P2L.append(gl - 1); ND.append(len(by_m.get(ym, [])))
        yr = int(ym[:4]); cp, dep = RATES.get(yr, RATES[max(RATES)])
        RF.append(cp); DEP.append(dep)
    for ym in lab:
        TWP.append(round(twm[ym][1], 2))
    # 各檔正二與 0050 的月底還原價（從第一個完整月底開始）
    px = {}
    for k, c in etf.items():
        me = month_ends(c)
        ks = [m for m in lab if m in me]
        if not ks:
            continue
        first = ks[0]
        # 上市當月不完整：從下一個月底開始（第一個值當起點）
        seq = [m for m in lab if m >= first]
        if any(m not in me for m in seq):
            raise ValueError(f"{k} 月底價缺月份")
        px[k] = {"start": first, "v": [round(me[m][1], 4) for m in seq]}
    as_of = days[-1]
    model = {"asOf": as_of, "start": START, "lab": lab, "U": [round(x, 7) for x in U], "P2": [round(x, 7) for x in P2],
             "P2L": [round(x, 7) for x in P2L], "RF": RF, "DEP": DEP, "TWP": TWP, "ND": ND, "px": px,
             "divPre2003": round(dy * 100, 3), "trFrom": t0, "l631Switch": L631_SWITCH, "fee0050": FEE0050,
             "source": "日資料：Yahoo Finance（^TWII 收盤、ETF 還原價）、臺灣證券交易所 發行量加權股價報酬指數；利率：中央銀行主要利率年資料"}
    for k in ("U", "P2", "P2L"):
        for x in model[k]:
            if not (-0.9 < x < 3):
                raise ValueError(f"{k} 月報酬不合理 {x}")
    return model


if __name__ == "__main__":
    m = build(sys.argv[1] if len(sys.argv) > 1 else ".")
    out = Path(sys.argv[1] if len(sys.argv) > 1 else ".") / "model.json"
    out.write_text(json.dumps(m, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print("ok model.json", m["asOf"], len(m["U"]), "months; div pre-2003 %.2f%%" % m["divPre2003"], {k: v["start"] for k, v in m["px"].items()})
