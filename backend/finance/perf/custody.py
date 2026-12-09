"""
Parser for the custodian's securities transaction list (UBS e-banking "Transaction list" export, .csv).

Layout: one header row ("Valuation date;Banking relationship;Portfolio;...;Trade date;...;Description 1;
Description 2;...;ISIN;Ccy.;Number/Amt.;Ccy.;Trans. price;...;Trans. value;Accrued interest;...") and a
footer "Transaction list: All transactions from dd.mm.yyyy to dd.mm.yyyy". Separator ';', thousands
with an apostrophe (1'064'045), prices may carry a flag letter ("757.53 a"), bond prices are in %.

Unlike the cash statement it lists every trade with its execution price and date, and every income
event, but none of the fund's own cash movements (subscriptions, fees). The engine uses it only to
fill what the cash statement does not cover yet (see engine.load_inputs).

Rows come out in the shape of finance.BankTransaction, with `account` ending in CUSTODY_SUFFIX.
"""
import csv
import hashlib
import io
import re

from .statement import _date

CUSTODY_SUFFIX = ' CUSTODIA'
# Withholding on dividends paid to the fund (Bahamas, no treaty): the transaction list shows the gross
# dividend, the cash statement the net amount. Bond interest is paid gross.
DIVIDEND_WITHHOLDING = 0.30

TYPE_MAP = {
    'Stock Market Spot Purchase': 'BUY',
    'Stock Market Spot Sale': 'SELL',
    'Interest': 'COUPON',
    'Securities Repayment': 'REDEMPTION',
    'Repayments': 'REDEMPTION',
    'Partial redemption without security booking': 'AMORTIZATION',
}
# moves of securities without cash: listed in pairs (out/in) when they are internal; a lone one changes
# the position and is reported by the engine for review
NO_CASH_MOVES = ('Securities change speciality', 'Outgoing from Securities Transfer', 'Incoming from Securities Transfer',
                 'Title shift outgoing securities to block', 'Incoming securities from title shift entry blocked',
                 'Carry out securities receipt without payment', 'Outgoing from Trading Currency Transfer',
                 'Incoming from Trading Currency Transfer')


def _n(s):
    s = (s or '').strip().replace("'", '').replace('’', '')
    s = re.sub(r'\s*[a-zA-Z]$', '', s).strip()
    pct = s.endswith('%')
    if pct:
        s = s[:-1]
    try:
        v = float(s)
    except ValueError:
        return None
    return v / 100 if pct else v


def _kind(desc1):
    if desc1 in TYPE_MAP:
        return TYPE_MAP[desc1]
    if 'dividend' in desc1.lower():
        return 'DIVIDEND'
    if desc1.startswith(('Sale FX', 'Purchase FX')):
        return 'TRANSFER'
    return 'OTHER'


def looks_like_custody_csv(data: bytes) -> bool:
    head = data[:600].decode('utf-8-sig', errors='ignore')
    return 'Trade date' in head and 'Trans. price' in head and ';' in head


def parse_csv(data: bytes, matcher):
    """Return (meta, rows). Raises ValueError with a readable message on a wrong file."""
    text = data.decode('utf-8-sig', errors='replace')
    rdr = csv.reader(io.StringIO(text), delimiter=';')
    try:
        hdr = [h.strip().rstrip(',') for h in next(rdr)]
    except StopIteration:
        raise ValueError('arquivo vazio')
    need = ['Trade date', 'Booking', 'Description 1', 'Description 2', 'ISIN', 'Number/Amt.', 'Trans. price', 'Trans. value']
    missing = [n for n in need if n not in hdr]
    if missing:
        raise ValueError('Colunas ausentes na lista de transações da custódia: ' + ', '.join(missing))
    col = {}
    for j, h in enumerate(hdr):
        col.setdefault(h, j)
    g = lambda r, k: (r[col[k]].strip() if k in col and col[k] < len(r) else '')

    meta, rows, seen = {}, [], {}
    for r in rdr:
        if not r:
            continue
        m = re.search(r'from (\d\d\.\d\d\.\d{4}) to (\d\d\.\d\d\.\d{4})', r[0])
        if m:
            meta['from'], meta['until'] = _date(m.group(1)), _date(m.group(2))
            continue
        td = _date(g(r, 'Trade date'))
        if not td:
            continue
        d1, d2 = g(r, 'Description 1'), g(r, 'Description 2')
        rev = d1 == 'Reversal'
        base = d2 if rev else d1
        typ = _kind(base)
        if base in NO_CASH_MOVES:
            typ = 'OTHER'
        isin = g(r, 'ISIN')
        qty = _n(g(r, 'Number/Amt.')) or 0.0
        val = _n(g(r, 'Trans. value')) or 0.0
        acc = _n(g(r, 'Accrued interest')) or 0.0
        px = _n(g(r, 'Trans. price'))
        account = (g(r, 'Banking relationship') or g(r, 'Portfolio')) + CUSTODY_SUFFIX
        units, amount = 0.0, 0.0
        if typ in ('BUY', 'SELL', 'REDEMPTION'):
            units = qty                                  # signed in the file: + in, − out (reversals flipped)
            amount = -(val + acc)                        # cash: purchases paid, sales/repayments received
        elif typ in ('DIVIDEND', 'COUPON', 'AMORTIZATION'):
            gross = qty if qty else val                  # Number/Amt. keeps the cents; Trans. value is rounded
            amount = gross * (1 - DIVIDEND_WITHHOLDING) if typ == 'DIVIDEND' else gross
        asset = matcher.from_isin(isin) if isin else None
        if not asset and typ != 'OTHER':
            asset = matcher.from_description(g(r, 'Description 2') if not rev else g(r, 'Description 3'))
        # stable key: the same row in a later (cumulative) export maps to the same record
        sig = '|'.join([str(td), g(r, 'Booking'), d1, d2, isin, f'{qty:.6f}', f'{val:.2f}', g(r, 'Order no.'), g(r, 'External reference')])
        k = seen.get(sig, 0); seen[sig] = k + 1
        txn = 'C' + hashlib.sha1(sig.encode()).hexdigest()[:20] + f'-{k}'
        rows.append(dict(
            account=account[:64], trade_date=td, trade_time=g(r, 'Trade time')[:16],
            booking_date=_date(g(r, 'Booking')), value_date=_date(g(r, 'Value date')), currency='USD',
            amount=round(amount, 2), balance=None, txn_no=txn,
            desc1=f'{base}; {d2 if not rev else g(r, "Description 3")}'.strip('; '), desc2=('Reversal' if rev else ''),
            desc3=f'ISIN {isin}; Number/Amt. {qty}; Trans. price {px}; Trans. value {val}; Accrued {acc}',
            type=typ, asset_id=asset or '', units=units, price=px, accrued=acc or None, is_reversal=rev,
            counterparty=''))
    if not rows:
        raise ValueError('nenhuma transação encontrada: este não parece a lista de transações da custódia (.csv).')
    meta['account'] = rows[0]['account']
    return meta, rows
