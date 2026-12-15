"""
IGF TR performance engine.

Builds, from data already in the database:
  * per-asset daily positions and P&L
      - up to FundConfig.perf_cutover_date: bloomberg.PositionSnapshot (old CS/Bloomberg history)
      - after it: cutover holdings + bank statement trades (trade date) + ManualLedgerEntry,
        priced with the Bloomberg Portfolio snapshots (finance.PortfolioItem), using for each
        business day the snapshot taken after the US close
  * the lead-series cota, daily
      - official daily cota (NAVPosition) while it exists, then estimated from per-asset P&L net
        of a daily management-fee accrual and a performance-fee provision above the high-water mark
      - re-scaled every month so that each month-end lands exactly on the administrator's cota
  * per-asset returns (TWR), P&L, contribution, attribution by class, benchmarks
  * reconciliation checks against the administrator report (quantities, bank cash, monthly return)

compute() returns (payload_dict, frames). The payload is what the Performance page renders and is
cached in PerformanceRun; frames feed the Excel export.
"""
import datetime as dt
import math
import os
import re

import numpy as np
import pandas as pd

from .statement import AliasMatcher, dealing_date
from .admin_report import lead_month_ends
from .custody import CUSTODY_SUFFIX
from .alpha import INDEX_CODES as ALPHA_INDEX_CODES, load_proxies, compute_alpha

FUND_POSITION_NAME = 'TOTAL RETURN'       # bloomberg.PositionSnapshot.fund icontains
NAV_FUND_NAME = 'IGFWM TOTAL RETURN'
MGMT_FEE = 0.01
PERF_FEE = 0.10
INCOME_TYPES = ('DIVIDEND', 'COUPON', 'REDEMPTION', 'AMORTIZATION')
TRADE_TYPES = ('BUY', 'SELL')
OTHER_PNL_TYPES = ('EXPENSE', 'BANK_FEE', 'BANK_INTEREST', 'OTHER_INCOME')
FEE_TYPES = ('MGMT_FEE', 'MGMT_PERF_FEE')
MESES = ['jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez']


# ───────────────────────────────────────────────────────────── helpers
def _clean(v):
    if v is None:
        return None
    if isinstance(v, (float, np.floating)):
        return None if (math.isnan(v) or math.isinf(v)) else round(float(v), 6)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, pd.Timestamp):
        return v.strftime('%Y-%m-%d')
    if isinstance(v, dt.date):
        return v.isoformat()
    return v


def bucket_of(cls, sub):
    if cls == 'Equity':
        return 'Ações individuais' if sub == 'Stock' else 'ETFs de ações'
    if sub in ('HY ETF', 'IG ETF'):
        return 'ETFs de crédito'
    if sub == 'US Treasury':
        return 'Treasuries'
    if cls == 'Fixed Income':
        return 'Bonds (crédito)'
    return 'Outros'


# Bloomberg "Type" / "Specific type" of a Portfolio row → (asset_class, sub_class) of the asset master.
_PORTFOLIO_CLASS = {
    ('Equity', 'Equity'): ('Equity', 'Stock'),
    ('Equity', 'Equity Index'): ('Equity', 'Index ETF'),
    ('Fixed Income', 'Fixed Income Index'): ('Fixed Income', 'HY ETF'),
    ('Fixed Income', 'Corporate Bonds'): ('Fixed Income', 'Corporate Bond'),
    ('Fixed Income', 'Treasury'): ('Fixed Income', 'US Treasury'),
    ('Treasury', None): ('Fixed Income', 'US Treasury'),
    ('EM Sovereign', None): ('Fixed Income', 'Sovereign Bond'),
}
_PORTFOLIO_TYPES = ('Equity', 'Fixed Income', 'Treasury', 'EM Sovereign')


def _portfolio_class(asset_type, specific_type):
    return (_PORTFOLIO_CLASS.get((asset_type, specific_type))
            or _PORTFOLIO_CLASS.get((asset_type, None))
            or (('Equity', 'Stock') if asset_type == 'Equity' else ('Fixed Income', 'Corporate Bond')))


def _portfolio_asset_id(ticker):
    """'SDHA LN EQUITY' -> 'SDHA'; 'BLK' -> 'BLK'; bond names are kept as they are."""
    t = re.sub(r'\s+(EQUITY|CORP|GOVT)$', '', ticker.strip(), flags=re.I)
    m = re.fullmatch(r'(\S+)\s+[A-Z]{2}', t)
    return m.group(1) if m else t


def register_unmatched_portfolio_assets(cutover):
    """Create an AssetAlias for every Portfolio holding (since the cutover) that matches no asset.

    After the cutover, positions are read from the Bloomberg Portfolio uploads, and a ticker with
    no AssetAlias is dropped from the cota without a trace: a new stock bought in the account
    simply never earns anything. Registering it here, before the engine loads the aliases, lets
    the purchase and its whole price history flow in on the same run. The class is a guess from
    Bloomberg's Type / Specific type, so the row is flagged ``auto_created`` for review.
    Returns the asset ids created.
    """
    from finance.models import AssetAlias, PortfolioItem

    matcher = AliasMatcher(list(AssetAlias.objects.values()))
    rows = (PortfolioItem.objects
            .filter(snapshot__date__gte=cutover, quantity__gt=0, asset_type__in=_PORTFOLIO_TYPES)
            .exclude(ticker__isnull=True).exclude(ticker='')
            .values_list('ticker', 'isin', 'asset_type', 'specific_type')
            .distinct())
    created = []
    for ticker, isin, asset_type, specific_type in rows:
        if ticker.strip().startswith('#') or matcher.from_ticker(ticker) or matcher.from_isin(isin):
            continue
        asset_id = _portfolio_asset_id(ticker)[:64]
        if not asset_id:
            continue
        cls, sub = _portfolio_class(asset_type, specific_type)
        names = [ticker.strip()] + [re.sub(r'\s+(EQUITY|CORP|GOVT)$', '', ticker.strip(), flags=re.I)]
        tickers = ','.join(dict.fromkeys(n for n in names if n and n.upper() != asset_id.upper()))
        alias, new = AssetAlias.objects.get_or_create(asset_id=asset_id, defaults=dict(
            name=asset_id, asset_class=cls, sub_class=sub, isin=(isin or '').strip()[:20],
            tickers=tickers[:255], auto_created=True))
        if new:
            created.append(asset_id)
        # Refresh the matcher so a second spelling of the same instrument is not registered twice.
        matcher = AliasMatcher(list(AssetAlias.objects.values()))
    return created


# ───────────────────────────────────────────────────────────── loading
def load_inputs(today=None):
    from finance.models import (AssetAlias, BankTransaction, ManualLedgerEntry, AdminNAVReport, FundConfig,
                                NAVPosition, PortfolioItem, HistIndexPrice)
    from bloomberg.models import PositionSnapshot

    cfg = FundConfig.get_solo()
    cutover = cfg.perf_cutover_date or dt.date(2026, 3, 24)
    register_unmatched_portfolio_assets(cutover)
    aliases = list(AssetAlias.objects.values())
    matcher = AliasMatcher(aliases)

    ps = pd.DataFrame(list(PositionSnapshot.objects.filter(fund__icontains=FUND_POSITION_NAME, date__lte=cutover).values(
        'date', 'asset_group', 'asset_ticker', 'units_close', 'amount_open', 'amount_close', 'amount_transaction',
        'pnl_dividend', 'pnl_total', 'price_close', 'avg_cost', 'currency', 'avg_price_transaction')))
    fx_info = []
    if not ps.empty:
        ps['asset_id'] = [matcher.from_ticker(t) or t for t in ps.asset_ticker]
        ps = ps_to_usd(ps, fx_info)

    man = pd.DataFrame(list(ManualLedgerEntry.objects.values()))
    if not man.empty:
        man = man.assign(is_reversal=False, source='Ajuste manual', counterparty='', desc1=man.note, desc2='', txn_no='',
                         booking_date=man.trade_date, value_date=man.trade_date, price=None, accrued=None)
    tx = pd.DataFrame(list(BankTransaction.objects.values()))
    custody = dict(used=0, stale=[], no_cash=[], cash_end=None)
    if not tx.empty:
        tx['type'] = np.where(tx.type_override.astype(str) != '', tx.type_override, tx.type)
        is_cust = tx.account.astype(str).str.endswith(CUSTODY_SUFFIX)
        cash, cust = tx[~is_cust].copy(), tx[is_cust].copy()
        cash['source'] = 'Extrato'
        used, custody = custody_fill(cash, cust, man)
        used['source'] = 'Custódia'
        tx = pd.concat([d for d in (cash, used) if not d.empty], ignore_index=True) if (len(cash) or len(used)) else cash
    led = pd.concat([d for d in (tx, man) if not d.empty], ignore_index=True) if (not tx.empty or not man.empty) else pd.DataFrame(
        columns=['trade_date', 'type', 'asset_id', 'units', 'amount', 'is_reversal', 'source', 'counterparty', 'desc1', 'desc2', 'txn_no', 'booking_date'])
    led['asset_id'] = led['asset_id'].fillna('').astype(str)
    led['units'] = led['units'].fillna(0.0).astype(float)
    led['amount'] = led['amount'].astype(float)

    items = pd.DataFrame(list(PortfolioItem.objects.filter(snapshot__isnull=False).values(
        'snapshot_id', 'snapshot__created_at', 'ticker', 'quantity', 'market_value', 'isin',
        'specific_type', 'cross_usd', 'chg_pct_1d')))
    if not items.empty:
        items = items.rename(columns={'snapshot__created_at': 'ts'})
        tmap = {(t, i): matcher.from_ticker(t) or matcher.from_isin(i) for t, i in set(zip(items.ticker, items['isin']))}
        items['asset_id'] = [tmap[(t, i)] for t, i in zip(items.ticker, items['isin'])]

    off = pd.DataFrame(list(NAVPosition.objects.filter(fund__icontains=NAV_FUND_NAME, nav_per_share__isnull=False).values(
        'date', 'nav', 'shares', 'nav_per_share', 'subscription_d0', 'redemption_d0')))
    if not off.empty:
        off = off.drop_duplicates('date', keep='last').set_index('date').sort_index()

    reps = [dict(date=r.date, lead_cota=r.lead_cota, lead_table=r.lead_table, series=r.series, holdings=r.holdings,
                 total_shares=r.total_shares, nav_closing=r.nav_closing, prev_nav_closing=r.prev_nav_closing,
                 subscriptions=r.subscriptions, prev_subscriptions=r.prev_subscriptions, nav=r.nav, mgmt_fee=r.mgmt_fee,
                 perf_fee=r.perf_fee, total_assets=r.total_assets, file_name=r.file_name)
            for r in AdminNAVReport.objects.order_by('date')]

    idx = pd.DataFrame(list(HistIndexPrice.objects.filter(
        asset__in=['SPX Index', 'CCMP Index', 'BTSISOFR Index', 'SOFRRATE Index', *ALPHA_INDEX_CODES], flt_value__isnull=False).values('date', 'asset', 'flt_value')))
    first_idx = pd.to_datetime(idx[idx.asset.isin(ALPHA_INDEX_CODES)].date).min() if not idx.empty else None
    proxies = load_proxies(first_idx.date()) if first_idx is not None and not pd.isna(first_idx) else {}

    from finance.models import ManualFundFlow
    manual_flows = {r.date: (r.subscription or 0.0) - (r.redemption or 0.0) for r in ManualFundFlow.objects.all()}

    return dict(cfg=cfg, aliases=aliases, matcher=matcher, cutover=cutover, ps=ps, led=led, items=items, off=off,
                reps=reps, idx=idx, proxies=proxies, manual_flows=manual_flows, today=today or dt.date.today(),
                fx_info=fx_info, custody=custody)


