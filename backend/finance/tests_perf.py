import datetime as dt
import io

import openpyxl
import pandas as pd
from django.test import TestCase

from finance.perf.statement import AliasMatcher, classify, dealing_date, parse_workbook as parse_statement
from finance.perf.admin_report import parse_workbook as parse_admin, lead_month_ends
import numpy as np

from finance.perf.engine import anchored, hwm_from, coupon_schedule, benchmarks, plausible_cost, history_cost, snapshot_prices

ALIASES = [
    dict(asset_id='QQQ', isin='US46090E1038', statement_pattern=r'Invesco QQQ', tickers='QQQ,QQQ US'),
    dict(asset_id='SDHA', isin='IE00BZ17CN18', statement_pattern='', tickers='SDHA LN EQUITY,SDHA LN'),
    dict(asset_id='UGPABZ 5.25 10/06/26', isin='USL9412AAA53', statement_pattern='Ultrapar', tickers=''),
]


def statement_xlsx(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in [('Account number:', '0308 00152481.60'), ('From:', dt.datetime(2026, 9, 1)), ('Until:', dt.datetime(2026, 10, 8)),
              ('Opening balance:', 0), ('Closing balance:', sum((r[5] or 0) + (r[6] or 0) for r in rows)), ('Valued in:', 'USD'), (None,)]:
        ws.append(list(r))
    ws.append(['Trade date', 'Trade time', 'Booking date', 'Value date', 'Currency', 'Debit', 'Credit', 'Individual amount',
               'Balance', 'Transaction no.', 'Description1', 'Description2', 'Description3', 'Footnotes'])
    for r in rows:
        ws.append(list(r))
    bio = io.BytesIO()
    wb.save(bio)
    bio.seek(0)
    return bio


class StatementParserTests(TestCase):
    def test_classification_units_and_mapping(self):
        d = dt.datetime(2026, 9, 1)
        rows = [
            (d, None, d, d, 'USD', -645331.53, None, None, 0, 'A1', 'Invesco QQQ Trust Series I; US46090E1038', 'Purchase Spot',
             'Number/Amt. 900; Transaction price: 716.963333 USD (*a); Transaction no. A1', None),
            (d, None, d, d, 'USD', 645331.53, None, None, 0, 'A2', 'Invesco QQQ Trust Series I; US46090E1038', 'Purchase Spot;Reversal',
             'Number/Amt. 900; Transaction price: 716.963333 USD; Transaction no. A2', None),
            (d, None, d, d, 'USD', None, 200000, None, 0, 'A3', '5.25%  Notes Ultrapar International S.A. 2016-06.10.2026 Reg S; USL9412AAA53',
             'Secur. Repay.', 'Number/Amt. 200000 USD; Transaction price: 100 %; Transaction no. A3', None),
            (d, None, d, d, 'USD', None, 3000000, None, 0, 'A4', 'BANCO BTG PACTUAL SA CAYMAN BRANCH;FLOOR 5', 'credit', 'Reason for payment: X', None),
            (d, None, d, d, 'USD', -34380.75, None, None, 0, 'A5', 'IGF WEALTH MANAGEMENT LTDA;AV BRIG FARIA LIMA', 'MGMT FEE AUG/2026; e-banking payment order', '', None),
            (d, None, d, d, 'USD', None, 400115.32, None, 0, 'A6', 'You sold CAD; You bought USD; FX CS-SGRFS', 'Sale FX Spot', 'You bought: 400115.32 USD', None),
            (d, None, d, d, 'USD', -8000, None, None, 0, 'A7', 'PRICEWATERHOUSECOOPERS AUDITORES IN;BR', 'PWC - AUDIT INV 139570; e-banking payment order', '', None),
        ]
        meta, out = parse_statement(statement_xlsx(rows), AliasMatcher(ALIASES))
        types = [r['type'] for r in out]
        self.assertEqual(types, ['BUY', 'BUY', 'REDEMPTION', 'SUBSCRIPTION', 'MGMT_FEE', 'TRANSFER', 'EXPENSE'])
        self.assertEqual(out[0]['units'], 900)
        self.assertEqual(out[1]['units'], -900)          # reversal cancels the booking
        self.assertTrue(out[1]['is_reversal'])
        self.assertEqual(out[0]['asset_id'], 'QQQ')
        self.assertEqual(out[2]['asset_id'], 'UGPABZ 5.25 10/06/26')
        self.assertEqual(out[2]['units'], -200000)
        self.assertEqual(meta['account'], '0308 00152481.60')

    def test_wrong_file_is_rejected(self):
        wb = openpyxl.Workbook()
        wb.active.append(['foo'])
        bio = io.BytesIO(); wb.save(bio); bio.seek(0)
        with self.assertRaises(ValueError):
            parse_statement(bio, AliasMatcher(ALIASES))

    def test_matcher_tickers(self):
        m = AliasMatcher(ALIASES)
        self.assertEqual(m.from_ticker('SDHA LN EQUITY'), 'SDHA')
        self.assertEqual(m.from_ticker('QQQ US'), 'QQQ')
        self.assertIsNone(m.from_ticker('ZZZ'))

    def test_dealing_date(self):
        self.assertEqual(dealing_date(dt.date(2026, 9, 28)), dt.date(2026, 9, 30))
        self.assertEqual(dealing_date(dt.date(2026, 4, 2)), dt.date(2026, 3, 31))
        self.assertEqual(dealing_date(dt.date(2026, 3, 12)), dt.date(2026, 2, 27))   # Feb-28 is a Saturday
        self.assertEqual(dealing_date(dt.date(2026, 8, 28)), dt.date(2026, 8, 31))


class AdminReportTests(TestCase):
    def _wb(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'NAV Report'
        for r in [['IGF WM TOTAL RETURN FUND LTD. SAC - Class A Segregated Account'], [dt.datetime(2026, 9, 30)], ['TOTAL FUND POSITION'],
                  ['Base NAV', 39923794.87, 42451734.22], ['  Management fee', -34380.75, -35378.21], ['  Performance fee', -694.71, 0],
                  ['NAV', 39888719.41, 42416356.01], ['Redemptions', 0, 0], ['Subscriptions', 3000000, 4000000], ['NAV Closing', 42888719.41, 46416356.01],
                  ['EQUITIES', 'CUSTODIAN', 'ISIN', '', 'CURRENCY', 'AMOUNT', 'COST VALUE', 'VALUE', 'PRICE', 'RATE', 'WEIGHT'],
                  [' POWERSHARES QQQ TRUST SERIES ', 'UBS', 'US46090E1038', None, 'USD', 7810, 4636928.73, 5777603.7, 739.77, 1, 0.124],
                  [5777603.7, 0.124],
                  ['BONDS', 'CUSTODIAN', 'ISIN', 'INTEREST', 'CURRENCY', 'AMOUNT', 'COST VALUE', 'VALUE', 'PRICE', 'RATE', 'WEIGHT'],
                  ['ULTRAPAR INTERNATIONAL SA', 'UBS', 'USL9412AAA53', 5104.17, 'USD', 200000, 198025, 199938, 97.4169, 1, 0.0043],
                  ['BANK ACCOUNTS', 'CUSTODIAN', '', '', 'CURRENCY', 'AMOUNT', '', 'VALUE', 'PRICE', 'RATE', 'WEIGHT'],
                  ['308-152481-01', 'UBS', 'USD', 3723416.87, 3723416.87, 1, 1, 0.08],
                  ['TOTAL', 46475107.1, 1.0]]:
            ws.append(r)
        ps = wb.create_sheet('Participating shares')
        for r in [['PARTICIPATING SHARES NOVEMBER 2025 SERIES'], ['NAV (CLOSING)', 32208632.5, 1.12635, 36278296.2],
                  ['Year', 'Jan', 'Feb'], ['2026', 1.1183, 1.1109], ['%', 0.0078, -0.0066], ['2025', 1.1088, 1.1096],
                  ['PARTICIPATING SHARES SEPTEMBER 2026 SERIES'], ['SUBSCRIPTIONS', 3588829.4, 1.11441, 4000000], ['NAV (CLOSING)', 3588829.4, 1.11441, 4000000]]:
            ps.append(r)
        bio = io.BytesIO(); wb.save(bio); bio.seek(0)
        return bio

    def test_parse(self):
        p = parse_admin(self._wb(), 'x.xlsx')
        self.assertEqual(p['date'], dt.date(2026, 9, 30))
        self.assertAlmostEqual(p['NAV Closing'], 46416356.01)
        self.assertAlmostEqual(p['Subscriptions_prev'], 3000000)
        self.assertAlmostEqual(p['Management fee'], -35378.21)
        secs = [h['section'] for h in p['holdings']]
        self.assertEqual(secs, ['EQUITIES', 'BONDS', 'BANK ACCOUNTS'])
        self.assertEqual(p['holdings'][1]['accrued'], 5104.17)
        self.assertAlmostEqual(p['total_shares'], 32208632.5 + 3588829.4)
        me = lead_month_ends([p])
        self.assertAlmostEqual(me[dt.date(2026, 1, 30)], 1.1183)
        self.assertAlmostEqual(me[dt.date(2025, 11, 28)], 1.1088)   # series launched in November
        self.assertAlmostEqual(me[dt.date(2026, 9, 30)], 1.12635)


class CotaMathTests(TestCase):
    def test_anchored_hits_month_ends(self):
        days = pd.bdate_range('2026-01-01', '2026-03-10').date
        r = pd.Series(0.001, index=days)
        anchors = pd.Series({dt.date(2025, 12, 31): 1.0, dt.date(2026, 1, 30): 1.01, dt.date(2026, 2, 27): 1.03})
        cota, adj = anchored(r, anchors)
        self.assertAlmostEqual(cota[dt.date(2026, 1, 30)], 1.01)
        self.assertAlmostEqual(cota[dt.date(2026, 2, 27)], 1.03)
        self.assertGreater(cota[dt.date(2026, 3, 10)], 1.03)        # after the last anchor: pure estimate
        self.assertEqual(len(adj), 2)

    def test_hwm(self):
        anchors = {dt.date(2025, 11, 28): 1.1088, dt.date(2026, 3, 31): 1.20, dt.date(2026, 5, 29): 1.1414}
        self.assertAlmostEqual(hwm_from(anchors, 1.1364), 1.1414)


class CouponScheduleTests(TestCase):
    def test_semiannual_dates(self):
        rate, dates = coupon_schedule('PEMEX 5.95 01/28/31', 'Corporate Bond', dt.date(2026, 6, 30), dt.date(2026, 12, 31))
        self.assertEqual(rate, 5.95)
        self.assertEqual(dates, [dt.date(2026, 7, 28)])
        _, dates = coupon_schedule('CHTR 6.375 09/01/29', 'Corporate Bond', dt.date(2026, 1, 1), dt.date(2026, 12, 31))
        self.assertEqual(dates, [dt.date(2026, 3, 2), dt.date(2026, 9, 1)])     # 01/03/2026 is a Sunday

    def test_skips_perpetuals_zeros_and_sovereigns(self):
        self.assertEqual(coupon_schedule('BNP 4.625 Perp', 'Corporate Bond', dt.date(2026, 1, 1), dt.date(2026, 12, 31))[1], [])
        self.assertEqual(coupon_schedule('T 0 12/10/26', 'US Treasury', dt.date(2026, 1, 1), dt.date(2026, 12, 31))[1], [])
        self.assertEqual(coupon_schedule('ARGENT 0.75 07/09/30', 'Sovereign Bond', dt.date(2026, 1, 1), dt.date(2026, 12, 31))[1], [])


class BenchmarkTests(TestCase):
    def setUp(self):
        self.days = pd.bdate_range('2025-11-03', '2026-08-31')
        rng = np.random.default_rng(1)
        self.truth = pd.Series(6800 * np.exp(np.cumsum(rng.normal(0, 0.01, len(self.days)))), index=self.days)
        self.pab = pd.DataFrame({'asset_id': 'SPY', 'date': self.days, 'price': self.truth.values / 10})

    def test_lagged_index_with_gaps_is_redated_and_spliced(self):
        # legacy table: close stored on the next business day, a hole over the year end, uploads stop in June
        raw = self.truth.shift(1).dropna()
        raw = raw[(raw.index <= '2026-06-11') & ~((raw.index >= '2025-12-30') & (raw.index <= '2026-01-06'))]
        idx = pd.DataFrame({'date': raw.index, 'asset': 'SPX Index', 'flt_value': raw.values})
        bm = benchmarks(idx, self.pab, self.days.min(), self.days.max())
        b = bm['S&P 500']
        self.assertLess(float((b / self.truth - 1).abs().max()), 1e-9)
        self.assertEqual(len(bm.attrs['info']), 1)

    def test_stale_etf_price_is_not_used_as_anchor(self):
        # ETF snapshot stuck for three days before the index hole over the year end
        pab = self.pab.copy()
        stuck = (pab.date >= '2025-12-24') & (pab.date <= '2025-12-26')
        pab.loc[stuck, 'price'] = float(self.truth['2025-12-23']) / 10
        raw = self.truth[(self.truth.index <= '2025-12-26') | (self.truth.index >= '2026-01-07')]
        idx = pd.DataFrame({'date': raw.index, 'asset': 'SPX Index', 'flt_value': raw.values})
        b = benchmarks(idx, pab, self.days.min(), self.days.max())['S&P 500']
        ye = pd.Timestamp('2025-12-31')
        self.assertAlmostEqual(float(b[ye] / self.truth[ye]), 1.0, places=9)

    def test_aligned_index_untouched(self):
        idx = pd.DataFrame({'date': self.days[:150], 'asset': 'SPX Index', 'flt_value': self.truth.values[:150]})
        bm = benchmarks(idx, self.pab, self.days.min(), self.days.max())
        self.assertLess(float((bm['S&P 500'] / self.truth - 1).abs().max()), 1e-9)
        self.assertEqual(bm.attrs['info'], [])


class CostSanityTests(TestCase):
    def test_cost_outside_price_range_is_dropped(self):
        px = pd.Series([496.0, 600.0, 779.0])
        self.assertIsNone(plausible_cost(244.6, px))                        # SPY: wrong admin column
        self.assertEqual(plausible_cost(543.0, px), 543.0)
        self.assertIsNone(plausible_cost(3.94, pd.Series([0.98, 0.9967])))  # T-bill: yield read as cost
        self.assertEqual(plausible_cost(0.97, pd.Series([0.86, 0.99])), 0.97)
        self.assertIsNone(plausible_cost(float('nan'), px))

    def test_history_cost(self):
        g = pd.DataFrame({'date': pd.bdate_range('2024-08-01', periods=4), 'units': [100.0, 100.0, 150.0, 75.0],
                          'price': [500.0, 520.0, 600.0, 610.0], 'net_invested': [50000.0, 0.0, 30000.0, -45750.0]})
        self.assertAlmostEqual(history_cost(g), 80000.0 / 150.0)        # a sale keeps the average
        g.loc[0, 'net_invested'] = 0.0                                   # position transferred in: valued at the price
        self.assertAlmostEqual(history_cost(g), 80000.0 / 150.0)


class MissedCloseTests(TestCase):
    """Friday 20/11/2026: uploads stopped at 14:00 ET; Monday's snapshot carries Bloomberg's 1D change from the close."""

    def items(self, monday_spy_chg=5.004277):
        def snap(sid, ts, rows):
            return [dict(snapshot_id=sid, ts=ts, ticker=t, asset_id=t, isin='', quantity=q, market_value=q * px,
                         specific_type=st, cross_usd=1.0, chg_pct_1d=c) for t, q, px, st, c in rows]
        filler = [(f'ETF{i}', 1000, 100.0, 'Fixed Income Index', 0.0) for i in range(10)]
        thu = snap(1, '2026-11-19T22:00:00Z', [('SPY', 1000, 715.87, 'Equity Index', 0.0),
                                                ('BOND', 1000, 0.9945, 'Corporate Bonds', 0.0)] + filler)
        fri = snap(2, '2026-11-20T19:00:00Z', [('SPY', 1000, 702.718, 'Equity Index', -1.84),
                                                ('BOND', 1000, 0.9945, 'Corporate Bonds', -0.27)] + filler)
        mon = snap(3, '2026-11-23T16:00:00Z', [('SPY', 1000, 724.33, 'Equity Index', monday_spy_chg),
                                                ('BOND', 1000, 0.9969, 'Corporate Bonds', 0.20)] + filler)
        return pd.DataFrame(thu + fri + mon)

    def test_intraday_friday_is_replaced_by_close_from_monday_change(self):
        uv, kinds, _ = snapshot_prices(self.items())
        fri, mon = dt.date(2026, 11, 20), dt.date(2026, 11, 23)
        self.assertAlmostEqual(uv.loc[fri, 'SPY'], 724.33 / 1.05004277, places=6)
        self.assertAlmostEqual(uv.loc[mon, 'SPY'] / uv.loc[fri, 'SPY'] - 1, 0.05004277, places=8)
        self.assertAlmostEqual(uv.loc[fri, 'BOND'], 0.9945)              # bonds keep the intraday mark
        self.assertEqual(kinds[fri], 'derived')
        self.assertEqual(kinds[mon], 'intraday')
        self.assertEqual(kinds[dt.date(2026, 11, 19)], 'close')

    def test_missing_day_gets_a_close_and_glitches_are_ignored(self):
        it = self.items()
        uv, kinds, _ = snapshot_prices(it[it.snapshot_id != 2])            # nothing uploaded on Friday
        self.assertEqual(kinds[dt.date(2026, 11, 20)], 'derived')
        self.assertAlmostEqual(uv.loc[dt.date(2026, 11, 20), 'SPY'], 724.33 / 1.05004277, places=6)
        uv, kinds, _ = snapshot_prices(self.items(monday_spy_chg=40.0))   # implausible vs the intraday mark
        self.assertAlmostEqual(uv.loc[dt.date(2026, 11, 20), 'SPY'], 702.718)


class AutoRegisterPortfolioAssetsTests(TestCase):
    """A Portfolio ticker with no AssetAlias used to be dropped from the cota silently."""

    def setUp(self):
        from finance.models import AssetAlias, PortfolioSnapshot, PortfolioItem
        AssetAlias.objects.get_or_create(asset_id='SDHA', defaults=dict(
            asset_class='Fixed Income', sub_class='HY ETF', isin='IE00BZ17CN18', tickers='SDHA LN EQUITY,SDHA LN'))
        self.cutover = dt.date(2026, 3, 24)
        old = PortfolioSnapshot.objects.create(date=dt.date(2026, 3, 1))
        new = PortfolioSnapshot.objects.create(date=dt.date(2026, 11, 27))
        rows = [
            (new, 'SDHA LN EQUITY', 'Fixed Income', 'Fixed Income Index', '', 100),   # already known
            (new, 'NEWCO', 'Equity', 'Equity', '', 505),                                # new stock
            (new, 'XYZ LN EQUITY', 'Fixed Income', 'Fixed Income Index', '', 10),     # new credit ETF
            (new, 'ACME 5.0 01/01/30', 'Fixed Income', 'Corporate Bonds', 'US0000000001', 1000),
            (new, 'T 0 01/01/27', 'Fixed Income', 'Treasury', 'US0000000002', 1000),
            (new, 'GONE', 'Equity', 'Equity', '', 0),                                 # zero quantity
            (new, '#N/A', 'Equity', 'Equity', '', 5),                                 # Bloomberg error
            (new, 'USD', 'Cash', 'Cash', '', 5),                                      # not a security type
            (old, 'OLDCO', 'Equity', 'Equity', '', 5),                                # before the cutover
        ]
        for snap, t, at, st, isin, q in rows:
            PortfolioItem.objects.create(snapshot=snap, ticker=t, asset_type=at, specific_type=st, isin=isin, quantity=q)

    def test_registers_only_unmatched_holdings(self):
        from finance.models import AssetAlias
        from finance.perf.engine import register_unmatched_portfolio_assets, bucket_of
        created = register_unmatched_portfolio_assets(self.cutover)
        self.assertEqual(sorted(created), ['ACME 5.0 01/01/30', 'NEWCO', 'T 0 01/01/27', 'XYZ'])
        got = {a.asset_id: a for a in AssetAlias.objects.filter(auto_created=True)}
        self.assertEqual(bucket_of(got['NEWCO'].asset_class, got['NEWCO'].sub_class), 'Ações individuais')
        self.assertEqual(bucket_of(got['XYZ'].asset_class, got['XYZ'].sub_class), 'ETFs de crédito')
        self.assertEqual(bucket_of(got['ACME 5.0 01/01/30'].asset_class, got['ACME 5.0 01/01/30'].sub_class), 'Bonds (crédito)')
        self.assertEqual(bucket_of(got['T 0 01/01/27'].asset_class, got['T 0 01/01/27'].sub_class), 'Treasuries')
        self.assertEqual(got['XYZ'].tickers, 'XYZ LN EQUITY,XYZ LN')
        self.assertEqual(got['ACME 5.0 01/01/30'].isin, 'US0000000001')
        matcher = AliasMatcher(list(AssetAlias.objects.values()))
        self.assertEqual(matcher.from_ticker('XYZ LN EQUITY'), 'XYZ')
        self.assertEqual(matcher.from_ticker('NEWCO'), 'NEWCO')
        # idempotent: a second run finds everything already registered
        self.assertEqual(register_unmatched_portfolio_assets(self.cutover), [])


# ───────────────────────────── custody transaction list, old-base currency
from finance.perf.custody import parse_csv as parse_custody, looks_like_custody_csv, CUSTODY_SUFFIX
from finance.perf.engine import custody_fill, ps_to_usd, to_grid, period_b

CUSTODY_HDR = ('Valuation date;Banking relationship;Portfolio;Product;Trade date;Trade time;Booking;Value date;Description 1;'
               'Description 2;Description 3;Valor;ISIN;Ccy.;Number/Amt.;Ccy.;Trans. price;Exchange rate;Valuation currency;'
               'Trans. value;Accrued interest;Realized P/L in %;Realized P/L;Order no.;External reference;Asset class;'
               'Sub-asset class;Instrument category,')


def custody_csv(lines, until='09.12.2026'):
    pre = '08.12.2026;0000 00000000;0000 00000000 0001;0000 00000000.S1;'
    body = '\n'.join(pre + l + ',' for l in lines)
    foot = f'Transaction list: All transactions from 13.12.2025 to {until};;;;;;;;;;;;;;;;;;;;;;;;;;;,'
    return (CUSTODY_HDR + '\n' + body + '\n' + foot + '\n').encode('utf-8-sig')


class CustodyParserTests(TestCase):
    LINES = [
        # purchase of an ETF, sale of a bond with accrued interest, a booking reversed and re-booked, a gross dividend
        "05.11.2026; Various;06.11.2026;06.11.2026;Stock Market Spot Purchase;Invesco QQQ;;1;US46090E1038;;10;USD;500.5 a;;USD;5'005;;;;;1001;;Equities;Common stock;Pooled vehicles",
        "06.10.2026;;06.10.2026;06.10.2026;Securities Repayment;5.25 Ultrap 26Nts-S;;1;USL9412AAA53;USD;-1'000;;100%;;USD;-1'000;;0.06;1;1002;;Bonds;Straight bonds;Direct investments",
        "02.04.2026;;06.04.2026;06.04.2026;Stock Market Spot Sale;Invesco QQQ;;1;US46090E1038;;-100;USD;500;;USD;-50'000;;;;;1;;Equities;Common stock;Pooled vehicles",
        "02.04.2026;;08.05.2026;06.04.2026;Reversal;Stock Market Spot Sale;Invesco QQQ;1;US46090E1038;;100;USD;500;;USD;50'000;;;;;1;;Equities;Common stock;Pooled vehicles",
        "02.04.2026;;08.05.2026;06.04.2026;Stock Market Spot Sale;Invesco QQQ;;1;US46090E1038;;-100;USD;500;;USD;-50'000;;;;;1;;Equities;Common stock;Pooled vehicles",
        "21.09.2026;;08.10.2026;08.10.2026;Dividend fund foreign;Invesco QQQ;;1;US46090E1038;USD;12.34;;;;USD;12;;;;1003;;Equities;Common stock;Pooled vehicles",
        "28.08.2026;;28.08.2026;28.08.2026;Outgoing from Securities Transfer;ARG 30 Bds SU;;1;US040114HS26;USD;-1'000;;0.55;;USD;;;;;;;Bonds;Straight bonds;Direct investments",
    ]

    def test_parse(self):
        data = custody_csv(self.LINES)
        self.assertTrue(looks_like_custody_csv(data))
        meta, rows = parse_custody(data, AliasMatcher(ALIASES))
        self.assertEqual(meta['until'], dt.date(2026, 12, 9))
        self.assertTrue(rows[0]['account'].endswith(CUSTODY_SUFFIX))
        buy = rows[0]
        self.assertEqual((buy['type'], buy['asset_id'], buy['units'], buy['amount']), ('BUY', 'QQQ', 10.0, -5005.0))
        self.assertAlmostEqual(buy['price'], 500.5)
        rep = rows[1]
        self.assertEqual((rep['type'], rep['asset_id'], rep['units'], rep['amount']), ('REDEMPTION', 'UGPABZ 5.25 10/06/26', -1000.0, 1000.0))
        self.assertEqual(sum(r['units'] for r in rows[2:5]), -100.0)            # sale, reversal, re-booking → one sale
        self.assertTrue(rows[3]['is_reversal'])
        self.assertEqual(len({r['txn_no'] for r in rows}), len(rows))           # identical bookings keep distinct keys
        div = rows[5]
        self.assertEqual((div['type'], div['asset_id']), ('DIVIDEND', 'QQQ'))
        self.assertAlmostEqual(div['amount'], 12.34 * 0.7, places=2)          # net of withholding, as the cash statement
        self.assertEqual(rows[6]['type'], 'OTHER')
        # a cumulative re-export maps the same rows to the same keys
        _, again = parse_custody(data, AliasMatcher(ALIASES))
        self.assertEqual([r['txn_no'] for r in rows], [r['txn_no'] for r in again])

    def test_not_custody(self):
        self.assertFalse(looks_like_custody_csv(b'PK\x03\x04 not a csv'))


class CustodyFillTests(TestCase):
    def frame(self, rows, account):
        cols = ['trade_date', 'booking_date', 'type', 'asset_id', 'units', 'amount', 'desc1']
        df = pd.DataFrame([dict(zip(cols, r)) for r in rows])
        df['account'] = account
        return df

    def test_only_what_the_cash_statement_misses(self):
        D = dt.date
        cash = self.frame([
            (D(2026, 9, 21), D(2026, 10, 8), 'DIVIDEND', 'QQQ', 0, 8.64, ''),
            (D(2026, 9, 30), D(2026, 10, 2), 'BUY', 'HYCB', 100, -700, ''),
        ], '0000 00000000.60')
        cust = self.frame([
            (D(2026, 9, 21), D(2026, 10, 8), 'DIVIDEND', 'QQQ', 0, 8.64, ''),         # already in the cash statement
            (D(2026, 9, 30), D(2026, 10, 2), 'BUY', 'HYCB', 100, -700, ''),       # idem
            (D(2026, 9, 18), D(2026, 10, 30), 'DIVIDEND', 'SPY', 0, 7.0, ''),         # paid after the statement → fill
            (D(2026, 11, 12), D(2026, 11, 13), 'BUY', 'TSM', 10, -4000, ''),         # after the statement → fill
            (D(2026, 9, 25), D(2026, 9, 28), 'SELL', 'VALEBZ', -1000, 1010, ''),     # inside it but missing → report only
            (D(2026, 11, 20), D(2026, 11, 20), 'OTHER', 'ARG', -1000, 0, 'Outgoing'),  # move without cash → report
        ], '0000 00000000' + CUSTODY_SUFFIX)
        used, out = custody_fill(cash, cust)
        self.assertEqual(sorted(used.asset_id), ['SPY', 'TSM'])
        self.assertEqual(out['cash_end'], D(2026, 10, 8))
        self.assertEqual([s['asset'] for s in out['stale']], ['VALEBZ'])
        self.assertEqual(len(out['no_cash']), 1)

    def test_fills_booked_as_one_manual_adjustment_are_covered(self):
        D = dt.date
        cash = self.frame([(D(2026, 4, 1), D(2026, 4, 1), 'BUY', 'QQQ', 1, -500, '')], '0000 00000000.60')
        cust = self.frame([
            (D(2026, 3, 26), D(2026, 3, 27), 'SELL', 'XYZ', -8, 100, ''),
            (D(2026, 3, 26), D(2026, 3, 27), 'SELL', 'XYZ', -2, 25, ''),
        ], '0000 00000000' + CUSTODY_SUFFIX)
        manual = pd.DataFrame([dict(trade_date=D(2026, 3, 26), type='SELL', asset_id='XYZ', units=-10, amount=125)])
        used, out = custody_fill(cash, cust, manual)
        self.assertEqual(len(used), 0)
        self.assertEqual(out['stale'], [])
        _, out2 = custody_fill(cash, cust)
        self.assertEqual(len(out2['stale']), 2)


class OldBaseCurrencyTests(TestCase):
    def test_cad_rows_converted_with_fx_pnl(self):
        ps = pd.DataFrame([
            dict(date=dt.date(2026, 3, 23), asset_group='Stock', asset_ticker='XYZ CN', units_close=10, amount_open=1000.0,
                 amount_close=1050.0, amount_transaction=0.0, pnl_dividend=0.0, pnl_total=50.0, price_close=105.0,
                 avg_cost=90.0, currency='CAD'),
            dict(date=dt.date(2026, 3, 24), asset_group='Stock', asset_ticker='XYZ CN', units_close=10, amount_open=1050.0,
                 amount_close=1000.0, amount_transaction=0.0, pnl_dividend=0.0, pnl_total=-50.0, price_close=100.0,
                 avg_cost=90.0, currency='CAD'),
            dict(date=dt.date(2026, 3, 24), asset_group='Stock', asset_ticker='ABC', units_close=10, amount_open=4900.0,
                 amount_close=5000.0, amount_transaction=0.0, pnl_dividend=0.0, pnl_total=100.0, price_close=500.0,
                 avg_cost=400.0, currency='USD'),
        ])
        info = []
        out = ps_to_usd(ps, info)
        self.assertEqual(info[0][:2], ('ok', 'CAD'))
        f24 = 0.72734                                    # ECB CAD→USD on 24/03/2026
        csu = out[out.asset_ticker == 'XYZ CN'].sort_values('date')
        self.assertTrue((csu.currency == 'USD').all())
        r = csu.iloc[1]
        self.assertAlmostEqual(r.price_close / 100.0, f24, delta=0.01)
        # P&L identity holds in USD: close − open (at the previous rate) − flows + dividends
        self.assertAlmostEqual(r.pnl_total, r.amount_close - r.amount_open, places=2)
        self.assertAlmostEqual(out[out.asset_ticker == 'ABC'].iloc[0].amount_close, 5000.0)

    def test_trade_booked_in_usd_on_a_cad_row(self):
        # buy 5 at USD 72.7 (= CAD 100 at the day's rate) on a position the base keeps in CAD
        ps = pd.DataFrame([
            dict(date=dt.date(2026, 1, 29), asset_group='Stock', asset_ticker='XYZ CN', units_close=10, amount_open=1000.0,
                 amount_close=1000.0, amount_transaction=0.0, avg_price_transaction=0.0, pnl_dividend=0.0, pnl_total=0.0,
                 price_close=100.0, avg_cost=90.0, currency='CAD'),
            dict(date=dt.date(2026, 1, 30), asset_group='Stock', asset_ticker='XYZ CN', units_close=15, amount_open=1000.0,
                 amount_close=1500.0, amount_transaction=369.7, avg_price_transaction=73.94, pnl_dividend=0.0, pnl_total=130.3,
                 price_close=100.0, avg_cost=90.0, currency='CAD'),
        ])
        out = ps_to_usd(ps, []).sort_values('date')
        r = out.iloc[1]
        self.assertAlmostEqual(r.amount_transaction, 369.7)                      # already USD: not converted again
        self.assertAlmostEqual(r.pnl_total, r.amount_close - r.amount_open - r.amount_transaction, places=2)
        self.assertLess(abs(r.pnl_total), 5)                                     # no phantom gain from the currency gap


class DayGridTests(TestCase):
    def test_weekend_coupon_moves_to_next_business_day(self):
        days = list(pd.bdate_range('2026-04-16', '2026-04-21').date)
        rows = pd.DataFrame([dict(trade_date=dt.date(2026, 4, 18), type='COUPON', asset_id='XYZ 5 04/18/30', amount=100.0),
                             dict(trade_date=dt.date(2026, 4, 17), type='COUPON', asset_id='ABC', amount=50.0),
                             dict(trade_date=dt.date(2026, 4, 25), type='COUPON', asset_id='ABC', amount=50.0)])
        out = to_grid(rows, days)
        self.assertEqual(list(out.trade_date), [dt.date(2026, 4, 20), dt.date(2026, 4, 17)])
        self.assertAlmostEqual(out.amount.sum(), 150.0)


class AmortizingBondTests(TestCase):
    """Fictitious amortizing bond: the bases count 120k of face, the administrator values 100k."""

    def setup(self, reps):
        D = dt.date
        cut = D(2026, 3, 2)
        ps = pd.DataFrame([dict(date=cut, asset_group='Bond', asset_id='XYZ 1 01/01/30', units_close=120000.0, avg_cost=0.9,
                                amount_close=108000.0)])
        led = pd.DataFrame([
            dict(trade_date=D(2026, 4, 6), type='AMORTIZATION', asset_id='XYZ 1 01/01/30', units=0.0, amount=20000.0, source='Extrato', is_reversal=False),
            dict(trade_date=D(2026, 4, 9), type='SELL', asset_id='XYZ 1 01/01/30', units=-150000.0, amount=72000.0, source='Extrato', is_reversal=False),
        ])
        days = pd.bdate_range(cut, D(2026, 4, 10))
        uv = pd.DataFrame({'XYZ 1 01/01/30': 0.9}, index=days.date)
        matcher = AliasMatcher([dict(asset_id='XYZ 1 01/01/30', isin='XS0000000001')])
        I = dict(ps=ps, led=led, cutover=cut, today=D(2026, 4, 10), aliases=[], matcher=matcher, reps=reps)
        long, _, _ = period_b(I, uv)
        return I, long.set_index('date')

    def test_amortization_reduces_face_and_admin_value_rescales_count(self):
        rep = dict(date=dt.date(2026, 3, 31), holdings=[dict(section='BONDS', isin='XS0000000001', qty=150000.0, value=90000.0)])
        I, g = self.setup([rep])
        self.assertAlmostEqual(g.loc[dt.date(2026, 3, 31), 'units'], 100000.0)           # 120 scaled to the admin value
        self.assertAlmostEqual(g.loc[dt.date(2026, 4, 6), 'units'], 80000.0)             # amortized 20 at par
        self.assertAlmostEqual(g.loc[dt.date(2026, 4, 6), 'pnl'], 20000.0 - 20000 * 0.9)    # cash at par vs mark
        self.assertAlmostEqual(g.loc[dt.date(2026, 4, 9), 'pnl'], 72000.0 - 80000 * 0.9)    # sale at original face closes it
        self.assertEqual(I['qty_rescaled'][0]['asset'], 'XYZ 1 01/01/30')

    def test_no_admin_report_keeps_count(self):
        I, g = self.setup([])
        self.assertAlmostEqual(g.loc[dt.date(2026, 3, 31), 'units'], 120000.0)
        self.assertAlmostEqual(g.loc[dt.date(2026, 4, 6), 'units'], 100000.0)


class AlphaVsNeutralTests(TestCase):
    """Decomposition against BMA3070 (30% B500T + 70% LBUSTRUU, monthly rebalance)."""

    def setUp(self):
        from finance.perf import alpha
        self.a = alpha
        rng = np.random.default_rng(7)
        self.days = pd.bdate_range('2025-01-31', '2025-04-30')
        n = len(self.days)
        self.eq = pd.Series(100 * np.cumprod(1 + rng.normal(0.0004, 0.01, n)), index=self.days)
        self.fi = pd.Series(100 * np.cumprod(1 + rng.normal(0.0002, 0.003, n)), index=self.days)
        self.bma = self.a.mix(self.eq, self.fi)
        self.lv = pd.DataFrame({alpha.NEUTRAL: self.bma, alpha.EQ_LEG: self.eq, alpha.FI_LEG: self.fi})

    def fund(self, fee=0.0, tilt=0.0, alpha_eq=0.0):
        """A fund holding the neutral (plus an equity tilt), paying `fee` a day and beating the equity leg by alpha_eq a day."""
        W = self.a.drift_weight(self.eq, self.fi)
        be, bf = self.eq.pct_change(), self.fi.pct_change()
        nav, rows, navs = 100.0, [], []
        for i, d in enumerate(self.days):
            if i:
                we = W.iloc[i] + tilt
                me, mf = nav * we, nav * (1 - we)
                pe, pf = me * (be.iloc[i] + alpha_eq), mf * bf.iloc[i]
                rows += [dict(date=d, bucket='ETFs de ações', mv_open=me, net_invested=0.0, pnl=pe),
                         dict(date=d, bucket='ETFs de crédito', mv_open=mf, net_invested=0.0, pnl=pf)]
                nav = nav + pe + pf - nav * fee
            navs.append(nav)
        f = pd.DataFrame({'nav': navs, 'cota': np.array(navs) / 100}, index=self.days)
        return f, pd.DataFrame(rows)

    def test_mix_rebalances_at_month_end(self):
        feb = self.days[(self.days > '2025-01-31') & (self.days <= '2025-02-28')]
        m0 = pd.Timestamp('2025-01-31')
        exp = 0.3 * self.eq[feb[-1]] / self.eq[m0] + 0.7 * self.fi[feb[-1]] / self.fi[m0]
        self.assertAlmostEqual(self.bma[feb[-1]] / self.bma[m0], exp, places=10)
        self.assertAlmostEqual(self.a.drift_weight(self.eq, self.fi)[pd.Timestamp('2025-03-03')], 0.3, places=12)

    def test_neutral_fund_has_no_alpha(self):
        f, pab = self.fund()
        d = self.a.daily_effects(f, pab, self.lv, None)
        for k in self.a.EFFECTS:
            self.assertLess(d[k].abs().max(), 1e-10, k)

    def test_effects_add_up_and_land_in_the_right_bucket(self):
        f, pab = self.fund(fee=0.01 / 360, tilt=0.1, alpha_eq=0.0002)
        d = self.a.daily_effects(f, pab, self.lv, None)
        np.testing.assert_allclose(d[self.a.EFFECTS].sum(axis=1), d.rp - d.rb, atol=1e-12)
        rows = self.a.monthly(d, None)
        for r in rows:
            self.assertAlmostEqual(sum(r[k] for k in self.a.EFFECTS), r['fund'] - r['bench'], places=10)
        tot = {k: sum(r[k] for r in rows) for k in self.a.EFFECTS}
        self.assertAlmostEqual(tot['rep'], 0.0, places=10)
        self.assertLess(tot['other'], 0)                          # the fee
        self.assertGreater(tot['sel_eq'], 0)                      # the equity alpha
        self.assertAlmostEqual(tot['sel_fi'], 0.0, places=10)
        Rp, Rb, e = self.a.link(d.rp, d.rb, d[self.a.EFFECTS])    # whole period, linked
        self.assertAlmostEqual(float(e.sum()), Rp - Rb, places=12)
        self.assertAlmostEqual(Rp, f.cota.iloc[-1] / f.cota.iloc[0] - 1, places=12)

    def test_a_switch_inside_a_class_does_not_change_its_weight(self):
        f, pab = self.fund()
        day = pab.date.iloc[40]
        base = self.a.daily_effects(f, pab, self.lv, None)
        eq = pab[(pab.date == day) & (pab.bucket == 'ETFs de ações')].iloc[0]
        # Same equity sleeve, split into SPY sold and QQQ bought for 10% of the NAV: nothing changes.
        switch = pd.DataFrame([dict(date=day, bucket='ETFs de ações', mv_open=eq.mv_open, net_invested=-10.0, pnl=eq.pnl),
                               dict(date=day, bucket='ETFs de ações', mv_open=0.0, net_invested=10.0, pnl=0.0)])
        pab2 = pd.concat([pab.drop(eq.name), switch], ignore_index=True)
        d = self.a.daily_effects(f, pab2, self.lv, None)
        self.assertAlmostEqual(d.we[day], base.we[day], places=12)
        for k in self.a.EFFECTS:
            self.assertAlmostEqual(d[k][day], base[k][day], places=12, msg=k)
        # Net buying still adds to the weight; net selling keeps the opening value.
        buy = pab2.copy(); buy.loc[buy.index[-1], 'net_invested'] = 15.0
        self.assertAlmostEqual(self.a.daily_effects(f, buy, self.lv, None).we[day] - base.we[day],
                               5.0 / f.nav.shift(1)[day], places=12)
        sell = pab2.copy(); sell.loc[sell.index[-1], 'net_invested'] = 0.0
        self.assertAlmostEqual(self.a.daily_effects(f, sell, self.lv, None).we[day], base.we[day], places=12)

    def test_without_index_history_it_says_so(self):
        idx = pd.DataFrame(columns=['date', 'asset', 'flt_value'])
        lv, last, info = self.a.neutral_levels(idx, {}, self.days)
        self.assertIsNone(lv)
        self.assertIn('BMA3070', info[0])

    def test_indices_are_carried_by_etfs_after_the_last_close(self):
        cut = pd.Timestamp('2025-03-14')
        rows = [dict(date=d.date(), asset=c, flt_value=float(s[d])) for c, s in self.lv.items() for d in s.index if d <= cut]
        idx = pd.DataFrame(rows)
        prox = {'IVV': self.eq * 5.0, 'AGG': self.fi * 0.9}
        lv, last, info = self.a.neutral_levels(idx, prox, self.days)
        self.assertEqual(last, cut)
        self.assertFalse(lv.isna().any().any())
        for c in self.lv.columns:                                 # proxies move exactly like the indices here
            np.testing.assert_allclose(lv[c].pct_change().dropna(), self.lv[c].pct_change().dropna(), atol=1e-10)
        self.assertTrue(any('estimativa' in i for i in info))
        lv2, _, info2 = self.a.neutral_levels(idx, {}, self.days)
        self.assertTrue(lv2[self.a.NEUTRAL][self.days > cut].isna().all())
        self.assertTrue(any('para em' in i for i in info2))

    def test_closes_stored_a_day_late_from_some_month_on_are_redated(self):
        late = self.eq.copy()
        cut = pd.Timestamp('2025-03-01')
        after = late.index >= cut
        stored = pd.concat([late[~after], pd.Series(late[after].values[:-1], index=late.index[after][1:])])   # from March, each close lands a day later
        lags = self.a.month_lags(stored, self.eq * 3)
        self.assertEqual(lags[pd.Period('2025-02', 'M')], 0)
        self.assertEqual(lags[pd.Period('2025-04', 'M')], 1)
        fixed = self.a.redate(stored, lags, self.eq.index)
        common = fixed.index.intersection(self.eq.index)
        np.testing.assert_allclose(fixed[common].values, self.eq[common].values)
