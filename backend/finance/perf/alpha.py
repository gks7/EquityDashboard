"""
IGF TR — return decomposition against the fund's neutral portfolio, BMA3070 Index.

BMA3070 is Bloomberg's 30/70 blend, rebalanced monthly: 30% B500T Index (US large cap, total
return) + 70% LBUSTRUU Index (US Aggregate, total return). The fund's daily return is split as

    R_fund − R_neutral = allocation + equity selection + bond selection + replica + fees/other

with three classes, equities (e), bonds (f) and cash (c), fund weights w_i at the day's open
(market value + the class's net purchases that day, over the previous NAV) and neutral weights W_i drifted from
30/70 since the last month-end:

    allocation = Σ (w_i − W_i)(B_i − B)        B_c = SOFR, W_c = 0
    selection  = C_i − w_i B_i                  C_i = class P&L / previous NAV (e and f)
    replica    = Σ W_i B_i − B                  BMA3070 vs the 30/70 rebuilt from its legs (≈ 0)
    other      = R_fund − C_e − C_f − w_c B_c   fees, cash vs SOFR, dividends not yet in the
                                                per-asset P&L, engine-vs-administrator adjustments

Days are compounded into months, and months into any period on the page, with Carino linking,
so the pieces add up exactly to R_fund − R_neutral over the period.

Bloomberg closes come from HistIndexPrice. After the last close each series is carried by the move
of a total-return ETF (IVV for B500T, AGG for LBUSTRUU, the 30/70 mix of both for BMA3070); those
months are flagged as estimated.
"""
import datetime as dt
import math

import numpy as np
import pandas as pd

NEUTRAL = 'BMA3070 Index'
EQ_LEG = 'B500T Index'
FI_LEG = 'LBUSTRUU Index'
INDEX_CODES = (NEUTRAL, EQ_LEG, FI_LEG)
W_EQ = 0.30
PROXIES = {EQ_LEG: 'IVV', FI_LEG: 'AGG'}
EQ_BUCKETS = ('Ações individuais', 'ETFs de ações')
FI_BUCKETS = ('ETFs de crédito', 'Bonds (crédito)', 'Treasuries')
EFFECTS = ['alloc', 'sel_eq', 'sel_fi', 'rep', 'other']


def load_proxies(start):
    """Adjusted (dividends reinvested) daily closes of the ETFs that carry the indices after the last
    Bloomberg upload. Returns {} when Yahoo cannot be reached; the decomposition then stops at the
    last index close."""
    try:
        import yfinance as yf
        df = yf.download(list(PROXIES.values()), start=start - dt.timedelta(days=10), auto_adjust=True,
                         progress=False, threads=False, timeout=20)
        close = df['Close'] if isinstance(df.columns, pd.MultiIndex) else df
        out = {}
        for t in PROXIES.values():
            if t in close:
                s = close[t].dropna()
                s.index = pd.to_datetime(s.index).tz_localize(None).normalize()
                if not s.empty:
                    out[t] = s.astype(float)
        return out
    except Exception:
        return {}


def mix(e, f, we=W_EQ):
    """Level of a we/(1−we) blend of two level series, rebalanced at every month-end close."""
    s = pd.concat([e, f], axis=1, keys=['e', 'f']).sort_index().ffill().dropna()
    if s.empty:
        return pd.Series(dtype=float)
    per = s.index.to_period('M')
    vals, lvl, cur = [], 1.0, per[0]
    be, bf = s.e.iloc[0], s.f.iloc[0]
    pe, pf = be, bf
    for (e_, f_), p in zip(s[['e', 'f']].itertuples(index=False), per):
        if p != cur:
            lvl, be, bf, cur = vals[-1], pe, pf, p
        vals.append(lvl * (we * e_ / be + (1 - we) * f_ / bf))
        pe, pf = e_, f_
    return pd.Series(vals, index=s.index)


def drift_weight(e, f, we=W_EQ):
    """Equity weight of the neutral at the start of each day: 30% at every month-end close, drifting
    with the legs during the month. e and f are level series on the same business-day grid."""
    s = pd.concat([e, f], axis=1, keys=['e', 'f'])
    per = s.index.to_period('M')
    base = s.shift(1).groupby(per).transform('first')          # previous month-end close
    base = base.fillna(s.iloc[0])
    ge, gf = we * s.e.shift(1) / base.e, (1 - we) * s.f.shift(1) / base.f
    return (ge / (ge + gf)).fillna(we)


