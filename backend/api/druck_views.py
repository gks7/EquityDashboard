"""
Druck page (/druck) live layer.

GET /api/druck/live/ — intraday Yahoo quotes for the "Ao vivo" strip and for
the market rows of the page table. Cached for 60 s per process so any number
of open pages costs one Yahoo round per minute. Strip quotes also carry
"m1" / "y0" (close a month ago / last close of last year) for the 1M and YTD
columns, from a daily batch download refreshed every 6 h.

The daily part of the page (FRED series, 3-month signals) is a static file,
frontend/public/data/druck.json, built by backend/scripts/fetch_druck_data.py.
"""
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from rest_framework.response import Response
from rest_framework.views import APIView

log = logging.getLogger(__name__)

CACHE_SECONDS = 60


def _spec(grp, id, name, unit="px", dec=2, pre="", pol=0):
    return {"grp": grp, "col": COL[grp], "id": id, "name": name, "unit": unit, "dec": dec, "pre": pre, "pol": pol}


# Strip layout: equities on the left, rates/credit/FX/commodities on the right.
COL = {"Risk": "L", "World equities": "L", "GICS sectors": "L",
       "Rates": "R", "Credit": "R", "FX": "R", "Commodities": "R"}

# Live strip, in display order within each column. pol = +1 if "up" is good for risk assets.
LIVE = [
    _spec("Risk", "^GSPC", "S&P 500", dec=0, pol=1),
    _spec("Risk", "QQQ", "QQQ", pol=1),
    _spec("Risk", "^SPXEW", "S&P 500 EW", dec=0, pol=1),
    _spec("Risk", "^VIX", "VIX", dec=1, pol=-1),
    _spec("Risk", "^MOVE", "MOVE", dec=0, pol=-1),
    _spec("World equities", "EWZ", "Brazil (EWZ)", pol=1),
    _spec("World equities", "EWJ", "Japan (EWJ)", pol=1),
    _spec("World equities", "VGK", "Europe (VGK)", pol=1),
    _spec("World equities", "EWY", "South Korea (EWY)", pol=1),
    _spec("World equities", "MCHI", "China (MCHI)", pol=1),
    _spec("World equities", "EWT", "Taiwan (EWT)", pol=1),
    _spec("World equities", "INDA", "India (INDA)", pol=1),
    _spec("World equities", "EWW", "Mexico (EWW)", pol=1),
    _spec("GICS sectors", "XLK", "Technology (XLK)", pol=1),
    _spec("GICS sectors", "XLC", "Communication (XLC)", pol=1),
    _spec("GICS sectors", "XLY", "Cons. discretionary (XLY)", pol=1),
    _spec("GICS sectors", "XLP", "Cons. staples (XLP)", pol=1),
    _spec("GICS sectors", "XLF", "Financials (XLF)", pol=1),
    _spec("GICS sectors", "XLV", "Health care (XLV)", pol=1),
    _spec("GICS sectors", "XLI", "Industrials (XLI)", pol=1),
    _spec("GICS sectors", "XLE", "Energy (XLE)", pol=1),
    _spec("GICS sectors", "XLB", "Materials (XLB)", pol=1),
    _spec("GICS sectors", "XLU", "Utilities (XLU)", pol=1),
    _spec("GICS sectors", "XLRE", "Real estate (XLRE)", pol=1),
    _spec("Rates", "^IRX", "3m T-bill", unit="yield", pol=-1),
    _spec("Rates", "^FVX", "5y UST", unit="yield", pol=-1),
    _spec("Rates", "^TNX", "10y UST", unit="yield"),
    _spec("Rates", "curva", "10y − 3m", unit="spread"),
    _spec("Rates", "IEF", "IEF (7–10y)"),
    _spec("Rates", "VGIT", "VGIT (3–10y)"),
    _spec("Credit", "HYG", "HYG", pol=1),
    _spec("Credit", "KRE", "KRE", pol=1),
    _spec("FX", "DX-Y.NYB", "DXY", pol=-1),
    _spec("FX", "JPY=X", "USD/JPY"),
    _spec("FX", "EURUSD=X", "EUR/USD", dec=4),
    _spec("FX", "BRL=X", "USD/BRL", dec=4),
    _spec("FX", "MXN=X", "USD/MXN", dec=3),
    _spec("FX", "CLP=X", "USD/CLP", dec=1),
    _spec("FX", "COP=X", "USD/COP", dec=0),
    _spec("FX", "PEN=X", "USD/PEN", dec=3),
    _spec("FX", "ARS=X", "USD/ARS", dec=0),
    _spec("Commodities", "HG=F", "Copper", pol=1),
    _spec("Commodities", "GC=F", "Gold", dec=0),
    _spec("Commodities", "CL=F", "WTI"),
    _spec("Commodities", "BTC-USD", "Bitcoin", dec=0, pol=1),
]
# Components of the market rows in the page table ("Último" column).
TABLE_TICKERS = ["SPY", "XLY", "XLP", "SMH", "XHB", "IYT", "XRT", "IWM", "RSP", "KRE", "CEW", "IEF", "VGIT",
                 "DX-Y.NYB", "JPY=X", "EURUSD=X", "HG=F", "GC=F", "CL=F", "BTC-USD",
                 "BRL=X", "MXN=X", "CLP=X", "COP=X", "PEN=X", "ARS=X",
                 "EWZ", "EWJ", "VGK", "EWY", "MCHI", "EWT", "INDA", "EWW",
                 "XLK", "XLC", "XLF", "XLV", "XLI", "XLE", "XLB", "XLU", "XLRE"]

