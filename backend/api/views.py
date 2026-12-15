from rest_framework import viewsets, status
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.parsers import MultiPartParser, FormParser
from finance.models import Stock, InvestmentThesis, Estimate5Y, PortfolioItem, ValuationModel, PortfolioSnapshot, HistCashTransaction, HistIndexPrice, AssetPositionHistOfficial, NAVPosition, ThesisEditHistory, AlphaDataPoint
from .serializers import StockSerializer, InvestmentThesisSerializer, Estimate5YSerializer, PortfolioItemSerializer, PortfolioSnapshotSerializer
from finance.services import update_stock_price, bloomberg_to_yfinance
from django.db import transaction
from django.db.models import Q
import pandas as pd
from datetime import datetime


class MeView(APIView):
    """Return the authenticated user's profile info."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        return Response({
            'id': user.id,
            'username': user.username,
            'first_name': user.first_name,
            'last_name': user.last_name,
            'email': user.email,
            'is_staff': user.is_staff,
        })

class StockViewSet(viewsets.ModelViewSet):
    queryset = Stock.objects.all()
    serializer_class = StockSerializer
    lookup_field = 'ticker'
    lookup_value_regex = '[^/]+'
    
    @action(detail=False, methods=['post'], url_path='add_ticker')
    def add_ticker(self, request):
        """Allows front end to easily add a ticker and immediately fetch its data"""
        ticker = request.data.get('ticker')
        if not ticker:
            return Response({"error": "Ticker is required"}, status=status.HTTP_400_BAD_REQUEST)
            
        stock = update_stock_price(ticker)
        if stock:
            serializer = self.get_serializer(stock)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        else:
            return Response({"error": "Failed to fetch stock from Yahoo Finance"}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'], url_path='save_thesis', lookup_field='ticker')
    def save_thesis(self, request, ticker=None):
        stock = self.get_object()
        user = request.user

        summary = request.data.get('thesis', '')
        conviction_val = int(request.data.get('conviction', 3))
        pe_multiple = float(request.data.get('pe_multiple', 0))
        eps_val = float(request.data.get('eps', 0))
        dividends_val = float(request.data.get('dividends', 0))

        thesis_data = {
            'summary': summary,
            'bull_case': summary,
            'bear_case': '',
            'conviction': conviction_val,
            'analyst': user,
        }

        # Use a single shared thesis per stock (get or create the first one)
        thesis = InvestmentThesis.objects.filter(stock=stock).first()
        if thesis:
            thesis.summary = summary
            thesis.bull_case = summary
            thesis.conviction = conviction_val
            thesis.analyst = user  # Track who last edited
            thesis.save()
        else:
            thesis = InvestmentThesis.objects.create(stock=stock, **thesis_data)

        Estimate5Y.objects.update_or_create(
            thesis=thesis,
            defaults={
                'target_pe_multiple': pe_multiple,
                'target_eps': eps_val,
                'accumulated_dividends_5y': dividends_val
            }
        )

        # Log edit history
        ThesisEditHistory.objects.create(
            stock=stock,
            edited_by=user,
            summary=summary,
            conviction=conviction_val,
            target_pe_multiple=pe_multiple,
            target_eps=eps_val,
            accumulated_dividends_5y=dividends_val,
        )

        return Response({"message": "Thesis and estimates saved successfully"}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get'], url_path='thesis_history', lookup_field='ticker')
    def thesis_history(self, request, ticker=None):
        """GET /api/stocks/{ticker}/thesis_history/ — Return edit history for this stock's thesis."""
        stock = self.get_object()
        history = ThesisEditHistory.objects.filter(stock=stock).select_related('edited_by')[:50]
        data = [
            {
                'id': h.id,
                'edited_by': {
                    'id': h.edited_by.id,
                    'username': h.edited_by.username,
                    'first_name': h.edited_by.first_name,
                    'last_name': h.edited_by.last_name,
                },
                'edited_at': h.edited_at.isoformat(),
                'summary': h.summary,
                'conviction': h.conviction,
                'target_pe_multiple': h.target_pe_multiple,
                'target_eps': h.target_eps,
                'accumulated_dividends_5y': h.accumulated_dividends_5y,
            }
            for h in history
        ]
        return Response(data)

    @action(detail=True, methods=['get'], url_path='get_model', lookup_field='ticker')
    def get_model(self, request, ticker=None):
        """Return the saved SOTP model state for this stock."""
        stock = self.get_object()
        try:
            model = stock.valuation_model
            return Response({'model_data': model.model_data, 'updated_at': model.updated_at})
        except ValuationModel.DoesNotExist:
            return Response({'model_data': None}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='save_model', lookup_field='ticker')
    def save_model(self, request, ticker=None):
        """Upsert the full SOTP model state for this stock."""
        stock = self.get_object()
        model_data = request.data.get('model_data')
        if model_data is None:
            return Response({'error': 'model_data is required'}, status=status.HTTP_400_BAD_REQUEST)
        # merge=true: update only the top-level keys sent (e.g. {"sheet": ...})
        # so the IRR bridge and the spreadsheet don't overwrite each other.
        if request.data.get('merge') and isinstance(model_data, dict):
            existing = ValuationModel.objects.filter(stock=stock).first()
            if existing and isinstance(existing.model_data, dict):
                model_data = {**existing.model_data, **model_data}
        ValuationModel.objects.update_or_create(
            stock=stock,
            defaults={'model_data': model_data}
        )
        return Response({'message': 'Model saved successfully'}, status=status.HTTP_200_OK)

class InvestmentThesisViewSet(viewsets.ModelViewSet):
    queryset = InvestmentThesis.objects.all()
    serializer_class = InvestmentThesisSerializer

class Estimate5YViewSet(viewsets.ModelViewSet):
    queryset = Estimate5Y.objects.all()
    serializer_class = Estimate5YSerializer

