// Starting workbooks per ticker. A template is only used the first time — once an
// analyst saves, the workbook lives in ValuationModel.model_data.sheet (DB, not repo).

import type { BridgeDefaults } from "@/components/GrowthBridgeTab";
import { SheetBuilder, STYLES, a1, colLetter, type WorkbookData, type SheetCell } from "./sheetModel";

export interface TemplateContext {
    ticker: string;
    bridge: BridgeDefaults;      // current bridge values (saved or defaults)
    targetYear: number;          // e.g. 2031
}

// ─── Dashboard (link) sheet ─────────────────────────────────────────────────

const INPUT_ROWS: { key: string; desc: string; style: string }[] = [
    { key: "IN_PRICE", desc: "Current price (US$)", style: "linkNum" },
    { key: "IN_FWD_PE", desc: "Forward P/E (yfinance)", style: "linkMult" },
    { key: "IN_FY", desc: "Last reported fiscal year", style: "linkInt" },
    { key: "IN_REV_FY", desc: "Revenue, last FY (US$ B)", style: "linkNum" },
    { key: "IN_OPINC_FY", desc: "Operating income, last FY (US$ B)", style: "linkNum" },
    { key: "IN_PCE", desc: "Nominal PCE, latest YoY (FRED)", style: "linkPct" },
    { key: "IN_GDP", desc: "Real GDP, latest YoY (FRED)", style: "linkPct" },
    { key: "IN_RETAIL", desc: "Retail sales, latest YoY (FRED)", style: "linkPct" },
    { key: "IN_CPI", desc: "CPI, latest YoY (FRED)", style: "linkPct" },
];

const IN_ROW0 = 4; // first input row (0-based)
export const inRef = (key: string) => {
    const i = INPUT_ROWS.findIndex((r) => r.key === key);
    return `${"Dashboard"}!$C$${IN_ROW0 + i + 1}`;
};

// ─── MA: growth-bridge drivers, year by year ────────────────────────────────

