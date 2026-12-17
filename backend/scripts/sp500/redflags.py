"""Accounting red flags per company: working capital, backlog, capex and earnings quality.

Built from the same per-company quarterly metrics as the S&P 500 page
(derive.derive_company), so it costs no extra SEC requests. The output,
``frontend/public/data/redflags.json``, covers every current S&P 500 member;
the page filters it to the fund's holdings and the watchlist in the browser,
so no position ever lands in the (public) repository.

Every rule compares the latest reported quarter with the same quarter a year
earlier, which takes seasonality out. A flag is "new" when it fires on the
latest quarter but did not on the quarter before, i.e. the latest filing
brought it.

Thresholds live in RULES / the functions below; tune them freely.
"""

from __future__ import annotations

import datetime as dt

D = 91.25  # days in a quarter

HIGH, WATCH = "high", "watch"

# code -> (title, what it catches) — shown in the page's legend.
RULES = {
    "dso": ("Recebíveis crescendo mais que a receita",
            "DSO (contas a receber ÷ receita do trimestre × 91) sobe ≥ 10 dias e ≥ 15% contra um ano antes "
            "(alto: ≥ 20 dias e ≥ 30%). Prazo estendido, cliente pagando mais devagar ou receita puxada para o fim do trimestre."),
    "unbilled": ("Receita reconhecida e não faturada",
                 "Contract assets / unbilled receivables sobem ≥ 10 dias de receita a/a e já passam de 5% da receita do trimestre. "
                 "É receita que ainda nem virou fatura."),
    "allow": ("Provisão para devedores duvidosos caindo",
              "Recebíveis crescem > 10% a/a enquanto a PDD como % dos recebíveis cai ≥ 25%. Menos provisão infla o lucro."),
    "dio": ("Estoque crescendo mais que as vendas",
            "Dias de estoque (estoque ÷ CPV × 91) sobem ≥ 15 dias e ≥ 20% a/a (alto: ≥ 30 dias e ≥ 40%). "
            "Só quando o estoque é ≥ 5% da receita anual."),
    "dpo": ("Prazo de fornecedor esticando",
            "Dias de contas a pagar sobem ≥ 15 dias e ≥ 25% a/a. Infla o caixa operacional uma vez só."),
    "defrev": ("Receita diferida perdendo ritmo",
               "Receita diferida (contract liabilities) cresce ≥ 15 pp abaixo da receita a/a (alto: cai > 10% com receita subindo). "
               "Faturamento antecipado desacelerando costuma vir antes da receita."),
    "rpo": ("Backlog (RPO) encolhendo",
            "Remaining performance obligations caem a/a, ou crescem ≥ 20 pp abaixo da receita. Só quando o RPO é ≥ 25% da receita anual."),
    "cfo_ni": ("Lucro sem caixa",
               "Caixa operacional 12m ÷ lucro líquido 12m < 0,8 (alto: < 0,5 ou caixa negativo com lucro positivo)."),
    "dep_rate": ("Depreciação caindo em relação ao ativo",
                 "D&A 12m ÷ imobilizado bruto médio cai ≥ 15% a/a. Pode ser alongamento de vida útil — "
                 "ou muito ativo novo ainda em construção (confira a nota de PP&E)."),
    "capex_gap": ("Capex ainda não passou pelo P&L",
                  "Capex ≥ 10% da receita e D&A < 50% do capex nos últimos 12m: a depreciação futura vai pesar na margem."),
    "sbc": ("Remuneração em ações alta",
            "SBC 12m ≥ 10% da receita (alto: ≥ 20%). Despesa real que o non-GAAP e o FCF não mostram."),
    "dilution": ("Base de ações crescendo",
                 "Ações diluídas médias +2% a/a ou mais, mesmo com recompra."),
    "nonop": ("Lucro dependente de não operacional",
              "Resultado não operacional ≥ 20% do lucro antes de IR nos últimos 12m (alto: ≥ 40%). "
              "Ganhos com participações, marcação de investimentos, juros."),
    "impair": ("Impairments relevantes",
               "Baixas de goodwill/ativos ≥ 2% da receita nos últimos 12m."),
    "inv_wd": ("Baixa de estoque",
               "Write-down de estoque ≥ 1% da receita nos últimos 12m."),
    "purch_oblig": ("Compromissos de compra disparando",
                    "Obrigações de compra fora do balanço ≥ 50% da receita anual e +50% a/a. Viram baixa se a demanda virar."),
}

SERIES = ["dso", "dio", "dpo", "unbilled_days", "allow_pct", "defrev_yoy", "rev_yoy", "rpo_yoy",
          "cfo_ni", "da_capex", "dep_rate", "sbc_rev", "nonop_share"]


