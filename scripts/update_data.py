"""抓最新資料給 dca70 網站（只用 Python 標準函式庫，給 GitHub Actions 每天跑）。

用法：python update_data.py <網站目錄>
輸出（各自獨立，抓失敗就保留舊檔）：
  data.json   回測用月資料：0050 還原價、00631L 收盤、加權指數（Yahoo Finance 月線）
  macro.json  最新行情（Yahoo）＋美國總經數據（FRED）
  news.json   總經新聞標題與連結（Google 新聞 RSS，只存標題、來源、時間、連結）
"""
import csv, io, json, sys, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime

UA = {"User-Agent": "Mozilla/5.0 (dca70 personal backtest site; github actions)"}
TPE = timezone(timedelta(hours=8))
P50_START, TW_START = "2015-12", "1997-07"
# Yahoo 的 ^TWII 月線從 1997-08 才開始；1997-07 月底收盤用先前從 Yahoo 取得的值補上（只當回測起點）
SEED = {"^TWII": {"1997-07": 10066.0}}


def get(url, tries=3):
    last = None
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return r.read()
        except Exception as e:  # 網路偶發錯誤就重試
            last = e
            time.sleep(2 + 3 * k)
    raise last


def chart(sym, rng, itv):
    q = urllib.parse.quote(sym)
    j = json.loads(get(f"https://query1.finance.yahoo.com/v8/finance/chart/{q}?range={rng}&interval={itv}&events=div"))
    res = (j.get("chart") or {}).get("result") or []
    if not res:
        raise ValueError(f"{sym}: no result {j.get('chart', {}).get('error')}")
    return res[0]


def months_between(a, b):
    ya, ma = map(int, a.split("-")); yb, mb = map(int, b.split("-"))
    return (yb - ya) * 12 + (mb - ma)


def monthly(sym, start, field):
    """回傳 (月份→值, 最新日期)。Yahoo 月線最後常多一列「當月最新價」，同月份取最後一列。"""
    r = chart(sym, "max", "1mo")
    off = r["meta"].get("gmtoffset", 28800)
    ts = r.get("timestamp") or []
    ind = r["indicators"]
    vals = ind["adjclose"][0]["adjclose"] if field == "adjclose" else ind["quote"][0]["close"]
    out, last_date = dict(SEED.get(sym, {})), None
    for t, v in zip(ts, vals):
        if v is None:
            continue
        d = datetime.fromtimestamp(t + off, tz=timezone.utc)
        ym = d.strftime("%Y-%m")
        if ym >= start:
            out[ym] = float(v)
            last_date = d.strftime("%Y-%m-%d")
    mt = r["meta"].get("regularMarketTime")
    if mt:
        last_date = datetime.fromtimestamp(mt + off, tz=timezone.utc).strftime("%Y-%m-%d")
    return out, last_date


def series_ok(name, arr, maxjump):
    for i in range(1, len(arr)):
        ch = arr[i] / arr[i - 1] - 1
        if not (-0.85 < ch < maxjump):
            raise ValueError(f"{name}: 第 {i} 筆月變動 {ch:.1%} 不合理")


def build_prices():
    p50, d1 = monthly("0050.TW", P50_START, "adjclose")
    pl, d2 = monthly("00631L.TW", P50_START, "close")
    tw, d3 = monthly("^TWII", TW_START, "close")
    end = min(max(p50), max(pl), max(tw))
    def arr(m, start):
        keys = [k for k in sorted(m) if k <= end]
        if keys[0] != start or len(keys) != months_between(start, end) + 1:
            raise ValueError(f"月份不連續：{start}～{end}，實得 {len(keys)} 筆")
        return [round(m[k], 4) for k in keys]
    P50, PL, TW = arr(p50, P50_START), arr(pl, P50_START), arr(tw, TW_START)
    series_ok("0050", P50, 0.6); series_ok("00631L", PL, 1.5); series_ok("加權", TW, 0.6)
    as_of = min(d for d in (d1, d2, d3) if d and d[:7] == end) if all((d1, d2, d3)) else end + "-28"
    if len(TW) - len(P50) != months_between(TW_START, P50_START):
        raise ValueError("加權與 0050 長度對不上")
    return {"asOf": as_of, "p50Start": P50_START, "twStart": TW_START, "P50": P50, "PL": PL, "TW": TW,
            "source": "Yahoo Finance 月線（0050 還原價、00631L 收盤、^TWII 收盤）"}