export function buildGrowthBridgeWorkbook(ctx: TemplateContext): WorkbookData {
    const { bridge, targetYear, ticker } = ctx;
    const startYear = 2026;
    const years = Array.from({ length: targetYear - startYear + 1 }, (_, i) => startYear + i); // 2026..2031
    const FIRST = 3; // column D = first projected year (2026E)
    const LAST = FIRST + years.length - 1;

    const m = new SheetBuilder();
    const L = (v: string, s = "label"): SheetCell => ({ v, s });
    const U = (v: string): SheetCell => ({ v, s: "unit" });

    m.row(0, [L(`${ticker} — IRR model`, "title")]);
    m.row(1, [L("Blue = input (edit freely) · Black = formula · Green = linked from the dashboard. Projected columns copy the year to their left unless you overwrite them.", "note")]);
    m.row(3, [
        L("US$ B unless noted", "colHeadL"),
        L("", "colHead"),
        { f: `="FY"&${inRef("IN_FY")}&"A"`, s: "colHead" },
        ...years.map((y) => L(`${y}E`, "colHead")),
    ]);

    // Driver rows. `first` = 2026E cell; later years default to "= prior year".
    type Driver = { r: number; label: string; first: SheetCell; later?: number };
    const pct = (x: number) => Math.round(x * 10) / 1000; // 5.5 → 0.055
    const drivers: Driver[] = [
        { r: 6, label: "Nominal market growth", first: { f: `=${inRef("IN_PCE")}`, s: "linkPct" }, later: pct(bridge.marketGrowth) },
        { r: 7, label: "Card penetration", first: { v: pct(bridge.cardPenetration), s: "inPct" } },
        { r: 8, label: "Cross-border / mix", first: { v: pct(bridge.crossBorderMix), s: "inPct" } },
        { r: 10, label: "Net yield expansion", first: { v: pct(bridge.netYield), s: "inPct" } },
        { r: 12, label: "Margin expansion", first: { v: pct(bridge.marginExpansion), s: "inPct" } },
        { r: 14, label: "Net buyback yield", first: { v: pct(bridge.netBuyback), s: "inPct" } },
        { r: 16, label: "Dividend yield", first: { v: pct(bridge.dividendYield), s: "inPct" } },
        { r: 17, label: "Multiple re-rate (P/E change)", first: { v: pct(bridge.multipleRerate), s: "inPct" } },
    ];

    m.row(5, [L("DRIVERS (% per year)", "section"), L("", "section"), L("", "section"), ...years.map(() => L("", "section"))]);
    for (const d of drivers) {
        m.row(d.r, [L(d.label), U("%")]);
        m.set(d.r, FIRST, d.first);
        for (let c = FIRST + 1; c <= LAST; c++) {
            // Market growth: 2026E tracks live PCE, later years use the long-run bridge value.
            if (d.later !== undefined) {
                m.set(d.r, c, c === FIRST + 1 ? { v: d.later, s: "inPct" } : { f: `=${a1(d.r, c - 1)}`, s: "pct" });
            } else {
                m.set(d.r, c, { f: `=${a1(d.r, c - 1)}`, s: "pct" });
            }
        }
    }
    const subtotal = (r: number, label: string, f: (col: string) => string) => {
        m.row(r, [L(label, "totalLabel"), { v: "%", s: "totalLabel" }, L("", "totalLabel")]);
        for (let c = FIRST; c <= LAST; c++) m.set(r, c, { f: f(colLetter(c)), s: "pctBold" });
    };
    subtotal(9, "= Volume growth", (k) => `=SUM(${k}7:${k}9)`);
    subtotal(11, "= Net revenue growth", (k) => `=${k}10+${k}11`);
    subtotal(13, "= Operating income growth", (k) => `=${k}12+${k}13`);
    subtotal(15, "= EPS growth", (k) => `=${k}14+${k}15`);

    // P&L
    m.row(19, [L("P&L", "section"), L("", "section"), L("", "section"), ...years.map(() => L("", "section"))]);
    m.row(20, [L("Net revenue"), U("US$ B"), { f: `=${inRef("IN_REV_FY")}`, s: "linkNum" }]);
    m.row(21, [L("Operating income"), U("US$ B"), { f: `=${inRef("IN_OPINC_FY")}`, s: "linkNum" }]);
    m.row(22, [L("Operating margin"), U("%"), { f: "=IFERROR(C22/C21,0)", s: "pct" }]);
    for (let c = FIRST; c <= LAST; c++) {
        const k = colLetter(c), p = colLetter(c - 1);
        m.set(20, c, { f: `=${p}21*(1+${k}12)`, s: "num" });
        m.set(21, c, { f: `=${p}22*(1+${k}14)`, s: "num" });
        m.set(22, c, { f: `=IFERROR(${k}22/${k}21,0)`, s: "pct" });
    }

    // Per share & valuation
    m.row(24, [L("PER SHARE & VALUATION", "section"), L("", "section"), L("", "section"), ...years.map(() => L("", "section"))]);
    m.row(25, [L("EPS (2026E = price ÷ forward P/E)"), U("US$")]);
    m.row(26, [L("P/E"), U("x")]);
    m.row(27, [L("Share price"), U("US$")]);
    m.row(28, [L("Dividend per share"), U("US$")]);
    m.row(29, [L("Cash flow to shareholder", "labelBold"), U("US$")]);
    const F = colLetter(FIRST);
    m.set(25, FIRST, { f: `=IFERROR(${inRef("IN_PRICE")}/${inRef("IN_FWD_PE")},0)`, s: "num" });
    m.set(26, FIRST, { f: `=${inRef("IN_FWD_PE")}`, s: "linkMult" });
    m.set(27, FIRST, { f: `=${inRef("IN_PRICE")}`, s: "linkNum" });
    m.set(29, FIRST, { f: `=-${F}28`, s: "numBold" });
    for (let c = FIRST + 1; c <= LAST; c++) {
        const k = colLetter(c), p = colLetter(c - 1);
        m.set(25, c, { f: `=${p}26*(1+${k}16)`, s: "num" });
        m.set(26, c, { f: `=${p}27*(1+${k}18)`, s: "mult" });
        m.set(27, c, { f: `=${k}26*${k}27`, s: "num" });
        m.set(28, c, { f: `=${p}28*${k}17`, s: "num" });
        m.set(29, c, { f: c === LAST ? `=${k}29+${k}28` : `=${k}29`, s: "numBold" });
    }

    // Returns
    const Lk = colLetter(LAST);
    const n = years.length - 1;
    m.row(31, [L("RETURNS", "section"), L("", "section"), L("", "section"), ...years.map(() => L("", "section"))]);
    m.row(32, [L("IRR (price + dividends)", "labelBold"), U("%"), null, { f: `=IRR(${F}30:${Lk}30)`, s: "outPct" }]);
    m.row(33, [L(`Target price ${targetYear}E`, "labelBold"), U("US$"), null, { f: `=${Lk}28`, s: "outUsd" }]);
    m.row(34, [L("Upside to target"), U("%"), null, { f: `=${Lk}28/${F}28-1`, s: "pct" }]);
    m.row(35, [L(`EPS CAGR ${years[0]}–${targetYear}`), U("%"), null, { f: `=(${Lk}26/${F}26)^(1/${n})-1`, s: "pct" }]);
    m.row(36, [L("Revenue CAGR"), U("%"), null, { f: `=(${Lk}21/${F}21)^(1/${n})-1`, s: "pct" }]);

    // Dashboard (link) sheet
    const d = new SheetBuilder();
    d.row(0, [L("Dashboard links", "title")]);
    d.row(1, [L("IN_ rows are filled by the site each time the sheet opens. OUT_ rows show up as cards above the sheet — add your own OUT_ row to surface any number. Keys in column A must stay as they are.", "note")]);
    d.row(3, [L("Key", "colHeadL"), L("Inputs from the dashboard", "colHeadL"), L("Value", "colHead")]);
    INPUT_ROWS.forEach((r, i) => d.row(IN_ROW0 + i, [{ v: r.key, s: "key" }, L(r.desc), { v: null, s: r.style }]));
    const OUT0 = IN_ROW0 + INPUT_ROWS.length + 1;
    d.row(OUT0, [L("Key", "colHeadL"), L("Outputs read by the dashboard", "colHeadL"), L("Value", "colHead")]);
    const outs: [string, string, string, string][] = [
        ["OUT_IRR", "IRR (price + dividends)", "=Model!D33", "outPct"],
        ["OUT_TARGET", `Target price ${targetYear}E`, "=Model!D34", "outUsd"],
        ["OUT_UPSIDE", "Upside to target", "=Model!D35", "outPct"],
        ["OUT_EPS_CAGR", "EPS CAGR", "=Model!D36", "outPct"],
        ["OUT_EXIT_PE", `Exit P/E ${targetYear}E`, `=Model!${Lk}27`, "outMult"],
    ];
    outs.forEach(([k, desc, f, s], i) => d.row(OUT0 + 1 + i, [{ v: k, s: "key" }, L(desc), { f, s }]));

    const wide = (first: number, rest: number, count: number) => {
        const cols: Record<number, { w: number }> = { 0: { w: first }, 1: { w: rest } };
        for (let c = 2; c < count; c++) cols[c] = { w: 88 };
        return cols;
    };

    return {
        id: `model-${ticker}`,
        name: `${ticker} model`,
        appVersion: "1.6.3",
        locale: "enUS",
        styles: STYLES,
        sheetOrder: ["model", "links"],
        sheets: {
            model: {
                id: "model",
                name: "Model",
                tabColor: "#7c3aed",
                rowCount: 60,
                columnCount: 14,
                cellData: m.cellData,
                columnData: wide(250, 56, 14),
                freeze: { xSplit: 2, ySplit: 4, startRow: 4, startColumn: 2 },
            },
            links: {
                id: "links",
                name: "Dashboard",
                tabColor: "#15803d",
                rowCount: 40,
                columnCount: 6,
                cellData: d.cellData,
                columnData: { 0: { w: 120 }, 1: { w: 300 }, 2: { w: 110 } },
            },
        },
    };
}