_lock = threading.Lock()
_cache = {"t": 0.0, "data": None}
# Daily closes for the 1M / YTD columns barely move intraday: one batch download every few hours.
BASES_SECONDS = 6 * 3600
_bases = {"t": 0.0, "day": None, "data": {}}


def _fetch_bases(tickers):
    """{ticker: {"m1": close ~1 month ago, "y0": last close of last year}} from daily closes."""
    import datetime as dt

    import pandas as pd
    import yfinance as yf
    today = dt.date.today()
    start = min(dt.date(today.year - 1, 12, 1), today - dt.timedelta(days=45))
    # Adjusted past closes against today's raw price = total return (matters for bond ETFs,
    # and matches the YTD of the daily table).
    df = yf.download(tickers, start=start.isoformat(), interval="1d", auto_adjust=True,
                     progress=False, threads=True)
    if df is None or df.empty:
        return {}
    close = df["Close"]
    if isinstance(close, pd.Series):
        close = close.to_frame(tickers[0])
    close.index = pd.to_datetime(close.index).tz_localize(None)
    y_start = pd.Timestamp(today.year, 1, 1)
    m_ago = pd.Timestamp(today) - pd.DateOffset(months=1)
    out = {}
    for tk in close.columns:
        s = close[tk].dropna()
        prev_year, month = s[s.index < y_start], s[s.index <= m_ago]
        out[tk] = {"y0": float(prev_year.iloc[-1]) if len(prev_year) else None,
                   "m1": float(month.iloc[-1]) if len(month) else None}
    return out


def _get_bases(tickers):
    import datetime as dt
    stale = (time.time() - _bases["t"] > BASES_SECONDS or _bases["day"] != dt.date.today()
             or not _bases["data"])
    if stale:
        try:
            data = _fetch_bases(tickers)
            if data:
                _bases.update(t=time.time(), day=dt.date.today(), data=data)
        except Exception:  # keep the old bases; the strip still shows 1D
            log.warning("druck live: bases download failed", exc_info=True)
    return _bases["data"]


def _quote(tk):
    import yfinance as yf
    try:
        t = yf.Ticker(tk)
        h = t.history(period="1d", interval="5m", auto_adjust=False)
        m = t.history_metadata or {}
        last = m.get("regularMarketPrice")
        prev = m.get("chartPreviousClose") or m.get("previousClose")
        if last is None:
            return None
        intraday = []
        if not h.empty:
            c = h["Close"].dropna()
            intraday = [[int(ts.timestamp()), round(float(v), 6)] for ts, v in c.items()]
        return {"last": float(last), "prev": float(prev) if prev else None,
                "time": int(m.get("regularMarketTime") or 0), "intraday": intraday}
    except Exception:  # one bad ticker must not sink the strip
        log.warning("druck live: quote failed for %s", tk, exc_info=True)
        return None


def _build():
    tickers = sorted({s["id"] for s in LIVE if s["id"] != "curva"} | set(TABLE_TICKERS) | {"^TNX", "^IRX"})
    with ThreadPoolExecutor(max_workers=12) as ex:
        quotes = {tk: q for tk, q in zip(tickers, ex.map(_quote, tickers)) if q}
    strip = sorted({s["id"] for s in LIVE if s["id"] != "curva"} | {"^TNX", "^IRX"})
    bases = _get_bases(strip)
    for tk, q in quotes.items():
        q.update(bases.get(tk) or {"m1": None, "y0": None})
    a, b = quotes.get("^TNX"), quotes.get("^IRX")
    if a and b:
        ib = dict(b["intraday"])
        diff = lambda k: a[k] - b[k] if a.get(k) is not None and b.get(k) is not None else None  # noqa: E731
        quotes["curva"] = {
            "last": a["last"] - b["last"],
            "prev": (a["prev"] - b["prev"]) if a["prev"] and b["prev"] else None,
            "time": min(a["time"], b["time"]),
            "intraday": [[t, round(v - ib[t], 6)] for t, v in a["intraday"] if t in ib],
            "m1": diff("m1"), "y0": diff("y0"),
        }
    return {"asof": int(time.time()), "spec": LIVE, "quotes": quotes}


class DruckLiveView(APIView):
    def get(self, request):
        with _lock:
            fresh = _cache["data"] is not None and time.time() - _cache["t"] < CACHE_SECONDS
            if not fresh:
                try:
                    data = _build()
                except Exception as e:  # Yahoo down: serve the last good payload if any
                    log.exception("druck live: build failed")
                    if _cache["data"] is None:
                        return Response({"error": f"{e.__class__.__name__}: {e}"}, status=502)
                    data = None
                if data and data["quotes"]:
                    _cache["data"], _cache["t"] = data, time.time()
            return Response(_cache["data"] or {"error": "no quotes"}, status=200 if _cache["data"] else 502)
