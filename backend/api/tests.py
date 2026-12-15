"""Regression tests for the NaN poisoning that returned HTTP 500 on every
endpoint serializing a Stock (``/api/stocks/``, ``/api/portfolio/``).

Note: Postgres stores NaN / Infinity in a ``double precision`` column, which is
how the bad rows survived in production. SQLite silently coerces them to NULL,
so the tests below exercise the serializers and helpers against in-memory
instances rather than relying on a database round trip.
"""

import io
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from openpyxl import Workbook
from rest_framework import serializers
from rest_framework.renderers import JSONRenderer
from rest_framework.test import APIClient

from api.serializers import PortfolioItemSerializer, StockSerializer, json_safe
from finance.management.commands.clean_nonfinite_stocks import _bad, _scrub_json
from api.models import CommitteeDecision
from finance.models import PortfolioItem, PortfolioSnapshot, Stock
from finance.services import finite

NAN = float("nan")
INF = float("inf")


class FiniteHelperTests(TestCase):
    def test_non_finite_becomes_none(self):
        for value in (NAN, INF, -INF, None, "not a number"):
            self.assertIsNone(finite(value), value)

    def test_real_numbers_survive(self):
        self.assertEqual(finite(12.5), 12.5)
        self.assertEqual(finite("3"), 3.0)
        self.assertEqual(finite(0), 0.0)

    def test_nan_is_truthy(self):
        """The original guard was `if not current_price`, which NaN sails past."""
        self.assertTrue(bool(NAN))

    def test_json_safe_walks_nested_structures(self):
        payload = {"a": NAN, "b": [1.0, INF], "c": {"d": 2.5}, "e": "text"}
        self.assertEqual(
            json_safe(payload),
            {"a": None, "b": [1.0, None], "c": {"d": 2.5}, "e": "text"},
        )


class UnguardedRendererTests(TestCase):
    """Documents the failure mode the fix protects against."""

    def test_json_renderer_rejects_non_finite_floats(self):
        class Unguarded(serializers.Serializer):
            price = serializers.FloatField()

        with self.assertRaises(ValueError) as ctx:
            JSONRenderer().render(Unguarded({"price": NAN}).data)
        self.assertIn("JSON compliant", str(ctx.exception))


class StockSerializerNonFiniteTests(TestCase):
    def test_renders_without_raising(self):
        # SQLite coerces NaN to NULL on write, so poison the in-memory instance
        # to mimic a row loaded from Postgres.
        poisoned = Stock.objects.create(ticker="NANCO", company_name="Poisoned Co")
        poisoned.current_price, poisoned.forward_pe, poisoned.previous_close = NAN, INF, -INF
        healthy = Stock.objects.create(ticker="GOOD", company_name="Fine Co",
                                       current_price=100.0)

        data = [StockSerializer(s).data for s in (poisoned, healthy)]
        rendered = JSONRenderer().render(data)  # this is what used to 500

        self.assertNotIn(b":NaN", rendered)
        self.assertNotIn(b":Infinity", rendered)
        self.assertIsNone(data[0]["current_price"])
        self.assertIsNone(data[0]["forward_pe"])
        self.assertIsNone(data[0]["previous_close"])
        self.assertEqual(data[1]["current_price"], 100.0)

    def test_nested_stock_details_are_scrubbed(self):
        stock = Stock.objects.create(ticker="NANCO", company_name="Poisoned Co")
        snapshot = PortfolioSnapshot.objects.create(date="2026-07-27")
        item = PortfolioItem.objects.create(
            snapshot=snapshot, stock=stock, ticker="NANCO", asset_type="Equity",
            quantity=10.0, average_cost=5.0, market_value=50.0)
        item.stock.current_price = NAN

        data = PortfolioItemSerializer(item).data
        JSONRenderer().render(data)

        self.assertIsNone(data["stock_details"]["current_price"])
        self.assertEqual(data["current_value"], 50.0)