# ───────────────────────────────────────────────────────────── old base in local currency
def load_fx(ccy):
    """USD per unit of `ccy`, daily (ECB reference rates, static file). Only the frozen pre-cutover base
    needs it, so a file in the repo is enough; None when there is no file for the currency."""
    path = os.path.join(os.path.dirname(__file__), f'fx_{ccy.lower()}usd.csv')
    if not os.path.exists(path):
        return None
    s = pd.read_csv(path, parse_dates=['date']).set_index('date').iloc[:, 0].astype(float)
    return s[~s.index.duplicated()].sort_index()


def ps_to_usd(ps, info):
    """The old CS/Bloomberg base keeps prices and amounts of a non-USD listing (e.g. a Toronto listing in CAD) in its
    own currency. Convert them to USD with that day's rate; the opening amount uses the previous row's
    rate, so the P&L picks up the currency move.

    A trade on such a row can be booked in the settlement currency (USD) while the position stays in the
    local one: the base then shows a gain on the trade day that is only the currency gap. The trade's
    currency is read from its average price — closer to price_close·fx (USD) or to price_close (local).
    With tx_usd the trade in USD: pnl_usd = (pnl_raw + tx_raw)·fx_t + open_local·(fx_t − fx_prev) − tx_usd."""
    if ps.empty or 'currency' not in ps.columns:
        return ps
    ps = ps.copy()
    ps['currency'] = ps.currency.fillna('USD').replace('', 'USD').str.upper()
    sel = (ps.currency != 'USD') & (ps.asset_group != 'Cash')
    for ccy in sorted(ps.loc[sel, 'currency'].unique()):
        fx = load_fx(ccy)
        rows = ps[sel & (ps.currency == ccy)].sort_values(['asset_ticker', 'date'])
        tickers = sorted(rows.asset_ticker.unique())
        if fx is None:
            info.append(('warn', ccy, tickers))
            continue
        d = pd.to_datetime(rows.date)
        f_t = pd.Series(fx.reindex(fx.index.union(d)).ffill().bfill().reindex(d).values, index=rows.index)
        f_p = f_t.groupby(rows.asset_ticker).shift(1).fillna(f_t)
        num = lambda c: pd.to_numeric(rows[c], errors='coerce')
        open_l = num('amount_open').fillna(0.0)
        tx_raw = num('amount_transaction').fillna(0.0)
        pc = num('price_close')
        apt = num('avg_price_transaction') if 'avg_price_transaction' in rows.columns else pd.Series(np.nan, index=rows.index)
        in_usd = (apt > 0) & (pc > 0) & ((apt / (pc * f_t) - 1).abs() < (apt / pc - 1).abs())
        tx_usd = tx_raw.where(in_usd, tx_raw * f_t)
        ps.loc[rows.index, 'pnl_total'] = (num('pnl_total') + tx_raw) * f_t + open_l * (f_t - f_p) - tx_usd
        ps.loc[rows.index, 'amount_open'] = num('amount_open') * f_p
        ps.loc[rows.index, 'amount_transaction'] = tx_usd
        for c in ('amount_close', 'pnl_dividend', 'price_close', 'avg_cost'):
            ps.loc[rows.index, c] = num(c) * f_t
        ps.loc[rows.index, 'currency'] = 'USD'
        info.append(('ok', ccy, tickers))
    return ps


# ───────────────────────────────────────────────────────────── custody transaction list
def to_grid(rows, days):
    """The day grid holds business days only. A coupon or trade dated on a weekend (a coupon due on a
    Saturday) is moved to the next grid day instead of falling off the grid and out of the P&L."""
    if rows.empty:
        return rows
    grid = pd.DatetimeIndex(pd.to_datetime(list(days)))
    pos = grid.searchsorted(pd.to_datetime(rows.trade_date))
    rows = rows[pos < len(grid)].copy()
    rows['trade_date'] = [grid[i].date() for i in pos[pos < len(grid)]]
    return rows


def custody_fill(cash, cust, manual=None):
    """Pick the custody rows the cash statement does not already hold.

    A custody row is the same event as a cash-statement row when asset and kind agree and: for a trade,
    the signed units are equal and the dates within 3 days; for income, the dates within 7 days and the
    amounts close (the cash statement is net of withholding). Unmatched rows booked after the cash
    statement's last booking date fill the gap (source 'Custódia'); unmatched rows inside its period are
    not used (that would double count) and are reported. Returns (rows to use, summary)."""
    out = dict(used=0, stale=[], no_cash=[], cash_end=None)
    if cust.empty:
        return cust, out
    bd = lambda df: pd.to_datetime(df.booking_date.where(df.booking_date.notna(), df.trade_date)).dt.date
    cash_end = bd(cash).max() if len(cash) else None
    out['cash_end'] = cash_end
    grp = {'BUY': 'T', 'SELL': 'T', 'REDEMPTION': 'T', 'DIVIDEND': 'I', 'COUPON': 'I', 'AMORTIZATION': 'I'}
    cand = cash[cash.type.isin(list(grp))].copy()
    cand['g'] = cand.type.map(grp)
    cand['td'] = pd.to_datetime(cand.trade_date).dt.date
    taken = set()
    keep, stale = [], []
    cust = cust.copy()
    cust['bk'] = bd(cust)
    for i, r in cust.iterrows():
        td = pd.Timestamp(r.trade_date).date()
        if r.type not in grp:
            if r.type == 'OTHER' and (cash_end is None or r.bk > cash_end):
                out['no_cash'].append(dict(date=str(td), desc=str(r.desc1)[:90], units=float(r.units or 0)))
            continue
        c = cand[(cand.asset_id == r.asset_id) & (cand.g == grp[r.type]) & (~cand.index.isin(taken))]
        if grp[r.type] == 'T':
            c = c[((c.td - td).map(lambda x: abs(x.days)) <= 3) & ((c.units - r.units).abs() < 0.5)]
        else:
            ratio = c.amount / r.amount if r.amount else pd.Series(np.nan, index=c.index)
            c = c[((c.td - td).map(lambda x: abs(x.days)) <= 7) & ratio.between(0.6, 1.6)]
        if len(c):
            taken.add(c.index[0])
        elif cash_end is None or r.bk > cash_end:
            keep.append(i)
        else:
            stale.append(i)
    # a trade split in several fills (or booked, reversed and re-booked) may sit in the books as one manual
    # adjustment: same asset, net units equal, within 3 days → covered, not a gap
    if stale and manual is not None and len(manual):
        mt = manual[manual.type.isin(['BUY', 'SELL', 'REDEMPTION'])].copy()
        mt['td'] = pd.to_datetime(mt.trade_date).dt.date
        st = cust.loc[stale]
        st = st.assign(td=pd.to_datetime(st.trade_date).dt.date)
        for (a, d), g in st[st.type.isin(['BUY', 'SELL', 'REDEMPTION'])].groupby(['asset_id', 'td']):
            hit = mt[(mt.asset_id == a) & ((mt.td - d).map(lambda x: abs(x.days)) <= 3) & ((mt.units - g.units.sum()).abs() < 0.5)]
            if len(hit):
                stale = [i for i in stale if i not in set(g.index)]
    for i in stale:
        r = cust.loc[i]
        out['stale'].append(dict(date=str(pd.Timestamp(r.trade_date).date()), type=r.type, asset=r.asset_id,
                                 units=float(r.units or 0), amount=float(r.amount)))
    used = cust.loc[keep].drop(columns=['bk'])
    out['used'] = len(used)
    return used, out