QUOTES = [("^TWII", "台股加權指數"), ("0050.TW", "0050 元大台灣50"), ("00631L.TW", "00631L 台灣50正2"),
          ("00685L.TW", "00685L 群益加權正2"), ("00675L.TW", "00675L 富邦加權正2"), ("00663L.TW", "00663L 國泰加權正2"),
          ("2330.TW", "台積電"), ("^GSPC", "美股 S&P 500"), ("^IXIC", "美股 那斯達克"), ("^SOX", "費城半導體"),
          ("^VIX", "VIX 恐慌指數"), ("^TNX", "美國 10 年公債殖利率 %"), ("TWD=X", "美元兌台幣")]


def build_quotes():
    out = []
    for sym, name in QUOTES:
        try:
            r = chart(sym, "1mo", "1d")
            m = r["meta"]
            off = m.get("gmtoffset", 0)
            byday = {}
            for t0, c in zip(r.get("timestamp") or [], r["indicators"]["quote"][0]["close"]):
                if c is not None:
                    byday[datetime.fromtimestamp(t0 + off, tz=timezone.utc).strftime("%Y-%m-%d")] = c
            days = sorted(byday)
            px = m.get("regularMarketPrice") or byday[days[-1]]
            # Yahoo 日線最後常重複一列「今天」：同一天只留一筆，前一個交易日的收盤當昨收
            mt = m.get("regularMarketTime")
            today = datetime.fromtimestamp(mt + off, tz=timezone.utc).strftime("%Y-%m-%d") if mt else days[-1]
            older = [d for d in days if d < today]
            prev = byday[older[-1]] if older else m.get("chartPreviousClose")
            t = m.get("regularMarketTime")
            out.append({"sym": sym, "name": name, "price": px, "prev": prev,
                        "chg": (px / prev - 1) if prev else None,
                        "hi52": m.get("fiftyTwoWeekHigh"), "lo52": m.get("fiftyTwoWeekLow"),
                        "time": datetime.fromtimestamp(t + m.get("gmtoffset", 0), tz=timezone.utc).strftime("%Y-%m-%d %H:%M") if t else None})
        except Exception as e:
            print("quote fail", sym, e, file=sys.stderr)
    if not out:
        raise ValueError("所有行情都抓不到")
    return out


FRED = [("FEDFUNDS", "美國聯邦基金利率 %", "level"), ("CPIAUCSL", "美國 CPI 年增率 %", "yoy"),
        ("CPILFESL", "美國核心 CPI 年增率 %", "yoy"), ("UNRATE", "美國失業率 %", "level"),
        ("DGS10", "美國 10 年公債殖利率 %", "level"), ("T10Y2Y", "美債 10 年 − 2 年利差 %", "level")]


def build_fred():
    out = []
    for sid, name, kind in FRED:
        try:
            raw = get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}").decode()
            rows = [(r[0], float(r[1])) for r in csv.reader(io.StringIO(raw)) if len(r) == 2 and r[1] not in ("", ".") and r[0][:1].isdigit()]
            if kind == "yoy":
                ys = [(rows[i][0], (rows[i][1] / rows[i - 12][1] - 1) * 100) for i in range(12, len(rows))]
            else:
                ys = rows
            last, prev = ys[-1], ys[-2]
            if kind == "level" and len(ys) > 40 and sid in ("DGS10", "T10Y2Y"):  # 日資料：和約一個月前比
                prev = ys[-22]
            out.append({"id": sid, "name": name, "date": last[0], "value": round(last[1], 2),
                        "prevDate": prev[0], "prev": round(prev[1], 2)})
        except Exception as e:
            print("fred fail", sid, e, file=sys.stderr)
    return out