class PortfolioEndpointTests(TestCase):
    def test_list_returns_200(self):
        stock = Stock.objects.create(ticker="GOOD", company_name="Fine Co",
                                     current_price=100.0)
        snapshot = PortfolioSnapshot.objects.create(date="2026-07-27")
        PortfolioItem.objects.create(snapshot=snapshot, stock=stock, ticker="GOOD",
                                     asset_type="Equity", quantity=10.0,
                                     average_cost=5.0, market_value=50.0)

        client = APIClient()
        client.force_authenticate(user=User.objects.create_user("tester", password="pw"))

        res = client.get("/api/portfolio/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()[0]["ticker"], "GOOD")

    def test_empty_newest_snapshot_does_not_blank_the_dashboard(self):
        """An upload that died half-way leaves a snapshot with no items. The list
        must fall back to the last snapshot that actually holds positions instead
        of returning [] and sending the dashboard to "No holdings yet"."""
        good = PortfolioSnapshot.objects.create(date="2026-11-10")
        PortfolioItem.objects.create(snapshot=good, ticker="GOOD", asset_type="Equity",
                                     quantity=10.0, average_cost=5.0, market_value=50.0)
        empty = PortfolioSnapshot.objects.create(date="2026-11-11")

        client = APIClient()
        client.force_authenticate(user=User.objects.create_user("tester", password="pw"))

        body = client.get("/api/portfolio/").json()
        self.assertEqual([h["ticker"] for h in body], ["GOOD"])

        # An explicit snapshot_id is still honoured, empty or not.
        self.assertEqual(client.get(f"/api/portfolio/?snapshot_id={empty.id}").json(), [])

    def test_an_unpriced_snapshot_does_not_zero_the_dashboard(self):
        """Bloomberg answering #N/A lands quantities with every price at zero. That
        snapshot has rows, so it is "the latest" — and it used to put a book worth 0
        on screen. The last priced upload is the one to show."""
        good = PortfolioSnapshot.objects.create(date="2026-11-10")
        PortfolioItem.objects.create(snapshot=good, ticker="AMZN", asset_type="Equity",
                                     quantity=2145.0, average_cost=5.0, price=268.71,
                                     market_value=576383.0)
        unpriced = PortfolioSnapshot.objects.create(date="2026-11-11")
        PortfolioItem.objects.create(snapshot=unpriced, ticker="AMZN", asset_type="Equity",
                                     quantity=2145.0, average_cost=0.0, price=0.0,
                                     market_value=0.0)

        client = APIClient()
        client.force_authenticate(user=User.objects.create_user("tester", password="pw"))

        body = client.get("/api/portfolio/").json()
        self.assertEqual(len(body), 1)
        self.assertEqual(body[0]["market_value"], 576383.0)
        # and it says which upload it is, so the page can flag that it is not today's
        self.assertEqual(body[0]["snapshot_date"], "2026-11-10")
        self.assertIsNotNone(body[0]["snapshot_at"])

        # Asking for it by id still returns it as stored.
        self.assertEqual(
            client.get(f"/api/portfolio/?snapshot_id={unpriced.id}").json()[0]["market_value"], 0.0)

    def test_no_snapshot_at_all_returns_empty(self):
        client = APIClient()
        client.force_authenticate(user=User.objects.create_user("tester", password="pw"))
        self.assertEqual(client.get("/api/portfolio/").json(), [])


class CleanNonFiniteCommandTests(TestCase):
    def test_bad_detects_only_non_finite_floats(self):
        self.assertTrue(_bad(NAN))
        self.assertTrue(_bad(INF))
        self.assertFalse(_bad(0.0))
        self.assertFalse(_bad(None))
        self.assertFalse(_bad("text"))

    def test_scrubs_nested_json(self):
        cleaned, changed = _scrub_json([{"revenue": NAN, "year": 2025}])
        self.assertTrue(changed)
        self.assertEqual(cleaned, [{"revenue": None, "year": 2025}])

    def test_leaves_clean_json_untouched(self):
        payload = [{"revenue": 1.0, "year": 2025}]
        cleaned, changed = _scrub_json(payload)
        self.assertFalse(changed)
        self.assertEqual(cleaned, payload)

    def test_command_runs_on_a_clean_table(self):
        Stock.objects.create(ticker="GOOD", company_name="Fine Co", current_price=1.0)
        call_command("clean_nonfinite_stocks", verbosity=0)
        call_command("clean_nonfinite_stocks", "--dry-run", verbosity=0)


def _workbook(rows):
    wb = Workbook()
    ws = wb.active
    ws.title = "Data"
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    buf.name = "DashboardData.xlsx"
    return buf


class UploadExcelEmptyTests(TestCase):
    """An unparseable sheet must not leave a blank snapshot for the UI to jump to."""

    def test_unrecognised_sheet_is_rejected(self):
        res = APIClient().post(
            "/api/snapshots/upload_excel/",
            {"file": _workbook([["Coluna A", "Coluna B"], ["x", 1]])},
            format="multipart",
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("columns_detected", res.json())
        self.assertEqual(PortfolioSnapshot.objects.count(), 0)

    def test_valid_sheet_still_works(self):
        res = APIClient().post(
            "/api/snapshots/upload_excel/",
            {"file": _workbook([["Ticker", "Quantity", "PX_LAST"], ["PETR4 BZ", 100, 38.5]])},
            format="multipart",
        )
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.json()["items_created"], 1)
        self.assertEqual(PortfolioSnapshot.objects.count(), 1)

    def test_bloomberg_junk_in_currency_does_not_kill_the_upload(self):
        """A cell longer than its column used to abort the whole INSERT
        (DataError: value too long for character varying(10)), so the day's
        portfolio never landed and the dashboard froze on the previous upload."""
        res = APIClient().post(
            "/api/snapshots/upload_excel/",
            {"file": _workbook([
                ["Ticker", "Quantity", "PX_LAST", "Currency"],
                ["PETR4 BZ", 100, 38.5, "#N/A Field Not Applicable"],
                ["SPY US", 10, 670.0, "USD Curncy"],
                ["IVVB11 BZ", 5, 300.0, "BRL"],
            ])},
            format="multipart",
        )
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.json()["items_created"], 3)
        self.assertEqual(
            [i.currency for i in PortfolioItem.objects.order_by("id")],
            [None, "USD", "BRL"],
        )

    def test_an_oversized_cell_is_trimmed_to_the_column(self):
        res = APIClient().post(
            "/api/snapshots/upload_excel/",
            {"file": _workbook([
                ["Ticker", "Quantity", "PX_LAST"],
                ["X" * 250, 100, 38.5],
            ])},
            format="multipart",
        )
        self.assertEqual(res.status_code, 201)
        self.assertEqual(len(PortfolioItem.objects.get().ticker), 100)

    def test_an_equity_symbol_that_does_not_fit_still_uploads(self):
        """Stock.ticker is varchar(10) as well; an odd symbol costs the Stock link,
        not the whole upload."""
        res = APIClient().post(
            "/api/snapshots/upload_excel/",
            {"file": _workbook([
                ["Ticker", "Quantity", "PX_LAST", "Type"],
                ["VERYLONGSYMBOL123 US", 10, 500.0, "Equity"],
                ["SPY US", 10, 670.0, "Equity"],
            ])},
            format="multipart",
        )
        self.assertEqual(res.status_code, 201)
        self.assertEqual(PortfolioItem.objects.count(), 2)
        self.assertEqual(Stock.objects.count(), 1)

    def test_a_sheet_with_no_prices_at_all_is_rejected(self):
        """Bloomberg down: quantities come through, every price cell is #N/A. Saving
        that stores a book worth zero and freezes the dashboard silently."""
        res = APIClient().post(
            "/api/snapshots/upload_excel/",
            {"file": _workbook([
                ["Ticker", "Quantity", "PX_LAST", "Market Value", "Currency"],
                ["AMZN US", 2145, "#N/A N/A", "#N/A N/A", "#N/A Field Not Applicable"],
                ["META US", 980, "#N/A N/A", "#N/A N/A", "#N/A Field Not Applicable"],
            ])},
            format="multipart",
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("#N/A", res.json()["error"])
        self.assertEqual(res.json()["holdings_without_price"], 2)
        self.assertEqual(PortfolioSnapshot.objects.count(), 0)
        self.assertEqual(PortfolioItem.objects.count(), 0)

    def test_a_partly_priced_sheet_still_lands(self):
        """One name Bloomberg cannot price is not a reason to drop the whole day."""
        res = APIClient().post(
            "/api/snapshots/upload_excel/",
            {"file": _workbook([
                ["Ticker", "Quantity", "PX_LAST"],
                ["AMZN US", 2145, "#N/A N/A"],
                ["META US", 980, 641.44],
            ])},
            format="multipart",
        )
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.json()["items_created"], 2)

    def test_a_failure_while_saving_leaves_no_snapshot(self):
        """The snapshot and its items commit together: a database error part-way
        through must not leave an empty snapshot shadowing the last good upload."""
        with mock.patch.object(PortfolioItem.objects, "bulk_create",
                               side_effect=RuntimeError("boom")):
            res = APIClient().post(
                "/api/snapshots/upload_excel/",
                {"file": _workbook([["Ticker", "Quantity", "PX_LAST"], ["PETR4 BZ", 100, 38.5]])},
                format="multipart",
            )
        self.assertEqual(res.status_code, 500)
        self.assertEqual(PortfolioSnapshot.objects.count(), 0)
        self.assertEqual(PortfolioItem.objects.count(), 0)

    def test_header_below_a_title_row_is_found(self):
        res = APIClient().post(
            "/api/snapshots/upload_excel/",
            {"file": _workbook([
                ["Bloomberg export", None, None],
                [None, None, None],
                ["Ticker", "Quantity", "PX_LAST"],
                ["PETR4 BZ", 100, 38.5],
            ])},
            format="multipart",
        )
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.json()["items_created"], 1)