class PortfolioSnapshotViewSet(viewsets.ModelViewSet):
    queryset = PortfolioSnapshot.objects.all()
    serializer_class = PortfolioSnapshotSerializer

    @action(detail=False, methods=['post'], url_path='upload_excel', permission_classes=[AllowAny])
    def upload_excel(self, request):
        file = request.FILES.get('file')
        if not file:
            return Response({"error": "No file uploaded"}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            import traceback
            try:
                # Try reading the "Data" sheet first (where Bloomberg data lives)
                xl = pd.ExcelFile(file)
                sheet = "Data" if "Data" in xl.sheet_names else xl.sheet_names[0]
                # The Data sheet often has blank/title rows above the real header,
                # which would make pandas treat row 0 as the header and produce
                # "Unnamed: N" columns (every holding then gets skipped). Detect the
                # row that actually contains the headers and parse from there.
                probe = xl.parse(sheet, header=None, nrows=15)
                header_row = 0
                for i in range(len(probe)):
                    cells = {str(v).strip() for v in probe.iloc[i].tolist()}
                    if 'Ticker' in cells or 'Quantity' in cells:
                        header_row = i
                        break
                df = xl.parse(sheet, header=header_row)
            except Exception as e:
                # Fallback: VBA might send it with a weird mimetype or encoding
                return Response({"error": f"Failed to read file as Excel. {str(e)}"}, status=status.HTTP_400_BAD_REQUEST)
            
            # Remove any empty rows
            df = df.dropna(how='all')

            # The snapshot row is created only after the whole sheet has parsed (see
            # below). Creating it up front means any error half-way through the loop
            # leaves an empty snapshot behind, and the dashboard — which always reads
            # the most recent snapshot — then shows "No holdings yet" on top of a
            # perfectly good book from the previous upload.

            # Carry over average costs
            prev_snapshot = PortfolioSnapshot.objects.first()
            prev_items = {}
            if prev_snapshot:
                for item in prev_snapshot.items.all():
                    key = item.ticker or item.isin
                    if key:
                        prev_items[key] = item.average_cost
            
            items_to_create = []

            # Which percent columns are already in percent units, decided per column and not
            # per cell. A cell-by-cell guess ("below 1 must be a fraction") turned a real
            # -0.65% YTD from Bloomberg into -65%. One value of 1 or more means the column is in
            # percent units; a column whose values are all below 1 keeps the fraction reading
            # that percent-formatted Excel cells need (0.0059 = 0.59%).
            def _column_in_pct_units(col):
                if col not in df.columns:
                    return False
                for raw in df[col]:
                    try:
                        if abs(float(str(raw).replace('%', '').replace(',', ''))) >= 1:
                            return True
                    except (TypeError, ValueError):
                        continue
                return False

            pct_unit_cols = {c for c in df.columns if _column_in_pct_units(c)}

            for index, row in df.iterrows():
                def get_val(col):
                    if col in df.columns and pd.notna(row[col]):
                        # If the value is a string, strip it. Ohterwise return as string
                        return str(row[col]).strip() if isinstance(row[col], str) else str(row[col])
                    return None

                def get_float(col):
                    if col in df.columns and pd.notna(row[col]):
                        try:
                            val = str(row[col]).strip().upper()
                            if val in ['#N/A', '#N/A N/A', '-', '']:
                                return 0.0
                            val = val.replace('%', '').replace(',', '')
                            return float(val)
                        except:
                            return 0.0
                    return 0.0

                raw_ticker = get_val('Ticker') 
                isin = get_val('ISIN')
                asset_type = get_val('Type')
                specific_type = get_val('Specific type')
                currency = _currency_code(get_val('Currency'))
                
                quantity = get_float('Quantity')
                if quantity == 0 and not raw_ticker and not isin:
                    continue # only skip if it's completely blank
                    
                price = get_float('PX_LAST') or get_float('PX_dirty_MID')
                cross_usd = get_float('Cross USD') or 1.0
                market_value = get_float('Market Value')
                
                def percent_or_none(col):
                    # Returns None — not 0.0 — for a blank cell or a Bloomberg error
                    # string ("#N/A Field Not Applicable" is what corporate bonds give
                    # back for CHG_PCT_YTD), so the UI can tell "no data" from "flat".
                    raw = row.get(col) if col else None
                    if raw is None or pd.isna(raw):
                        return None
                    txt = str(raw).strip()
                    if not txt or txt.startswith('#'):
                        return None
                    try:
                        val = float(txt.replace('%', '').replace(',', ''))
                    except ValueError:
                        return None
                    # Percent-formatted Excel cells arrive as fractions (0.0059 = 0.59%),
                    # while a plain Bloomberg number is already in percent units (0.59).
                    if val and '%' not in txt and abs(val) < 1 and col not in pct_unit_cols:
                        val = val * 100
                    return val

                chg_pct_1d = percent_or_none('CHG_PCT_1D') or 0.0

                # YTD return per name. Optional column, and null per row wherever
                # Bloomberg has no YTD for that security (corporate bonds).
                ytd_col = next(
                    (c for c in ('CHG_PCT_YTD', 'ReturnYTD', 'YTD %', 'YTD') if c in df.columns),
                    None,
                )
                chg_pct_ytd = percent_or_none(ytd_col)

                pnl_1d = get_float('1 day PnL')
                pe_next_12_months = get_float('BEST_EST_PE_4QTRS') or get_float('P/E Next 12 Quarters')
                yield_to_worst = get_float('INDEX_YIELD_TO_WORST') or get_float('YIELD_TO_WORST') 
                duration = get_float('DUR_ADJ_OAS_MID') or get_float('Duration')
                rating = get_val('BB_COMPSTE_RATING_IG_HY_INDCTR')
                best_eps = get_float('BEST_EST_LONG_TERM_GROWTH')
                eps_lt_growth = get_float('BEST_EST_LONG_TERM_GROWTH')

                stock = None
                ticker = raw_ticker
                
                if asset_type == 'Equity' and raw_ticker:
                    yf_ticker = bloomberg_to_yfinance(raw_ticker)
                    ticker = yf_ticker
                    # Stock.ticker is varchar(10) too. A symbol that does not fit is kept
                    # on the holding but gets no Stock row, instead of 500-ing the upload.
                    if yf_ticker and len(yf_ticker) <= 10:
                        stock, _ = Stock.objects.get_or_create(
                            ticker=yf_ticker, defaults={'company_name': yf_ticker})

                # Carried over average cost
                key = ticker or isin
                avg_cost = prev_items.get(key, price)

                item = PortfolioItem(
                    snapshot=None,  # set below, once the whole sheet parsed
                    stock=stock,
                    ticker=ticker,
                    isin=isin,
                    asset_type=asset_type,
                    specific_type=specific_type,
                    quantity=quantity,
                    average_cost=avg_cost,
                    price=price,
                    currency=currency,
                    cross_usd=cross_usd,
                    market_value=market_value,
                    chg_pct_1d=chg_pct_1d,
                    pnl_1d=pnl_1d,
                    chg_pct_ytd=chg_pct_ytd,
                    pe_next_12_months=pe_next_12_months,
                    yield_to_worst=yield_to_worst,
                    duration=duration,
                    rating=rating if rating else None,
                    best_eps=best_eps if best_eps else None,
                    eps_lt_growth=eps_lt_growth if eps_lt_growth else None
                )
                items_to_create.append(item)

            # An empty parse must not leave a snapshot behind: the UI always jumps to
            # the most recent one, so a blank snapshot silently hides the real data and
            # the VBA macro still reports "Upload Successful". Fail loudly instead.
            if not items_to_create:
                return Response({
                    "error": (
                        "No holdings recognised in the sheet — nothing was saved. "
                        "Check that the header row contains 'Ticker' and 'Quantity'."
                    ),
                    "columns_detected": df.columns.tolist(),
                }, status=status.HTTP_400_BAD_REQUEST)

            # A sheet whose Bloomberg columns all came back "#N/A" parses fine — the
            # quantities are typed in — but carries no prices at all. Saving it stores a
            # book worth zero: the performance engine then refuses to price the day and
            # the dashboard freezes on the previous upload, with nothing on screen
            # saying why. Refuse it, so the macro reports it while Excel is still open.
            held = sum(1 for i in items_to_create if i.quantity)
            priced = sum(1 for i in items_to_create if i.market_value or i.price)
            if held and not priced:
                return Response({
                    "error": (
                        f"Bloomberg devolveu #N/A em todos os preços ({held} posições sem "
                        "preço) — nada foi salvo. Confere o terminal, recalcula a planilha "
                        "(Ctrl+Alt+F9) e sobe de novo."
                    ),
                    "columns_detected": df.columns.tolist(),
                    "holdings_without_price": held,
                }, status=status.HTTP_400_BAD_REQUEST)

            # Postgres rejects the whole INSERT when one value overflows its column, so a
            # single oversized cell used to kill the upload (DataError on bulk_create).
            for item in items_to_create:
                _fit_text_fields(item)

            # Snapshot and its items land together or not at all.
            with transaction.atomic():
                snapshot = PortfolioSnapshot.objects.create(date=datetime.now().date())
                for item in items_to_create:
                    item.snapshot = snapshot
                PortfolioItem.objects.bulk_create(items_to_create)

            # Update stock prices in background (best-effort, don't block the response)
            equity_tickers = list({item.ticker for item in items_to_create if item.asset_type == 'Equity' and item.ticker})
            import threading
            def _update_prices(tickers):
                for t in tickers:
                    try:
                        update_stock_price(t)
                    except Exception:
                        pass
            threading.Thread(target=_update_prices, args=(equity_tickers,), daemon=True).start()

            # Refresh the IGF TR performance base with the new prices/quantities (best-effort, background)
            def _rebuild_performance():
                try:
                    from finance.perf import service as perf_service
                    perf_service.rebuild()
                except Exception:
                    pass
            threading.Thread(target=_rebuild_performance, daemon=True).start()

            return Response({
                "message": f"Portfolio uploaded successfully. {len(items_to_create)} items created.",
                "snapshot_id": snapshot.id,
                "columns_detected": df.columns.tolist(),
                "items_created": len(items_to_create)
            }, status=status.HTTP_201_CREATED)
            
        except Exception as e:
            error_details = traceback.format_exc()
            print("EXCEL UPLOAD ERROR:", error_details)
            return Response({"error": str(e), "traceback": error_details}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

_TEXT_LIMITS = {f.name: f.max_length for f in PortfolioItem._meta.fields
                if getattr(f, 'max_length', None)}


def _fit_text_fields(item):
    """Trim every text field to what its column holds.

    Bloomberg puts error strings and decorated values in text cells
    ("#N/A Field Not Applicable" in Currency, a full security name in Ticker).
    Postgres then rejects the whole batch and the day's upload is lost — a trimmed
    label is worth more than no portfolio at all.
    """
    for name, limit in _TEXT_LIMITS.items():
        value = getattr(item, name, None)
        if isinstance(value, str) and len(value) > limit:
            setattr(item, name, value[:limit])


def _currency_code(raw):
    """"USD Curncy" -> "USD"; "#N/A Field Not Applicable" and other junk -> None."""
    if not raw:
        return None
    head = raw.strip().split()[0] if raw.strip() else ''
    return head if head.isalpha() and len(head) <= 10 else None


class PortfolioItemViewSet(viewsets.ModelViewSet):
    serializer_class = PortfolioItemSerializer

    def get_queryset(self):
        snapshot_id = self.request.query_params.get('snapshot_id')
        if snapshot_id:
            return PortfolioItem.objects.filter(snapshot_id=snapshot_id).order_by('-market_value')
        
        # The newest snapshot is not always the one to show. Two ways it can be junk:
        # an upload that died part-way leaves it with no rows at all, and a sheet whose
        # Bloomberg columns came back "#N/A" leaves it with every row priced at zero.
        # Either one, read as "the latest portfolio", wipes the dashboard — blank in the
        # first case, a book worth 0 in the second — while the last good upload sits one
        # row below. So take the most recent snapshot that actually has a price on it.
        priced = (PortfolioItem.objects
                  .filter(Q(market_value__gt=0) | Q(price__gt=0))
                  .order_by('-snapshot__date', '-snapshot__created_at')
                  .values_list('snapshot_id', flat=True)
                  .first())
        if priced:
            return PortfolioItem.objects.filter(snapshot_id=priced).order_by('-market_value')

        # Nothing priced anywhere (a fresh database): fall back to whatever has rows.
        latest_snapshot = PortfolioSnapshot.objects.filter(items__isnull=False).distinct().first()
        if latest_snapshot:
            return PortfolioItem.objects.filter(snapshot=latest_snapshot).order_by('-market_value')

        return PortfolioItem.objects.none()

    def create(self, request, *args, **kwargs):
        return Response({"error": "Manual creation is disabled; please upload a snapshot"}, status=status.HTTP_400_BAD_REQUEST)

from finance.models import MoatScore, MoatRanking, HistCashTransaction, HistIndexPrice, AssetPositionHistOfficial
from .serializers import MoatScoreSerializer, MoatRankingSerializer, HistCashTransactionSerializer, HistIndexPriceSerializer, AssetPositionHistOfficialSerializer
from django.contrib.auth.models import User

class MoatScoreViewSet(viewsets.ModelViewSet):
    queryset = MoatScore.objects.all()
    serializer_class = MoatScoreSerializer

    def get_queryset(self):
        queryset = MoatScore.objects.all()
        ticker = self.request.query_params.get('ticker', None)
        if ticker:
            queryset = queryset.filter(stock__ticker=ticker)
        return queryset

    @action(detail=False, methods=['post'], url_path='save_score')
    def save_score(self, request):
        ticker = request.data.get('ticker')
        analyst_name = request.data.get('analyst')
        scores = request.data.get('scores', {})

        if not ticker or not scores:
            return Response({'error': 'ticker and scores are required'}, status=status.HTTP_400_BAD_REQUEST)

        stock = Stock.objects.filter(ticker=ticker).first()
        if not stock:
            return Response({'error': 'Stock not found'}, status=status.HTTP_404_NOT_FOUND)

        analyst = request.user

        moat_score = MoatScore.objects.create(
            stock=stock,
            analyst=analyst,
            scale=scores.get('scale', 1),
            switch_costs=scores.get('switchCosts', 1),
            physical_assets=scores.get('physicalAssets', 1),
            ip=scores.get('ip', 1),
            network_effects=scores.get('networkEffects', 1)
        )

        serializer = self.get_serializer(moat_score)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

class MoatRankingViewSet(viewsets.ModelViewSet):
    queryset = MoatRanking.objects.all()
    serializer_class = MoatRankingSerializer

    def get_queryset(self):
        queryset = MoatRanking.objects.all()
        analyst = self.request.query_params.get('analyst', None)
        if analyst:
            queryset = queryset.filter(analyst__username=analyst)
        return queryset

    @action(detail=False, methods=['post'], url_path='save_ranking')
    def save_ranking(self, request):
        analyst_name = request.data.get('analyst')
        rankings = request.data.get('rankings') # list of {ticker, rank}

        if not isinstance(rankings, list):
            return Response({'error': 'rankings array is required'}, status=status.HTTP_400_BAD_REQUEST)

        analyst = request.user

        # Clear old rankings for this analyst
        MoatRanking.objects.filter(analyst=analyst).delete()

        created_rankings = []
        for r in rankings:
            ticker = r.get('ticker')
            rank = r.get('rank')
            stock = Stock.objects.filter(ticker=ticker).first()
            if stock and rank:
                mr = MoatRanking(stock=stock, analyst=analyst, rank=rank)
                created_rankings.append(mr)

        MoatRanking.objects.bulk_create(created_rankings)
        return Response({'message': f'Saved {len(created_rankings)} rankings'}, status=status.HTTP_200_OK)

    @action(detail=False, methods=['delete'], url_path='clear_ranking')
    def clear_ranking(self, request):
        deleted, _ = MoatRanking.objects.filter(analyst=request.user).delete()
        return Response({'message': f'Cleared {deleted} rankings'}, status=status.HTTP_200_OK)


def _parse_date(val):
    """Try to parse a date value from various formats. Returns None on failure."""
    if not val or (isinstance(val, float) and val != val):  # NaN check
        return None
    from datetime import datetime, timedelta
    import re
    s = str(val).strip()
    if not s or s in ('nan', 'None', ''):
        return None

    # Handle Excel serial date numbers (e.g. 45505 = 2024-08-01)
    # Excel epoch is 1899-12-30 (accounting for the Lotus 1-2-3 leap year bug)
    try:
        num = float(s)
        if 1 < num < 200000 and '.' not in s and '-' not in s and '/' not in s:
            return (datetime(1899, 12, 30) + timedelta(days=int(num))).date()
    except (ValueError, OverflowError):
        pass

    # Try common string date formats
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%m/%d/%Y', '%d-%m-%Y', '%Y%m%d'):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def _safe_float(val):
    if val is None:
        return None
    try:
        s = str(val).strip()
        if s in ('', 'nan', 'None', '#N/A', '-'):
            return None
        return float(s.replace(',', ''))
    except (ValueError, AttributeError):
        return None


def _safe_bool(val):
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    if s in ('true', '1', 'yes'):
        return True
    if s in ('false', '0', 'no'):
        return False
    return None


def _merge_hist_rows(model, objs, key_fields, reset=False):
    """Merge uploaded rows into a historical table without wiping the whole base.

    Deletes only the existing rows whose composite key (``key_fields``) also appears
    in this batch, then bulk-inserts the batch. Rows whose key is not in the upload
    are preserved — so the macro can send just the new days (or the full history) and
    the previously-uploaded base is kept. Chunk-safe: a chunk only deletes the rows it
    is about to re-insert, so earlier chunks of the same upload are never clobbered.

    Pass ``reset=True`` (``?reset=1``) to wipe the table first, for a full rebuild.
    """
    if reset:
        model.objects.all().delete()
    if not objs:
        return 0
    incoming = {tuple(getattr(o, f) for f in key_fields) for o in objs}
    # Narrow the scan to the values actually present in this batch (by date when the
    # key has one, else by the first key field). Fall back to a full scan only when a
    # narrowing value is null.
    narrow = 'date' if 'date' in key_fields else key_fields[0]
    values = {getattr(o, narrow) for o in objs}
    scan = model.objects.all()
    if None not in values:
        scan = scan.filter(**{f'{narrow}__in': values})
    stale_ids = [
        row.id for row in scan.only('id', *key_fields).iterator()
        if tuple(getattr(row, f) for f in key_fields) in incoming
    ]
    if stale_ids:
        model.objects.filter(id__in=stale_ids).delete()
    model.objects.bulk_create(objs)
    return len(objs)


class HistCashTransactionViewSet(viewsets.ViewSet):
    permission_classes = [AllowAny]

    @action(detail=False, methods=['post'], url_path='upload')
    def upload(self, request):
        import traceback
        try:
            data = request.data.get('rows')
            if not data or not isinstance(data, list):
                return Response({'error': 'Expected {"rows": [...]}'}, status=status.HTTP_400_BAD_REQUEST)

            reset = request.query_params.get('reset') == '1'
            objs = []
            for row in data:
                objs.append(HistCashTransaction(
                    excel_id=row.get('ID'),
                    date=_parse_date(row.get('Date')),
                    settlement_date=_parse_date(row.get('SettlementDate')),
                    fund=row.get('Fund') or None,
                    cash_account=row.get('Cash Account') or None,
                    amount=_safe_float(row.get('Amount')),
                    type=row.get('Type') or None,
                    counterparty_account=row.get('Counterparty Account') or None,
                    is_manual=_safe_bool(row.get('IsManual')),
                    obs=row.get('Obs') or None,
                    cmd=row.get('CMD') or None,
                ))
            _merge_hist_rows(
                HistCashTransaction, objs,
                ['date', 'excel_id', 'amount', 'type', 'cash_account', 'counterparty_account'],
                reset=reset,
            )
            return Response({'message': f'{len(objs)} cash transactions merged.'}, status=status.HTTP_201_CREATED)
        except Exception as e:
            return Response({'error': str(e), 'traceback': traceback.format_exc()}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class HistIndexPriceViewSet(viewsets.ViewSet):
    permission_classes = [AllowAny]

    @action(detail=False, methods=['post'], url_path='upload')
    def upload(self, request):
        import traceback
        try:
            data = request.data.get('rows')
            if not data or not isinstance(data, list):
                return Response({'error': 'Expected {"rows": [...]}'}, status=status.HTTP_400_BAD_REQUEST)

            reset = request.query_params.get('reset') == '1'
            objs = []
            for row in data:
                objs.append(HistIndexPrice(
                    pk_asset_info_id=row.get('pk_AssetInfoID'),
                    date=_parse_date(row.get('Date')),
                    fund=row.get('Fund') or None,
                    asset=row.get('Asset') or None,
                    info=row.get('Info') or None,
                    st_value=row.get('st_Value') or None,
                    flt_value=_safe_float(row.get('flt_Value')),
                    bln_value=_safe_bool(row.get('bln_Value')),
                    dte_value=_parse_date(row.get('dte_Value')),
                    column1=row.get('Column1') or None,
                    column2=row.get('Column2') or None,
                ))
            _merge_hist_rows(
                HistIndexPrice, objs,
                ['date', 'pk_asset_info_id', 'fund', 'asset', 'info'],
                reset=reset,
            )
            return Response({'message': f'{len(objs)} index prices merged.'}, status=status.HTTP_201_CREATED)
        except Exception as e:
            return Response({'error': str(e), 'traceback': traceback.format_exc()}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class AssetPositionHistOfficialViewSet(viewsets.ViewSet):
    permission_classes = [AllowAny]

    @action(detail=False, methods=['post'], url_path='upload')
    def upload(self, request):
        import traceback
        try:
            data = request.data.get('rows')
            if not data or not isinstance(data, list):
                return Response({'error': 'Expected {"rows": [...]}'}, status=status.HTTP_400_BAD_REQUEST)

            reset = request.query_params.get('reset') == '1'
            objs = []
            for row in data:
                objs.append(AssetPositionHistOfficial(
                    date=_parse_date(row.get('Date')),
                    fund=row.get('Fund') or None,
                    portfolio=row.get('Portfolio') or None,
                    asset_group=row.get('AssetGroup') or None,
                    broker=row.get('Broker') or None,
                    asset_market=row.get('AssetMarket') or None,
                    asset=row.get('Asset') or None,
                    is_leveraged_product=_safe_bool(row.get('IsLeveragedProduct')),
                    units_open=_safe_float(row.get('UnitsOpen')),
                    units_close=_safe_float(row.get('UnitsClose')),
                    units_transaction=_safe_float(row.get('Units Transaction')),
                    units_lending=_safe_float(row.get('Units Lending')),
                    units_margin=_safe_float(row.get('Units Margin')),
                    currency=row.get('Currency') or None,
                    avg_cost=_safe_float(row.get('AvgCost')),
                    price_open=_safe_float(row.get('PriceOpen')),
                    price_close=_safe_float(row.get('PriceClose')),
                    price_open_source=row.get('PriceOpenSource') or None,
                    price_close_source=row.get('PriceCloseSource') or None,
                    price_open_date=_parse_date(row.get('PriceOpenDate')),
                    price_close_date=_parse_date(row.get('PriceCloseDate')),
                    price_opens_official=_safe_float(row.get('PriceOpensOfficial')),
                    price_closes_official=_safe_float(row.get('PriceCloselsOfficial')),
                    delta_open=_safe_float(row.get('DeltaOpen')),
                    delta_close=_safe_float(row.get('DeltaClose')),
                    underlying_price_open=_safe_float(row.get('UnderlyingPriceOpen')),
                    underlying_price_close=_safe_float(row.get('UnderlyingPriceClose')),
                    contract_size=_safe_float(row.get('ContractSize')),
                    avg_price_transaction=_safe_float(row.get('Avg PriceTransaction')),
                    amount_open=_safe_float(row.get('AmountOpen')),
                    amount_close=_safe_float(row.get('AmountClose')),
                    amount_transaction=_safe_float(row.get('AmountTransaction')),
                    pnl_open_position=_safe_float(row.get('Pnl OpenPosition')),
                    pnl_transaction=_safe_float(row.get('Pnl Transaction')),
                    pnl_transaction_fee=_safe_float(row.get('PnlTransactionFee')),
                    pnl_dividend=_safe_float(row.get('Pnl Dividend')),
                    pnl_lending=_safe_float(row.get('Pnl Lending')),
                    pnl_total=_safe_float(row.get('Pnl Total')),
                ))
            _merge_hist_rows(
                AssetPositionHistOfficial, objs,
                ['date', 'fund', 'portfolio', 'asset_group', 'broker', 'asset_market', 'asset'],
                reset=reset,
            )
            return Response({'message': f'{len(objs)} asset positions merged.'}, status=status.HTTP_201_CREATED)
        except Exception as e:
            return Response({'error': str(e), 'traceback': traceback.format_exc()}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class NAVPositionViewSet(viewsets.ViewSet):
    permission_classes = [AllowAny]

    @action(detail=False, methods=['post'], url_path='upload')
    def upload(self, request):
        import traceback
        try:
            data = request.data.get('rows')
            if not data or not isinstance(data, list):
                return Response({'error': 'Expected {"rows": [...]}'}, status=status.HTTP_400_BAD_REQUEST)

            reset = request.query_params.get('reset') == '1'
            objs = []
            for row in data:
                objs.append(NAVPosition(
                    fund=row.get('Fund') or None,
                    date=_parse_date(row.get('Date')),
                    nav=_safe_float(row.get('NAV')),
                    shares=_safe_float(row.get('Shares')),
                    nav_per_share=_safe_float(row.get('NAV/Shares')),
                    subscription_d0=_safe_float(row.get('Subscription D0')),
                    redemption_d0=_safe_float(row.get('Redemption D0')),
                    redemption_d1=_safe_float(row.get('Redemption D1')),
                ))
            _merge_hist_rows(NAVPosition, objs, ['date', 'fund'], reset=reset)
            return Response({'message': f'{len(objs)} NAV positions merged.'}, status=status.HTTP_201_CREATED)
        except Exception as e:
            return Response({'error': str(e), 'traceback': traceback.format_exc()}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class IgfTrView(APIView):
    """
    GET /api/igf-tr/
    Returns all data needed for the IGF TR dashboard.
    Primary data source is NAVPosition; HistIndexPrice supplies benchmark comparison series.

    ``unified`` additionally carries the official NAVPosition history chain-linked onto
    the calculated-NAV estimate (from Portfolio snapshots), so the cota/NAV series
    continues past the last administrator upload. See
    ``finance.services.compute_unified_fund_series``.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        fund_filter = request.query_params.get('fund', None)

        nav_qs = NAVPosition.objects.order_by('date')
        ip_qs = HistIndexPrice.objects.filter(flt_value__isnull=False).order_by('date')

        if fund_filter:
            nav_qs = nav_qs.filter(fund__icontains=fund_filter)
            ip_qs = ip_qs.filter(fund__icontains=fund_filter)

        nav_positions = list(nav_qs.values(
            'date', 'fund', 'nav', 'shares', 'nav_per_share',
            'subscription_d0', 'redemption_d0', 'redemption_d1',
        ))
        for row in nav_positions:
            if row['date']:
                row['date'] = row['date'].isoformat()

        index_prices = list(ip_qs.values('date', 'fund', 'asset', 'info', 'flt_value'))
        for row in index_prices:
            if row['date']:
                row['date'] = row['date'].isoformat()

        available_funds = sorted(
            NAVPosition.objects.exclude(fund=None).values_list('fund', flat=True).distinct()
        )
        available_assets = sorted(
            HistIndexPrice.objects.exclude(asset=None).values_list('asset', flat=True).distinct()
        )
        available_infos = sorted(
            HistIndexPrice.objects.exclude(info=None).values_list('info', flat=True).distinct()
        )

        # Official history spliced onto the calculated estimate. Kept in its own key
        # so 'nav_positions' stays strictly the administrator data.
        from finance.services import compute_unified_fund_series
        try:
            unified = compute_unified_fund_series(fund=fund_filter)
        except Exception:
            unified = None

        return Response({
            'nav_positions': nav_positions,
            'index_prices': index_prices,
            'available_funds': available_funds,
            'available_assets': available_assets,
            'available_infos': available_infos,
            'unified': unified,
        })


class CalculatedNAVView(APIView):
    """
    GET /api/igf-tr/calculated-nav/[?date=YYYY-MM-DD]

    Returns the fund's estimated NAV/cota computed from the latest Portfolio
    snapshot plus the daily cash balance, net of the accrued management fee and
    performance-fee provision. ``date`` limits the calculation to snapshots on or
    before that date.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        from finance.services import compute_calculated_nav
        as_of = _parse_date(request.query_params.get('date'))
        result = compute_calculated_nav(as_of=as_of)
        if result is None:
            return Response(
                {'error': 'No portfolio snapshots available to compute NAV.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(result)


class FundConsolidatedView(APIView):
    """
    GET /api/igf-tr/consolidated/ — the official NAV bridged to an estimated current
    value, derived entirely from already-uploaded data (NAVPosition + asset position
    history + cash transactions + the calculated-NAV engine). Carries a ``_debug``
    block while the exact definitions (P&L window, which cash type is a realized fee)
    are being locked against the workbook's "Consolidated Information" block.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        from django.db.models import Sum, Max, Count
        from finance.models import FundConfig, NAVPosition, AssetPositionHistOfficial, HistCashTransaction
        from finance.services import compute_calculated_nav

        cfg = FundConfig.get_solo()
        fund = request.query_params.get('fund', cfg.fund)

        def ff(qs):
            # Apply the fund filter, but fall back to unfiltered when it matches
            # nothing (the uploaded data labels the fund differently than cfg.fund).
            if fund:
                f = qs.filter(fund__icontains=fund)
                if f.exists():
                    return f
            return qs

        # ── Official NAV / shares / NAVPS (latest NAVPosition row) ──────────────
        nav_qs = ff(NAVPosition.objects.filter(nav_per_share__isnull=False))
        latest_nav = nav_qs.order_by('-date').first()

        # ── P&L from the official asset-position history (Sum of pnl_total) ─────
        ap = ff(AssetPositionHistOfficial.objects.all())
        latest_ap_date = ap.aggregate(m=Max('date'))['m']

        def pnl_sum(qs):
            return round(qs.aggregate(s=Sum('pnl_total'))['s'] or 0.0, 2)

        pnl_day = pnl_mtd = pnl_ytd = pnl_all = 0.0
        if latest_ap_date:
            pnl_day = pnl_sum(ap.filter(date=latest_ap_date))
            pnl_mtd = pnl_sum(ap.filter(date__year=latest_ap_date.year, date__month=latest_ap_date.month))
            pnl_ytd = pnl_sum(ap.filter(date__year=latest_ap_date.year))
            pnl_all = pnl_sum(ap)

        # ── Accrued fees estimated by the calculated-NAV engine ─────────────────
        calc = compute_calculated_nav()
        accrued = None
        if calc:
            accrued = round(calc['latest']['mgmt_fee_accrued'] + calc['latest']['perf_fee_provision'], 2)

        # ── Cash transactions grouped by type, to locate realized fees ──────────
        cash = ff(HistCashTransaction.objects.all())
        cash_types = [
            {'type': r['type'], 'total': round(r['total'] or 0.0, 2), 'count': r['n']}
            for r in cash.values('type').annotate(total=Sum('amount'), n=Count('id')).order_by('type')
        ]

        # Distinct fund labels actually present, so we can see the real naming.
        funds_seen = {
            'nav': sorted(set(NAVPosition.objects.exclude(fund=None).values_list('fund', flat=True).distinct())),
            'asset_pos': sorted(set(AssetPositionHistOfficial.objects.exclude(fund=None).values_list('fund', flat=True).distinct())),
            'cash': sorted(set(HistCashTransaction.objects.exclude(fund=None).values_list('fund', flat=True).distinct())),
        }

        return Response({
            'nav': latest_nav.nav if latest_nav else None,
            'shares': latest_nav.shares if latest_nav else None,
            'navps': latest_nav.nav_per_share if latest_nav else None,
            'nav_date': latest_nav.date.isoformat() if latest_nav and latest_nav.date else None,
            'accrued_fees': accrued,
            '_debug': {
                'fund_filter': fund,
                'latest_ap_date': latest_ap_date.isoformat() if latest_ap_date else None,
                'pnl_day': pnl_day,
                'pnl_mtd': pnl_mtd,
                'pnl_ytd': pnl_ytd,
                'pnl_all': pnl_all,
                'cash_types': cash_types,
                'funds_seen': funds_seen,
            },
        })


class FundConfigView(APIView):
    """
    GET  /api/fund-config/  — current calculated-NAV parameters.
    PATCH /api/fund-config/ — update any subset of the parameters.
    """

    def get(self, request):
        from finance.models import FundConfig
        cfg = FundConfig.get_solo()
        return Response(self._serialize(cfg))

    def patch(self, request):
        from finance.models import FundConfig
        cfg = FundConfig.get_solo()

        float_fields = ['shares', 'mgmt_fee_rate', 'perf_fee_rate', 'high_water_mark']
        for f in float_fields:
            if f in request.data:
                val = _safe_float(request.data.get(f))
                if val is not None:
                    setattr(cfg, f, val)
        if 'trading_days' in request.data:
            val = _safe_float(request.data.get('trading_days'))
            if val:
                cfg.trading_days = int(val)
        if 'fund' in request.data and request.data.get('fund'):
            cfg.fund = str(request.data.get('fund'))
        if 'flow_share_convention' in request.data:
            from finance.models import FundConfig as FC
            val = str(request.data.get('flow_share_convention') or '')
            valid = {c[0] for c in FC.FLOW_CONVENTION_CHOICES}
            if val not in valid:
                return Response(
                    {'error': f"flow_share_convention must be one of {sorted(valid)}."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            cfg.flow_share_convention = val
        # Nullable base cotas — an empty value clears the override (back to automatic).
        for f in ['mtd_base_cota', 'ytd_base_cota']:
            if f in request.data:
                setattr(cfg, f, _safe_float(request.data.get(f)))
        for f in ['mgmt_fee_paid_through', 'perf_fee_paid_through']:
            if f in request.data:
                setattr(cfg, f, _parse_date(request.data.get(f)))
        cfg.save()
        return Response(self._serialize(cfg))

    @staticmethod
    def _serialize(cfg):
        return {
            'fund': cfg.fund,
            'shares': cfg.shares,
            'mgmt_fee_rate': cfg.mgmt_fee_rate,
            'trading_days': cfg.trading_days,
            'perf_fee_rate': cfg.perf_fee_rate,
            'high_water_mark': cfg.high_water_mark,
            'mtd_base_cota': cfg.mtd_base_cota,
            'ytd_base_cota': cfg.ytd_base_cota,
            'mgmt_fee_paid_through': cfg.mgmt_fee_paid_through.isoformat() if cfg.mgmt_fee_paid_through else None,
            'perf_fee_paid_through': cfg.perf_fee_paid_through.isoformat() if cfg.perf_fee_paid_through else None,
            'flow_share_convention': cfg.flow_share_convention,
        }


class DailyCashView(APIView):
    """
    GET  /api/igf-tr/daily-cash/         — list all cash entries.
    POST /api/igf-tr/daily-cash/         — upsert {date, cash}.
    """

    def get(self, request):
        from finance.models import DailyCash
        rows = list(DailyCash.objects.order_by('date').values('date', 'cash'))
        for r in rows:
            if r['date']:
                r['date'] = r['date'].isoformat()
        return Response(rows)

    def post(self, request):
        from finance.models import DailyCash
        d = _parse_date(request.data.get('date'))
        if d is None:
            return Response({'error': 'A valid date is required.'}, status=status.HTTP_400_BAD_REQUEST)
        cash = _safe_float(request.data.get('cash'))
        if cash is None:
            cash = 0.0
        obj, _ = DailyCash.objects.update_or_create(date=d, defaults={'cash': cash})
        return Response({'date': obj.date.isoformat(), 'cash': obj.cash}, status=status.HTTP_200_OK)


class ManualFlowsView(APIView):
    """
    GET    /api/igf-tr/manual-flows/  — list all hand-entered capital events.
    POST   /api/igf-tr/manual-flows/  — upsert {date, subscription, redemption, note}.
    DELETE /api/igf-tr/manual-flows/?date=YYYY-MM-DD — remove one entry.

    Fills the flow gap left by the stalled administrator upload; consumed by
    ``finance.services.compute_unified_fund_series``. Amounts are positive magnitudes.
    """

    def get(self, request):
        from finance.models import ManualFundFlow
        rows = list(ManualFundFlow.objects.order_by('date').values(
            'date', 'subscription', 'redemption', 'note'))
        for r in rows:
            if r['date']:
                r['date'] = r['date'].isoformat()
        return Response(rows)

    def post(self, request):
        from finance.models import ManualFundFlow
        d = _parse_date(request.data.get('date'))
        if d is None:
            return Response({'error': 'A valid date is required.'}, status=status.HTTP_400_BAD_REQUEST)

        subs = _safe_float(request.data.get('subscription')) or 0.0
        redemps = _safe_float(request.data.get('redemption')) or 0.0
        # Stored as positive magnitudes so the sign convention lives in one place
        # (services.compute_unified_fund_series), not in whatever the caller typed.
        if subs < 0 or redemps < 0:
            return Response(
                {'error': 'subscription and redemption must be positive amounts.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        obj, _ = ManualFundFlow.objects.update_or_create(
            date=d,
            defaults={
                'subscription': subs,
                'redemption': redemps,
                'note': (request.data.get('note') or '')[:255] or None,
            },
        )
        return Response({
            'date': obj.date.isoformat(),
            'subscription': obj.subscription,
            'redemption': obj.redemption,
            'note': obj.note,
        }, status=status.HTTP_200_OK)

    def delete(self, request):
        from finance.models import ManualFundFlow
        d = _parse_date(request.query_params.get('date'))
        if d is None:
            return Response({'error': 'A valid date is required.'}, status=status.HTTP_400_BAD_REQUEST)
        deleted, _ = ManualFundFlow.objects.filter(date=d).delete()
        return Response({'deleted': deleted}, status=status.HTTP_200_OK)


class AssetBreakdownView(APIView):
    """
    GET /api/igf-tr/asset-breakdown/

    Groups finance_assetpositionhistofficial by (date, asset_market) and returns:
      - allocation_history : daily % of portfolio per asset_market
      - synthetic_cotas    : time-weighted return index (base=100) per asset_market
      - available_groups   : sorted list of distinct asset_market values

    "global bond" and "treasury" asset_market values are normalised to "Fixed Income".

    TWR per group:
        daily_return_t = pnl_total_t / amount_open_t
        index_t        = index_{t-1} * (1 + daily_return_t)
    """
    permission_classes = [AllowAny]

    # asset_market values that should be merged into "Fixed Income"
    FIXED_INCOME_MARKETS = {'global bond', 'treasury'}

    def _normalise_market(self, raw: str) -> str:
        if raw.lower() in self.FIXED_INCOME_MARKETS:
            return 'Fixed Income'
        return raw

    def get(self, request):
        from django.db.models import Sum

        fund_filter = request.query_params.get('fund', None)

        qs = AssetPositionHistOfficial.objects.filter(
            asset_market__isnull=False,
        ).exclude(asset_market='').order_by('date')

        if fund_filter:
            qs = qs.filter(fund__icontains=fund_filter)

        daily = (
            qs.values('date', 'asset_market')
            .annotate(
                amt_close=Sum('amount_close'),
                amt_open=Sum('amount_open'),
                pnl=Sum('pnl_total'),
            )
            .order_by('date', 'asset_market')
        )

        # Organise into {date: {market: {amt_close, amt_open, pnl}}}
        # Rows sharing the same normalised market are summed together.
        by_date: dict = {}
        for row in daily:
            d = row['date'].isoformat() if row['date'] else None
            if not d:
                continue
            market = self._normalise_market(row['asset_market'])
            bucket = by_date.setdefault(d, {}).setdefault(market, {
                'amt_close': 0.0,
                'amt_open':  0.0,
                'pnl':       0.0,
            })
            bucket['amt_close'] += row['amt_close'] or 0.0
            bucket['amt_open']  += row['amt_open']  or 0.0
            bucket['pnl']       += row['pnl']       or 0.0

        sorted_dates = sorted(by_date.keys())
        all_groups = sorted({g for d in by_date.values() for g in d})

        # ── 1. Allocation history (% of total amt_close) ───────────────────────
        allocation_history = []
        for date in sorted_dates:
            groups = by_date[date]
            total = sum(abs(v['amt_close']) for v in groups.values())
            entry: dict = {'date': date, 'total': round(sum(v['amt_close'] for v in groups.values()), 2)}
            for g in all_groups:
                val = groups.get(g, {}).get('amt_close', 0.0)
                entry[g] = round((abs(val) / total * 100) if total else 0.0, 2)
            allocation_history.append(entry)

        # ── 2. Synthetic TWR cota indices (base = 100) ────────────────────────
        cota_idx = {g: 100.0 for g in all_groups}
        synthetic_cotas = []
        for date in sorted_dates:
            groups = by_date[date]
            entry = {'date': date}
            for g in all_groups:
                if g in groups:
                    amt_open = groups[g]['amt_open']
                    pnl      = groups[g]['pnl']
                    if amt_open and abs(amt_open) > 1e-9:
                        daily_ret = pnl / amt_open
                        # Clamp extreme daily returns (likely data errors)
                        daily_ret = max(-0.5, min(0.5, daily_ret))
                        cota_idx[g] = round(cota_idx[g] * (1.0 + daily_ret), 4)
                entry[g] = cota_idx[g]
            synthetic_cotas.append(entry)

        return Response({
            'allocation_history': allocation_history,
            'synthetic_cotas':    synthetic_cotas,
            'available_groups':   all_groups,
        })


# ── Admin / tracking views ─────────────────────────────────────────────────────

ADMIN_EMAIL = 'gabriel@igfwm.com'


from rest_framework_simplejwt.views import TokenObtainPairView


class LoggingTokenObtainPairView(TokenObtainPairView):
    """JWT login endpoint that records a UserEvent on successful authentication."""

    def post(self, request, *args, **kwargs):
        response = super().post(request, *args, **kwargs)
        if response.status_code == 200:
            from .models import UserEvent
            username = request.data.get('username', '')
            try:
                user_obj = User.objects.get(username=username)
                ip = request.META.get('HTTP_X_FORWARDED_FOR', request.META.get('REMOTE_ADDR'))
                if ip:
                    ip = ip.split(',')[0].strip()
                UserEvent.objects.create(
                    user=user_obj,
                    action=UserEvent.ACTION_LOGIN,
                    page='',
                    ip_address=ip or None,
                )
            except User.DoesNotExist:
                pass
        return response


class TrackEventView(APIView):
    """POST /api/admin/track/ — record a page-view event for the authenticated user."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from .models import UserEvent
        page = request.data.get('page', '')
        ip = request.META.get('HTTP_X_FORWARDED_FOR', request.META.get('REMOTE_ADDR'))
        if ip:
            ip = ip.split(',')[0].strip()
        UserEvent.objects.create(
            user=request.user,
            action=UserEvent.ACTION_PAGE_VIEW,
            page=page,
            ip_address=ip or None,
        )
        return Response({'ok': True})


class AdminOverviewView(APIView):
    """GET /api/admin/overview/ — site-wide usage stats. Only for ADMIN_EMAIL."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if request.user.email != ADMIN_EMAIL:
            return Response({'error': 'Forbidden'}, status=status.HTTP_403_FORBIDDEN)

        from .models import UserEvent
        from django.db.models import Count

        all_users = User.objects.all().order_by('username')

        user_data = []
        for u in all_users:
            events = list(
                UserEvent.objects.filter(user=u).order_by('-timestamp').values(
                    'action', 'page', 'timestamp', 'ip_address'
                )[:200]
            )
            login_count = sum(1 for e in events if e['action'] == 'login')
            pv_events = [e for e in events if e['action'] == 'page_view']
            last_event = events[0] if events else None

            # Page view counts
            page_counts: dict = {}
            for e in pv_events:
                pg = e['page'] or '/'
                page_counts[pg] = page_counts.get(pg, 0) + 1

            user_data.append({
                'id': u.id,
                'username': u.username,
                'email': u.email,
                'full_name': f'{u.first_name} {u.last_name}'.strip() or u.username,
                'is_active': u.is_active,
                'date_joined': u.date_joined.isoformat() if u.date_joined else None,
                'last_activity': last_event['timestamp'].isoformat() if last_event else None,
                'last_action': last_event['action'] if last_event else None,
                'last_page': last_event['page'] if last_event and last_event['action'] == 'page_view' else (
                    next((e['page'] for e in events if e['action'] == 'page_view'), None)
                ),
                'login_count': login_count,
                'page_view_count': len(pv_events),
                'page_counts': page_counts,
            })

        # Last 100 events across all users
        recent_activity = []
        for ev in UserEvent.objects.select_related('user').order_by('-timestamp')[:100]:
            recent_activity.append({
                'user': ev.user.username,
                'full_name': f'{ev.user.first_name} {ev.user.last_name}'.strip() or ev.user.username,
                'action': ev.action,
                'page': ev.page,
                'timestamp': ev.timestamp.isoformat(),
                'ip_address': ev.ip_address,
            })

        return Response({
            'users': user_data,
            'recent_activity': recent_activity,
        })


# ── CRM Views ────────────────────────────────────────────────────────────────

from api.models import CRMContact, CRMMeeting
from api.serializers import CRMContactSerializer, CRMMeetingSerializer


class CRMContactViewSet(viewsets.ModelViewSet):
    queryset = CRMContact.objects.all()
    serializer_class = CRMContactSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        contact_type = self.request.query_params.get('type')
        if contact_type in ('client', 'prospect'):
            qs = qs.filter(contact_type=contact_type)
        temperature = self.request.query_params.get('temperature')
        if temperature:
            qs = qs.filter(temperature=temperature)
        search = self.request.query_params.get('search')
        if search:
            from django.db.models import Q
            qs = qs.filter(
                Q(name__icontains=search) |
                Q(company__icontains=search) |
                Q(role__icontains=search)
            )
        return qs


class CRMMeetingViewSet(viewsets.ModelViewSet):
    queryset = CRMMeeting.objects.all()
    serializer_class = CRMMeetingSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        meeting_type = self.request.query_params.get('type')
        if meeting_type in ('group', 'one-on-one', 'follow-up'):
            qs = qs.filter(meeting_type=meeting_type)
        search = self.request.query_params.get('search')
        if search:
            from django.db.models import Q
            qs = qs.filter(
                Q(title__icontains=search) |
                Q(description__icontains=search)
            )
        return qs


# ============================================================================
# Alpha (P/E-band forward-return) analysis
# ============================================================================

class AlphaUploadView(APIView):
    """
    Accepts an .xlsx with a 'Data' sheet (Stock, Date, Price, P/E, Forward Return).
    Bulk-upserts rows into AlphaDataPoint. Replaces all rows for any stock present
    in the upload — partial updates per stock are not supported (full refresh).
    """
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        import traceback
        file = request.FILES.get('file')
        if not file:
            return Response({"error": "No file uploaded"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            xl = pd.ExcelFile(file)
            sheet = "Data" if "Data" in xl.sheet_names else xl.sheet_names[0]
            # The Excel has a blank top row before the real header.
            # Try header=1 first, fall back to header=0 if columns don't match.
            df = xl.parse(sheet, header=1)
            required = {'Stock', 'Date', 'Price', 'P/E'}
            if not required.issubset(set(df.columns)):
                df = xl.parse(sheet, header=0)
            if not required.issubset(set(df.columns)):
                return Response(
                    {"error": f"Sheet '{sheet}' missing required columns. Found: {list(df.columns)}"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Keep only the columns we care about
            keep = ['Stock', 'Date', 'Price', 'P/E']
            if 'Forward Return' in df.columns:
                keep.append('Forward Return')
            df = df[keep].copy()

            # Drop rows with no Stock or Date
            df = df.dropna(subset=['Stock', 'Date'])
            df['Stock'] = df['Stock'].astype(str).str.strip()
            df = df[df['Stock'].str.len() > 0]
            df['Date'] = pd.to_datetime(df['Date'], errors='coerce').dt.date
            df = df.dropna(subset=['Date'])

            stocks_in_upload = sorted(df['Stock'].unique().tolist())

            # Wipe existing rows for these stocks then bulk insert (full refresh)
            from django.db import transaction
            with transaction.atomic():
                AlphaDataPoint.objects.filter(stock__in=stocks_in_upload).delete()

                rows = []
                for _, r in df.iterrows():
                    try:
                        price = float(r['Price'])
                    except (TypeError, ValueError):
                        continue
                    if pd.isna(price):
                        continue
                    try:
                        pe = float(r['P/E']) if pd.notna(r['P/E']) else None
                    except (TypeError, ValueError):
                        pe = None
                    fwd = None
                    if 'Forward Return' in df.columns and pd.notna(r['Forward Return']):
                        try:
                            fwd = float(r['Forward Return'])
                        except (TypeError, ValueError):
                            fwd = None
                    rows.append(AlphaDataPoint(
                        stock=r['Stock'],
                        date=r['Date'],
                        price=price,
                        pe=pe,
                        forward_return=fwd,
                    ))
                AlphaDataPoint.objects.bulk_create(rows, batch_size=2000)

            return Response({
                "message": f"Uploaded {len(rows)} rows across {len(stocks_in_upload)} stocks.",
                "stocks": stocks_in_upload,
                "rows": len(rows),
            }, status=status.HTTP_201_CREATED)

        except Exception as e:
            return Response(
                {"error": str(e), "traceback": traceback.format_exc()},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class AlphaStocksView(APIView):
    """Distinct stock tickers available in the Alpha dataset, with row counts."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from django.db.models import Count, Min, Max
        qs = (AlphaDataPoint.objects
              .values('stock')
              .annotate(rows=Count('id'), since=Min('date'), latest=Max('date'))
              .order_by('stock'))
        return Response(list(qs))


class AlphaAnalysisView(APIView):
    """
    GET /api/alpha/analysis/?stock=GOOGL&years=1&band_pct=5

    Computes P/E-band forward-return statistics for the given stock and lookahead
    window, using the configured band % around the most recent P/E. Forward return
    for each historical point is recomputed from the price series so any window
    is supported. Returns descriptive stats plus a 5%-bucket histogram of in-band
    forward returns.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        stock = (request.query_params.get('stock') or '').strip()
        if not stock:
            return Response({"error": "stock is required"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            years = float(request.query_params.get('years', '1'))
        except ValueError:
            years = 1.0
        try:
            band_pct = float(request.query_params.get('band_pct', '5'))
        except ValueError:
            band_pct = 5.0

        rows = list(AlphaDataPoint.objects
                    .filter(stock=stock)
                    .order_by('date')
                    .values('date', 'price', 'pe'))
        if not rows:
            return Response({"error": f"No data for stock '{stock}'"}, status=status.HTTP_404_NOT_FOUND)

        import bisect
        from datetime import timedelta

        dates = [r['date'] for r in rows]
        prices = [r['price'] for r in rows]
        pes = [r['pe'] for r in rows]

        window_days = int(round(years * 365.25))

        # Forward total return for each row: find first row whose date >= date_i + window
        forward_returns = [None] * len(rows)
        for i, d in enumerate(dates):
            target = d + timedelta(days=window_days)
            j = bisect.bisect_left(dates, target, lo=i + 1)
            if j >= len(rows):
                continue
            p_now = prices[i]
            p_fut = prices[j]
            if p_now and p_now > 0 and p_fut is not None:
                forward_returns[i] = (p_fut / p_now) - 1.0

        # Current P/E = most recent non-null
        current_pe = None
        current_date = None
        for r in reversed(rows):
            if r['pe'] is not None:
                current_pe = r['pe']
                current_date = r['date']
                break
        if current_pe is None:
            return Response({"error": "No P/E observations available"}, status=status.HTTP_400_BAD_REQUEST)

        lower_pe = current_pe * (1 - band_pct / 100.0)
        upper_pe = current_pe * (1 + band_pct / 100.0)

        # Percentile rank of current P/E vs full history
        valid_pes = [p for p in pes if p is not None]
        below = sum(1 for p in valid_pes if p < current_pe)
        percentile_rank = below / len(valid_pes) if valid_pes else None

        # In-band sample. We count occurrences over ALL in-band days (including
        # recent ones where the forward window has not yet elapsed). Avg / max
        # drawdown / histogram are computed only over the realised subset, but
        # win rate uses the full denominator — so unrealised future days are
        # treated as 'not yet a win', which matches the source spreadsheet.
        occurrences = 0
        in_band_realised = []
        wins = 0
        for i in range(len(rows)):
            pe_i = pes[i]
            if pe_i is None or not (lower_pe <= pe_i <= upper_pe):
                continue
            occurrences += 1
            fr = forward_returns[i]
            if fr is not None:
                in_band_realised.append(fr)
                if fr > 0:
                    wins += 1

        if in_band_realised:
            avg_return = sum(in_band_realised) / len(in_band_realised)
            max_drawdown = min(in_band_realised)
        else:
            avg_return = None
            max_drawdown = None
        win_rate = (wins / occurrences) if occurrences > 0 else None
        in_band_returns = in_band_realised

        # 5%-wide histogram across the in-band sample
        histogram = []
        if in_band_returns:
            bucket_w = 0.05
            lo = min(in_band_returns)
            hi = max(in_band_returns)
            # Snap bucket edges to multiples of 5%
            import math
            start = math.floor(lo / bucket_w) * bucket_w
            end = math.ceil(hi / bucket_w) * bucket_w
            # Build buckets [start, start+w), [start+w, start+2w), ...
            edges = []
            x = start
            # guard against floating-point creep
            while x < end - 1e-9:
                edges.append(x)
                x += bucket_w
            if not edges:
                edges = [start]
            counts = [0] * len(edges)
            for v in in_band_returns:
                # find bucket index
                k = int(math.floor((v - start) / bucket_w))
                if k < 0:
                    k = 0
                if k >= len(edges):
                    k = len(edges) - 1
                counts[k] += 1
            for k, e in enumerate(edges):
                histogram.append({
                    "lower": round(e, 4),
                    "upper": round(e + bucket_w, 4),
                    "label": f"[{int(round(e*100))}%, {int(round((e+bucket_w)*100))}%]",
                    "count": counts[k],
                })

        return Response({
            "stock": stock,
            "years": years,
            "band_pct": band_pct,
            "current_pe": current_pe,
            "current_pe_date": current_date,
            "lower_pe": lower_pe,
            "upper_pe": upper_pe,
            "data_since": dates[0],
            "data_until": dates[-1],
            "total_observations": len(rows),
            "occurrences_in_band": occurrences,
            "percentile_rank": percentile_rank,
            "avg_forward_return": avg_return,
            "win_rate": win_rate,
            "max_drawdown_in_band": max_drawdown,
            "histogram": histogram,
        })


# ── Investment committee ─────────────────────────────────────────────────────

from api.models import CommitteeMeeting, CommitteeDecision
from api.serializers import CommitteeMeetingSerializer, OpenDecisionSerializer


class CommitteeMeetingViewSet(viewsets.ModelViewSet):
    """Weekly committee minutes, decisions and follow-ups nested in one payload."""

    queryset = (
        CommitteeMeeting.objects
        .select_related('author')
        .prefetch_related('decisions', 'action_items')
    )
    serializer_class = CommitteeMeetingSerializer

    def perform_create(self, serializer):
        serializer.save(author=self.request.user if self.request.user.is_authenticated else None)

    def get_queryset(self):
        qs = super().get_queryset()
        meeting_status = self.request.query_params.get('status')
        if meeting_status in (CommitteeMeeting.STATUS_DRAFT, CommitteeMeeting.STATUS_FINAL):
            qs = qs.filter(status=meeting_status)
        year = self.request.query_params.get('year')
        if year and year.isdigit():
            qs = qs.filter(date__year=int(year))
        search = self.request.query_params.get('search')
        if search:
            from django.db.models import Q
            qs = qs.filter(
                Q(title__icontains=search) |
                Q(attendees__icontains=search) |
                Q(macro_view__icontains=search) |
                Q(portfolio_view__icontains=search) |
                Q(risks__icontains=search) |
                Q(notes__icontains=search) |
                Q(decisions__asset__icontains=search) |
                Q(decisions__rationale__icontains=search)
            ).distinct()
        return qs

    @action(detail=False, methods=['get'], url_path='open-decisions')
    def open_decisions(self, request):
        """Everything the committee decided that has not been executed yet."""
        qs = (
            CommitteeDecision.objects
            .filter(status__in=[CommitteeDecision.STATUS_PENDING, CommitteeDecision.STATUS_PARTIAL])
            .exclude(action__in=[CommitteeDecision.ACTION_HOLD, CommitteeDecision.ACTION_WATCH])
            .select_related('meeting')
            .order_by('due_date', '-meeting__date', 'order')
        )
        return Response(OpenDecisionSerializer(qs, many=True).data)


# ─────────────────────────────────────────────────────────────────────────────
# IGF TR — Performance (cota + per-asset performance). Engine: finance/perf/engine.py
# ─────────────────────────────────────────────────────────────────────────────

class PerformanceView(APIView):
    """GET /api/igf-tr/performance/[?rebuild=1] — cached dashboard payload (rebuilt when stale or on demand)."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from finance.perf import service
        if request.query_params.get('rebuild') == '1':
            run = service.rebuild()
            if not run.ok:
                return Response({'error': run.error.splitlines()[0] if run.error else 'erro', 'detail': run.error},
                                status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        else:
            run = service.latest()
        if run is None or not run.ok:
            return Response({'error': (run.error.splitlines()[0] if run and run.error else 'Sem cálculo disponível'),
                             'detail': run.error if run else ''}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        data = dict(run.payload)
        data['run'] = {'created_at': run.created_at.isoformat(), 'duration_s': round(run.duration_s, 1)}
        return Response(data)


class PerformanceUploadView(APIView):
    """POST /api/igf-tr/performance/upload/ — multipart `files` (bank statement and/or administrator NAV reports).
    The file kind is detected from its content. Recomputes after importing."""
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        from finance.perf import service
        import openpyxl
        files = request.FILES.getlist('files') or list(request.FILES.values())
        if not files:
            return Response({'error': 'Nenhum arquivo enviado.'}, status=status.HTTP_400_BAD_REQUEST)
        results = []
        for fobj in files:
            name = fobj.name
            try:
                data = fobj.read()
                import io as _io
                from finance.perf.custody import looks_like_custody_csv
                if looks_like_custody_csv(data):
                    out = service.import_custody(data)
                    results.append({'file': name, 'kind': 'Transações da custódia', 'ok': True, **out})
                    continue
                try:
                    sheets = openpyxl.load_workbook(_io.BytesIO(data), read_only=True).sheetnames
                except Exception:
                    raise ValueError('não abre como .xlsx (arquivo com senha ou formato antigo). Salve uma cópia .xlsx sem senha.')
                if 'NAV Report' in sheets:
                    out = service.import_admin_report(_io.BytesIO(data), name)
                    results.append({'file': name, 'kind': 'Relatório do administrador', 'ok': True, **out})
                else:
                    out = service.import_statement(_io.BytesIO(data))
                    results.append({'file': name, 'kind': 'Extrato bancário', 'ok': True, **out})
            except ValueError as e:
                results.append({'file': name, 'ok': False, 'error': str(e)})
            except Exception as e:  # pragma: no cover - surfaced to the user
                results.append({'file': name, 'ok': False, 'error': f'{e.__class__.__name__}: {e}'})
        run = service.rebuild()
        return Response({'results': results, 'rebuild_ok': run.ok, 'rebuild_error': (run.error.splitlines()[0] if run.error else '')})


class PerformanceExportView(APIView):
    """GET /api/igf-tr/performance/export/ — Excel workbook with the full base."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from django.http import HttpResponse
        from finance.perf.engine import compute
        from finance.perf.excel import build_workbook
        payload, frames = compute()
        content = build_workbook(payload, frames)
        resp = HttpResponse(content, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = f'attachment; filename="IGF_TR_performance_{payload["asof"]}.xlsx"'
        return resp


class PerformanceManualEntriesView(APIView):
    """GET/POST/DELETE /api/igf-tr/performance/manual/ — trades and income outside the uploaded statement."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from finance.models import ManualLedgerEntry
        return Response(list(ManualLedgerEntry.objects.values('id', 'trade_date', 'type', 'asset_id', 'units', 'amount', 'note')))

    def post(self, request):
        from finance.models import ManualLedgerEntry, AssetAlias
        d = request.data
        try:
            td = datetime.strptime(str(d.get('trade_date')), '%Y-%m-%d').date()
            typ = str(d.get('type'))
            if typ not in dict(ManualLedgerEntry.TYPE_CHOICES):
                raise ValueError('tipo inválido')
            asset = str(d.get('asset_id') or '').strip()
            if asset and not AssetAlias.objects.filter(asset_id=asset).exists():
                raise ValueError(f'ativo "{asset}" não cadastrado (Asset aliases)')
            e = ManualLedgerEntry.objects.create(trade_date=td, type=typ, asset_id=asset, units=float(d.get('units') or 0),
                                                 amount=float(d.get('amount')), note=str(d.get('note') or '')[:255])
        except (TypeError, ValueError) as ex:
            return Response({'error': f'Ajuste inválido: {ex}'}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'id': e.id}, status=status.HTTP_201_CREATED)

    def delete(self, request):
        from finance.models import ManualLedgerEntry
        ManualLedgerEntry.objects.filter(id=request.query_params.get('id')).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