TOPICS = [("台股", "台股 大盤"), ("聯準會與利率", "聯準會 OR Fed 利率"), ("通膨", "通膨 OR CPI"),
          ("台灣央行", "台灣 央行 利率 OR 新台幣"), ("美股與科技", "美股 OR 輝達 OR 台積電 ADR"), ("景氣", "景氣 OR 經濟成長 OR GDP")]


def build_news():
    out, seen = [], set()
    for topic, q in TOPICS:
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": f"{q} when:3d", "hl": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant"})
        try:
            root = ET.fromstring(get(url))
        except Exception as e:
            print("news fail", topic, e, file=sys.stderr); continue
        items = []
        for it in root.iter("item"):
            title = (it.findtext("title") or "").strip()
            src = (it.findtext("source") or "").strip()
            if src and title.endswith(" - " + src):
                title = title[: -len(src) - 3]
            key = title[:40]
            if not title or key in seen:
                continue
            try:
                ts = parsedate_to_datetime(it.findtext("pubDate")).astimezone(timezone.utc).isoformat()
            except Exception:
                ts = None
            items.append({"title": title, "source": src, "link": it.findtext("link"), "time": ts})
            seen.add(key)
        items.sort(key=lambda x: x["time"] or "", reverse=True)
        out.append({"topic": topic, "items": items[:8]})
    if not any(t["items"] for t in out):
        raise ValueError("新聞全部抓不到")
    return out


# ---------- 台灣景氣：國發會開放資料（政府資料開放授權條款） ----------
LIGHTS = [(38, "紅燈"), (32, "黃紅燈"), (23, "綠燈"), (17, "黃藍燈"), (0, "藍燈")]  # 綜合分數區間（國發會現行標準）


def light_of(score):
    for lo, name in LIGHTS:
        if score >= lo:
            return name
    return "藍燈"


def _urls(obj):
    out = []
    if isinstance(obj, dict):
        for v in obj.values():
            out += _urls(v)
    elif isinstance(obj, list):
        for v in obj:
            out += _urls(v)
    elif isinstance(obj, str) and obj.startswith("http"):
        out.append(obj)
    return out