class UploadExcelYTDTests(TestCase):
    """CHG_PCT_YTD is optional and arrives either as a fraction or in percent units."""

    def _upload(self, rows):
        # The upload starts background threads (price refresh, performance rebuild). Left
        # running, the rebuild writes AssetAlias rows while the next test runs and SQLite
        # answers "database table is locked". This class only checks the parsed values.
        with mock.patch("threading.Thread"):
            res = APIClient().post(
                "/api/snapshots/upload_excel/",
                {"file": _workbook(rows)},
                format="multipart",
            )
        self.assertEqual(res.status_code, 201, res.content)
        return PortfolioItem.objects.latest("id")

    def test_fraction_is_scaled_to_percent(self):
        # Percent-formatted Excel cells reach pandas as 0.1234 = 12.34%
        item = self._upload([
            ["Ticker", "Quantity", "PX_LAST", "CHG_PCT_YTD"],
            ["PETR4 BZ", 100, 38.5, 0.1234],
        ])
        self.assertAlmostEqual(item.chg_pct_ytd, 12.34, places=4)

    def test_percent_units_pass_through(self):
        item = self._upload([
            ["Ticker", "Quantity", "PX_LAST", "CHG_PCT_YTD"],
            ["PETR4 BZ", 100, 38.5, -12.34],
        ])
        self.assertAlmostEqual(item.chg_pct_ytd, -12.34, places=4)

    def test_missing_column_stays_null(self):
        item = self._upload([
            ["Ticker", "Quantity", "PX_LAST"],
            ["PETR4 BZ", 100, 38.5],
        ])
        self.assertIsNone(item.chg_pct_ytd)

    def test_bloomberg_na_stays_null(self):
        # Corporate bonds do not support CHG_PCT_YTD — a fake 0.00% would read as flat.
        for na in ("#N/A N/A", "#N/A Field Not Applicable", "#N/A Invalid Security"):
            with self.subTest(na=na):
                item = self._upload([
                    ["Ticker", "Quantity", "PX_LAST", "CHG_PCT_YTD"],
                    ["XS1234567890 Corp", 100, 98.5, na],
                ])
                self.assertIsNone(item.chg_pct_ytd)

    def test_blank_cell_stays_null(self):
        item = self._upload([
            ["Ticker", "Quantity", "PX_LAST", "CHG_PCT_YTD"],
            ["LQD US", 100, 108.2, 0.0812],
            ["XS1234567890 Corp", 100, 98.5, None],
        ])
        self.assertIsNone(item.chg_pct_ytd)
        etf = PortfolioItem.objects.get(ticker="LQD US")
        self.assertAlmostEqual(etf.chg_pct_ytd, 8.12, places=4)

    def test_small_percent_values_in_a_percent_column_are_not_scaled(self):
        # Bloomberg's CHG_PCT_YTD is in percent units. A -0.65% next to a 10.12% used to be
        # read as a fraction and shown as -65%.
        self._upload([
            ["Ticker", "Quantity", "PX_LAST", "CHG_PCT_YTD"],
            ["AMZN US EQUITY", 100, 254.0, 10.11827],
            ["IHYA LN EQUITY", 100, 7.3, -0.6503189],
            ["SDHA LN EQUITY", 100, 7.1, 0.04203817],
        ])
        got = {i.ticker: i.chg_pct_ytd for i in PortfolioItem.objects.all()}
        self.assertAlmostEqual(got["IHYA LN EQUITY"], -0.6503189, places=6)
        self.assertAlmostEqual(got["SDHA LN EQUITY"], 0.04203817, places=6)
        self.assertAlmostEqual(got["AMZN US EQUITY"], 10.11827, places=5)

    def test_zero_ytd_is_kept_as_zero(self):
        item = self._upload([
            ["Ticker", "Quantity", "PX_LAST", "CHG_PCT_YTD"],
            ["PETR4 BZ", 100, 38.5, 0],
        ])
        self.assertEqual(item.chg_pct_ytd, 0.0)