def _g(m: dict, key: str):
    v = m.get(key)
    return v if isinstance(v, (int, float)) else None


def _div(a, b):
    return a / b if a is not None and b not in (None, 0) else None


def _yoy(a, b):
    return a / b - 1 if a is not None and b is not None and b > 0 else None


def _r(x, n=4):
    return None if x is None else round(x, n)


class _Co:
    """Quarterly metrics of one company, indexed by position in the quarter list."""

    def __init__(self, m: dict, quarters: list):
        self.rows = [m.get(q, {}) for q in quarters]

    def v(self, k, key):
        return _g(self.rows[k], key) if 0 <= k < len(self.rows) else None

    def ttm(self, k, key):
        vals = [self.v(k - d, key) for d in range(4)]
        return None if None in vals else sum(vals)

    def recent(self, k, key, back=3):
        """Latest value within quarters k-back..k (for facts only filed in the 10-K)."""
        for d in range(back + 1):
            x = self.v(k - d, key)
            if x is not None:
                return x
        return None

    # ---- point-in-time ratios
    def days(self, k, num, den):
        n, d = self.v(k, num), self.v(k, den)
        return n / d * D if n is not None and d and d > 0 else None

    def dso(self, k):
        return self.days(k, "ar", "rev")

    def dio(self, k):
        return self.days(k, "inv", "cogs")

    def dpo(self, k):
        return self.days(k, "ap", "cogs")

    def unbilled_days(self, k):
        return self.days(k, "unbilled", "rev")

    def allow_pct(self, k):
        a, ar = self.v(k, "allow"), self.v(k, "ar")
        return a / (ar + a) if a is not None and ar is not None and ar + a > 0 else None

    def cfo_ni(self, k):
        c, n = self.ttm(k, "cfo"), self.ttm(k, "ni")
        return c / n if c is not None and n and n > 0 else None

    def da_capex(self, k):
        return _div(self.ttm(k, "da"), self.ttm(k, "capex"))

    def dep_rate(self, k):
        da = self.ttm(k, "da")
        # gross PP&E is often disclosed only in the 10-K: take the latest figure of each year
        g1, g0 = self.recent(k, "ppe_gross"), self.recent(k - 4, "ppe_gross")
        if da is None or g1 is None or g0 is None or g1 + g0 <= 0:
            return None
        return da / ((g1 + g0) / 2)

    def sbc_rev(self, k):
        s, r = self.ttm(k, "sbc"), self.ttm(k, "rev")
        return s / r if s is not None and r and r > 0 else None

    def nonop_share(self, k):
        n, p = self.ttm(k, "nonop"), self.ttm(k, "pretax")
        return n / p if n is not None and p and p > 0 else None

    def series(self, k, key):
        if key in ("defrev_yoy", "rev_yoy", "rpo_yoy"):
            f = {"defrev_yoy": "defrev_tot", "rev_yoy": "rev", "rpo_yoy": "rpo"}[key]
            return _yoy(self.v(k, f), self.v(k - 4, f))
        return getattr(self, key)(k)


def _fmt_d(x):
    return f"{x:.0f} d"


def _pct(x):
    return f"{x * 100:+.0f}%" if x is not None else "n/d"


def _bn(x):
    return f"US$ {x / 1e9:,.1f} bi" if abs(x) >= 1e9 else f"US$ {x / 1e6:,.0f} mi"


