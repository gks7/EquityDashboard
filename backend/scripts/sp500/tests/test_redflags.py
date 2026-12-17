import datetime as dt
import unittest

from backend.scripts.sp500 import redflags

Q = [(2024, 1), (2024, 2), (2024, 3), (2024, 4), (2025, 1), (2025, 2), (2025, 3), (2025, 4), (2026, 1), (2026, 2)]
L = [f"{q}Q{str(y)[2:]}" for y, q in Q]


def co(rows, sector="Information Technology"):
    """rows: list of per-quarter dicts aligned with Q (missing quarters = {})."""
    base = {"rev": 100, "cogs": 50, "ni": 20, "cfo": 22, "da": 5, "capex": 6, "sbc": 2, "pretax": 25, "sh_dil": 100}
    m = {q: {**base, **(rows[i] if i < len(rows) else {})} for i, q in enumerate(Q)}
    return {"t": "XYZ", "n": "Xyz Inc", "s": sector, "current": True, "m": m, "latest": "2026-06-30", "filed": "2026-08-01"}


def codes(entry):
    return {f["code"]: f for f in entry["flags"]}


class RedFlagTest(unittest.TestCase):
    def test_clean_company_has_no_flags(self):
        e = redflags.company(co([{"ar": 50, "inv": 40, "ap": 30}] * 10), Q, L)
        self.assertEqual(e["flags"], [])
        self.assertEqual(e["last_quarter"], "2Q26")
        self.assertAlmostEqual(e["series"]["dso"][-1], 45.625)

    def test_receivables_outgrowing_revenue_is_new_flag(self):
        rows = [{"ar": 50}] * 9 + [{"ar": 80}]  # DSO 46 -> 73 days in the latest quarter
        f = codes(redflags.company(co(rows), Q, L))["dso"]
        self.assertEqual(f["level"], "high")
        self.assertTrue(f["new"])

    def test_old_flag_is_not_new(self):
        rows = [{"ar": 50}] * 8 + [{"ar": 70}, {"ar": 70}]
        f = codes(redflags.company(co(rows), Q, L))["dso"]
        self.assertFalse(f["new"])

    def test_profit_without_cash(self):
        rows = [{}] * 6 + [{"cfo": 8}] * 4
        self.assertEqual(codes(redflags.company(co(rows), Q, L))["cfo_ni"]["level"], "high")

    def test_deferred_revenue_shrinking_while_sales_grow(self):
        rows = [{"defrev_tot": 40}] * 6 + [{"defrev_tot": 40, "rev": 120}] * 3 + [{"defrev_tot": 30, "rev": 130}]
        self.assertEqual(codes(redflags.company(co(rows), Q, L))["defrev"]["level"], "high")

    def test_depreciation_rate_drop_reads_as_longer_useful_life(self):
        rows = [{"ppe_gross": 100, "da": 5}] * 6 + [{"ppe_gross": 100, "da": 3.5}] * 4
        f = codes(redflags.company(co(rows), Q, L))["dep_rate"]
        self.assertIn("vida útil", f["detail"])

    def test_share_split_is_not_dilution(self):
        rows = [{}] * 6 + [{"sh_dil": 1000}] * 4
        self.assertNotIn("dilution", codes(redflags.company(co(rows), Q, L)))

    def test_financials_skip_cash_rule_and_stale_companies_skipped(self):
        rows = [{}] * 6 + [{"cfo": 8}] * 4
        self.assertNotIn("cfo_ni", codes(redflags.company(co(rows, sector="Financials"), Q, L)))
        stale = co([{}] * 10)
        for q in Q[2:]:
            stale["m"][q] = {}
        self.assertIsNone(redflags.company(stale, Q, L))

    def test_build_sorts_by_score(self):
        bad = co([{"ar": 50}] * 9 + [{"ar": 80}])
        bad["t"] = "BAD"
        out = redflags.build([co([{}] * 10), bad], Q, L, dt.date(2026, 8, 2))
        self.assertEqual(out["companies"][0]["ticker"], "BAD")
        self.assertIn("dso", out["rules"])


if __name__ == "__main__":
    unittest.main()