class DataMigrationTests(TestCase):
    """The 0019 migration duplicates the scrubbing logic on purpose — migrations
    must not import app code that can change under them. Keep the two in sync."""

    def test_migration_helpers_match_the_command(self):
        import importlib

        migration = importlib.import_module(
            "finance.migrations.0019_clean_nonfinite_stocks"
        )

        for value in (NAN, INF, -INF, 0.0, 1.5, None, "text"):
            self.assertEqual(migration._bad(value), _bad(value), value)

        payload = [{"revenue": NAN, "year": 2025, "nested": {"x": INF}}]
        self.assertEqual(migration._scrub_json(payload), _scrub_json(payload))

    def test_migration_is_applied(self):
        from django.db.migrations.loader import MigrationLoader
        from django.db import connection

        loader = MigrationLoader(connection)
        self.assertIn(("finance", "0019_clean_nonfinite_stocks"), loader.graph.nodes)


class CommitteeMeetingTests(TestCase):
    """Minutes are saved as one payload: header + decisions + follow-ups."""

    def setUp(self):
        self.user = User.objects.create_user("analyst", password="pw", first_name="Ana", last_name="Lista")
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _payload(self, **over):
        base = {
            "date": "2026-08-26",
            "title": "Committee 26 Aug",
            "attendees": "GS, RS",
            "status": "final",
            "stance": "neutral",
            "macro_view": "Fed on hold.",
            "target_allocation": {"equities": 55, "fixed_income": 30, "cash": 15},
            "decisions": [
                {"asset": "NVDA US", "action": "trim", "target_weight_pct": 4.0,
                 "rationale": "Size got too big.", "owner": "GS", "status": "pending"},
                {"asset": "LQD US", "action": "add", "target_weight_pct": 6.0, "status": "executed"},
            ],
            "action_items": [
                {"task": "Update the credit deck", "owner": "Ana", "done": False},
            ],
        }
        base.update(over)
        return base

    def test_create_persists_nested_children_and_author(self):
        res = self.client.post("/api/committee/meetings/", self._payload(), format="json")
        self.assertEqual(res.status_code, 201, res.content)
        body = res.json()
        self.assertEqual(len(body["decisions"]), 2)
        self.assertEqual(len(body["action_items"]), 1)
        self.assertEqual(body["author_name"], "Ana Lista")
        self.assertEqual(body["pending_count"], 1)   # the executed one does not count
        self.assertEqual([d["order"] for d in body["decisions"]], [0, 1])

    def test_update_replaces_children_so_deleted_rows_disappear(self):
        created = self.client.post("/api/committee/meetings/", self._payload(), format="json").json()
        payload = self._payload(decisions=[
            {"asset": "NVDA US", "action": "trim", "target_weight_pct": 4.0, "status": "executed"},
        ], action_items=[])
        res = self.client.put(f"/api/committee/meetings/{created['id']}/", payload, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual(len(body["decisions"]), 1)
        self.assertEqual(body["action_items"], [])
        self.assertEqual(body["pending_count"], 0)
        self.assertEqual(CommitteeDecision.objects.count(), 1)

    def test_open_decisions_skips_executed_and_watch_only_lines(self):
        self.client.post("/api/committee/meetings/", self._payload(decisions=[
            {"asset": "NVDA US", "action": "trim", "status": "pending"},
            {"asset": "LQD US", "action": "add", "status": "executed"},
            {"asset": "TSLA US", "action": "watch", "status": "pending"},
            {"asset": "IEF US", "action": "buy", "status": "partial"},
        ]), format="json")
        res = self.client.get("/api/committee/meetings/open-decisions/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual({d["asset"] for d in res.json()}, {"NVDA US", "IEF US"})
        self.assertEqual(res.json()[0]["meeting_date"], "2026-08-26")

    def test_search_matches_a_decision_asset(self):
        self.client.post("/api/committee/meetings/", self._payload(), format="json")
        res = self.client.get("/api/committee/meetings/?search=NVDA")
        self.assertEqual(len(res.json()), 1)
        self.assertEqual(len(self.client.get("/api/committee/meetings/?search=PETR").json()), 0)

    def test_non_numeric_allocation_weight_is_rejected(self):
        res = self.client.post(
            "/api/committee/meetings/",
            self._payload(target_allocation={"equities": "muito"}),
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("target_allocation", res.json())

    def test_requires_authentication(self):
        res = APIClient().get("/api/committee/meetings/")
        self.assertEqual(res.status_code, 401)


class YieldNetOfTerTests(TestCase):
    """The upload's yields are the ETF portfolio's YTM, gross of the ETF's own TER."""

    def setUp(self):
        from finance.models import AssetAlias
        # 0027 seeds the TER of the fund's ETFs onto the aliases 0024 created.
        self.assertEqual(AssetAlias.objects.get(asset_id='SDHA').expense_ratio, 0.45)
        AssetAlias.objects.update_or_create(asset_id='NEWHY', defaults=dict(
            asset_class='Fixed Income', sub_class='HY ETF', tickers='NEWHY LN EQUITY'))
        self.snap = PortfolioSnapshot.objects.create(date="2026-12-15")

    def _item(self, ticker, ytw, specific_type='Fixed Income Index'):
        return PortfolioItem.objects.create(
            snapshot=self.snap, ticker=ticker, asset_type='Fixed Income', specific_type=specific_type,
            quantity=1.0, average_cost=1.0, market_value=100.0, yield_to_worst=ytw)

    def test_etf_with_ter(self):
        data = PortfolioItemSerializer(self._item('SDHA LN EQUITY', 0.0806)).data
        self.assertEqual(data['expense_ratio'], 0.45)
        self.assertAlmostEqual(data['yield_net'], 0.0761)

    def test_bond_yield_is_already_net(self):
        data = PortfolioItemSerializer(self._item('CHTR 6.375 09/01/29', 0.0689, 'Corporate Bonds')).data
        self.assertIsNone(data['expense_ratio'])
        self.assertAlmostEqual(data['yield_net'], 0.0689)

    def test_etf_without_ter_has_no_net_yield(self):
        data = PortfolioItemSerializer(self._item('NEWHY LN EQUITY', 0.08)).data
        self.assertIsNone(data['yield_net'])

    def test_list_endpoint_carries_net_yield(self):
        self._item('HYCB NA EQUITY', 0.0849)
        client = APIClient()
        client.force_authenticate(user=User.objects.create_user("ter", password="pw"))
        row = client.get('/api/portfolio/').json()
        row = (row['results'] if isinstance(row, dict) else row)[0]
        self.assertEqual(row['expense_ratio'], 0.20)
        self.assertAlmostEqual(row['yield_net'], 0.0829)
