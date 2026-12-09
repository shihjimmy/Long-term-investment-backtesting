"""每日資料 → 網站用的月資料（model.json）。只用 Python 標準函式庫，給 GitHub Actions 每天跑。

做三件事：
1. 抓日資料並快取在 <網站>/daily/：
   - Yahoo Finance 日線：^TWII（加權價格指數，只用 2003 年以前）
   - 證交所「發行量加權股價報酬指數」（含息，2003-01-02 起）、0050 與四檔正二每日收盤價，每月一個 API 請求，已抓過的月份不重抓；
     0050 的配息用證交所「除權除息計算結果表」還原
2. 用日資料算「每天剛好 2 倍」的正二（理論值，不扣任何成本），按月彙總：
   - U[m]   ：加權報酬指數（含息）當月報酬
   - P2[m]  ：每天 2 倍加權報酬指數、連乘到月底的當月報酬（已含每日重設的波動耗損）
   - P2L[m] ：00631L 的版本：2026-05-26 起改用 1/3 加權含息＋2/3 台灣50 含息（0050 還原價加回費用）的每日 2 倍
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
# ETF 一律用證交所每日收盤價（Yahoo 的早期日資料有錯、而且 2016 年前的配息沒有還原），從這個月份開始抓；
# 分割用官方比例（SPLITS）接起來；0050 會配息，另外用證交所「除權除息計算結果表」把配息加回去（還原成含息）
LEV_START = {"0050": (2010, 1), "00631L": (2014, 10), "00663L": (2016, 7), "00675L": (2016, 10), "00685L": (2017, 3)}  # 證交所 STOCK_DAY 只有 2010 年起；正二為上市月份
FEE0050 = 0.22  # 0050 2025 年總費用率 %：把 0050 還原價還原成「台灣50 含息指數」時加回
L631_SWITCH = "2026-05-26"  # 元大公告 00631L 增持台積電現貨、貼近台灣50 兩倍的日期（科技新報 2026-05-26）
# 之後的持有約為台指期 160%＋台積電現股約 40%，不是純 2 倍台灣50；用日資料回歸約 0.68×加權＋1.35×台灣50，
# 所以模型用 2 ×（1/3 加權含息 ＋ 2/3 台灣50 含息）近似
MIX631 = (1 / 3, 2 / 3)
# ETF 分割（復牌日, 一拆幾）：證交所／投信公告。復牌日以前的收盤價除以比例接起來，停牌期間的真實漲跌保留在復牌價裡
SPLITS = {"0050": [("2025-06-18", 4)], "00663L": [("2025-06-11", 7)], "00631L": [("2026-03-31", 22)], "00685L": [("2026-07-07", 24)]}
# 中央銀行〈主要利率〉年資料（https://www.cbc.gov.tw/public/data/economic/statistics/key/interest-y.pdf）
# 年: (商業本票31-90天期次級市場利率：年平均, 一年期存款牌告利率：期底＝年底值)；2026 尚無年資料，暫用 2025
# 定存是年底值，整年套用會用到「年底才知道」的利率：改用（前一年底＋當年底）÷ 2
RATES = {1996: (5.79, 6.02), 1997: (6.83, 6.025), 1998: (6.81, 5.44), 1999: (4.88, 5.03), 2000: (4.91, 5.0), 2001: (3.69, 2.41),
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


FAILS = [0]


def twse_stock_month(sym, y, m):
    j = json.loads(get(f"https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY?date={y}{m:02d}01&stockNo={sym}&response=json"))
    if j.get("stat") != "OK":
        return {}
    out = {}
    for row in j.get("data") or []:
        roc, mm, dd = row[0].strip().split("/")
        c = row[6].replace(",", "").strip()
        try:
            v = float(c)
        except ValueError:
            continue  # 當天沒成交（--）
        if v > 0:
            out["%04d-%s-%s" % (int(roc) + 1911, mm, dd)] = v
    return out


def update_stock(sym, cache, empty, today, budget):
    """補齊某檔 ETF 每個月的收盤價；上市前沒有資料的月份記在 empty，不再重抓。回傳用掉的請求數。"""
    have = {k[:7] for k in cache} | empty
    y, m = LEV_START[sym]
    recent = recent_months(today)
    calls = 0
    while (y, m) <= (today.year, today.month) and calls < budget:
        ym = "%04d-%02d" % (y, m)
        if ym not in have or ym in recent:
            try:
                got = twse_stock_month(sym, y, m)
                if got:
                    cache.update(got)
                elif ym not in recent:
                    empty.add(ym)
            except Exception as e:
                print("twse stock fail", sym, ym, e, file=sys.stderr)
                FAILS[0] += 1
                if FAILS[0] >= 6:  # 證交所連續失敗（可能被限流）：這次先停，下次再補
                    print("證交所連續失敗，這次先停止補資料", file=sys.stderr)
                    return calls + budget
            calls += 1
            time.sleep(2.2)
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return calls


def twse_div_year(sym, y, today):
    end = min(date(y, 12, 31), today)
    j = json.loads(get(f"https://www.twse.com.tw/rwd/zh/exRight/TWT49U?startDate={y}0101&endDate={end:%Y%m%d}&response=json"))
    out = {}
    for row in j.get("data") or []:
        if row[1].strip() != sym:
            continue
        roc = row[0].strip().replace("年", "/").replace("月", "/").replace("日", "")
        yy, mm, dd = roc.split("/")
        before, ref = float(row[3].replace(",", "")), float(row[4].replace(",", ""))
        if before > 0 and ref > 0:
            out["%04d-%02d-%02d" % (int(yy) + 1911, int(mm), int(dd))] = before / ref
    return out


def update_div(sym, cache, done, today):
    """配息還原係數（除息前收盤 ÷ 除息參考價），每年一個請求；今年和去年每天重抓。"""
    for y in range(2003, today.year + 1):
        if str(y) in done and (y < today.year - 1 or (y == today.year - 1 and today.month > 1)):
            continue
        try:
            cache.update(twse_div_year(sym, y, today))
            done.add(str(y))
        except Exception as e:
            print("twse div fail", sym, y, e, file=sys.stderr)
        time.sleep(2.2)


def adjust_div(px, fac):
    """收盤價 × 之前所有除息的係數 → 含息還原價（除息日當天起才乘）。"""
    out, m = {}, 1.0
    ev = sorted(fac.items())
    i = 0
    for k in sorted(px):
        while i < len(ev) and ev[i][0] <= k:
            m *= ev[i][1]
            i += 1
        out[k] = px[k] * m
    return out


def recent_months(today):
    """每次都重抓「這個月」（補新的交易日）；上個月只在月初 5 天內再確認一次，之後就不再重抓。"""
    r = {today.strftime("%Y-%m")}
    if today.day <= 5:
        r.add((today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m"))
    return r


def update_tr(cache, today, max_calls=400):
    """補齊 2003-01 起每個月；已有完整月份就跳過，最近兩個月每天重抓。"""
    have = {k[:7] for k in cache}
    y, m, calls = 2003, 1, 0
    recent = recent_months(today)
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


def fix_splits(name, d, lim=0.35):
    """用 SPLITS 的官方比例把分割前的收盤價接起來。之後如果還有不可能的跳動（國內 ETF 一天最多 ±10%，
    2 倍 ETF ±20%；分割停牌好幾天也不會超過 35%），代表有新的分割沒登記，直接報錯，不自己猜比例。"""
    out = dict(d)
    for day, ratio in SPLITS.get(name, []):
        for k in out:
            if k < day:
                out[k] /= ratio
    ks = sorted(out)
    for a, b in zip(ks, ks[1:]):
        r = out[b] / out[a]
        if not (1 - lim < r < 1 + lim):
            raise ValueError(f"{name} {a}→{b} 跳動 {r - 1:.1%}：可能是新的分割，請把官方比例加進 SPLITS")
    return out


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
    tr = update_tr(load_csv(dd / "twtr.csv"), today)
    budget = 1000
    dv = load_csv(dd / "0050_div.csv")
    dp = dd / "0050_div.years"
    done = set(dp.read_text().split()) if dp.exists() else set()
    update_div("0050", dv, done, today)
    save_csv(dd / "0050_div.csv", dv)
    dp.write_text("\n".join(sorted(done)) + "\n")
    for sym in LEV_START:
        c = load_csv(dd / f"{sym}_twse.csv")
        ep = dd / f"{sym}.empty"
        empty = set(ep.read_text().split()) if ep.exists() else set()
        budget -= update_stock(sym, c, empty, today, budget)
        ep.write_text("\n".join(sorted(empty)) + "\n")
        etf[sym] = c
    save_csv(dd / "twii.csv", tw)
    save_csv(dd / "twtr.csv", tr)
    for k, c in etf.items():
        save_csv(dd / f"{k}_twse.csv", c)

    etf["0050"] = adjust_div(etf["0050"], dv)
    etf = {k: fix_splits(k, c) for k, c in etf.items()}
    for k, c in etf.items():
        check_daily(k, c, 0.25)
    # 各資料最後一天可能不同（Yahoo 常比證交所晚一天）：只用全部都有的日期以前
    cut = min([max(tr)] + [max(c) for c in etf.values()])
    tw = {k: v for k, v in tw.items() if "1997-07-01" <= k <= cut}
    tr = {k: v for k, v in tr.items() if k <= cut}
    t0 = min(tr)
    if not t0.startswith("2003-01"):
        raise ValueError(f"報酬指數不是從 2003-01 開始：{t0}")
    etf = {k: {d: v for d, v in c.items() if d <= cut} for k, c in etf.items()}
    check_daily("^TWII", {k: v for k, v in tw.items() if k <= t0}, 0.115)
    check_daily("報酬指數", tr, 0.115)
    days = sorted([k for k in tw if k < t0] + list(tr))
    if len([k for k in tw if k < t0]) < 200 * 5:
        raise ValueError(f"^TWII 只有 {len(days)} 筆，不像日資料")
    for k, c in etf.items():
        ks = sorted(c)
        if len(ks) < 150 * max(1, (date.fromisoformat(ks[-1]) - date.fromisoformat(ks[0])).days / 365.25):
            raise ValueError(f"{k} 只有 {len(ks)} 筆，不像日資料")
    if days[0][:7] != START:
        raise ValueError(f"^TWII 日線不是從 {START} 開始：{days[:1]}")
    # 2003 以前的股息：用 2003～2007 報酬指數比價格指數每年多出的平均
    both = sorted(k for k in tr if k in tw and k <= "2007-12-31")
    a, b = both[0], both[-1]
    yrs = (date.fromisoformat(b) - date.fromisoformat(a)).days / 365.25
    dy = (math.log(tr[b] / tr[a]) - math.log(tw[b] / tw[a])) / yrs
    # 日報酬：含息加權（2003 前＝價格＋每日股息）
    u = {}
    prev = None
    for k in days:
        if prev is not None:
            if k in tr and prev in tr:
                u[k] = tr[k] / tr[prev] - 1
            elif k in tw and prev in tw:
                u[k] = (tw[k] / tw[prev]) * math.exp(dy / 252) - 1
            else:
                raise ValueError(f"{prev}→{k} 接不起來（加權指數和報酬指數都缺）")
        prev = k
    # 台灣50 含息（0050 還原價＋加回 0050 費用）
    p50 = etf["0050"]
    k50 = sorted(p50)
    t50 = {k50[i]: p50[k50[i]] / p50[k50[i - 1]] * math.exp(FEE0050 / 100 / 252) - 1 for i in range(1, len(k50))}
    last_m = days[-1][:7]
    lab = months(START, last_m)
    U, P2, P2L, RF, DEP, ND = [], [], [], [], [], []
    by_m = {}
    for k, r in u.items():
        by_m.setdefault(k[:7], []).append((k, r))
    for ym in lab[1:]:
        g = gu = gl = 1.0
        for k, r in sorted(by_m.get(ym, [])):
            g *= 1 + r
            gu *= 1 + 2 * r
            rl = MIX631[0] * r + MIX631[1] * t50.get(k, r) if k >= L631_SWITCH else r
            gl *= 1 + 2 * rl
        U.append(g - 1); P2.append(gu - 1); P2L.append(gl - 1); ND.append(len(by_m.get(ym, [])))
        yr = int(ym[:4]); cp = RATES.get(yr, RATES[max(RATES)])[0]
        dep = (RATES.get(yr - 1, RATES[max(RATES)])[1] + RATES.get(yr, RATES[max(RATES)])[1]) / 2
        RF.append(cp); DEP.append(dep)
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
             "P2L": [round(x, 7) for x in P2L], "RF": RF, "DEP": DEP, "ND": ND, "px": px,
             "divPre2003": round(dy * 100, 3), "trFrom": t0, "l631Switch": L631_SWITCH, "mix631": MIX631, "fee0050": FEE0050,
             "source": "日資料：臺灣證券交易所（發行量加權股價報酬指數、ETF 每日收盤價、除權除息計算結果表）、Yahoo Finance（2003 年前加權指數）；利率：中央銀行主要利率年資料"}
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