# ───────────────────────────────────────────────────────────── prices
def snapshot_prices(items):
    """Unit value (USD) per asset per business day, from the snapshot that best reflects that day's close.
    >= 20:05 UTC -> that day's close; < 13:30 UTC -> previous business day's close; otherwise intraday."""
    if items.empty:
        return pd.DataFrame(), pd.Series(dtype=object), pd.DataFrame()
    it = items[items.asset_id.notna()].copy()
    it['ts'] = pd.to_datetime(it.ts, utc=True)
    snaps = it.groupby('snapshot_id').agg(ts=('ts', 'first'), n=('ticker', 'size'), mv=('market_value', 'sum')).reset_index()
    snaps = snaps[(snaps.n >= 10) & (snaps.mv > 1e6)]
    if snaps.empty:
        return pd.DataFrame(), pd.Series(dtype=object), pd.DataFrame()
    hm = snaps.ts.dt.hour * 60 + snaps.ts.dt.minute
    day = snaps.ts.dt.tz_convert(None).dt.normalize()
    snaps['kind'] = np.where(hm >= 20 * 60 + 5, 'close', np.where(hm < 13 * 60 + 30, 'preopen', 'intraday'))
    snaps['px_date'] = pd.to_datetime(np.where(snaps.kind == 'preopen', day - pd.offsets.BDay(1), day)).date
    snaps['rk'] = snaps.kind.map({'close': 0, 'preopen': 1, 'intraday': 2})
    snaps['tsn'] = np.where(snaps.kind == 'preopen', snaps.ts.astype('int64'), -snaps.ts.astype('int64'))
    best = snaps.sort_values(['px_date', 'rk', 'tsn']).groupby('px_date').head(1).set_index('snapshot_id')
    allq = it[it.snapshot_id.isin(best.index)].copy()
    allq['px_date'] = allq.snapshot_id.map(best.px_date)
    units = allq.groupby(['px_date', 'asset_id']).quantity.sum().unstack().fillna(0.0).sort_index()
    x = it[it.snapshot_id.isin(best.index) & (it.quantity.abs() > 0) & it.market_value.notna()].copy()
    x['px_date'] = x.snapshot_id.map(best.px_date)
    x['uv'] = x.market_value / x.quantity
    x = x[x.uv > 0]                                          # a zero mark (e.g. a matured bond still listed) is no price
    uv = x.groupby(['px_date', 'asset_id']).uv.last().unstack().sort_index()
    kind = best.set_index('px_date').kind
    uv, kind = derive_missed_closes(x, best, uv, kind)
    for c in uv.columns:                                     # feed glitches (e.g. LSE ETF quoted in pence)
        s = uv[c]
        med = s.rolling(5, center=True, min_periods=3).median()
        uv.loc[(s / med - 1).abs() > 0.25, c] = np.nan
    return uv, kind, units


# Bloomberg's CHG_PCT_1D is a like-for-like price change only for listed equities/ETFs in USD;
# a bond's 1D change is on its clean price while its unit value here is dirty.
CLOSE_FROM_CHG_TYPES = {'Equity', 'Equity Index', 'Fixed Income Index'}


def derive_missed_closes(x, best, uv, kind):
    """A day whose upload stopped before the US close (only an intraday snapshot) or that has no snapshot at all
    would be marked at a stale price, misplacing P&L between it and the next day. Its close is backed out of the
    next priced day's snapshot: price / (1 + CHG_PCT_1D), the change Bloomberg measures from that close.
    Assets this doesn't apply to keep the intraday price (or are carried forward). Derived days get kind 'derived'."""
    if not {'chg_pct_1d', 'specific_type'} <= set(x.columns) or uv.empty:
        return uv, kind
    cross = x['cross_usd'].fillna(1.0).astype(float) if 'cross_usd' in x.columns else pd.Series(1.0, index=x.index)
    chg = pd.to_numeric(x.chg_pct_1d, errors='coerce')
    ok = x.specific_type.isin(CLOSE_FROM_CHG_TYPES) & ((cross - 1).abs() < 1e-9) & chg.notna() & (chg != 0) & (chg.abs() < 50)
    rows = x[ok].assign(prev=lambda d: d.uv / (1 + pd.to_numeric(d.chg_pct_1d) / 100))
    by_day = best.reset_index().set_index('px_date')
    for d in sorted(by_day.index):
        if by_day.loc[d, 'kind'] == 'preopen':               # taken next morning: its 1D change may be d's own move
            continue
        p = (pd.Timestamp(d) - pd.offsets.BDay(1)).date()
        if kind.get(p) not in (None, 'intraday'):
            continue
        prev = rows[rows.snapshot_id == by_day.loc[d, 'snapshot_id']].groupby('asset_id').prev.last()
        if p in uv.index:                                    # sanity: an intraday mark is within 15% of the close
            cur = uv.loc[p].reindex(prev.index)
            prev = prev[cur.isna() | ((prev / cur - 1).abs() < 0.15)]
        if prev.empty:
            continue
        if p not in uv.index:
            uv.loc[p] = np.nan
        uv.loc[p, prev.index] = prev.values
        kind.loc[p] = 'derived'
    return uv.sort_index(), kind.sort_index()


# ───────────────────────────────────────────────────────────── positions & P&L
def period_a(ps):
    if ps.empty:
        return pd.DataFrame()
    x = ps[ps.asset_group != 'Cash']
    g = x.groupby(['date', 'asset_id']).agg(units=('units_close', 'sum'), mv_open=('amount_open', 'sum'),
                                             mv_close=('amount_close', 'sum'), net_invested=('amount_transaction', 'sum'),
                                             income=('pnl_dividend', 'sum'), pnl=('pnl_total', 'sum'),
                                             price=('price_close', 'last')).reset_index()
    g['price'] = np.where(g.units.abs() > 0, g.mv_close / g.units.replace(0, np.nan), g.price)
    g['source'] = 'Histórico CS/Bloomberg'
    return g


COUPON_RX = __import__('re').compile(r'^\S.*?\s(\d+(?:\.\d+)?)\s+(\d{2})/(\d{2})/(\d{2,4})$')


def coupon_schedule(asset_id, sub_class, start, end):
    """Expected semi-annual coupon dates (next business day) between start and end for a fixed-rate bond
    named like 'PEMEX 5.95 01/28/31'. Returns (rate %, [dates]). Perpetuals, zeros and sovereign
    step-ups are skipped."""
    if sub_class not in ('Corporate Bond', 'US Treasury'):
        return 0.0, []
    m = COUPON_RX.match(asset_id or '')
    if not m:
        return 0.0, []
    rate, mm, dd = float(m.group(1)), int(m.group(2)), int(m.group(3))
    if rate <= 0:
        return 0.0, []
    out = []
    for y in range(start.year, end.year + 1):
        for mth in sorted({mm, (mm + 6 - 1) % 12 + 1}):
            try:
                d = dt.date(y, mth, min(dd, 28 if mth == 2 else 30 if mth in (4, 6, 9, 11) else 31))
            except ValueError:
                continue
            while d.weekday() >= 5:
                d += dt.timedelta(days=1)
            if start < d <= end:
                out.append(d)
    return rate, out


BOND_SUBS = ('Corporate Bond', 'US Treasury', 'Sovereign Bond')