def month_lags(raw, etf, min_obs=8):
    """Business days (0 or 1) by which the stored closes trail the real trading date, month by month.
    The HistIndexPrice upload changed convention over time (same-day closes until Nov/2024, next
    business day after), so one lag for the whole series is wrong. Each month takes the lag that
    clearly fits the ETF's daily moves better; months that are too sparse or unclear keep the last one."""
    from .engine import _obs_returns
    r = _obs_returns(raw.groupby(level=0).last())
    e = etf.pct_change()
    lags, prev = {}, 0
    for p, g in r.groupby(r.index.to_period('M')):
        err = {}
        for k in (0, 1):
            x = pd.concat([g, e.shift(k).reindex(g.index)], axis=1).dropna()
            if len(x) >= min_obs:
                err[k] = float((x.iloc[:, 0] - x.iloc[:, 1]).abs().median())
        if len(err) == 2:
            prev = 1 if err[1] < 0.6 * err[0] else 0 if err[0] < 0.6 * err[1] else prev
        lags[p] = prev
    return lags


def redate(raw, lags, cal=None):
    """Move each lagged close back to the trading day it was struck: the previous session in `cal`
    (the ETF's trading days, so holidays are skipped), or the previous business day without one."""
    if not lags:
        return raw
    cal = pd.DatetimeIndex(sorted(cal)) if cal is not None and len(cal) else None

    def back(d):
        if cal is not None:
            i = cal.searchsorted(d) - 1
            if 0 <= i and (d - cal[i]).days <= 7:
                return cal[i]
        return d - pd.offsets.BDay(1)
    k = [lags.get(p, 0) for p in raw.index.to_period('M')]
    idx = pd.DatetimeIndex([back(d) if n else d for d, n in zip(raw.index, k)])
    out = pd.Series(raw.values, index=idx)
    return out[~out.index.duplicated(keep='last')].sort_index()


def neutral_levels(idx, proxies, days):
    """Daily levels of BMA3070 and its two legs on `days`, plus the date of the last Bloomberg close
    and notes for the page. None when the index history is not in the database."""
    from .engine import index_with_etf
    idx = idx.copy()
    idx['date'] = pd.to_datetime(idx.date)
    raw = {c: idx[idx.asset == c].drop_duplicates('date', keep='last').set_index('date').flt_value.sort_index() for c in INDEX_CODES}
    raw = {c: s[s > 0] for c, s in raw.items()}
    if any(s.empty for s in raw.values()):
        missing = ', '.join(c for c, s in raw.items() if s.empty)
        return None, None, [f'Sem histórico de {missing} na base (HistIndexPrice): decomposição indisponível.']
    ep, fp = proxies.get(PROXIES[EQ_LEG]), proxies.get(PROXIES[FI_LEG])
    comp = mix(ep, fp) if ep is not None and fp is not None else None
    lv, info = {}, []
    if ep is not None:                                          # one upload, one convention: lags from the equity leg
        lags = month_lags(raw[EQ_LEG], ep)
        raw = {c: redate(s, lags, ep.index) for c, s in raw.items()}
        late = sorted(p for p, k in lags.items() if k)
        if late:
            info.append(f'Fechamentos Bloomberg datados 1 dia útil depois do pregão a partir de {late[0].strftime("%m/%Y")}; re-datados.')
    for code, e in ((EQ_LEG, ep), (FI_LEG, fp), (NEUTRAL, comp)):
        s, lag = index_with_etf(raw[code], e, days)
        if e is None:                                            # no proxy: stop at the last close
            s[s.index > raw[code].index.max()] = np.nan
        if lag:
            info.append(f'{code}: datas ajustadas em mais {lag} dia(s) útil(eis) pelo ETF.')
        lv[code] = s
    last = min(s.index.max() for s in raw.values())
    if comp is None:
        info.append(f'Sem preços de IVV/AGG (Yahoo): a decomposição para em {last:%d/%m/%Y}, último fechamento do índice na base.')
    elif last < days.max():
        info.append(f'Depois de {last:%d/%m/%Y} (último fechamento Bloomberg na base) o neutro segue IVV e AGG com dividendos: estimativa.')
    return pd.DataFrame(lv, index=days), last, info


