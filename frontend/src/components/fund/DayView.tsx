"use client";

import { Fragment, useState, useEffect, useMemo } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  Briefcase,
  RefreshCcw,
  ChevronUp,
  ChevronDown,
  ChevronRight,
  ArrowUpDown,
} from "lucide-react";
import { authFetch } from "@/lib/authFetch";
import { PieChart, Pie, Cell, Tooltip as RechartsTooltip, ResponsiveContainer, Legend } from "recharts";
import { SP500_INDUSTRY_GROUPS, SP500_SECTORS, UNCLASSIFIED, industryGroupOf } from "./gicsIndustryGroups";

const PIE_COLORS = [
  "#3b82f6", "#10b981", "#f59e0b", "#ef4444", "#8b5cf6",
  "#ec4899", "#14b8a6", "#f97316", "#06b6d4", "#84cc16", "#64748b"
];

// ─── Types ──────────────────────────────────────────────────────────
export interface PortfolioHolding {
  id: number;
  ticker: string | null;
  isin: string | null;
  quantity: number;
  average_cost: number;
  price: number | null;
  currency: string | null;
  market_value: number | null;
  total_cost: number;
  current_value: number;
  unrealized_pl: number;
  unrealized_pl_pct: number;
  asset_type: string | null;
  specific_type: string | null;
  chg_pct_1d: number | null;
  /** Which upload these holdings came from. The API falls back to the last one that
   *  carried prices, so it is not always today's. */
  snapshot_date?: string | null;
  snapshot_at?: string | null;
  pnl_1d: number | null;
  chg_pct_ytd: number | null;
  pe_next_12_months: number | null;
  best_eps: number | null;
  eps_lt_growth: number | null;
  yield_to_worst: number | null;
  /** ETF TER in % a year (0.45 = 0.45%); null for bonds and for ETFs with no TER on file. */
  expense_ratio?: number | null;
  /** Yield net of the ETF's TER, as a fraction like yield_to_worst; null when unknown. */
  yield_net?: number | null;
  duration: number | null;
  rating: string | null;
  stock_details?: {
    ticker: string;
    company_name: string;
    current_price: number;
    previous_close: number | null;
    sector: string;
    industry?: string | null;
    forward_pe: number | null;
    consensus_target_pe: number;
    consensus_target_eps: number;
    consensus_yield: number;
  };
}

// ─── Helpers ────────────────────────────────────────────────────────
function fmt(n: number): string {
  const a = Math.abs(n);
  if (a >= 1e9) return (n / 1e9).toFixed(2) + "B";
  if (a >= 1e6) return (n / 1e6).toFixed(2) + "M";
  if (a >= 1e3) return (n / 1e3).toFixed(1) + "K";
  return n.toFixed(0);
}

function calcIRR(item: PortfolioHolding): number {
  if (!item.stock_details) return 0;
  const divYield = item.stock_details.consensus_yield || 0;
  const cur = item.price || item.stock_details.current_price || 0;
  const tgt =
    (item.stock_details.consensus_target_pe || 0) *
    (item.stock_details.consensus_target_eps || 0);
  if (cur > 0 && tgt > 0) {
    return (Math.pow(tgt / cur, 1 / 5) - 1) * 100 + divYield;
  }
  return 0;
}

// ─── S&P 500 benchmark weights ──────────────────────────────────────
// Sector weights are the sums of the GICS Industry Groups (see gicsIndustryGroups.ts).
const SP500: Record<string, number> = SP500_SECTORS;

// ─── ETF sector breakdown mappings ──────────────────────────────────
// Maps ETF tickers to their approximate sector allocations (must sum to ~100)
const ETF_SECTOR_WEIGHTS: Record<string, Record<string, number>> = {
  // S&P 500 trackers
  SPY:  { ...SP500 },
  VOO:  { ...SP500 },
  IVV:  { ...SP500 },
  SPLG: { ...SP500 },
  // Nasdaq 100
  QQQ:  { Technology: 50.5, "Communication Services": 16.5, "Consumer Cyclical": 14.5, "Consumer Defensive": 6.5, Healthcare: 5.5, Industrials: 4.0, Utilities: 1.5, "Basic Materials": 1.0 },
  QQQM: { Technology: 50.5, "Communication Services": 16.5, "Consumer Cyclical": 14.5, "Consumer Defensive": 6.5, Healthcare: 5.5, Industrials: 4.0, Utilities: 1.5, "Basic Materials": 1.0 },
  // Total US market
  VTI:  { Technology: 30.5, "Financial Services": 13.0, "Consumer Cyclical": 10.5, Healthcare: 12.0, Industrials: 10.0, "Communication Services": 9.0, "Consumer Defensive": 5.5, Energy: 3.8, Utilities: 2.7, "Real Estate": 2.0, "Basic Materials": 2.0 },
  ITOT: { Technology: 30.5, "Financial Services": 13.0, "Consumer Cyclical": 10.5, Healthcare: 12.0, Industrials: 10.0, "Communication Services": 9.0, "Consumer Defensive": 5.5, Energy: 3.8, Utilities: 2.7, "Real Estate": 2.0, "Basic Materials": 2.0 },
  SPTM: { Technology: 30.5, "Financial Services": 13.0, "Consumer Cyclical": 10.5, Healthcare: 12.0, Industrials: 10.0, "Communication Services": 9.0, "Consumer Defensive": 5.5, Energy: 3.8, Utilities: 2.7, "Real Estate": 2.0, "Basic Materials": 2.0 },
  // Dow Jones
  DIA:  { Technology: 20.0, "Financial Services": 22.0, Healthcare: 17.0, Industrials: 15.0, "Consumer Cyclical": 12.0, "Consumer Defensive": 5.0, "Communication Services": 4.0, Energy: 3.0, "Basic Materials": 2.0 },
  // Russell 2000
  IWM:  { "Financial Services": 16.0, Healthcare: 15.5, Industrials: 15.5, Technology: 13.5, "Consumer Cyclical": 11.0, Energy: 7.5, "Real Estate": 7.0, "Consumer Defensive": 4.0, "Basic Materials": 4.0, "Communication Services": 3.0, Utilities: 3.0 },
  // Russell 1000
  IWB:  { Technology: 31.0, "Financial Services": 12.5, Healthcare: 11.0, "Consumer Cyclical": 10.5, Industrials: 9.0, "Communication Services": 10.0, "Consumer Defensive": 5.5, Energy: 3.5, Utilities: 2.5, "Real Estate": 2.0, "Basic Materials": 2.0 },
  // S&P 500 Growth / Value
  SPYG: { Technology: 46.0, "Communication Services": 14.0, "Consumer Cyclical": 15.0, Healthcare: 10.0, Industrials: 6.0, "Financial Services": 4.0, "Consumer Defensive": 3.0, Energy: 1.0, "Basic Materials": 1.0 },
  SPYV: { "Financial Services": 22.0, Healthcare: 14.0, Industrials: 11.0, "Consumer Defensive": 10.0, Energy: 8.0, Technology: 9.0, Utilities: 7.0, "Consumer Cyclical": 6.0, "Real Estate": 5.0, "Communication Services": 4.0, "Basic Materials": 4.0 },
  IVW:  { Technology: 46.0, "Communication Services": 14.0, "Consumer Cyclical": 15.0, Healthcare: 10.0, Industrials: 6.0, "Financial Services": 4.0, "Consumer Defensive": 3.0, Energy: 1.0, "Basic Materials": 1.0 },
  IVE:  { "Financial Services": 22.0, Healthcare: 14.0, Industrials: 11.0, "Consumer Defensive": 10.0, Energy: 8.0, Technology: 9.0, Utilities: 7.0, "Consumer Cyclical": 6.0, "Real Estate": 5.0, "Communication Services": 4.0, "Basic Materials": 4.0 },
  // SPDR Sector ETFs
  XLK:  { Technology: 100.0 },
  XLF:  { "Financial Services": 100.0 },
  XLV:  { Healthcare: 100.0 },
  XLY:  { "Consumer Cyclical": 100.0 },
  XLP:  { "Consumer Defensive": 100.0 },
  XLE:  { Energy: 100.0 },
  XLI:  { Industrials: 100.0 },
  XLB:  { "Basic Materials": 100.0 },
  XLRE: { "Real Estate": 100.0 },
  XLC:  { "Communication Services": 100.0 },
  XLU:  { Utilities: 100.0 },
  // Vanguard sector ETFs
  VGT:  { Technology: 100.0 },
  VFH:  { "Financial Services": 100.0 },
  VHT:  { Healthcare: 100.0 },
  VCR:  { "Consumer Cyclical": 100.0 },
  VDC:  { "Consumer Defensive": 100.0 },
  VDE:  { Energy: 100.0 },
  VIS:  { Industrials: 100.0 },
  VAW:  { "Basic Materials": 100.0 },
  VNQ:  { "Real Estate": 100.0 },
  VOX:  { "Communication Services": 100.0 },
  VPU:  { Utilities: 100.0 },
  // iShares sector ETFs
  IYW:  { Technology: 100.0 },
  IYF:  { "Financial Services": 100.0 },
  IYH:  { Healthcare: 100.0 },
  IYC:  { "Consumer Cyclical": 100.0 },
  IYK:  { "Consumer Defensive": 100.0 },
  IYE:  { Energy: 100.0 },
  IYJ:  { Industrials: 100.0 },
  IYM:  { "Basic Materials": 100.0 },
  IYR:  { "Real Estate": 100.0 },
  IYZ:  { "Communication Services": 100.0 },
  IDU:  { Utilities: 100.0 },
  // MSCI EAFE / International (approximate)
  EFA:  { "Financial Services": 18.0, Industrials: 15.0, Healthcare: 13.0, Technology: 10.0, "Consumer Cyclical": 12.0, "Consumer Defensive": 10.0, "Basic Materials": 7.0, Energy: 5.0, Utilities: 4.0, "Communication Services": 4.0, "Real Estate": 2.0 },
  IEFA: { "Financial Services": 18.0, Industrials: 15.0, Healthcare: 13.0, Technology: 10.0, "Consumer Cyclical": 12.0, "Consumer Defensive": 10.0, "Basic Materials": 7.0, Energy: 5.0, Utilities: 4.0, "Communication Services": 4.0, "Real Estate": 2.0 },
  VEA:  { "Financial Services": 18.0, Industrials: 15.0, Healthcare: 13.0, Technology: 10.0, "Consumer Cyclical": 12.0, "Consumer Defensive": 10.0, "Basic Materials": 7.0, Energy: 5.0, Utilities: 4.0, "Communication Services": 4.0, "Real Estate": 2.0 },
  // Emerging Markets
  EEM:  { Technology: 22.0, "Financial Services": 21.0, "Consumer Cyclical": 14.0, "Communication Services": 10.0, Energy: 6.0, "Basic Materials": 7.0, Industrials: 6.0, "Consumer Defensive": 6.0, Healthcare: 4.0, Utilities: 3.0, "Real Estate": 1.0 },
  VWO:  { Technology: 22.0, "Financial Services": 21.0, "Consumer Cyclical": 14.0, "Communication Services": 10.0, Energy: 6.0, "Basic Materials": 7.0, Industrials: 6.0, "Consumer Defensive": 6.0, Healthcare: 4.0, Utilities: 3.0, "Real Estate": 1.0 },
  IEMG: { Technology: 22.0, "Financial Services": 21.0, "Consumer Cyclical": 14.0, "Communication Services": 10.0, Energy: 6.0, "Basic Materials": 7.0, Industrials: 6.0, "Consumer Defensive": 6.0, Healthcare: 4.0, Utilities: 3.0, "Real Estate": 1.0 },
  // All-World / ACWI
  VT:   { Technology: 26.0, "Financial Services": 15.0, Healthcare: 10.5, "Consumer Cyclical": 11.0, Industrials: 10.0, "Communication Services": 8.0, "Consumer Defensive": 6.0, Energy: 4.5, "Basic Materials": 4.0, Utilities: 3.0, "Real Estate": 2.0 },
  ACWI: { Technology: 26.0, "Financial Services": 15.0, Healthcare: 10.5, "Consumer Cyclical": 11.0, Industrials: 10.0, "Communication Services": 8.0, "Consumer Defensive": 6.0, Energy: 4.5, "Basic Materials": 4.0, Utilities: 3.0, "Real Estate": 2.0 },
  // S&P 500 Equal Weight
  RSP:  { ...SP500 },
  // Mid-Cap
  MDY:  { Industrials: 18.0, "Financial Services": 15.0, Technology: 13.0, "Consumer Cyclical": 13.0, Healthcare: 10.0, "Real Estate": 7.0, Energy: 6.0, "Basic Materials": 5.0, "Consumer Defensive": 5.0, Utilities: 4.0, "Communication Services": 4.0 },
  IJH:  { Industrials: 18.0, "Financial Services": 15.0, Technology: 13.0, "Consumer Cyclical": 13.0, Healthcare: 10.0, "Real Estate": 7.0, Energy: 6.0, "Basic Materials": 5.0, "Consumer Defensive": 5.0, Utilities: 4.0, "Communication Services": 4.0 },
  VO:   { Industrials: 18.0, "Financial Services": 15.0, Technology: 13.0, "Consumer Cyclical": 13.0, Healthcare: 10.0, "Real Estate": 7.0, Energy: 6.0, "Basic Materials": 5.0, "Consumer Defensive": 5.0, Utilities: 4.0, "Communication Services": 4.0 },
  // Large Cap Growth
  VUG:  { Technology: 46.0, "Communication Services": 14.0, "Consumer Cyclical": 15.0, Healthcare: 10.0, Industrials: 6.0, "Financial Services": 4.0, "Consumer Defensive": 3.0, Energy: 1.0, "Basic Materials": 1.0 },
  IWF:  { Technology: 46.0, "Communication Services": 14.0, "Consumer Cyclical": 15.0, Healthcare: 10.0, Industrials: 6.0, "Financial Services": 4.0, "Consumer Defensive": 3.0, Energy: 1.0, "Basic Materials": 1.0 },
  MGK:  { Technology: 50.0, "Communication Services": 15.0, "Consumer Cyclical": 14.0, Healthcare: 8.0, Industrials: 5.0, "Financial Services": 4.0, "Consumer Defensive": 2.0, Energy: 1.0, "Basic Materials": 1.0 },
  // Large Cap Value
  VTV:  { "Financial Services": 22.0, Healthcare: 14.0, Industrials: 11.0, "Consumer Defensive": 10.0, Energy: 8.0, Technology: 9.0, Utilities: 7.0, "Consumer Cyclical": 6.0, "Real Estate": 5.0, "Communication Services": 4.0, "Basic Materials": 4.0 },
  IWD:  { "Financial Services": 22.0, Healthcare: 14.0, Industrials: 11.0, "Consumer Defensive": 10.0, Energy: 8.0, Technology: 9.0, Utilities: 7.0, "Consumer Cyclical": 6.0, "Real Estate": 5.0, "Communication Services": 4.0, "Basic Materials": 4.0 },
  SCHV: { "Financial Services": 22.0, Healthcare: 14.0, Industrials: 11.0, "Consumer Defensive": 10.0, Energy: 8.0, Technology: 9.0, Utilities: 7.0, "Consumer Cyclical": 6.0, "Real Estate": 5.0, "Communication Services": 4.0, "Basic Materials": 4.0 },
};