def flags_at(c: _Co, k: int, fin: bool = False) -> list[dict]:
    """Flags for quarter k (needs k-4 for the year-ago comparison).

    fin: Financials sector. Banks and insurers have no COGS and their
    operating cash flow swings with trading and loan books, so the cash and
    inventory/payables rules are skipped (receivables, SBC etc. still apply,
    which matters for Visa / Mastercard)."""
    out = []

    def add(code, level, detail, value=None):
        out.append({"code": code, "level": level, "detail": detail, "value": _r(value)})

    rev, rev0 = c.v(k, "rev"), c.v(k - 4, "rev")
    rev_g = _yoy(rev, rev0)
    rev_ttm = c.ttm(k, "rev")

    # 1. DSO
    d1, d0 = c.dso(k), c.dso(k - 4)
    if d1 is not None and d0:
        dd, rel = d1 - d0, d1 / d0 - 1
        if dd >= 10 and rel >= 0.15:
            ar_g = _yoy(c.v(k, "ar"), c.v(k - 4, "ar"))
            prev = c.dso(k - 1)
            add("dso", HIGH if dd >= 20 and rel >= 0.30 else WATCH,
                f"DSO {_fmt_d(d1)} (há 1 ano {_fmt_d(d0)}" + (f", tri anterior {_fmt_d(prev)}" if prev else "")
                + f"). Recebíveis {_pct(ar_g)} a/a vs receita {_pct(rev_g)}.", dd)

    # 2. unbilled
    u1, u0 = c.unbilled_days(k), c.unbilled_days(k - 4)
    ub = c.v(k, "unbilled")
    if u1 is not None and u0 is not None and ub is not None and rev and ub >= 0.05 * rev and u1 - u0 >= 10:
        add("unbilled", WATCH, f"Contract assets = {_fmt_d(u1)} de receita (há 1 ano {_fmt_d(u0)}).", u1 - u0)

    # 3. allowance
    a1, a0 = c.allow_pct(k), c.allow_pct(k - 4)
    ar_g = _yoy(c.v(k, "ar"), c.v(k - 4, "ar"))
    if a1 is not None and a0 and a0 >= 0.005 and ar_g is not None and ar_g > 0.10 and a1 / a0 - 1 <= -0.25:
        add("allow", WATCH, f"PDD {a1 * 100:.1f}% dos recebíveis (há 1 ano {a0 * 100:.1f}%), recebíveis {_pct(ar_g)} a/a.",
            a1 / a0 - 1)

    # 4. DIO
    i1, i0 = c.dio(k), c.dio(k - 4)
    inv = c.v(k, "inv")
    if i1 is not None and i0 and inv is not None and rev_ttm and inv >= 0.05 * rev_ttm:
        dd, rel = i1 - i0, i1 / i0 - 1
        if dd >= 15 and rel >= 0.20:
            inv_g = _yoy(inv, c.v(k - 4, "inv"))
            add("dio", HIGH if dd >= 30 and rel >= 0.40 else WATCH,
                f"Dias de estoque {_fmt_d(i1)} (há 1 ano {_fmt_d(i0)}). Estoque {_pct(inv_g)} a/a vs receita {_pct(rev_g)}.", dd)

    # 5. DPO
    p1, p0 = c.dpo(k), c.dpo(k - 4)
    if p1 is not None and p0 and p1 - p0 >= 15 and p1 / p0 - 1 >= 0.25:
        add("dpo", WATCH, f"Dias de contas a pagar {_fmt_d(p1)} (há 1 ano {_fmt_d(p0)}).", p1 - p0)

    # 6. deferred revenue
    dr1, dr0 = c.v(k, "defrev_tot"), c.v(k - 4, "defrev_tot")
    dr_g = _yoy(dr1, dr0)
    if dr_g is not None and rev_g is not None and rev_ttm and dr1 >= 0.05 * rev_ttm:
        if dr_g < -0.10 and rev_g > 0:
            add("defrev", HIGH, f"Receita diferida {_pct(dr_g)} a/a com receita {_pct(rev_g)}.", dr_g - rev_g)
        elif dr_g < rev_g - 0.15:
            add("defrev", WATCH, f"Receita diferida {_pct(dr_g)} a/a vs receita {_pct(rev_g)}.", dr_g - rev_g)

    # 7. RPO
    r1, r0 = c.v(k, "rpo"), c.v(k - 4, "rpo")
    rpo_g = _yoy(r1, r0)
    if rpo_g is not None and rev_ttm and r1 >= 0.25 * rev_ttm:
        if rpo_g < 0:
            add("rpo", WATCH, f"RPO {_pct(rpo_g)} a/a (receita {_pct(rev_g)}); backlog = {r1 / rev_ttm:.1f}× a receita anual.", rpo_g)
        elif rev_g is not None and rpo_g < rev_g - 0.20:
            add("rpo", WATCH, f"RPO {_pct(rpo_g)} a/a vs receita {_pct(rev_g)}; backlog = {r1 / rev_ttm:.1f}× a receita anual.",
                rpo_g - rev_g)

    # 8. CFO / NI
    cfo, ni = c.ttm(k, "cfo"), c.ttm(k, "ni")
    if not fin and cfo is not None and ni and ni > 0:
        x = cfo / ni
        if x < 0.8:
            add("cfo_ni", HIGH if x < 0.5 else WATCH,
                f"Caixa operacional 12m = {x:.2f}× o lucro líquido (há 1 ano {c.cfo_ni(k - 4) or 0:.2f}×).", x)

    # 9. depreciation rate
    dr_1, dr_0 = c.dep_rate(k), c.dep_rate(k - 4)
    if dr_1 is not None and dr_0 and dr_1 / dr_0 - 1 <= -0.15:
        add("dep_rate", WATCH,
            f"D&A ÷ imobilizado bruto {dr_1 * 100:.1f}% (há 1 ano {dr_0 * 100:.1f}%): vida útil implícita "
            f"{1 / dr_1:.1f} anos vs {1 / dr_0:.1f}.", dr_1 / dr_0 - 1)

    # 10. capex not yet depreciated
    capex, da = c.ttm(k, "capex"), c.ttm(k, "da")
    if capex and da is not None and rev_ttm and capex >= 0.10 * rev_ttm and da / capex < 0.5:
        add("capex_gap", WATCH, f"Capex 12m = {capex / rev_ttm * 100:.0f}% da receita; D&A cobre só {da / capex * 100:.0f}% dele.",
            da / capex)

    # 11. SBC
    s = c.sbc_rev(k)
    if s is not None and s >= 0.10:
        add("sbc", HIGH if s >= 0.20 else WATCH, f"SBC 12m = {s * 100:.1f}% da receita.", s)

    # 12. dilution
    sh_g = _yoy(c.v(k, "sh_dil"), c.v(k - 4, "sh_dil"))
    if sh_g is not None and 0.02 <= sh_g < 0.5:  # > 50% is a split, not dilution
        bb = c.ttm(k, "buyback")
        add("dilution", WATCH, f"Ações diluídas {_pct(sh_g)} a/a" + (" apesar de recompras." if bb else "."), sh_g)

    # 13. non-operating income
    n = c.nonop_share(k)
    if n is not None and n >= 0.20:
        add("nonop", HIGH if n >= 0.40 else WATCH, f"Não operacional = {n * 100:.0f}% do lucro antes de IR (12m).", n)

    # 14. impairments
    imp = c.ttm(k, "impair")
    if imp and rev_ttm and imp >= 0.02 * rev_ttm:
        add("impair", WATCH, f"Impairments 12m = {imp / rev_ttm * 100:.1f}% da receita.", imp / rev_ttm)

    # 15. inventory write-downs
    wd = c.ttm(k, "inv_wd")
    if wd and rev_ttm and wd >= 0.01 * rev_ttm:
        add("inv_wd", WATCH, f"Baixa de estoque 12m = {wd / rev_ttm * 100:.1f}% da receita.", wd / rev_ttm)

    # 16. purchase obligations (usually only in the 10-K)
    po1, po0 = c.recent(k, "purch_oblig"), c.recent(k - 4, "purch_oblig")
    po_g = _yoy(po1, po0)
    if po_g is not None and rev_ttm and po1 >= 0.5 * rev_ttm and po_g >= 0.5:
        add("purch_oblig", WATCH, f"Obrigações de compra {_bn(po1)} = {po1 / rev_ttm:.1f}× a receita anual "
            f"(há 1 ano {_bn(po0)}). Saltos muito grandes podem ser mudança de tag: confira a nota de commitments.", po_g)

    return out