def maturity_of(asset_id, sub_class):
    """Final maturity of a bond named like 'PEMEX 5.95 01/28/31' (None for perpetuals and other names)."""
    if sub_class not in BOND_SUBS:
        return None
    m = COUPON_RX.match(asset_id or '')
    if not m:
        return None
    y = int(m.group(4))
    try:
        return dt.date(y + 2000 if y < 100 else y, int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def bond_face_scale(I, q, uv, trades, cutover):
    """An amortizing bond can carry a count that is not its current face in both bases (the old base and the
    Portfolio upload kept counting units after amortizations). The administrator values the current face: at
    its first report after the cutover, a bond worth >5% (and >US$ 5k) more or less here than there, with no
    trade in between, gets its quantity scaled to the administrator's value. Returns {asset: factor}."""
    I['qty_rescaled'] = []
    reps = [r for r in I.get('reps') or [] if r['date'] > cutover and r['date'] in q.index]
    if not reps:
        return {}
    rep = reps[0]; rd = rep['date']
    adm = {}
    for h in rep.get('holdings') or []:
        if h.get('section') != 'BONDS' or not h.get('isin'):
            continue
        aid = I['matcher'].from_isin(h['isin'])
        if aid:
            c, d = adm.get(aid, (0.0, 0.0))
            v = float(h.get('value') or 0.0)
            adm[aid] = (c + v, d + v + float(h.get('accrued') or 0.0))
    traded = set(trades[(trades.trade_date > cutover) & (trades.trade_date <= rd)].asset_id)
    out = {}
    for a, (clean, dirty) in adm.items():
        if a not in q.columns or a in traded or clean <= 0 or pd.isna(uv.loc[rd, a]):
            continue
        mine = float(q.loc[rd, a] * uv.loc[rd, a])
        v = min((clean, dirty), key=lambda x: abs(mine - x))      # the mark here may be clean or dirty
        if mine > 0 and abs(mine / v - 1) > 0.05 and abs(mine - v) > 5000:
            out[a] = v / mine
            I['qty_rescaled'].append(dict(asset=a, date=str(rd), units=float(q.loc[rd, a]), units_new=float(q.loc[rd, a] * v / mine),
                                          mv=mine, mv_admin=v))
    return out


def period_b(I, uv_site, units_site=None):
    ps, led, cutover, today = I['ps'], I['led'], I['cutover'], I['today']
    days = list(pd.bdate_range(cutover, today).date)
    h0 = ps[(ps.date == cutover) & (ps.asset_group != 'Cash')].groupby('asset_id').units_close.sum() if not ps.empty else pd.Series(dtype=float)
    avg0 = ps[(ps.date == cutover)].groupby('asset_id').avg_cost.last() if not ps.empty else pd.Series(dtype=float)
    post = led[(pd.to_datetime(led.trade_date).dt.date > cutover)].copy()
    post['trade_date'] = pd.to_datetime(post.trade_date).dt.date
    post = post[post.trade_date <= today]
    post = to_grid(post, days)
    trades = post[post.type.isin(TRADE_TYPES + ('REDEMPTION',)) & (post.asset_id != '')]
    income = post[post.type.isin(INCOME_TYPES) & (post.asset_id != '')]
    # Statement coverage (cash statement + custody transaction list): after its last date, positions come
    # from the Portfolio uploads
    stmt = led[led.source.isin(['Extrato', 'Custódia'])] if 'source' in led.columns else led.iloc[0:0]
    ledger_end = max(pd.to_datetime(stmt.trade_date).dt.date.max(), cutover) if len(stmt) else cutover
    cash_stmt = led[led.source == 'Extrato'] if 'source' in led.columns else led.iloc[0:0]
    I['ledger_end'] = ledger_end
    I['cash_end'] = max(pd.to_datetime(cash_stmt.trade_date).dt.date.max(), cutover) if len(cash_stmt) else cutover
    use_snap = units_site is not None and not units_site.empty and ledger_end < today
    if use_snap:
        snap_assets = set(units_site.columns[(units_site[units_site.index > ledger_end].abs() > 0).any()]) if (units_site.index > ledger_end).any() else set()
    else:
        snap_assets = set()
    assets = sorted(set(h0[h0.abs() > 0].index) | set(trades.asset_id) | set(income.asset_id) | snap_assets)
    if not assets:
        return pd.DataFrame(), {}, []

    # quantities, with sells/redemptions clamped at the position (a bond sold at original face after
    # amortisations, or a maturity booked for the full face, closes the position)
    def build_q(scale):
        # an amortization pays back face at par: the bond's quantity (face) drops by the cash received
        am = income[income.type == 'AMORTIZATION'].groupby(['trade_date', 'asset_id']).amount.sum()
        unit_flow = trades.groupby(['trade_date', 'asset_id']).units.sum().sub(am, fill_value=0.0)
        q_rows, cur = [], {a: float(h0.get(a, 0.0)) * scale.get(a, 1.0) for a in assets}
        warnings = []
        for d in days:
            if d > cutover:
                for a in assets:
                    u = float(unit_flow.get((d, a), 0.0))
                    if u:
                        new = cur[a] + u
                        if u < 0 and new < -1e-6 and cur[a] > 0:
                            new = 0.0
                        elif new < -1e-6:
                            warnings.append(f'{a}: venda em {d:%d/%m/%Y} sem posição suficiente')
                        cur[a] = new
            q_rows.append(dict(cur))
        q = pd.DataFrame(q_rows, index=days)[assets]
        q[q.abs() < 1e-6] = 0.0
        snap_days_after = []
        if use_snap:
            us = units_site.reindex(columns=assets).fillna(0.0)
            for a, k in scale.items():
                us[a] = us[a] * k
            snap_days_after = [d for d in us.index if ledger_end < d <= today]
            last = q.loc[ledger_end].copy() if ledger_end in q.index else q.iloc[0].copy()
            for d in days:
                if d <= ledger_end:
                    continue
                if d in us.index:
                    last = us.loc[d].copy()
                q.loc[d] = last.values
        redemptions_est = []
        if use_snap:
            # A Portfolio upload can keep listing a bond after it has been paid off (and later mark it at zero).
            # Redeemed in the statement -> stays closed; past its maturity -> closed, redeemed at par on that date.
            after = [d for d in days if d > ledger_end]
            ainfo = {a['asset_id']: a for a in I['aliases']}
            redeemed = trades[trades.type == 'REDEMPTION'].groupby('asset_id').trade_date.max()
            prev = q.shift(1)
            for a in assets:
                if a in redeemed.index and redeemed[a] <= ledger_end and ledger_end in q.index and q.loc[ledger_end, a] == 0:
                    q.loc[after, a] = 0.0
                    continue
                mat = maturity_of(a, ainfo.get(a, {}).get('sub_class', ''))
                dm = [d for d in after if mat is not None and d >= mat]
                if dm:
                    face = float(prev.loc[dm[0], a])
                    q.loc[dm, a] = 0.0
                    if face > 0:
                        redemptions_est.append((dm[0], a, face))
        return q, warnings, snap_days_after, redemptions_est

    q, warnings, snap_days_after, redemptions_est = build_q({})

    ex = trades[trades.type.isin(TRADE_TYPES) & (trades.units != 0) & (~trades.is_reversal.astype(bool))].copy()
    ex['px'] = (-ex.amount / ex.units).abs()
    ex_px = ex.groupby(['trade_date', 'asset_id']).px.mean().unstack()
    uv = uv_site.reindex(columns=assets) if not uv_site.empty else pd.DataFrame(columns=assets)
    jumps = []
    if not ps.empty:
        old = ps[ps.date == cutover].assign(uv=lambda d: d.amount_close / d.units_close.replace(0, np.nan)).groupby('asset_id').uv.last()
        # the two bases should agree on the price at the cutover; a big gap (wrong currency, clean vs
        # dirty price, a bad mark) moves value between the bases without passing through any P&L
        later = uv[uv.index > cutover].dropna(how='all')
        if len(later):
            nxt = later.iloc[0]
            for a, p0 in old.dropna().items():
                p1 = nxt.get(a)
                if p0 and p1 and np.isfinite(p1) and abs(p1 / p0 - 1) > 0.05:
                    jumps.append(dict(asset=a, old=float(p0), new=float(p1), chg=float(p1 / p0 - 1),
                                      value=float((p1 - p0) * float(h0.get(a, 0.0)))))
        if cutover not in uv.index or uv.loc[cutover].isna().all():
            uv.loc[cutover] = old.reindex(assets)
    I['cutover_jumps'] = jumps
    uv = uv.combine_first(ex_px.reindex(columns=assets)) if not ex_px.empty else uv
    uv = uv.reindex(sorted(set(uv.index) | set(days))).ffill().bfill().reindex(days)
    scale = bond_face_scale(I, q, uv, trades, cutover)
    if scale:
        q, warnings, snap_days_after, redemptions_est = build_q(scale)
    mv = (q * uv).fillna(0.0)
    cash = trades[trades.type.isin(TRADE_TYPES) & (trades.trade_date <= ledger_end)].groupby(['trade_date', 'asset_id']).amount.sum().unstack()
    net_inv = (-cash).reindex(index=days, columns=assets).fillna(0.0) if cash is not None and len(cash) else pd.DataFrame(0.0, index=days, columns=assets)
    inc = income.groupby(['trade_date', 'asset_id']).amount.sum().unstack().reindex(index=days, columns=assets).fillna(0.0)
    coupons_est = []
    if use_snap:
        # after the statement: trades inferred from the change in Portfolio quantities, at that day's price
        after = [d for d in days if d > ledger_end]
        dq = q.diff().loc[after]
        net_inv.loc[after] = (dq * uv.loc[after]).fillna(0.0).values
        st = dq.stack()
        I['inferred_trades'] = [(d, a, float(u), float(uv.loc[d, a]) if pd.notna(uv.loc[d, a]) else None)
                                for (d, a), u in st[st.abs() > 0.5].items()
                                if not any(r[0] == d and r[1] == a for r in redemptions_est)]
        # coupons are not in any upload: credit the scheduled coupon (the dirty price drops on the ex-date)
        info = {a['asset_id']: a for a in I['aliases']}
        for a in assets:
            rate, dates = coupon_schedule(a, info.get(a, {}).get('sub_class', ''), ledger_end, today)
            for d in dates:
                if d in q.index:
                    face = float(q.shift(1).loc[d, a]) if d != days[0] else float(q.loc[d, a])
                    if face > 0 and not (inc.loc[d, a] > 0):
                        amt = face * rate / 100 / 2
                        inc.loc[d, a] += amt
                        coupons_est.append((d, a, amt))
        for d, a, face in redemptions_est:                   # principal at par, not a sale at the day's mark
            par = 100.0 if float(uv[a].median()) > 10 else 1.0
            net_inv.loc[d, a] = 0.0
            inc.loc[d, a] += face * par
    I['coupons_est'] = coupons_est
    I['redemptions_est'] = redemptions_est
    mv_open = mv.shift(1)
    mv_open.iloc[0] = mv.iloc[0]
    pnl = mv - mv_open - net_inv + inc
    long = pd.concat([fr.stack(future_stack=True).rename(n) for fr, n in ((q, 'units'), (uv, 'price'), (mv, 'mv_close'), (mv_open, 'mv_open'),
                                                               (net_inv, 'net_invested'), (inc, 'income'), (pnl, 'pnl'))], axis=1).reset_index()
    long.columns = ['date', 'asset_id'] + list(long.columns[2:])
    long = long[(long.date > cutover) & ((long.mv_close.abs() > 0) | (long.mv_open.abs() > 0) | (long.net_invested != 0) | (long.income != 0))]
    long['source'] = 'Extrato + preços Bloomberg'

    # average cost rolled forward from the cutover (buys update, sells keep)
    avg = {a: (float(avg0[a]) if a in avg0.index and pd.notna(avg0[a]) else np.nan) for a in assets}
    held = {a: float(h0.get(a, 0.0)) for a in assets}
    for _, t in ex.sort_values('trade_date').iterrows():
        a = t.asset_id
        if t.units > 0:
            base = (avg[a] if not np.isnan(avg[a]) else 0.0) * max(held[a], 0.0)
            held[a] += t.units
            avg[a] = (base - t.amount) / held[a] if held[a] else np.nan
        else:
            held[a] = max(0.0, held[a] + t.units)
    return long, avg, warnings


# ───────────────────────────────────────────────────────────── fund cota
def engine_returns(nav0, cota0, pnl_by_day, other_by_day, subs_by_deal, start, end, hwm):
    days = list(pd.bdate_range(start, end).date)
    nav, cota, prov = nav0, cota0, 0.0
    prev = start - dt.timedelta(days=1)
    while prev.weekday() >= 5:
        prev -= dt.timedelta(days=1)
    rows = []
    for d in days:
        g = float(pnl_by_day.get(d, 0.0)) + float(other_by_day.get(d, 0.0))
        mg = nav * MGMT_FEE * (d - prev).days / 360.0     # administrator: 1% a.a. Act/360 on base NAV
        pre = nav + g - mg + prov
        c_pre = cota * pre / nav
        prov_new = (c_pre - hwm) / c_pre * pre * PERF_FEE if c_pre > hwm else 0.0
        post = pre - prov_new
        r = post / nav - 1
        cota *= 1 + r
        flow = float(subs_by_deal.get(d, 0.0))
        nav = post + flow
        rows.append(dict(date=d, ret=r, gross_pnl=g, mgmt_fee=mg, perf_provision=prov_new))
        prov, prev = prov_new, d
    return pd.DataFrame(rows).set_index('date') if rows else pd.DataFrame(columns=['ret'])


def anchored(daily_ret, anchors):
    r = daily_ret.sort_index()
    out, adj = {}, []
    a_dates = sorted(anchors.index)
    out[a_dates[0]] = anchors[a_dates[0]]
    for i, a0 in enumerate(a_dates):
        a1 = a_dates[i + 1] if i + 1 < len(a_dates) else None
        seg = r[(r.index > a0) & ((r.index <= a1) if a1 else True)]
        if seg.empty:
            continue
        c = (1 + seg.fillna(0)).cumprod()
        base = anchors[a0]
        if a1 is not None and a1 in c.index:
            k = (anchors[a1] / base) / c.iloc[-1]
            tau = np.arange(1, len(c) + 1) / len(c)
            path = base * c.values * k ** tau
            adj.append(dict(month_end=a1, est=float(c.iloc[-1] - 1), off=float(anchors[a1] / base - 1),
                            bps=float((c.iloc[-1] - anchors[a1] / base) * 1e4)))
        else:
            path = base * c.values
        out.update(dict(zip(c.index, path)))
    return pd.Series(out).sort_index(), adj


def hwm_from(anchors, cfg_hwm):
    """High-water mark = max(config, lead cota at every past crystallisation month-end: May and November)."""
    h = cfg_hwm or 0.0
    for d, v in anchors.items():
        if d.month in (5, 11) and v:
            h = max(h, float(v))
    return h


# ───────────────────────────────────────────────────────────── main
def compute(today=None):
    I = load_inputs(today)
    cfg, off, reps, led, today = I['cfg'], I['off'], I['reps'], I['led'], I['today']
    if off.empty:
        raise ValueError('Sem histórico oficial de cota (NAVPosition) — nada a calcular.')

    uv_site, kinds, units_site = snapshot_prices(I['items'])
    pa = period_a(I['ps'])
    pb, avg_cost, warnings = period_b(I, uv_site, units_site)
    pab = pd.concat([d for d in (pa, pb) if not d.empty], ignore_index=True)
    pab['date'] = pd.to_datetime(pab.date)
    info = {a['asset_id']: a for a in I['aliases']}
    pab['bucket'] = [bucket_of(info.get(a, {}).get('asset_class', 'Other'), info.get(a, {}).get('sub_class', '')) for a in pab.asset_id]

    # ── subscriptions: administrator figures where a report exists, otherwise bank receipts by dealing date
    subs = led[led.type == 'SUBSCRIPTION'].copy()
    subs['dealing'] = [dealing_date(d) for d in subs.trade_date]
    bank_subs = subs.groupby('dealing').amount.sum()
    admin_subs = {}
    for rep in reps:
        if rep.get('subscriptions') is not None:
            admin_subs[rep['date']] = rep['subscriptions'] or 0.0
        if rep.get('prev_subscriptions') is not None:
            pme = (pd.Timestamp(rep['date']) - pd.offsets.BMonthEnd(1)).date()
            admin_subs.setdefault(pme, rep['prev_subscriptions'] or 0.0)
    subs_by_deal = dict(bank_subs)
    for d, v in I.get('manual_flows', {}).items():          # IGF TR page "Captações e Resgates (manual)"
        subs_by_deal[d] = subs_by_deal.get(d, 0.0) + v
    subs_by_deal.update({d: v for d, v in admin_subs.items() if v})

    # ── anchors: official month-ends (NAVPosition before the admin reports, admin lead series after)
    o = off[off.index >= off.index.min()]
    o_ret = (o.nav_per_share / o.nav_per_share.shift(1) - 1).dropna()
    last_off = o.index.max()
    adm_me = lead_month_ends(reps)
    first_adm = min(adm_me) if adm_me else None
    me = o.groupby(pd.to_datetime(o.index).to_period('M')).nav_per_share.last()
    me_dates = [max(d for d in o.index if pd.Timestamp(d).to_period('M') == p) for p in me.index]
    anchors = pd.Series(me.values, index=me_dates)
    if first_adm:
        anchors = anchors[anchors.index < first_adm]
        anchors = pd.concat([anchors, pd.Series(adm_me)])
    anchors = pd.concat([pd.Series({o.index.min(): float(o.nav_per_share.iloc[0])}), anchors])
    anchors = anchors[~anchors.index.duplicated(keep='last')].sort_index()
    hwm = hwm_from({d: v for d, v in anchors.items()}, cfg.high_water_mark)

    pnl_day = pab.groupby(pab.date.dt.date).pnl.sum()
    other = led[led.type.isin(OTHER_PNL_TYPES)].copy()
    other_day = other.groupby(pd.to_datetime(other.trade_date).dt.date).amount.sum() if not other.empty else pd.Series(dtype=float)
    eng = engine_returns(float(o.nav.iloc[-1]), float(o.nav_per_share.iloc[-1]), pnl_day, other_day, subs_by_deal,
                         last_off + dt.timedelta(days=1), today, hwm)
    daily_ret = pd.concat([o_ret, eng.ret]) if not eng.empty else o_ret
    daily_ret = daily_ret[~daily_ret.index.duplicated(keep='first')]
    cota, adj = anchored(daily_ret, anchors)
    f = pd.DataFrame({'cota': cota})
    f['estimated'] = [d > max(anchors.index) for d in f.index]
    f['official_daily'] = [d <= last_off for d in f.index]

    # shares and NAV: official daily while it exists, then admin month-end totals, then carried + subscriptions
    rep_by_date = {r['date']: r for r in reps}
    shares, navs, sub_col = [], [], []
    sh = float(o.shares.iloc[-1]); nav_base_d, nav_base = last_off, float(o.nav.iloc[-1])
    for d in f.index:
        if d <= last_off:
            shares.append(float(o.shares.get(d, np.nan))); navs.append(float(o.nav.get(d, np.nan)))
            sub_col.append(float(o.subscription_d0.get(d) or 0.0))
            continue
        flow = float(subs_by_deal.get(d, 0.0))
        rep = rep_by_date.get(d)
        prev_c = f.cota.loc[:d].iloc[-2] if len(f.cota.loc[:d]) > 1 else f.cota[d]
        if rep and rep.get('total_shares'):
            sh = float(rep['total_shares'])
        elif flow:
            sh += flow / prev_c
        nav_est = nav_base * f.cota[d] / f.cota[nav_base_d] + 0.0
        if rep and rep.get('nav_closing'):
            nav_d = float(rep['nav_closing'])
        else:
            nav_d = nav_est + flow
        if flow or rep:
            nav_base_d, nav_base = d, nav_d
        shares.append(sh); navs.append(nav_d); sub_col.append(flow)
    f['shares'], f['nav'], f['subscription'] = shares, navs, sub_col
    f.index = pd.to_datetime(f.index)

    # ── per-asset analytics
    nav_prev = f.nav.shift(1)
    pab['contrib'] = pab.pnl / pab.date.map(nav_prev)
    den = pab.mv_open.fillna(0) + pab.net_invested.clip(lower=0).fillna(0)
    pab['ret'] = np.where(den > 1000, pab.pnl / den.replace(0, np.nan), 0.0)
    pab['ret'] = pab.ret.clip(-0.5, 0.5).fillna(0.0)

    bm = benchmarks(I['idx'], pab, f.index.min(), f.index.max())
    I['bench_info'] = bm.attrs.get('info', [])
    payload, frames = build_payload(I, f, pab, bm, anchors, adj, eng, subs, subs_by_deal, avg_cost, kinds, hwm, warnings)
    try:
        payload['alpha'] = _jsonify(compute_alpha(I, f, pab, bm))
    except Exception as e:                      # the decomposition must never take the page down
        payload['alpha'] = dict(rows=[], info=[f'Decomposição vs neutro falhou: {e}'], neutral='BMA3070 Index')
    return payload, frames


def _obs_returns(s):
    """Daily returns only between two consecutive observed values (gaps and repeated values -> NaN)."""
    r = s / s.shift(1) - 1
    r[s.isna() | s.shift(1).isna()] = np.nan
    return r.where(r != 0)


def index_lag(a, e, max_lag=2, min_obs=30):
    """Business days by which the index series is dated late versus the ETF (0 = aligned).
    The legacy HistIndexPrice table stores some closes on the next business day; the ETF prices
    (Portfolio snapshots) carry the real trading date. A lag is only adopted when it clearly beats 0."""
    re_ = _obs_returns(e)
    errs = {}
    for k in range(-max_lag, max_lag + 1):
        x = pd.concat([_obs_returns(a.shift(-k)), re_], axis=1, keys=['i', 'e']).dropna()
        if len(x) >= min_obs:
            errs[k] = float((x.i - x.e).abs().median())
    if not errs or 0 not in errs:
        return 0
    best = min(errs, key=errs.get)
    return best if best != 0 and errs[best] < 0.5 * errs[0] else 0


def index_with_etf(a_raw, e_raw, days):
    """Price index on business days: index closes re-dated to the ETF's trading dates, and every
    day without an index close (gaps, holidays, after the last upload) carried by the ETF's move
    since the last index close. Returns (series, lag_in_business_days)."""
    span = pd.bdate_range(min(days.min(), a_raw.index.min()), days.max())
    a = a_raw.groupby(level=0).last()
    a = a[a.ne(a.shift(1))].reindex(span)          # a close repeated from the day before is a stale value, not a close
    if e_raw is None or e_raw.empty:
        return a.ffill().reindex(days), 0
    e = e_raw.groupby(level=0).last().reindex(span.union(e_raw.index)).ffill().reindex(span)
    lag = index_lag(a, e)
    if lag:
        a = a.shift(-lag)
    obs = a.notna()
    # Gap days are carried from an anchor: a day with an index close AND a fresh ETF price (an ETF
    # price repeated from the day before is stale and would bend the level). Previous anchor first,
    # the next one for days before the first anchor.
    good = obs & e.notna() & e.ne(e.shift(1))
    if not good.any():
        good = obs
    anchors = pd.Series(span.where(good.values), index=span)
    p_date = anchors.ffill().fillna(anchors.bfill())
    pd_idx = pd.DatetimeIndex(p_date.values)
    a_at_p = pd.Series(a.reindex(pd_idx).values, index=span)
    e_at_p = pd.Series(e.reindex(pd_idx).values, index=span)
    carried = a_at_p * e / e_at_p
    out = a.where(obs, carried).fillna(a.ffill())
    return out.reindex(days), lag


def benchmarks(idx, pab, start, end):
    days = pd.bdate_range(start, end)
    out, info = {}, []
    if idx.empty:
        return pd.DataFrame(index=days)
    idx = idx.copy(); idx['date'] = pd.to_datetime(idx.date)
    for name, code, etf in [('S&P 500', 'SPX Index', 'SPY'), ('Nasdaq Composite', 'CCMP Index', 'QQQ')]:
        a = idx[idx.asset == code].drop_duplicates('date').set_index('date').flt_value.sort_index()
        if a.empty:
            continue
        e = pab[pab.asset_id == etf].drop_duplicates('date', keep='last').set_index('date').price.sort_index()
        e = e[e > 0]
        out[name], lag = index_with_etf(a, e, days)
        if lag:
            info.append(f"{code} veio datado {lag} dia(s) útil(eis) depois do pregão; re-datado pelo {etf}. "
                        f"Dias sem fechamento do índice seguem a variação do {etf}.")
    s = idx[idx.asset == 'BTSISOFR Index'].drop_duplicates('date').set_index('date').flt_value.sort_index()
    r = idx[idx.asset == 'SOFRRATE Index'].drop_duplicates('date').set_index('date').flt_value.sort_index()
    if not s.empty:
        last = s.index.max(); rate = (r.iloc[-1] / 100) if not r.empty else 0.04
        s = s.reindex(days.union(s.index)).ffill().reindex(days)
        for d in s.index[s.index > last]:
            s[d] = s[last] * (1 + rate) ** ((d - last).days / 360)
        out['SOFR (caixa USD)'] = s
    df = pd.DataFrame(out, index=days)
    df.attrs['info'] = info
    return df


def history_cost(g):
    """Average cost per unit from the fund's own position history: units added are valued at the cash
    paid that day (net_invested) or, without it, at that day's price; sales keep the average."""
    d = g.groupby('date').agg(units=('units', 'sum'), price=('price', 'last'), ni=('net_invested', 'sum')).sort_index()
    units = cost = 0.0
    for u, p, ni in zip(d.units.fillna(0.0), d.price, d.ni.fillna(0.0)):
        du = u - units
        if du > 1e-9:
            paid = ni if ni > 0 and p and math.isfinite(p) and 0.8 < ni / (du * p) < 1.25 else (du * p if p and math.isfinite(p) else np.nan)
            cost += paid
        elif du < -1e-9 and units > 0:
            cost *= max(u, 0.0) / units
        units = u
        if units <= 1e-9:
            units = cost = 0.0
    return float(cost / units) if units > 1e-9 and math.isfinite(cost) else None


def plausible_cost(cost, prices, tol=0.15):
    """Average cost per unit, or None when it cannot be an average of the prices seen while the asset
    was held (e.g. a wrong column read from the administrator report)."""
    if cost is None or not isinstance(cost, (int, float)) or not math.isfinite(cost) or cost <= 0:
        return None
    px = pd.to_numeric(prices, errors='coerce').dropna()
    px = px[px > 0]
    if px.empty:
        return float(cost)
    return float(cost) if (1 - tol) * px.min() <= cost <= (1 + tol) * px.max() else None


def _twr(r):
    return float((1 + r).prod() - 1) if len(r) else None


def sleeve(pab, mask):
    g = pab[mask].groupby('date').agg(pnl=('pnl', 'sum'), mo=('mv_open', 'sum'), ni=('net_invested', lambda s: s.clip(lower=0).sum()))
    den = g.mo + g.ni
    return (g.pnl / den.where(den > 1000)).fillna(0).clip(-0.2, 0.2)


def build_payload(I, f, pab, bm, anchors, adj, eng, subs, subs_by_deal, avg_cost, kinds, hwm, warnings):
    today = f.index.max()
    s = f.cota
    ye = pd.Timestamp(today.year - 1, 12, 31)
    base_ytd = s[s.index <= ye].iloc[-1] if (s.index <= ye).any() else s.iloc[0]
    base_mtd = s[s.index < today.replace(day=1)].iloc[-1]
    base_12m = s[s.index <= today - pd.DateOffset(years=1)]
    r = s.pct_change().dropna()
    years = (s.index[-1] - s.index[0]).days / 365.25
    dd = s / s.cummax() - 1
    kpi = dict(cota=float(s.iloc[-1]), date=today, mtd=float(s.iloc[-1] / base_mtd - 1), ytd=float(s.iloc[-1] / base_ytd - 1),
               m12=float(s.iloc[-1] / base_12m.iloc[-1] - 1) if len(base_12m) else None, itd=float(s.iloc[-1] / s.iloc[0] - 1),
               ann=float((s.iloc[-1] / s.iloc[0]) ** (1 / years) - 1) if years > 0.5 else None, vol=float(r.std() * np.sqrt(252)),
               maxdd=float(dd.min()), maxdd_date=dd.idxmin(), nav=float(f.nav.iloc[-1]), shares=float(f.shares.iloc[-1]),
               hwm=hwm, inception=s.index[0])
    official_last = max(anchors.index)

    # monthly table
    me = s.resample('ME').last()
    mr = me.pct_change().iloc[1:]
    sleeves = pd.DataFrame({
        'Livro de ações': sleeve(pab, pab.bucket.isin(['Ações individuais', 'ETFs de ações'])),
        'Ações individuais': sleeve(pab, pab.bucket == 'Ações individuais'),
        'Crédito': sleeve(pab, pab.bucket.isin(['ETFs de crédito', 'Bonds (crédito)'])),
    })
    months = []
    for p, v in mr.items():
        row = {'m': p.strftime('%Y-%m'), 'Fundo': v}
        for name in bm.columns:
            b = bm[name]
            e1 = b[b.index <= p].dropna(); e0 = b[b.index <= p - pd.offsets.MonthEnd(1)].dropna()
            row[name] = float(e1.iloc[-1] / e0.iloc[-1] - 1) if len(e1) and len(e0) else None
        for name in sleeves.columns:
            sl = sleeves[name]; sl = sl[(sl.index > p - pd.offsets.MonthEnd(1)) & (sl.index <= p)]
            row[name] = _twr(sl) if len(sl) else None
        months.append(row)

    # per-asset summary
    last_day = pab.date.max()
    ytd0 = ye
    info = {a['asset_id']: a for a in I['aliases']}
    adm_cost = {}
    if I['reps']:
        for h in I['reps'][-1]['holdings']:
            aid = I['matcher'].from_isin(h.get('isin')) if h.get('isin') else None
            if aid and h.get('qty') and h.get('cost') and h['section'] in ('EQUITIES', 'BONDS'):
                adm_cost[aid] = h['cost'] / h['qty']
    spx = bm['S&P 500'] if 'S&P 500' in bm else None

    def spx_ret(a, b):
        if spx is None:
            return None
        # base = close on or before the window start (the 12/31 close for the year), like the asset returns
        s0 = spx[spx.index <= a].dropna()
        s1 = spx[spx.index <= b].dropna()
        if s0.empty:
            s0 = spx[spx.index >= a].dropna().iloc[:1]
        return float(s1.iloc[-1] / s0.iloc[-1] - 1) if len(s0) and len(s1) and s1.index[-1] > s0.index[-1] else None

    assets, cost_flags = [], []
    I['cost_flags'] = cost_flags
    for a, g in pab.groupby('asset_id'):
        g = g.sort_values('date')
        held = g[(g.mv_close.abs() > 0) | (g.mv_open.abs() > 0)]
        if held.empty:
            continue
        first, last = held.date.min(), held.date.max()
        lr = g[g.date == last_day]
        is_open = len(lr) and abs(float(lr.mv_close.sum())) > 0
        ytd = g[g.date > ytd0]; mtd = g[g.date >= last_day.replace(day=1)]
        m3 = g[g.date > last_day - pd.DateOffset(months=3)]
        ai = info.get(a, {})
        price = float(lr.price.iloc[-1]) if is_open else None
        px_held = g[g.date >= first].price
        cost = plausible_cost(adm_cost.get(a), px_held)
        if cost is None:
            cost, src = plausible_cost(history_cost(g), px_held), 'pelo histórico de posições do fundo'
            if cost is None:
                cost, src = plausible_cost(avg_cost.get(a) if isinstance(avg_cost, dict) else None, px_held), 'médio da base antiga'
            if is_open and a in adm_cost:
                cost_flags.append(f"{a}: custo do administrador {adm_cost[a]:,.2f} fora da faixa de preços desde a entrada; "
                                  + (f"usando o custo {src} ({cost:,.2f})" if cost is not None else 'custo omitido'))
        idxs = (1 + g[g.date >= first].ret).cumprod()
        wk = idxs.groupby(g[g.date >= first].date.dt.to_period('W')).last()
        assets.append(dict(
            id=a, name=ai.get('name') or a, bucket=bucket_of(ai.get('asset_class', 'Other'), ai.get('sub_class', '')),
            sector=ai.get('sector') or ai.get('sub_class') or '', status='Em carteira' if is_open else 'Encerrada',
            first=first, last=last, units=float(lr.units.iloc[-1]) if is_open else 0.0, price=price,
            mv=float(lr.mv_close.sum()) if is_open else 0.0, w=float(lr.mv_close.sum()) / kpi['nav'] if is_open else 0.0,
            cost=cost if is_open else None, gain=(price / cost - 1) if is_open and cost and price else None,
            r_mtd=_twr(mtd.ret) if len(mtd) and is_open else None, r_3m=_twr(m3.ret) if len(m3) else None,
            r_ytd=_twr(ytd.ret) if len(ytd[ytd.mv_open.abs() > 0]) else None, r_itd=_twr(g.ret),
            spx_ytd=spx_ret(max(first, ytd0), last), spx_itd=spx_ret(first, last),
            pnl_mtd=float(mtd.pnl.sum()), pnl_ytd=float(ytd.pnl.sum()), pnl_itd=float(g.pnl.sum()), inc=float(g.income.fillna(0).sum()),
            c_ytd=float(ytd.contrib.sum()), c_itd=float(g.contrib.sum()), spark=[float(v) for v in wk.values[-80:]]))
    assets.sort(key=lambda r: (r['status'] != 'Em carteira', -r['mv']))

    # attribution by class
    pab['month'] = pab.date.dt.to_period('M')
    cls = pab.groupby(['month', 'bucket']).contrib.sum().unstack().fillna(0)
    fr = mr.copy(); fr.index = fr.index.to_period('M')
    cls['Cota'] = fr.reindex(cls.index)
    cls['Taxas, caixa e outros'] = cls['Cota'] - cls.drop(columns=['Cota']).sum(axis=1)
    attrib = [dict(m=str(p), **{k: cls.loc[p, k] for k in cls.columns}) for p in cls.index]

    # monthly asset returns (2 last years)
    mret = pab.groupby(['asset_id', 'month']).ret.apply(lambda x: (1 + x).prod() - 1).unstack()
    heldm = pab.assign(h=(pab.mv_open.abs() + pab.mv_close.abs()) > 0).groupby(['asset_id', 'month']).h.any().unstack()
    mret = mret.where(heldm)
    mpnl = pab.groupby(['asset_id', 'month']).pnl.sum().unstack()

    # ── reconciliation checks
    checks = reconcile(I, pab, f, anchors, adj, kinds, warnings, hwm)

    subs_list = (subs.groupby('dealing').agg(v=('amount', 'sum'), o=('counterparty', lambda c: ' + '.join(sorted(set(x for x in c if x)))))
                 .reset_index().rename(columns={'dealing': 'd'}).to_dict('records'))
    flows = sorted(((d, v) for d, v in zip(f.index, f.subscription) if v), key=lambda x: x[0])

    # Last business day with real Bloomberg prices, and how that day was priced. The
    # series always runs to `asof`: a day whose upload brought no prices is carried at
    # the previous close, so the page must be able to say whose prices it is showing
    # instead of letting the rebuild time pass for a data date.
    px_dates = sorted(kinds.index) if len(kinds) else []
    px_asof = px_dates[-1] if px_dates else None

    payload = dict(
        asof=today, official_last=official_last, official_cota=float(anchors[official_last]),
        px_asof=px_asof, px_kind=(kinds.get(px_asof) if px_asof is not None else None),
        kpi=kpi,
        fund=[[d, c, 1 if e else 0, n] for d, c, e, n in zip(f.index, f.cota, f.estimated, f.nav)],
        bench={k: [v for v in bm[k].reindex(f.index).ffill().values] for k in bm.columns},
        sleeves={k: list((1 + sleeves[k].reindex(f.index).fillna(0)).cumprod().values) for k in sleeves.columns},
        months=months, attrib=attrib, assets=assets,
        subs=[dict(d=d, v=v) for d, v in flows], subs_bank=subs_list,
        engine_check=[a for a in adj if a['month_end'] >= dt.date(2025, 12, 1)],
        checks=checks, hwm=hwm,
        method=dict(cutover=I['cutover'], last_official_daily=f.index[f.official_daily].max() if f.official_daily.any() else None,
                    admin_reports=[r['date'] for r in I['reps']]),
    )
    payload = _jsonify(payload)
    frames = dict(f=f, pab=pab, bm=bm, mret=mret, mpnl=mpnl, cls=cls, led=I['led'], reps=I['reps'], adj=adj, assets=assets, months=months)
    return payload, frames


def reconcile(I, pab, f, anchors, adj, kinds, warnings, hwm):
    checks = []
    def add(status, title, detail, rows=None):
        checks.append(dict(status=status, title=title, detail=detail, rows=rows or []))

    led = I['led']; m = I['matcher']
    # 1. quantities and cash vs every administrator report after the cutover
    for rep in I['reps']:
        d = pd.Timestamp(rep['date'])
        if rep['date'] <= I['cutover']:
            continue
        mine = pab[pab.date == d].groupby('asset_id').agg(units=('units', 'sum'), mv=('mv_close', 'sum'))
        mine = mine[mine.units.abs() > 0]
        adm = {}
        unmapped = []
        for h in rep['holdings']:
            if h['section'] not in ('EQUITIES', 'BONDS'):
                continue
            aid = m.from_isin(h.get('isin'))
            if not aid:
                unmapped.append(h['name']); continue
            a = adm.setdefault(aid, dict(qty=0.0, value=0.0, clean=0.0, bond=False))
            a['qty'] += h.get('qty') or 0.0
            a['value'] += (h.get('value') or 0.0) + (h.get('accrued') or 0.0)
            a['clean'] += h.get('value') or 0.0
            a['bond'] = a['bond'] or h['section'] == 'BONDS'
        rows, bad = [], 0
        for aid in sorted(set(adm) | set(mine.index)):
            q1 = float(mine.units.get(aid, 0.0)); q2 = adm.get(aid, {}).get('qty', 0.0)
            v1 = float(mine.mv.get(aid, 0.0)); v2 = adm.get(aid, {}).get('clean', 0.0)
            # an amortizing bond is counted at original face by the administrator and the custodian: compare value
            same_qty = abs(q1 - q2) <= 1 or (adm.get(aid, {}).get('bond') and q1 > 0 and q2 > 0)
            v3 = adm.get(aid, {}).get('value', 0.0)        # with accrued: a bond's mark here can be clean or dirty
            same_val = not v2 or any(abs(v1 - v) <= 5000 or abs(v1 / v - 1) <= 0.05 for v in (v2, v3) if v)
            ok = same_qty and same_val
            bad += 0 if ok else 1
            rows.append(dict(asset=aid, mine=q1, admin=q2, ok=ok, mv=v1, mv_admin=adm.get(aid, {}).get('value', 0.0),
                             value_gap=(v1 / v2 - 1) if v2 else None))
        mv1 = sum(r['mv'] for r in rows); mv2 = sum(r['mv_admin'] for r in rows)
        status = 'ok' if bad == 0 and not unmapped else 'warn'
        detail = f"{len(rows) - bad}/{len(rows)} quantidades iguais · valor {mv1/1e6:,.2f} mi vs adm {mv2/1e6:,.2f} mi ({(mv1/mv2-1)*100 if mv2 else 0:+.2f}%)"
        if unmapped:
            detail += ' · sem cadastro: ' + ', '.join(unmapped)
        add(status, f"Posições vs administrador em {rep['date']:%d/%m/%Y}", detail, [r for r in rows if not r['ok']])
        # bank cash (statement balance by booking date) vs the administrator's first bank account
        banks = [h for h in rep['holdings'] if h['section'] == 'BANK ACCOUNTS']
        tx = led[led.source == 'Extrato'] if 'source' in led else led
        if banks and not tx.empty and I.get('cash_end', I['cutover']) >= rep['date']:
            acct_digits = ''.join(ch for ch in str(banks[0]['name']) if ch.isdigit())[:9]
            bal = tx[pd.to_datetime(tx.booking_date).dt.date <= rep['date']].amount.sum()
            adm_bal = banks[0]['value']
            st = 'ok' if abs(bal - adm_bal) < 1 else 'warn'
            add(st, f"Caixa da conta {banks[0]['name']} em {rep['date']:%d/%m/%Y}",
                f"extrato US$ {bal:,.2f} vs administrador US$ {adm_bal:,.2f}" + ('' if st == 'ok' else ' — falta extrato ou há lançamento fora dele'))
    if I.get('qty_rescaled'):
        add('warn', 'Quantidade de título ajustada pelo administrador',
            f"{len(I['qty_rescaled'])} título(s) com valor mais de 5% diferente do administrador no primeiro relatório depois da troca "
            "de base, sem operação no meio: a quantidade foi ajustada ao valor do administrador (título amortizável contado pela face "
            "original). Corrija a quantidade no Portfolio da Bloomberg.", I['qty_rescaled'])
    # 2. estimator vs official month
    for a in adj:
        if a['month_end'] < dt.date(2026, 1, 1):
            continue
        crystal = a['month_end'].month in (5, 11) and a['bps'] > 0
        st = 'ok' if abs(a['bps']) <= 25 else ('info' if crystal else 'warn')
        add(st, f"Cota estimada vs oficial — {MESES[a['month_end'].month-1]}/{a['month_end'].year}",
            f"estimado {a['est']*100:+.2f}% · oficial {a['off']*100:+.2f}% · diferença {a['bps']:+.1f} bps"
            + (' (mês de cristalização da taxa de performance)' if crystal else ''))
    # 3. statement rows not mapped to an asset
    um = led[led.type.isin(TRADE_TYPES + INCOME_TYPES) & (led.asset_id == '')]
    if len(um):
        add('error', 'Lançamentos sem ativo cadastrado', f"{len(um)} linha(s) do extrato não casaram com nenhum ativo — cadastre em Asset aliases (Django admin) e recalcule.",
            [dict(date=str(r.trade_date), desc=str(r.desc1)[:90], amount=r.amount) for r in um.itertuples()][:20])
    auto = [a for a in I['aliases'] if a.get('auto_created')]
    if auto:
        add('warn', 'Ativos cadastrados automaticamente',
            f"{len(auto)} ativo(s) do Portfolio sem cadastro foram criados com a classe deduzida do Bloomberg: "
            + ', '.join(a['asset_id'] for a in auto)
            + " — confira classe e subclasse em Asset aliases (Django admin) e desmarque 'auto created'.",
            [dict(asset=a['asset_id'], classe=a['asset_class'], subclasse=a['sub_class'],
                  grupo=bucket_of(a['asset_class'], a['sub_class'])) for a in auto])
    other = led[led.type == 'OTHER']
    if len(other):
        add('warn', 'Lançamentos não classificados', f"{len(other)} linha(s) com tipo OTHER — confira e defina o tipo no Django admin.",
            [dict(date=str(r.trade_date), desc=str(r.desc1)[:90], amount=r.amount) for r in other.itertuples()][:20])
    # 4. price coverage over the last 30 business days
    last30 = pd.bdate_range(end=I['today'], periods=30).date
    missing = [d for d in last30 if d not in set(kinds.index)]
    intraday = [d for d in last30 if d in kinds.index and kinds.get(d) == 'intraday']
    derived = [d for d in last30 if d in kinds.index and kinds.get(d) == 'derived']
    st = 'ok' if len(missing) <= 2 else 'warn'
    add(st, 'Preços Bloomberg (últimos 30 dias úteis)',
        f"{30-len(missing)}/30 dias com preço" + (f" · sem preço: {', '.join(d.strftime('%d/%m') for d in missing[-8:])}" if missing else '') +
        (f" · só intraday: {', '.join(d.strftime('%d/%m') for d in intraday[-5:])}" if intraday else '') +
        (f" · fechamento reconstruído pela variação 1D do dia seguinte: {', '.join(d.strftime('%d/%m') for d in derived[-8:])}" if derived else ''))
    # 5. administrator report freshness
    if I['reps']:
        last_rep = I['reps'][-1]['date']
        expected = (pd.Timestamp(I['today']) - pd.offsets.BMonthEnd(1)).date()
        days_late = (I['today'] - expected).days
        if last_rep < expected and days_late > 12:
            add('warn', 'Relatório do administrador pendente', f"último relatório {last_rep:%d/%m/%Y}; o de {expected:%d/%m/%Y} já deveria ter chegado")
        else:
            add('ok', 'Relatório do administrador', f"último relatório {last_rep:%d/%m/%Y}")
    else:
        add('error', 'Nenhum relatório do administrador carregado', 'Suba os arquivos NAV Calculation para ancorar a cota.')
    # 6. subscriptions received but not yet in an admin report
    subs = led[led.type == 'SUBSCRIPTION']
    if len(subs):
        last_rep = I['reps'][-1]['date'] if I['reps'] else dt.date(2000, 1, 1)
        pend = [(r.trade_date, r.amount, r.counterparty) for r in subs.itertuples() if dealing_date(r.trade_date) > last_rep]
        if pend:
            add('info', 'Aplicações aguardando cotização', '; '.join(f"{d:%d/%m} US$ {v:,.0f} ({c})" for d, v, c in pend))
    for w in warnings:
        add('warn', 'Quantidade inconsistente', w)
    for w in I.get('cost_flags') or []:
        add('warn', 'Custo do administrador descartado', w)
    for w in I.get('bench_info') or []:
        add('info', 'Benchmark re-datado', w)
    # 7. data that would silently distort the per-asset P&L
    cu = I.get('custody') or {}
    if cu.get('used'):
        add('ok', 'Transações da custódia', f"{cu['used']} lançamento(s) da lista de transações da custódia usados depois do extrato bancário "
            f"(último lançamento do extrato em {cu['cash_end']:%d/%m/%Y}), com data e preço de execução.")
    if cu.get('stale'):
        add('warn', 'Custódia sem par no extrato bancário',
            f"{len(cu['stale'])} lançamento(s) da custódia dentro do período do extrato bancário não têm lançamento igual nele "
            "(ativo, quantidade e data). Não foram usados para não contar duas vezes; confira se falta algo no extrato.", cu['stale'][:20])
    if cu.get('no_cash'):
        add('info', 'Movimentos de títulos sem caixa na custódia',
            f"{len(cu['no_cash'])} transferência(s)/remanejamento(s) de títulos sem caixa depois do extrato bancário. "
            "Pares de entrada e saída se anulam; um movimento sozinho muda a posição e precisa de ajuste manual.", cu['no_cash'][:20])
    inf = I.get('inferred_trades') or []
    if inf:
        add('warn', 'Operações deduzidas pelos snapshots',
            f"{len(inf)} compra(s)/venda(s) depois de {I.get('ledger_end', I['cutover']):%d/%m/%Y} sem extrato: lidas pela mudança de quantidade no "
            "Portfolio e registradas ao fechamento do dia em que a quantidade mudou (vendas totais, ao último fechamento). "
            "Data e preço podem estar errados — suba a lista de transações da custódia (.csv) ou o extrato.",
            [dict(date=str(d), asset=a, units=u, price=p) for d, a, u, p in inf[-20:]])
    for st_, ccy, tickers in I.get('fx_info') or []:
        if st_ == 'ok':
            add('info', 'Base antiga em moeda local', f"{', '.join(tickers)}: preços em {ccy} na base CS/Bloomberg convertidos para USD pelo câmbio do dia (BCE).")
        else:
            add('error', 'Base antiga em moeda sem câmbio', f"{', '.join(tickers)} em {ccy} na base CS/Bloomberg e sem arquivo de câmbio "
                f"(finance/perf/fx_{ccy.lower()}usd.csv): P&L desse ativo está na moeda local, não em USD.")
    jumps = I.get('cutover_jumps') or []
    if jumps:
        add('warn', 'Preço diferente entre as bases na troca',
            f"{len(jumps)} ativo(s) com preço mais de 5% diferente entre a base antiga ({I['cutover']:%d/%m/%Y}) e o primeiro preço do Portfolio. "
            f"A diferença (US$ {sum(j['value'] for j in jumps):,.0f}) não passa pelo P&L de nenhum ativo.", jumps)
    le = I.get('ledger_end', I['cutover'])
    if le < I['today']:
        add('info', 'Fonte das posições', f"extrato/custódia até {le:%d/%m/%Y}; depois, quantidades e preços do Portfolio (uploads Bloomberg). "
            "Compras e vendas são lidas pela mudança de quantidade, ao preço de fechamento do dia.")
        ce = I.get('coupons_est') or []
        if ce:
            add('info', 'Cupons estimados pelo calendário', f"{len(ce)} cupom(ns) creditado(s) sem extrato, total US$ {sum(x[2] for x in ce):,.0f}: "
                + ', '.join(f"{a} {d:%d/%m}" for d, a, _ in ce[-6:]))
        re_ = I.get('redemptions_est') or []
        if re_:
            add('info', 'Vencimentos sem extrato', f"{len(re_)} bond(s) vencido(s) depois do extrato, resgatado(s) ao par na data de vencimento: "
                + ', '.join(f"{a} {d:%d/%m} (face {f:,.0f})" for d, a, f in re_[-6:]))
        add('info', 'Dividendos de ações', 'sem extrato, dividendos de ações/ETFs não entram no P&L por ativo até o próximo extrato (a cota oficial do mês já os inclui).')
    add('info', 'Marca d\'água usada na provisão de performance', f"{hwm:.6f} (maior cota de fechamento de maio/novembro)")
    return checks


def _jsonify(o):
    if isinstance(o, dict):
        return {str(k) if not isinstance(k, (dt.date, pd.Timestamp)) else _clean(k): _jsonify(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonify(v) for v in o]
    return _clean(o)