def _decode(b):
    for enc in ("utf-8-sig", "cp950", "big5"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            pass
    return b.decode("utf-8", "replace")


def _csv_tables(raw):
    """回傳 [(檔名, rows)]；raw 可以是 zip 或 csv。"""
    import zipfile
    if raw[:2] == b"PK":
        z = zipfile.ZipFile(io.BytesIO(raw))
        return [(n, list(csv.reader(io.StringIO(_decode(z.read(n)))))) for n in z.namelist() if n.lower().endswith(".csv")]
    return [("data.csv", list(csv.reader(io.StringIO(_decode(raw)))))]


def _ym(v):
    v = str(v).strip().replace("/", "").replace("-", "")
    if len(v) >= 6 and v[:6].isdigit():
        return f"{v[:4]}-{v[4:6]}"
    return None


def _num(v):
    try:
        return float(str(v).replace(",", "").strip())
    except ValueError:
        return None


def dataset_files(nid):
    j = json.loads(get(f"https://data.gov.tw/api/v2/rest/dataset/{nid}"))
    urls = [u for u in _urls(j) if any(k in u.lower() for k in ("download", ".zip", ".csv"))]
    if not urls:
        raise ValueError(f"dataset {nid}: 找不到下載網址")
    tables = []
    for u in urls:
        try:
            tables += _csv_tables(get(u))
        except Exception as e:
            print("tw dl fail", u[:80], e, file=sys.stderr)
    return tables


def build_tw():
    out = {}
    try:
        for name, rows in dataset_files(6099):
            if not rows:
                continue
            h = [c.strip() for c in rows[0]]
            ci = next((i for i, c in enumerate(h) if "綜合分數" in c), None)
            if ci is None:
                continue
            si = next((i for i, c in enumerate(h) if "對策信號" in c and "分數" not in c), None)
            li = next((i for i, c in enumerate(h) if "領先指標不含趨勢" in c), None)
            ti = next((i for i, c in enumerate(h) if "同時指標不含趨勢" in c), None)
            sig = []
            for r in rows[1:]:
                if not r or len(r) <= ci:
                    continue
                ym, sc = _ym(r[0]), _num(r[ci])
                if not ym or sc is None:
                    continue
                txt = r[si].strip() if si is not None and si < len(r) else ""
                sig.append({"ym": ym, "score": sc, "light": txt if "燈" in txt else light_of(sc),
                            "lead": _num(r[li]) if li is not None and li < len(r) else None,
                            "coin": _num(r[ti]) if ti is not None and ti < len(r) else None})
            sig.sort(key=lambda x: x["ym"])
            if sig:
                out["signal"] = sig[-36:]
                out["signalAll"] = [{"ym": x["ym"], "score": x["score"], "lead": x["lead"]} for x in sig]
                break
    except Exception as e:
        print("tw signal fail", e, file=sys.stderr)
    try:
        for name, rows in dataset_files(6100):
            h = [c.strip().upper() for c in rows[0]] if rows else []
            if "PMI" not in h:
                continue
            pi, ni = h.index("PMI"), (h.index("NMI") if "NMI" in h else None)
            pm = [{"ym": _ym(r[0]), "pmi": _num(r[pi]), "nmi": _num(r[ni]) if ni is not None and ni < len(r) else None}
                  for r in rows[1:] if r and _ym(r[0]) and len(r) > pi and _num(r[pi]) is not None]
            pm.sort(key=lambda x: x["ym"])
            if pm:
                out["pmi"] = pm[-24:]
                out["pmiAll"] = pm
                break
    except Exception as e:
        print("tw pmi fail", e, file=sys.stderr)
    return out


def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def main(site):
    from pathlib import Path
    site = Path(site)
    now = datetime.now(TPE).strftime("%Y-%m-%d %H:%M")
    ok = 0
    jobs = [("data.json", build_prices), ("news.json", lambda: {"topics": build_news()})]
    for fn, f in jobs:
        try:
            obj = f(); obj["generatedAt"] = now; write(site / fn, obj); ok += 1; print("ok", fn)
        except Exception as e:
            print("FAIL", fn, e, file=sys.stderr)
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import daily_model
        old = json.loads((site / "model.json").read_text(encoding="utf-8")) if (site / "model.json").exists() else {}
        today, hour = datetime.now(TPE).strftime("%Y-%m-%d"), datetime.now(TPE).hour
        # 一天只需要更新一次：今天的收盤已經有了，或今天早上已經跑過（收盤前不會有新資料），就跳過
        if old.get("asOf") == today or (hour < 14 and str(old.get("generatedAt", "")).startswith(today)):
            print("skip model.json：今天已更新過")
        else:
            m = daily_model.build(site); m["generatedAt"] = now; write(site / "model.json", m); ok += 1
            print("ok model.json", m["asOf"], len(m["U"]), {k: v["start"] for k, v in m["px"].items()})
    except Exception as e:
        print("FAIL model.json", e, file=sys.stderr)
    try:
        q = build_quotes()
        tw = build_tw()
        print("tw keys", list(tw), file=sys.stderr)
        hist = {k: tw.pop(k) for k in ("signalAll", "pmiAll") if k in tw}
        if hist:  # 完整歷史另存，給研究用；網頁只讀 macro.json 的最近幾年
            write(site / "tw_history.json", {"generatedAt": now, **hist}); print("ok tw_history.json", {k: len(v) for k, v in hist.items()})
        write(site / "macro.json", {"generatedAt": now, "quotes": q, "fred": build_fred(), "tw": tw}); ok += 1; print("ok macro.json")
    except Exception as e:
        print("FAIL macro.json", e, file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "."))