def daily_effects(f, pab, lv, sofr):
    """One row per business day: fund and neutral returns and the five effects (they add up to rp − rb)."""
    days = f.index
    nav_prev = f.nav.shift(1)
    cls = np.where(pab.bucket.isin(EQ_BUCKETS), 'e', np.where(pab.bucket.isin(FI_BUCKETS), 'f', 'o'))
    g = pab.assign(cls=cls, mv=pab.mv_open.fillna(0), net=pab.net_invested.fillna(0))
    agg = g.groupby(['date', 'cls']).agg(mv=('mv', 'sum'), net=('net', 'sum'), c=('pnl', 'sum'))
    # A class's weight is its opening value plus the cash put into it that day, net of what it sold
    # that day: a switch inside the class (QQQ bought with SPY sold) leaves the weight unchanged.
    # A class that sold more than it bought keeps its opening value, since it held it until the sale.
    agg['w'] = agg.mv + agg.net.clip(lower=0)
    agg = agg[['w', 'c']].unstack('cls').reindex(days).fillna(0.0)
    col = lambda k, c: agg[(k, c)] if (k, c) in agg.columns else pd.Series(0.0, index=days)
    we, wf = col('w', 'e') / nav_prev, col('w', 'f') / nav_prev
    ce, cf = col('c', 'e') / nav_prev, col('c', 'f') / nav_prev
    wc = 1 - we - wf

    rp = f.cota.pct_change()
    b, be, bf = (lv[c].pct_change() for c in (NEUTRAL, EQ_LEG, FI_LEG))
    bc = sofr.reindex(days).ffill().pct_change().fillna(0.0) if sofr is not None else pd.Series(0.0, index=days)
    W = drift_weight(lv[EQ_LEG], lv[FI_LEG])
    We, Wf = W, 1 - W

    d = pd.DataFrame(dict(rp=rp, rb=b, be=be, bf=bf, we=we, wf=wf, ce=ce, cf=cf))
    d['alloc'] = (we - We) * (be - b) + (wf - Wf) * (bf - b) + wc * (bc - b)
    d['sel_eq'] = ce - we * be
    d['sel_fi'] = cf - wf * bf
    d['rep'] = We * be + Wf * bf - b
    d['other'] = rp - ce - cf - wc * bc
    return d.dropna(subset=['rp', 'rb', 'be', 'bf', 'alloc'])


def _k(a, b):
    return (math.log1p(a) - math.log1p(b)) / (a - b) if abs(a - b) > 1e-12 else 1 / (1 + a)


def link(rp, rb, eff):
    """Carino linking: compounded fund and neutral returns over the rows, and each effect scaled so the
    effects add up to R_fund − R_neutral exactly."""
    Rp, Rb = float((1 + rp).prod() - 1), float((1 + rb).prod() - 1)
    kt = np.array([_k(a, b) for a, b in zip(rp, rb)])
    K = _k(Rp, Rb)
    linked = (eff.mul(kt / K, axis=0)).sum()
    return Rp, Rb, linked


def monthly(d, last_close):
    rows = []
    for p, g in d.groupby(d.index.to_period('M')):
        Rp, Rb, e = link(g.rp, g.rb, g[EFFECTS])
        comp = lambda c, w: float((1 + (g[c] / g[w].where(g[w].abs() > 0.01))).fillna(1).prod() - 1)
        rows.append(dict(
            m=str(p), fund=Rp, bench=Rb, **{k: float(e[k]) for k in EFFECTS},
            eq_bm=float((1 + g.be).prod() - 1), fi_bm=float((1 + g.bf).prod() - 1),
            eq_r=comp('ce', 'we'), fi_r=comp('cf', 'wf'),
            w_eq=float(g.we.mean()), w_fi=float(g.wf.mean()),
            est=bool(last_close is not None and g.index.max() > last_close),
            days=int(len(g))))
    return rows


def compute_alpha(I, f, pab, bm):
    """Payload block for the Dashboard's attribution tab (see module docstring)."""
    days = f.index
    lv, last, info = neutral_levels(I['idx'], I.get('proxies') or {}, days)
    if lv is None:
        return dict(rows=[], info=info, neutral=NEUTRAL)
    sofr = bm['SOFR (caixa USD)'] if 'SOFR (caixa USD)' in bm else None
    d = daily_effects(f, pab, lv, sofr)
    return dict(rows=monthly(d, last), info=info, neutral=NEUTRAL, legs=dict(eq=EQ_LEG, fi=FI_LEG, w_eq=W_EQ),
                last_close=last, proxies=PROXIES)