// ─── Scatter color map for FI sub-types ─────────────────────────────
const FI_COLORS: Record<string, string> = {
  corp: "#14b8a6",      // teal
  index: "#8b5cf6",     // violet
  etf: "#8b5cf6",       // violet
  em: "#f97316",        // orange
  sovereign: "#f97316", // orange
  treasury: "#f43f5e",  // rose
};

function fiColor(item: PortfolioHolding): string {
  const s = ((item.specific_type || "") + " " + (item.asset_type || "")).toLowerCase();
  for (const [key, color] of Object.entries(FI_COLORS)) {
    if (s.includes(key)) return color;
  }
  return "#64748b"; // slate fallback
}

// ─── Main Component ─────────────────────────────────────────────────
/** Dia a dia da carteira: variação de hoje por ativo e por classe, posições, setores e renda fixa. */
export default function DayView({ nav }: {
  /** Fund NAV (Patrimônio from the hero, cota × shares). When given, the breakdown is
   *  measured against it and the difference to the positions shows as "Caixa e outros". */
  nav?: number;
} = {}) {
  const router = useRouter();
  const [holdings, setHoldings] = useState<PortfolioHolding[]>([]);
  const [loading, setLoading] = useState(true);
  const [activeTab, setActiveTab] = useState<"equities" | "fi">("equities");
  const [sortCfg, setSortCfg] = useState<{ key: string; dir: "asc" | "desc" } | null>({
    key: "current_value",
    dir: "desc",
  });
  const [hoveredDot, setHoveredDot] = useState<PortfolioHolding | null>(null);
  const [exposureTab, setExposureTab] = useState<"diff" | "pies" | "table">("diff");
  /** Sectors opened down to their GICS industry groups in the Data Table. */
  const [openSectors, setOpenSectors] = useState<Set<string>>(new Set());

  useEffect(() => {
    (async () => {
      try {
        const apiUrl = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
        const portfolioRes = await authFetch(`${apiUrl}/api/portfolio/`);
        setHoldings(await portfolioRes.json());
      } catch (e) {
        console.error("Fetch failed", e);
      } finally {
        setLoading(false);
      }
    })();
  }, []);

  // ─── Derived data ──────────────────────────────────────────────────
  const totalValue = holdings.reduce((s, h) => s + h.current_value, 0);
  // The positions only sum to the invested part; the fund's NAV also holds the bank
  // cash, net of the fee accruals and anything receivable/payable. Weights are taken
  // over the NAV so they match the Renda variável / Renda fixa bar above.
  const hasNav = nav != null && isFinite(nav) && nav > 0;
  const baseValue = hasNav ? nav! : totalValue;

  const equities = useMemo(
    () => holdings.filter((h) => h.asset_type === "Equity" || h.stock_details),
    [holdings]
  );
  const fixedIncome = useMemo(
    () =>
      holdings.filter(
        (h) =>
          h.asset_type === "Fixed Income" ||
          h.asset_type === "Treasury" ||
          h.asset_type === "EM Sovereign"
      ),
    [holdings]
  );

  const eqValue = equities.reduce((s, h) => s + h.current_value, 0);
  const fiValue = fixedIncome.reduce((s, h) => s + h.current_value, 0);


  // ─── Portfolio breakdown table data ─────────────────────────────────
  const breakdown = useMemo(() => {
    const isEtf = (h: PortfolioHolding) => {
      const t = (h.ticker || "").toUpperCase().split(/[\s.\/]+/)[0];
      return !!ETF_SECTOR_WEIGHTS[t];
    };
    const fiCat = (h: PortfolioHolding): string => {
      const s = ((h.specific_type || "") + " " + (h.asset_type || "")).toLowerCase();
      if (s.includes("index") || s.includes("etf")) return "FI Index";
      if (s.includes("corp")) return "Corporate Bonds";
      if (h.asset_type === "Treasury" || s.includes("treasury")) return "Treasury";
      if (h.asset_type === "EM Sovereign" || s.includes("em") || s.includes("sovereign")) return "EM Sovereign";
      return "Other FI";
    };

    type Agg = { mv: number; pnl: number | null; ret: number | null; pct: number };
    const pctOf = (mv: number) => (baseValue > 0 ? (mv / baseValue) * 100 : 0);
    const withPnl = (mv: number, pnl: number): Agg => {
      const prev = mv - pnl;
      return { mv, pnl, ret: prev > 0 ? (pnl / prev) * 100 : 0, pct: pctOf(mv) };
    };
    const agg = (items: PortfolioHolding[]): Agg =>
      withPnl(
        items.reduce((s, h) => s + h.current_value, 0),
        items.reduce((s, h) => s + (h.pnl_1d || 0), 0),
      );

    const eqStocks = equities.filter((h) => !isEtf(h));
    const eqIndex = equities.filter((h) => isEtf(h));

    const fiByType: Record<string, PortfolioHolding[]> = {};
    fixedIncome.forEach((h) => {
      const cat = fiCat(h);
      (fiByType[cat] = fiByType[cat] || []).push(h);
    });

    const positions = agg(holdings);
    // With the NAV known, the total row is the fund itself: same day P&L (cash earns
    // nothing intraday here), return measured over the whole NAV.
    const total = hasNav ? withPnl(baseValue, positions.pnl ?? 0) : positions;
    const eq = agg(equities);
    const fi = agg(fixedIncome);
    const cash = baseValue - totalValue;

    const rows: { label: string; indent: number; bold: boolean; total?: boolean; data: Agg }[] = [
      { label: hasNav ? "Patrimônio (NAV)" : "Portfolio Total", indent: 0, bold: true, total: true, data: total },
      { label: "Equity", indent: 0, bold: true, data: eq },
      ...(eqStocks.length > 0 ? [{ label: "Equity", indent: 1, bold: false, data: agg(eqStocks) }] : []),
      ...(eqIndex.length > 0 ? [{ label: "Equity Index", indent: 1, bold: false, data: agg(eqIndex) }] : []),
      { label: "Fixed Income", indent: 0, bold: true, data: fi },
      ...["FI Index", "Corporate Bonds", "Treasury", "EM Sovereign", "Other FI"]
        .filter((cat) => fiByType[cat]?.length)
        .map((cat) => ({ label: cat, indent: 1, bold: false, data: agg(fiByType[cat]) })),
      ...(hasNav
        ? [{ label: "Caixa e outros", indent: 0, bold: true, data: { mv: cash, pnl: null, ret: null, pct: pctOf(cash) } }]
        : []),
    ];
    return rows;
  }, [holdings, equities, fixedIncome, totalValue, hasNav, baseValue]);


  // Bar chart: all equities sorted by 1D % change (smallest → largest, left to right)
  const barChartData = useMemo(
    () =>
      equities
        .filter((h) => h.chg_pct_1d != null)
        .sort((a, b) => (a.chg_pct_1d ?? 0) - (b.chg_pct_1d ?? 0)),
    [equities]
  );

  // ─── Sort logic ────────────────────────────────────────────────────
  const toggleSort = (key: string) => {
    setSortCfg((prev) =>
      prev?.key === key && prev.dir === "desc"
        ? { key, dir: "asc" }
        : { key, dir: "desc" }
    );
  };

  const sorted = (arr: PortfolioHolding[]) => {
    if (!sortCfg) return arr;
    return [...arr].sort((a, b) => {
      let av: number | string = 0,
        bv: number | string = 0;
      switch (sortCfg.key) {
        case "ticker":
          av = a.ticker || a.isin || "";
          bv = b.ticker || b.isin || "";
          break;
        case "qty":
          av = a.quantity;
          bv = b.quantity;
          break;
        case "price":
          av = a.price || 0;
          bv = b.price || 0;
          break;
        case "current_value":
          av = a.current_value;
          bv = b.current_value;
          break;
        case "chg_1d":
          av = a.chg_pct_1d || 0;
          bv = b.chg_pct_1d || 0;
          break;
        case "pnl_1d":
          av = a.pnl_1d || 0;
          bv = b.pnl_1d || 0;
          break;
        case "ytd":
          av = a.chg_pct_ytd ?? 0;
          bv = b.chg_pct_ytd ?? 0;
          break;
        case "pe":
          av = a.pe_next_12_months || 0;
          bv = b.pe_next_12_months || 0;
          break;
        case "tgt_pe":
          av = a.stock_details?.consensus_target_pe || 0;
          bv = b.stock_details?.consensus_target_pe || 0;
          break;
        case "tgt_eps":
          av = a.stock_details?.consensus_target_eps || 0;
          bv = b.stock_details?.consensus_target_eps || 0;
          break;
        case "irr":
          av = calcIRR(a);
          bv = calcIRR(b);
          break;
        case "best_eps":
          av = a.best_eps || 0;
          bv = b.best_eps || 0;
          break;
        case "eps_growth":
          av = a.eps_lt_growth || 0;
          bv = b.eps_lt_growth || 0;
          break;
        case "ytw":
          av = a.yield_to_worst || 0;
          bv = b.yield_to_worst || 0;
          break;
        case "ter":
          av = a.expense_ratio || 0;
          bv = b.expense_ratio || 0;
          break;
        case "ytw_net":
          av = a.yield_net ?? a.yield_to_worst ?? 0;
          bv = b.yield_net ?? b.yield_to_worst ?? 0;
          break;
        case "duration":
          av = a.duration || 0;
          bv = b.duration || 0;
          break;
        case "rating":
          av = a.rating || '';
          bv = b.rating || '';
          break;
        case "total_pnl":
          av = a.unrealized_pl_pct;
          bv = b.unrealized_pl_pct;
          break;
      }
      if (av < bv) return sortCfg.dir === "asc" ? -1 : 1;
      if (av > bv) return sortCfg.dir === "asc" ? 1 : -1;
      return 0;
    });
  };

  const SortIcon = ({ k }: { k: string }) => {
    if (!sortCfg || sortCfg.key !== k)
      return <ArrowUpDown className="w-3 h-3 ml-1 opacity-0 group-hover:opacity-100 transition-opacity" />;
    return sortCfg.dir === "asc" ? (
      <ChevronUp className="w-3 h-3 ml-1 text-blue-500" />
    ) : (
      <ChevronDown className="w-3 h-3 ml-1 text-blue-500" />
    );
  };

  // ─── Sector exposure data ──────────────────────────────────────────
  const sectorData = useMemo(() => {
    const vals: Record<string, number> = {};
    // Same money, one level down: sector → GICS Industry Group → value.
    const groupVals: Record<string, Record<string, number>> = {};
    const addGroup = (sec: string, group: string, v: number) => {
      const g = (groupVals[sec] = groupVals[sec] || {});
      g[group] = (g[group] || 0) + v;
    };
    equities.forEach((h) => {
      const rawTicker = (h.ticker || "").toUpperCase();
      // Bloomberg exports often format equities as "SPY US Equity". We just want the base ticker.
      const ticker = rawTicker.split(/[\s.\/]+/)[0].trim();
      const val = h.current_value;

      // Check if this ticker has a known ETF sector breakdown
      const etfWeights = ETF_SECTOR_WEIGHTS[ticker];
      if (etfWeights) {
        Object.entries(etfWeights).forEach(([sec, w]) => {
          const v = val * (w / 100);
          vals[sec] = (vals[sec] || 0) + v;
          // ETFs only carry sector weights here, so each sector's slice is split across its
          // industry groups in the S&P 500's proportions (exact for the S&P 500 trackers).
          const bench = SP500_INDUSTRY_GROUPS[sec];
          const benchTotal = bench ? Object.values(bench).reduce((s, x) => s + x, 0) : 0;
          if (bench && benchTotal > 0) {
            Object.entries(bench).forEach(([g, gw]) => addGroup(sec, g, v * (gw / benchTotal)));
          } else {
            addGroup(sec, UNCLASSIFIED, v);
          }
        });
      } else {
        const sec = h.stock_details?.sector || "Unknown";
        vals[sec] = (vals[sec] || 0) + val;
        addGroup(sec, industryGroupOf(sec, h.stock_details?.industry, ticker), val);
      }
    });

    const pct = (v: number) => (eqValue > 0 ? (v / eqValue) * 100 : 0);
    const allSecs = new Set([...Object.keys(vals), ...Object.keys(SP500)]);
    return Array.from(allSecs)
      .map((s) => {
        const pw = pct(vals[s] || 0);
        const bw = SP500[s] || 0;
        const benchGroups = SP500_INDUSTRY_GROUPS[s] || {};
        const allGroups = new Set([...Object.keys(groupVals[s] || {}), ...Object.keys(benchGroups)]);
        const groups = Array.from(allGroups)
          .map((g) => {
            const gpw = pct(groupVals[s]?.[g] || 0);
            const gbw = benchGroups[g] || 0;
            return { group: g, pw: gpw, bw: gbw, diff: gpw - gbw };
          })
          .filter((g) => g.pw > 0 || g.bw > 0)
          .sort((a, b) => b.diff - a.diff);
        return { sector: s, pw, bw, diff: pw - bw, groups };
      })
      .filter((d) => d.pw > 0 || d.bw > 1)
      .sort((a, b) => b.diff - a.diff);
  }, [equities, eqValue]);
  const maxDiff = Math.max(...sectorData.map((d) => Math.abs(d.diff)), 1);

  // ─── FI scatter data ──────────────────────────────────────────────
  const fiWithData = useMemo(
    () => fixedIncome.filter((h) => h.yield_to_worst && h.duration),
    [fixedIncome]
  );
  const maxDur = Math.max(...fiWithData.map((h) => h.duration || 0), 1);
  const maxYtw = Math.max(...fiWithData.map((h) => (h.yield_to_worst || 0) * 100), 1);
  const maxVal = Math.max(...fiWithData.map((h) => h.current_value), 1);

  // ─── Which upload is on screen ────────────────────────────────────
  // /api/portfolio/ serves the most recent snapshot that carries prices, so on a day
  // whose sheet came back empty these are the previous day's positions. Say it.
  const snapAt = holdings[0]?.snapshot_at ?? null;
  const snapDate = holdings[0]?.snapshot_date ?? null;
  const asOf = snapAt
    ? new Date(snapAt).toLocaleString("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })
    : snapDate
      ? `${snapDate.slice(8, 10)}/${snapDate.slice(5, 7)}`
      : null;
  const asOfIsToday = snapDate === new Date().toLocaleDateString("en-CA");

  // ─── Loading / empty ──────────────────────────────────────────────
  if (loading) {
    return (
      <div className="py-16 text-center text-slate-500">
        <RefreshCcw className="w-8 h-8 animate-spin mx-auto mb-3 text-blue-500" />
        <p className="text-sm font-medium">Carregando posições…</p>
      </div>
    );
  }

  if (holdings.length === 0) {
    return (
      <div className="py-16 text-center">
        <Briefcase className="w-12 h-12 text-slate-300 mx-auto mb-4" />
        <h2 className="text-lg font-semibold text-slate-900 dark:text-white mb-2">No holdings yet</h2>
        <p className="text-sm text-slate-500 mb-6">Upload a portfolio to get started.</p>
        <Link
          href="/portfolio"
          className="inline-flex items-center gap-2 text-white font-semibold py-2.5 px-6 rounded-lg bg-slate-900 dark:bg-blue-600 hover:opacity-90 transition-all"
        >
          <Briefcase className="w-4 h-4" /> Go to Portfolio
        </Link>
      </div>
    );
  }

  // ─── Render ────────────────────────────────────────────────────────
  return (
    <div className="space-y-5 sm:space-y-6">
      {asOf && (
        <p className={`text-[11px] sm:text-xs font-medium tabular-nums ${asOfIsToday ? "text-slate-400" : "text-amber-600 dark:text-amber-400 font-semibold"}`}>
          {asOfIsToday
            ? `Posições de ${asOf}`
            : `Posições de ${asOf} — a planilha de hoje não trouxe preços`}
        </p>
      )}
      {/* ─── Portfolio Breakdown ─────────────────────────────────── */}
      <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-[#111827] shadow-sm overflow-hidden">
        <table className="w-full text-[11px] sm:text-xs">
          <thead>
            <tr className="border-b border-slate-200 dark:border-slate-700 text-[9px] sm:text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              <th className="text-left px-3 py-1.5"></th>
              <th className="text-right px-3 py-1.5">Mkt Value</th>
              <th className="text-right px-3 py-1.5">1D P&L</th>
              <th className="text-right px-3 py-1.5 hidden sm:table-cell">1D Return</th>
              <th className="text-right px-3 py-1.5">% Portfolio</th>
            </tr>
          </thead>
          <tbody>
            {breakdown.map((row, i) => {
              const isTotal = !!row.total;
              const isGroup = row.bold && !isTotal;
              const { pnl, ret } = row.data;
              const isCash = row.label === "Caixa e outros";
              const zebra = i % 2 === 0;
              return (
                <tr
                  key={`${row.label}-${row.indent}-${i}`}
                  className={`
                    ${zebra ? "bg-slate-50/70 dark:bg-slate-800/30" : ""}
                    ${isTotal || isGroup ? "border-t border-slate-200/80 dark:border-slate-700/60" : ""}
                  `}
                >
                  <td
                    className={`px-3 py-1 ${row.bold ? "font-bold text-slate-900 dark:text-white" : "font-medium text-slate-500 dark:text-slate-400"}`}
                    style={{ paddingLeft: row.indent ? `${(row.indent * 16) + 12}px` : undefined }}
                  >
                    <span title={isCash ? "Patrimônio menos as posições: caixa no banco, líquido de taxas provisionadas e valores a receber/pagar" : undefined}>
                      {row.label}
                    </span>
                  </td>
                  <td className={`px-3 py-1 text-right tabular-nums ${row.bold ? "font-bold text-slate-900 dark:text-white" : "text-slate-600 dark:text-slate-400"}`}>
                    {row.data.mv < 0 ? "(" : ""}
                    {Math.abs(row.data.mv) >= 1e6
                      ? `${(Math.abs(row.data.mv) / 1e6).toLocaleString(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 })}M`
                      : Math.abs(row.data.mv).toLocaleString(undefined, { maximumFractionDigits: 0 })}
                    {row.data.mv < 0 ? ")" : ""}
                  </td>
                  <td className={`px-3 py-1 text-right tabular-nums font-medium ${pnl == null ? "text-slate-400" : pnl >= 0 ? "text-emerald-600 dark:text-emerald-400" : "text-rose-600 dark:text-rose-400"}`}>
                    {pnl == null ? "—" : (
                      <>
                        {pnl >= 0 ? "" : "("}
                        {Math.abs(pnl).toLocaleString(undefined, { maximumFractionDigits: 1 })}
                        {pnl < 0 ? ")" : ""}
                      </>
                    )}
                  </td>
                  <td className={`px-3 py-1 text-right tabular-nums font-medium hidden sm:table-cell ${ret == null ? "text-slate-400" : ret >= 0 ? "text-emerald-600 dark:text-emerald-400" : "text-rose-600 dark:text-rose-400"}`}>
                    {ret == null ? "—" : `${ret.toFixed(2)}%`}
                  </td>
                  <td className={`px-3 py-1 text-right tabular-nums ${row.bold ? "font-bold text-slate-900 dark:text-white" : "text-slate-500 dark:text-slate-400"}`}>
                    {row.data.pct.toFixed(1)}%
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {/* ─── Tab Switcher ───────────────────────────────────────── */}
      <div className="flex gap-1 bg-slate-100 dark:bg-slate-800 p-1 rounded-xl w-full sm:w-fit">
        {(["equities", "fi"] as const).map((t) => (
          <button
            key={t}
            onClick={() => setActiveTab(t)}
            className={`flex-1 sm:flex-none px-5 py-2 text-sm font-semibold rounded-lg transition-all ${activeTab === t
              ? "bg-white dark:bg-[#111827] text-slate-900 dark:text-white shadow-sm"
              : "text-slate-500 hover:text-slate-700 dark:hover:text-slate-300"
              }`}
          >
            {t === "equities" ? `Equities (${equities.length})` : `Fixed Income (${fixedIncome.length})`}
          </button>
        ))}
      </div>

      {/* ─── EQUITIES TAB ─────────────────────────────────────── */}
      {activeTab === "equities" && (
        <div className="space-y-5 sm:space-y-6">

          {/* ── 1D % Change Bar Chart ─────────────────────────────── */}
          {barChartData.length > 0 && (() => {
            const maxAbs = Math.max(...barChartData.map((h) => Math.abs(h.chg_pct_1d ?? 0)), 0.01);
            const BENCHMARKS = ["SPY", "QQQ"];
            const isBenchmark = (ticker: string | null) => {
              if (!ticker) return false;
              const base = ticker.split(/[\s.\/]+/)[0].toUpperCase();
              return BENCHMARKS.includes(base);
            };
            const halfH = 60;
            return (
              <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-[#111827] shadow-sm p-4 sm:p-5">
                <p className="text-[11px] font-semibold uppercase tracking-widest text-slate-400 mb-4">
                  1D % Change — All Equities
                </p>
                <div className="overflow-x-auto -mx-4 sm:-mx-5 px-4 sm:px-5 pb-2">
                  <div
                    className="flex gap-1 sm:gap-[3px]"
                    style={{
                      height: halfH * 2 + 48,
                      minWidth: barChartData.length * 52,
                    }}
                  >
                    {barChartData.map((h) => {
                      const pct = h.chg_pct_1d ?? 0;
                      const barH = Math.max((Math.abs(pct) / maxAbs) * halfH, 3);
                      const positive = pct >= 0;
                      const bench = isBenchmark(h.ticker);
                      const label = h.ticker ? h.ticker.split(/[\s.\/]+/)[0] : (h.isin ?? "");
                      return (
                        <div
                          key={h.id}
                          className="flex flex-col items-center flex-1"
                          style={{ minWidth: 44 }}
                        >
                          {/* ── Top half (positive bars grow up from center) ── */}
                          <div className="w-full flex flex-col items-center justify-end" style={{ height: halfH }}>
                            {positive && (
                              <>
                                <span
                                  className={`text-[11px] sm:text-xs font-semibold tabular-nums mb-0.5 ${bench ? "text-blue-600 dark:text-blue-400" : "text-emerald-600 dark:text-emerald-400"}`}
                                >
                                  +{pct.toFixed(1)}%
                                </span>
                                <div
                                  className={`w-3/4 rounded-t ${bench
                                      ? "bg-blue-500 ring-2 ring-blue-300 dark:ring-blue-500 ring-offset-1 ring-offset-white dark:ring-offset-[#111827]"
                                      : "bg-emerald-500/80 dark:bg-emerald-400/80"
                                    }`}
                                  style={{ height: barH }}
                                />
                              </>
                            )}
                          </div>

                          {/* ── Center line ── */}
                          <div className="w-full h-px bg-slate-200 dark:bg-slate-700" />

                          {/* ── Bottom half (negative bars grow down from center) ── */}
                          <div className="w-full flex flex-col items-center justify-start" style={{ height: halfH }}>
                            {!positive && (
                              <>
                                <div
                                  className={`w-3/4 rounded-b ${bench
                                      ? "bg-blue-400 ring-2 ring-blue-300 dark:ring-blue-500 ring-offset-1 ring-offset-white dark:ring-offset-[#111827]"
                                      : "bg-rose-500/80 dark:bg-rose-400/80"
                                    }`}
                                  style={{ height: barH }}
                                />
                                <span
                                  className={`text-[11px] sm:text-xs font-semibold tabular-nums mt-0.5 ${bench ? "text-blue-600 dark:text-blue-400" : "text-rose-600 dark:text-rose-400"}`}
                                >
                                  {pct.toFixed(1)}%
                                </span>
                              </>
                            )}
                          </div>

                          {/* Ticker label */}
                          <span
                            className={`text-[10px] sm:text-[11px] mt-1 truncate w-full text-center ${bench
                                ? "font-extrabold text-blue-600 dark:text-blue-400"
                                : "font-medium text-slate-500 dark:text-slate-400"
                              }`}
                          >
                            {label}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                </div>
              </div>
            );
          })()}

          {/* Equities — Desktop Table */}
          <div className="hidden md:block rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-[#111827] shadow-sm overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full text-sm text-left">
                <thead>
                  <tr className="bg-slate-50 dark:bg-slate-800 border-b border-slate-200 dark:border-slate-700 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                    {[
                      ["ticker", "Ticker"],
                      ["qty", "Qty"],
                      ["price", "Price"],
                      ["current_value", "Mkt Value"],
                      ["chg_1d", "1D %"],
                      ["pnl_1d", "1D PnL"],
                      ["ytd", "YTD %"],
                      ["total_pnl", "Total PnL %"],
                      ["pe", "NTM P/E"],
                      ["eps_growth", "EPS Growth"],
                      ["tgt_pe", "Tgt P/E"],
                      ["tgt_eps", "Tgt EPS"],
                      ["irr", "5Y IRR"],
                    ].map(([k, label]) => (
                      <th
                        key={k}
                        onClick={() => toggleSort(k)}
                        className={`px-4 py-3 cursor-pointer group ${k !== "ticker" ? "text-right" : ""
                          } ${["tgt_pe", "tgt_eps", "irr"].includes(k) ? "bg-violet-50/30 dark:bg-violet-900/10" : ""}`}
                      >
                        <span className="inline-flex items-center">
                          {label}
                          <SortIcon k={k} />
                        </span>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                  {sorted(equities).map((item) => {
                    const irr = calcIRR(item);
                    return (
                      <tr
                        key={item.id}
                        className="hover:bg-slate-50 dark:hover:bg-slate-800/50 transition-colors cursor-pointer"
                        onClick={() =>
                          item.stock_details &&
                          router.push(`/stock/${item.stock_details.ticker}`)
                        }
                      >
                        <td className="px-4 py-3 font-semibold text-slate-900 dark:text-white">
                          <div>{item.ticker || item.isin}</div>
                          <div className="text-xs text-slate-500 font-normal truncate max-w-[140px]">
                            {item.stock_details?.company_name}
                          </div>
                        </td>
                        <td className="px-4 py-3 text-right text-slate-600 dark:text-slate-400 font-medium">
                          {item.quantity.toLocaleString(undefined, { maximumFractionDigits: 0 })}
                        </td>
                        <td className="px-4 py-3 text-right font-medium text-slate-900 dark:text-white">
                          ${item.price?.toFixed(2) || "—"}
                        </td>
                        <td className="px-4 py-3 text-right font-bold text-slate-900 dark:text-white">
                          ${item.current_value.toLocaleString(undefined, { maximumFractionDigits: 0 })}
                        </td>
                        <td
                          className={`px-4 py-3 text-right font-medium ${(item.chg_pct_1d || 0) >= 0 ? "text-emerald-600" : "text-rose-600"
                            }`}
                        >
                          {(item.chg_pct_1d || 0) > 0 ? "+" : ""}
                          {(item.chg_pct_1d || 0).toFixed(2)}%
                        </td>
                        <td
                          className={`px-4 py-3 text-right font-medium ${(item.pnl_1d || 0) >= 0 ? "text-emerald-600" : "text-rose-600"
                            }`}
                        >
                          {(item.pnl_1d || 0) > 0 ? "+" : ""}
                          {Math.round(item.pnl_1d || 0).toLocaleString()}
                        </td>
                        <td
                          className={`px-4 py-3 text-right font-medium ${item.chg_pct_ytd == null
                            ? "text-slate-400"
                            : item.chg_pct_ytd >= 0
                              ? "text-emerald-600"
                              : "text-rose-600"
                            }`}
                        >
                          {item.chg_pct_ytd == null
                            ? "—"
                            : `${item.chg_pct_ytd > 0 ? "+" : ""}${item.chg_pct_ytd.toFixed(2)}%`}
                        </td>
                        <td
                          className={`px-4 py-3 text-right font-bold ${item.unrealized_pl_pct >= 0 ? "text-emerald-600" : "text-rose-600"
                            }`}
                        >
                          {item.average_cost > 0
                            ? `${item.unrealized_pl_pct > 0 ? "+" : ""}${item.unrealized_pl_pct.toFixed(1)}%`
                            : "—"}
                        </td>
                        <td className="px-4 py-3 text-right text-slate-900 dark:text-white font-medium">
                          {item.pe_next_12_months ? `${item.pe_next_12_months.toFixed(1)}x` : "—"}
                        </td>
                        <td className={`px-4 py-3 text-right font-medium ${(item.eps_lt_growth || 0) >= 15 ? "text-emerald-600" : "text-slate-700 dark:text-slate-300"
                          }`}>
                          {item.eps_lt_growth ? `${item.eps_lt_growth.toFixed(1)}%` : "—"}
                        </td>
                        <td className="px-4 py-3 text-right text-violet-700 dark:text-violet-400 bg-violet-50/10">
                          {item.stock_details?.consensus_target_pe
                            ? `${item.stock_details.consensus_target_pe.toFixed(1)}x`
                            : "—"}
                        </td>
                        <td className="px-4 py-3 text-right text-violet-700 dark:text-violet-400 bg-violet-50/10">
                          {item.stock_details?.consensus_target_eps
                            ? `$${item.stock_details.consensus_target_eps.toFixed(2)}`
                            : "—"}
                        </td>
                        <td
                          className={`px-4 py-3 text-right font-bold bg-violet-50/10 ${irr >= 15
                            ? "text-emerald-600"
                            : "text-slate-900 dark:text-white"
                            }`}
                        >
                          {irr > 0 ? `${irr.toFixed(1)}%` : "—"}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>

          {/* Equities — Mobile Cards */}
          <div className="md:hidden space-y-3">
            {sorted(equities).map((item) => {
              const irr = calcIRR(item);
              return (
                <div
                  key={item.id}
                  className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-[#111827] shadow-sm p-4 active:bg-slate-50 dark:active:bg-slate-800/50 transition-colors"
                  onClick={() =>
                    item.stock_details &&
                    router.push(`/stock/${item.stock_details.ticker}`)
                  }
                >
                  {/* Row 1: Ticker + Value */}
                  <div className="flex items-start justify-between mb-3">
                    <div>
                      <p className="text-sm font-bold text-slate-900 dark:text-white">
                        {item.ticker || item.isin}
                      </p>
                      <p className="text-xs text-slate-400 truncate max-w-[160px]">
                        {item.stock_details?.company_name}
                      </p>
                    </div>
                    <p className="text-sm font-bold text-slate-900 dark:text-white tabular-nums">
                      ${item.current_value.toLocaleString(undefined, { maximumFractionDigits: 0 })}
                    </p>
                  </div>

                  {/* Row 2: Key metrics */}
                  <div className="grid grid-cols-4 gap-2">
                    <div>
                      <p className="text-[10px] uppercase tracking-wider text-slate-400 mb-0.5">1D Chg</p>
                      <p className={`text-xs font-bold tabular-nums ${(item.chg_pct_1d || 0) >= 0 ? "text-emerald-600" : "text-rose-600"}`}>
                        {(item.chg_pct_1d || 0) > 0 ? "+" : ""}{(item.chg_pct_1d || 0).toFixed(2)}%
                      </p>
                    </div>
                    <div>
                      <p className="text-[10px] uppercase tracking-wider text-slate-400 mb-0.5">1D PnL</p>
                      <p className={`text-xs font-bold tabular-nums ${(item.pnl_1d || 0) >= 0 ? "text-emerald-600" : "text-rose-600"}`}>
                        {(item.pnl_1d || 0) > 0 ? "+" : ""}{Math.round(item.pnl_1d || 0).toLocaleString()}
                      </p>
                    </div>
                    <div>
                      <p className="text-[10px] uppercase tracking-wider text-slate-400 mb-0.5">YTD</p>
                      <p className={`text-xs font-bold tabular-nums ${item.chg_pct_ytd == null ? "text-slate-400" : item.chg_pct_ytd >= 0 ? "text-emerald-600" : "text-rose-600"}`}>
                        {item.chg_pct_ytd == null ? "—" : `${item.chg_pct_ytd > 0 ? "+" : ""}${item.chg_pct_ytd.toFixed(1)}%`}
                      </p>
                    </div>
                    <div>
                      <p className="text-[10px] uppercase tracking-wider text-slate-400 mb-0.5">Total PnL</p>
                      <p className={`text-xs font-bold tabular-nums ${item.unrealized_pl_pct >= 0 ? "text-emerald-600" : "text-rose-600"}`}>
                        {item.average_cost > 0
                          ? `${item.unrealized_pl_pct > 0 ? "+" : ""}${item.unrealized_pl_pct.toFixed(1)}%`
                          : "—"}
                      </p>
                    </div>
                  </div>

                  {/* Row 3: Valuation */}
                  <div className="grid grid-cols-3 gap-3 mt-2 pt-2 border-t border-slate-100 dark:border-slate-800">
                    <div>
                      <p className="text-[10px] uppercase tracking-wider text-slate-400 mb-0.5">NTM P/E</p>
                      <p className="text-xs font-medium text-slate-700 dark:text-slate-300 tabular-nums">
                        {item.pe_next_12_months ? `${item.pe_next_12_months.toFixed(1)}x` : "—"}
                      </p>
                    </div>
                    <div>
                      <p className="text-[10px] uppercase tracking-wider text-slate-400 mb-0.5">EPS Gr</p>
                      <p className={`text-xs font-medium tabular-nums ${(item.eps_lt_growth || 0) >= 15 ? "text-emerald-600" : "text-slate-700 dark:text-slate-300"}`}>
                        {item.eps_lt_growth ? `${item.eps_lt_growth.toFixed(1)}%` : "—"}
                      </p>
                    </div>
                    <div>
                      <p className="text-[10px] uppercase tracking-wider text-violet-400 mb-0.5">5Y IRR</p>
                      <p className={`text-xs font-bold tabular-nums ${irr >= 15 ? "text-emerald-600" : "text-violet-700 dark:text-violet-400"}`}>
                        {irr > 0 ? `${irr.toFixed(1)}%` : "—"}
                      </p>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>

          {/* Sector Exposure vs S&P 500 */}
          <div className="rounded-xl border border-slate-200 dark:border-slate-800 p-4 sm:p-6 bg-white dark:bg-[#111827] shadow-sm">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-6">
              <h2 className="text-sm sm:text-base font-bold text-slate-900 dark:text-white">
                Sector Exposure vs. S&P 500
              </h2>
              <div className="flex items-center gap-1 bg-slate-100 dark:bg-slate-800 p-1 rounded-lg">
                {(["diff", "pies", "table"] as const).map((t) => (
                  <button
                    key={t}
                    onClick={() => setExposureTab(t)}
                    className={`flex-1 sm:flex-none px-3 py-1.5 text-xs font-semibold rounded-md transition-all ${exposureTab === t
                      ? "bg-white dark:bg-[#111827] text-slate-900 dark:text-white shadow-sm"
                      : "text-slate-500 hover:text-slate-700 dark:hover:text-slate-300"
                      }`}
                  >
                    {t === "diff" ? "Difference" : t === "pies" ? "Pie Charts" : "Data Table"}
                  </button>
                ))}
              </div>
            </div>

            {exposureTab === "diff" && (
              <>
                <div className="flex items-center justify-end mb-4">
                  <div className="flex items-center gap-4 text-[11px] font-bold text-slate-400">
                    <span>← Underweight</span>
                    <span>Overweight →</span>
                  </div>
                </div>
                <div className="space-y-2">
                  {sectorData.map((d) => {
                    const barW = (Math.abs(d.diff) / maxDiff) * 50;
                    const over = d.diff >= 0;
                    return (
                      <div key={d.sector} className="flex items-center gap-2">
                        <span className="text-[10px] sm:text-xs font-semibold text-slate-500 w-24 sm:w-40 text-right truncate shrink-0">
                          {d.sector}
                        </span>
                        <div className="flex-1 flex items-center h-6 relative bg-slate-50 dark:bg-slate-800/20 rounded-sm">
                          <div className="absolute left-1/2 top-0 bottom-0 w-px bg-slate-200 dark:bg-slate-700 z-10" />
                          {!over && (
                            <div
                              className="absolute right-1/2 h-5 rounded-l-sm bg-rose-500 transition-all"
                              style={{ width: `${barW}%` }}
                            />
                          )}
                          {over && (
                            <div
                              className="absolute left-1/2 h-5 rounded-r-sm bg-emerald-500 transition-all"
                              style={{ width: `${barW}%` }}
                            />
                          )}
                        </div>
                        <span
                          className={`text-xs font-bold w-16 text-right shrink-0 ${d.diff > 0.5
                            ? "text-emerald-600 dark:text-emerald-400"
                            : d.diff < -0.5
                              ? "text-rose-600 dark:text-rose-400"
                              : "text-slate-500"
                            }`}
                        >
                          {d.diff > 0 ? "+" : ""}
                          {d.diff.toFixed(1)}%
                        </span>
                      </div>
                    );
                  })}
                </div>
              </>
            )}

            {exposureTab === "pies" && (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-8 items-center">
                <div className="flex flex-col items-center">
                  <h3 className="text-sm font-bold text-slate-700 dark:text-slate-300 mb-2">Your Portfolio</h3>
                  <div className="w-full h-[300px]">
                    <ResponsiveContainer width="100%" height="100%">
                      <PieChart>
                        <Pie
                          data={sectorData.filter(d => d.pw > 0).map(d => ({ name: d.sector, value: d.pw }))}
                          cx="50%" cy="50%" innerRadius={60} outerRadius={100} dataKey="value" stroke="none"
                        >
                          {sectorData.filter(d => d.pw > 0).map((entry, index) => (
                            <Cell key={`cell-${index}`} fill={PIE_COLORS[index % PIE_COLORS.length]} />
                          ))}
                        </Pie>
                        <RechartsTooltip formatter={(val) => `${Number(val).toFixed(1)}%`} />
                        <Legend wrapperStyle={{ fontSize: '11px', paddingTop: '10px' }} />
                      </PieChart>
                    </ResponsiveContainer>
                  </div>
                </div>
                <div className="flex flex-col items-center">
                  <h3 className="text-sm font-bold text-slate-700 dark:text-slate-300 mb-2">S&P 500</h3>
                  <div className="w-full h-[300px]">
                    <ResponsiveContainer width="100%" height="100%">
                      <PieChart>
                        <Pie
                          data={sectorData.filter(d => d.bw > 0).map(d => ({ name: d.sector, value: d.bw }))}
                          cx="50%" cy="50%" innerRadius={60} outerRadius={100} dataKey="value" stroke="none"
                        >
                          {sectorData.filter(d => d.bw > 0).map((entry, index) => (
                            <Cell key={`cell-${index}`} fill={PIE_COLORS[index % PIE_COLORS.length]} />
                          ))}
                        </Pie>
                        <RechartsTooltip formatter={(val) => `${Number(val).toFixed(1)}%`} />
                        <Legend wrapperStyle={{ fontSize: '11px', paddingTop: '10px' }} />
                      </PieChart>
                    </ResponsiveContainer>
                  </div>
                </div>
              </div>
            )}

            {exposureTab === "table" && (() => {
              const expandable = sectorData.filter((d) => d.groups.length > 1);
              const allOpen = expandable.length > 0 && expandable.every((d) => openSectors.has(d.sector));
              const toggleSector = (s: string) =>
                setOpenSectors((prev) => {
                  const next = new Set(prev);
                  if (next.has(s)) next.delete(s);
                  else next.add(s);
                  return next;
                });
              const activeCls = (v: number) => (v > 0 ? "text-emerald-600" : v < 0 ? "text-rose-600" : "text-slate-500");
              return (
                <>
                  <div className="flex items-center justify-between mb-3 gap-3">
                    <p className="text-[11px] text-slate-400">
                      Click a sector to see its GICS industry groups (Level 2).
                    </p>
                    <button
                      onClick={() => setOpenSectors(allOpen ? new Set() : new Set(expandable.map((d) => d.sector)))}
                      className="text-[11px] font-semibold text-blue-600 dark:text-blue-400 hover:underline shrink-0"
                    >
                      {allOpen ? "Collapse all" : "Expand all"}
                    </button>
                  </div>
                  <div className="rounded-lg border border-slate-200 dark:border-slate-800 overflow-x-auto">
                    <table className="w-full text-sm text-left">
                      <thead className="bg-slate-50 dark:bg-slate-800 border-b border-slate-200 dark:border-slate-700">
                        <tr className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                          <th className="px-4 py-3">Sector</th>
                          <th className="px-4 py-3 text-right">Portfolio weight</th>
                          <th className="px-4 py-3 text-right">S&P 500 weight</th>
                          <th className="px-4 py-3 text-right">Active weight</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                        {sectorData.map((d) => {
                          const canOpen = d.groups.length > 1;
                          const open = canOpen && openSectors.has(d.sector);
                          return (
                            <Fragment key={d.sector}>
                              <tr
                                onClick={canOpen ? () => toggleSector(d.sector) : undefined}
                                aria-expanded={canOpen ? open : undefined}
                                className={`transition-colors hover:bg-slate-50 dark:hover:bg-slate-800/50 ${canOpen ? "cursor-pointer select-none" : ""}`}
                              >
                                <td className="px-4 py-3 font-medium text-slate-900 dark:text-white">
                                  <span className="inline-flex items-center gap-1.5">
                                    {canOpen ? (
                                      <ChevronRight
                                        className={`w-3.5 h-3.5 text-slate-400 transition-transform ${open ? "rotate-90" : ""}`}
                                      />
                                    ) : (
                                      <span className="w-3.5" />
                                    )}
                                    {d.sector}
                                  </span>
                                </td>
                                <td className="px-4 py-3 text-right text-slate-600 dark:text-slate-300">{d.pw.toFixed(2)}%</td>
                                <td className="px-4 py-3 text-right text-slate-600 dark:text-slate-300">{d.bw.toFixed(2)}%</td>
                                <td className={`px-4 py-3 text-right font-bold ${activeCls(d.diff)}`}>
                                  {d.diff > 0 ? "+" : ""}{d.diff.toFixed(2)}%
                                </td>
                              </tr>
                              {open &&
                                d.groups.map((g) => (
                                  <tr key={`${d.sector}|${g.group}`} className="bg-slate-50/60 dark:bg-slate-800/20">
                                    <td className="pl-11 pr-4 py-2 text-xs text-slate-600 dark:text-slate-400">{g.group}</td>
                                    <td className="px-4 py-2 text-right text-xs text-slate-500 dark:text-slate-400">{g.pw.toFixed(2)}%</td>
                                    <td className="px-4 py-2 text-right text-xs text-slate-500 dark:text-slate-400">{g.bw.toFixed(2)}%</td>
                                    <td className={`px-4 py-2 text-right text-xs font-semibold ${activeCls(g.diff)}`}>
                                      {g.diff > 0 ? "+" : ""}{g.diff.toFixed(2)}%
                                    </td>
                                  </tr>
                                ))}
                            </Fragment>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                  <p className="mt-2 text-[10px] text-slate-400">
                    S&P 500 weights from SPY holdings as of 25-Nov-2026. Stocks are grouped by their industry;
                    ETFs other than S&P 500 trackers are split within each sector in the S&P 500&apos;s proportions.
                  </p>
                </>
              );
            })()}
          </div>
        </div>
      )}

      {/* ─── FIXED INCOME TAB ─────────────────────────────────── */}
      {activeTab === "fi" && (() => {
        const wAvgYtw = fiValue > 0
          ? fixedIncome.reduce((s, h) => s + (h.yield_to_worst || 0) * h.current_value, 0) / fiValue * 100
          : 0;
        // Net of each ETF's TER. An ETF with no TER on file keeps its gross yield here,
        // and the card says how many of them there are.
        const wAvgYtwNet = fiValue > 0
          ? fixedIncome.reduce((s, h) => s + (h.yield_net ?? h.yield_to_worst ?? 0) * h.current_value, 0) / fiValue * 100
          : 0;
        const etfFeesYear = fixedIncome.reduce((s, h) => s + (h.expense_ratio || 0) / 100 * h.current_value, 0);
        const missingTer = fixedIncome.filter((h) => h.yield_to_worst && h.yield_net == null).length;
        const wAvgDur = fiValue > 0
          ? fixedIncome.reduce((s, h) => s + (h.duration || 0) * h.current_value, 0) / fiValue
          : 0;
        const fiDailyPL = fixedIncome.reduce((s, h) => s + (h.pnl_1d || 0), 0);
        return (
          <div className="space-y-5 sm:space-y-6">
            {/* FI Key Stats */}
            <div className="rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-[#111827] shadow-sm p-4 sm:p-6">
              <div className="grid grid-cols-2 sm:grid-cols-3 lg:flex lg:items-center gap-4 lg:gap-x-10 lg:gap-y-4">
                <div>
                  <p className="text-[11px] font-semibold uppercase tracking-widest text-slate-400 mb-1">FI Market Value</p>
                  <p className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900 dark:text-white">${fmt(fiValue)}</p>
                </div>
                <div>
                  <p className="text-[11px] font-semibold uppercase tracking-widest text-slate-400 mb-1">1D P&L</p>
                  <span className={`inline-flex items-center gap-1 px-2 sm:px-2.5 py-1 rounded-full text-xs sm:text-sm font-bold ${fiDailyPL >= 0
                    ? "bg-emerald-50 text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-400"
                    : "bg-rose-50 text-rose-700 dark:bg-rose-500/10 dark:text-rose-400"}`}>
                    {fiDailyPL >= 0 ? "+" : ""}${fmt(fiDailyPL)}
                  </span>
                </div>
                <div className="hidden lg:block h-10 w-px bg-slate-200 dark:bg-slate-700" />
                <div>
                  <p className="text-[11px] font-semibold uppercase tracking-widest text-slate-400 mb-1">Wtd Avg YTW</p>
                  <p className="text-lg sm:text-xl font-bold text-amber-600 dark:text-amber-400">{wAvgYtw.toFixed(2)}%</p>
                </div>
                <div title="Yield menos o TER de cada ETF (custo do ETF, já embutido no preço). Bonds não têm TER.">
                  <p className="text-[11px] font-semibold uppercase tracking-widest text-slate-400 mb-1">YTW líquido de TER</p>
                  <p className="text-lg sm:text-xl font-bold text-amber-600 dark:text-amber-400">{wAvgYtwNet.toFixed(2)}%</p>
                  <p className="text-[11px] text-slate-400 mt-0.5">
                    TER ≈ ${fmt(etfFeesYear)}/ano{missingTer > 0 ? ` · ${missingTer} ETF sem TER` : ""}
                  </p>
                </div>
                <div>
                  <p className="text-[11px] font-semibold uppercase tracking-widest text-slate-400 mb-1">Wtd Avg Duration</p>
                  <p className="text-lg sm:text-xl font-bold text-amber-600 dark:text-amber-400">{wAvgDur.toFixed(2)}y</p>
                </div>
                <div>
                  <p className="text-[11px] font-semibold uppercase tracking-widest text-slate-400 mb-1">Positions</p>
                  <p className="text-lg sm:text-xl font-bold text-slate-900 dark:text-white">{fixedIncome.length}</p>
                </div>
              </div>
            </div>

            {/* Yield × Duration Scatter */}
            <div className="rounded-xl border border-slate-200 dark:border-slate-800 p-4 sm:p-6 bg-white dark:bg-[#111827] shadow-sm">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 mb-2">
                <h2 className="text-sm sm:text-base font-bold text-slate-900 dark:text-white">
                  Yield to Worst × Duration
                </h2>
                {/* Legend */}
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] sm:text-xs font-medium text-slate-500">
                  {[
                    ["Corporate", "#14b8a6"],
                    ["Index / ETF", "#8b5cf6"],
                    ["EM Sovereign", "#f97316"],
                    ["Treasury", "#f43f5e"],
                    ["Other", "#64748b"],
                  ].map(([l, c]) => (
                    <span key={l} className="flex items-center gap-1.5">
                      <span className="w-2.5 h-2.5 rounded-full" style={{ background: c }} />
                      {l}
                    </span>
                  ))}
                </div>
              </div>
              <p className="text-xs text-slate-400 mb-4">
                Bubble size = market value. Hover for details.
              </p>

              {fiWithData.length === 0 ? (
                <p className="text-center text-slate-400 py-10">No FI positions with yield & duration data.</p>
              ) : (
                <div className="relative">
                  <svg
                    viewBox="0 0 600 350"
                    className="w-full"
                    style={{ maxHeight: 400 }}
                  >
                    {/* Grid lines */}
                    {[0, 0.25, 0.5, 0.75, 1].map((f) => (
                      <g key={`g-${f}`}>
                        {/* Horizontal */}
                        <line
                          x1={60}
                          y1={20 + f * 280}
                          x2={580}
                          y2={20 + f * 280}
                          stroke="currentColor"
                          className="text-slate-200 dark:text-slate-700"
                          strokeWidth={0.5}
                        />
                        {/* Y label */}
                        <text
                          x={55}
                          y={20 + f * 280 + 4}
                          textAnchor="end"
                          className="fill-slate-400 text-[10px]"
                        >
                          {(maxYtw * (1 - f)).toFixed(1)}%
                        </text>
                        {/* Vertical */}
                        <line
                          x1={60 + f * 520}
                          y1={20}
                          x2={60 + f * 520}
                          y2={300}
                          stroke="currentColor"
                          className="text-slate-200 dark:text-slate-700"
                          strokeWidth={0.5}
                        />
                        {/* X label */}
                        <text
                          x={60 + f * 520}
                          y={318}
                          textAnchor="middle"
                          className="fill-slate-400 text-[10px]"
                        >
                          {(maxDur * f).toFixed(1)}y
                        </text>
                      </g>
                    ))}

                    {/* Axis labels */}
                    <text x={320} y={340} textAnchor="middle" className="fill-slate-500 text-[11px] font-semibold">
                      Duration (years)
                    </text>
                    <text
                      x={12}
                      y={160}
                      textAnchor="middle"
                      className="fill-slate-500 text-[11px] font-semibold"
                      transform="rotate(-90, 12, 160)"
                    >
                      YTW (%)
                    </text>

                    {/* Data dots */}
                    {fiWithData.map((h) => {
                      const cx = 60 + ((h.duration || 0) / maxDur) * 520;
                      const cy = 300 - (((h.yield_to_worst || 0) * 100) / maxYtw) * 280;
                      const r = Math.max(6, Math.min(30, Math.sqrt(h.current_value / maxVal) * 30));
                      const color = fiColor(h);
                      return (
                        <circle
                          key={h.id}
                          cx={cx}
                          cy={cy}
                          r={r}
                          fill={color}
                          fillOpacity={hoveredDot?.id === h.id ? 0.9 : 0.55}
                          stroke={color}
                          strokeWidth={hoveredDot?.id === h.id ? 2 : 1}
                          className="transition-all duration-150 cursor-pointer"
                          onMouseEnter={() => setHoveredDot(h)}
                          onMouseLeave={() => setHoveredDot(null)}
                        />
                      );
                    })}
                  </svg>

                  {/* Tooltip */}
                  {hoveredDot && (
                    <div className="absolute top-4 right-4 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-lg shadow-lg px-4 py-3 text-sm pointer-events-none z-20">
                      <p className="font-bold text-slate-900 dark:text-white mb-1">
                        {hoveredDot.ticker || hoveredDot.isin || "Unknown"}
                      </p>
                      <p className="text-slate-500 text-xs mb-2">{hoveredDot.specific_type}</p>
                      <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
                        <span className="text-slate-400">YTW</span>
                        <span className="font-semibold text-slate-900 dark:text-white">
                          {((hoveredDot.yield_to_worst || 0) * 100).toFixed(2)}%
                        </span>
                        <span className="text-slate-400">YTW líq.</span>
                        <span className="font-semibold text-slate-900 dark:text-white">
                          {hoveredDot.yield_net != null ? `${(hoveredDot.yield_net * 100).toFixed(2)}%` : "—"}
                        </span>
                        <span className="text-slate-400">Duration</span>
                        <span className="font-semibold text-slate-900 dark:text-white">
                          {hoveredDot.duration?.toFixed(2)}y
                        </span>
                        <span className="text-slate-400">Mkt Value</span>
                        <span className="font-semibold text-slate-900 dark:text-white">
                          ${fmt(hoveredDot.current_value)}
                        </span>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>

            {/* FI Summary — Desktop Table */}
            <div className="hidden md:block rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-[#111827] shadow-sm overflow-hidden">
              <div className="overflow-x-auto">
                <table className="w-full text-sm text-left">
                  <thead>
                    <tr className="bg-slate-50 dark:bg-slate-800 border-b border-slate-200 dark:border-slate-700 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                      {[
                        ["ticker", "Identifier"],
                        ["qty", "Qty / Face"],
                        ["price", "Price"],
                        ["current_value", "Mkt Value"],
                        ["chg_1d", "1D %"],
                        ["pnl_1d", "1D PnL"],
                        ["ytd", "YTD %"],
                        ["total_pnl", "Total PnL %"],
                        ["rating", "Rating"],
                        ["ytw", "YTW"],
                        ["ter", "TER"],
                        ["ytw_net", "YTW líq."],
                        ["duration", "Duration"],
                      ].map(([k, label]) => (
                        <th
                          key={k}
                          onClick={() => toggleSort(k)}
                          className={`px-4 py-3 cursor-pointer group ${k !== "ticker" ? "text-right" : ""} ${["ytw", "ter", "ytw_net", "duration", "rating"].includes(k) ? "bg-amber-50/30 dark:bg-amber-900/10" : ""
                            }`}
                        >
                          <span className="inline-flex items-center">
                            {label}
                            <SortIcon k={k} />
                          </span>
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                    {sorted(fixedIncome).map((item) => (
                      <tr key={item.id} className="hover:bg-slate-50 dark:hover:bg-slate-800/50 transition-colors">
                        <td className="px-4 py-3 font-semibold text-slate-900 dark:text-white max-w-[220px] truncate">
                          {item.ticker ? item.ticker.replace("Corp", "").replace("@", " ") : item.isin}
                          <div className="text-xs text-slate-500 font-normal">{item.specific_type}</div>
                        </td>
                        {/* Bonds come as face value and price in % of par, so no currency sign. */}
                        <td className="px-4 py-3 text-right text-slate-600 dark:text-slate-400 font-medium tabular-nums">
                          {item.quantity.toLocaleString(undefined, { maximumFractionDigits: 0 })}
                        </td>
                        <td className="px-4 py-3 text-right font-medium text-slate-900 dark:text-white tabular-nums">
                          {item.price ? item.price.toFixed(2) : "—"}
                        </td>
                        <td className="px-4 py-3 text-right font-bold text-slate-900 dark:text-white">
                          ${item.current_value.toLocaleString(undefined, { maximumFractionDigits: 0 })}
                        </td>
                        <td
                          className={`px-4 py-3 text-right font-medium ${(item.chg_pct_1d || 0) >= 0 ? "text-emerald-600" : "text-rose-600"
                            }`}
                        >
                          {(item.chg_pct_1d || 0) > 0 ? "+" : ""}
                          {(item.chg_pct_1d || 0).toFixed(2)}%
                        </td>
                        <td
                          className={`px-4 py-3 text-right font-medium ${(item.pnl_1d || 0) >= 0 ? "text-emerald-600" : "text-rose-600"
                            }`}
                        >
                          {(item.pnl_1d || 0) > 0 ? "+" : ""}
                          {Math.round(item.pnl_1d || 0).toLocaleString()}
                        </td>
                        <td
                          className={`px-4 py-3 text-right font-medium ${item.chg_pct_ytd == null
                            ? "text-slate-400"
                            : item.chg_pct_ytd >= 0
                              ? "text-emerald-600"
                              : "text-rose-600"
                            }`}
                        >
                          {item.chg_pct_ytd == null
                            ? "—"
                            : `${item.chg_pct_ytd > 0 ? "+" : ""}${item.chg_pct_ytd.toFixed(2)}%`}
                        </td>
                        <td
                          className={`px-4 py-3 text-right font-bold ${item.unrealized_pl_pct >= 0 ? "text-emerald-600" : "text-rose-600"
                            }`}
                        >
                          {item.average_cost > 0
                            ? `${item.unrealized_pl_pct > 0 ? "+" : ""}${item.unrealized_pl_pct.toFixed(1)}%`
                            : "—"}
                        </td>
                        <td className="px-4 py-3 text-right font-bold text-amber-700 dark:text-amber-400 bg-amber-50/10">
                          {item.rating || "—"}
                        </td>
                        <td className="px-4 py-3 text-right font-bold text-amber-700 dark:text-amber-400 bg-amber-50/10">
                          {item.yield_to_worst ? `${(item.yield_to_worst * 100).toFixed(2)}%` : "—"}
                        </td>
                        <td className="px-4 py-3 text-right font-medium text-slate-500 dark:text-slate-400 bg-amber-50/10 tabular-nums">
                          {item.expense_ratio != null ? `${item.expense_ratio.toFixed(2)}%` : "—"}
                        </td>
                        <td className="px-4 py-3 text-right font-bold text-amber-700 dark:text-amber-400 bg-amber-50/10 tabular-nums">
                          {item.yield_net != null ? `${(item.yield_net * 100).toFixed(2)}%` : "—"}
                        </td>
                        <td className="px-4 py-3 text-right font-medium text-amber-700 dark:text-amber-400 bg-amber-50/10">
                          {item.duration ? `${item.duration.toFixed(2)}y` : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            {/* FI Summary — Mobile Cards */}
            <div className="md:hidden space-y-3">
              {sorted(fixedIncome).map((item) => (
                <div
                  key={item.id}
                  className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-[#111827] shadow-sm p-4"
                >
                  {/* Row 1: Name + Value */}
                  <div className="flex items-start justify-between mb-3">
                    <div className="min-w-0 flex-1 mr-3">
                      <p className="text-sm font-bold text-slate-900 dark:text-white truncate">
                        {item.ticker ? item.ticker.replace("Corp", "").replace("@", " ") : item.isin}
                      </p>
                      <p className="text-xs text-slate-400">{item.specific_type}</p>
                    </div>
                    <div className="text-right shrink-0">
                      <p className="text-sm font-bold text-slate-900 dark:text-white tabular-nums">
                        ${item.current_value.toLocaleString(undefined, { maximumFractionDigits: 0 })}
                      </p>
                      <p className="text-xs text-slate-400 tabular-nums">
                        {item.quantity.toLocaleString(undefined, { maximumFractionDigits: 0 })} @ {item.price ? item.price.toFixed(2) : "—"}
                      </p>
                    </div>
                  </div>

                  {/* Row 2: PnL metrics */}
                  <div className="grid grid-cols-4 gap-2">
                    <div>
                      <p className="text-[10px] uppercase tracking-wider text-slate-400 mb-0.5">1D Chg</p>
                      <p className={`text-xs font-bold tabular-nums ${(item.chg_pct_1d || 0) >= 0 ? "text-emerald-600" : "text-rose-600"}`}>
                        {(item.chg_pct_1d || 0) > 0 ? "+" : ""}{(item.chg_pct_1d || 0).toFixed(2)}%
                      </p>
                    </div>
                    <div>
                      <p className="text-[10px] uppercase tracking-wider text-slate-400 mb-0.5">1D PnL</p>
                      <p className={`text-xs font-bold tabular-nums ${(item.pnl_1d || 0) >= 0 ? "text-emerald-600" : "text-rose-600"}`}>
                        {(item.pnl_1d || 0) > 0 ? "+" : ""}{Math.round(item.pnl_1d || 0).toLocaleString()}
                      </p>
                    </div>
                    <div>
                      <p className="text-[10px] uppercase tracking-wider text-slate-400 mb-0.5">YTD</p>
                      <p className={`text-xs font-bold tabular-nums ${item.chg_pct_ytd == null ? "text-slate-400" : item.chg_pct_ytd >= 0 ? "text-emerald-600" : "text-rose-600"}`}>
                        {item.chg_pct_ytd == null ? "—" : `${item.chg_pct_ytd > 0 ? "+" : ""}${item.chg_pct_ytd.toFixed(1)}%`}
                      </p>
                    </div>
                    <div>
                      <p className="text-[10px] uppercase tracking-wider text-slate-400 mb-0.5">Total PnL</p>
                      <p className={`text-xs font-bold tabular-nums ${item.unrealized_pl_pct >= 0 ? "text-emerald-600" : "text-rose-600"}`}>
                        {item.average_cost > 0
                          ? `${item.unrealized_pl_pct > 0 ? "+" : ""}${item.unrealized_pl_pct.toFixed(1)}%`
                          : "—"}
                      </p>
                    </div>
                  </div>

                  {/* Row 3: FI-specific */}
                  <div className="grid grid-cols-4 gap-3 mt-2 pt-2 border-t border-slate-100 dark:border-slate-800">
                    <div>
                      <p className="text-[10px] uppercase tracking-wider text-amber-500 mb-0.5">Rating</p>
                      <p className="text-xs font-bold text-amber-700 dark:text-amber-400">{item.rating || "—"}</p>
                    </div>
                    <div>
                      <p className="text-[10px] uppercase tracking-wider text-amber-500 mb-0.5">YTW</p>
                      <p className="text-xs font-bold text-amber-700 dark:text-amber-400 tabular-nums">
                        {item.yield_to_worst ? `${(item.yield_to_worst * 100).toFixed(2)}%` : "—"}
                      </p>
                    </div>
                    <div>
                      <p className="text-[10px] uppercase tracking-wider text-amber-500 mb-0.5">YTW líq.</p>
                      <p className="text-xs font-bold text-amber-700 dark:text-amber-400 tabular-nums">
                        {item.yield_net != null ? `${(item.yield_net * 100).toFixed(2)}%` : "—"}
                      </p>
                    </div>
                    <div>
                      <p className="text-[10px] uppercase tracking-wider text-amber-500 mb-0.5">Duration</p>
                      <p className="text-xs font-bold text-amber-700 dark:text-amber-400 tabular-nums">
                        {item.duration ? `${item.duration.toFixed(2)}y` : "—"}
                      </p>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </div>
        );
      })()}
    </div>
  );
}