def company(c: dict, quarters: list, labels: list, hist: int = 9) -> dict | None:
    """Red-flag entry for one company, or None when there is too little data."""
    if not c.get("current"):
        return None
    fin = c.get("s") == "Financials"
    co = _Co(c["m"], quarters)
    L = next((k for k in range(len(quarters) - 1, 4, -1)
              if co.v(k, "rev") is not None and co.v(k - 4, "rev") is not None), None)
    if L is None or L < len(quarters) - 6:  # nothing reported in the last ~year and a half
        return None
    now = flags_at(co, L, fin)
    before = {f["code"] for f in flags_at(co, L - 1, fin)} if L >= 5 else set()
    for f in now:
        f["new"] = f["code"] not in before
    ks = list(range(max(0, L - hist + 1), L + 1))
    score = sum(2 if f["level"] == HIGH else 1 for f in now)
    return {
        "ticker": c["t"], "name": c["n"], "sector": c["s"], "last_quarter": labels[L],
        "report_date": c.get("latest"), "filed": c.get("filed"),
        "score": score, "flags": now,
        "q": [labels[k] for k in ks],
        "series": {s: [_r(co.series(k, s)) for k in ks] for s in SERIES},
    }


def build(cos: list[dict], quarters: list, labels: list, today: dt.date) -> dict:
    out = [x for x in (company(c, quarters, labels) for c in cos) if x]
    out.sort(key=lambda x: (-x["score"], x["ticker"]))
    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "as_of": today.isoformat(),
        "rules": {k: {"title": t, "rule": w} for k, (t, w) in RULES.items()},
        "companies": out,
    }
