// Starting workbooks per ticker. A template is only used the first time — once an
// analyst saves, the workbook lives in ValuationModel.model_data.sheet (DB, not repo).
//
// Every template has three sheets:
//   • Model      — the projection, columns C = last actual, D.. = 2026E..targetYear
//   • Scenarios  — Bear / Base / Bull drivers; the model reads the "Active" column
//   • Dashboard  — the link to the site (IN_* written, SCENARIO picked, OUT_* read)

import type { BridgeDefaults } from "@/components/GrowthBridgeTab";
import { SheetBuilder, STYLES, a1, colLetter, type WorkbookData, type SheetCell, type SheetData } from "./sheetModel";

export interface TemplateContext {
    ticker: string;
    targetYear: number;      // e.g. 2031
    bridge?: BridgeDefaults; // current bridge values (MA)
}

const START_YEAR = 2026;
const BASE_COL = 2; // C
const FIRST = 3;    // D = 2026E

const L = (v: string, s = "label"): SheetCell => ({ v, s });
const U = (v: string): SheetCell => ({ v, s: "unit" });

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
const IN_ROW0 = 4;
const SCEN_ROW = IN_ROW0 + INPUT_ROWS.length + 2;
const OUT_HEAD = SCEN_ROW + 2;

export const SCENARIOS = ["Bear", "Base", "Bull"] as const;
export const inRef = (key: string) => `Dashboard!$C$${IN_ROW0 + INPUT_ROWS.findIndex((r) => r.key === key) + 1}`;
const SCEN_REF = `Dashboard!$C$${SCEN_ROW + 1}`;

type OutputRow = { key: string; desc: string; f: string; s: string };

function linkSheet(outputs: OutputRow[]): SheetData {
    const d = new SheetBuilder();
    d.row(0, [L("Dashboard links", "title")]);
    d.row(1, [L("IN_ rows are filled by the site each time the sheet opens. SCENARIO picks Bear / Base / Bull. OUT_ rows show up as cards above the sheet — add your own OUT_ row to surface any number. Keys in column A must stay as they are.", "note")]);
    d.row(3, [L("Key", "colHeadL"), L("Inputs from the dashboard", "colHeadL"), L("Value", "colHead")]);
    INPUT_ROWS.forEach((r, i) => d.row(IN_ROW0 + i, [{ v: r.key, s: "key" }, L(r.desc), { v: null, s: r.style }]));
    d.row(SCEN_ROW - 1, [L("Key", "colHeadL"), L("Scenario", "colHeadL"), L("Value", "colHead")]);
    d.row(SCEN_ROW, [{ v: "SCENARIO", s: "key" }, L("Active scenario — type Bear, Base or Bull"), { v: "Base", s: "inText" }]);
    d.row(OUT_HEAD, [L("Key", "colHeadL"), L("Outputs read by the dashboard", "colHeadL"), L("Value", "colHead")]);
    const all: OutputRow[] = [{ key: "OUT_SCENARIO", desc: "Scenario", f: `=${SCEN_REF}`, s: "labelBold" }, ...outputs];
    all.forEach((o, i) => d.row(OUT_HEAD + 1 + i, [{ v: o.key, s: "key" }, L(o.desc), { f: o.f, s: o.s }]));
    return {
        id: "links",
        name: "Dashboard",
        tabColor: "#15803d",
        rowCount: 40,
        columnCount: 6,
        cellData: d.cellData,
        columnData: { 0: { w: 120 }, 1: { w: 320 }, 2: { w: 110 } },
    };
}

// ─── Scenarios sheet ────────────────────────────────────────────────────────

type Kind = "pct" | "mult" | "num1";
interface ScenarioRow {
    key: string;
    label: string;
    kind: Kind;
    unit?: string;
    bear: number;
    base: number;
    bull: number;
}
const IN_STYLE: Record<Kind, string> = { pct: "inPct", mult: "inMult", num1: "inNum1" };

function scenarioSheet(rows: ScenarioRow[]) {
    const s = new SheetBuilder();
    s.row(0, [L("Scenarios", "title")]);
    s.row(1, [L("Edit Bear / Base / Bull (blue). The Model sheet reads the Active column; switch scenario on the Dashboard sheet (SCENARIO row).", "note")]);
    s.row(2, [
        L("Active scenario", "labelBold"), null, null, null,
        { f: `=${SCEN_REF}`, s: "inText" },
        { f: `=IF(${SCEN_REF}="Bear",1,IF(${SCEN_REF}="Bull",3,2))`, s: "unit" },
    ]);
    s.row(3, [L("Driver", "colHeadL"), L("", "colHead"), L("Bear", "colHead"), L("Base", "colHead"), L("Bull", "colHead"), L("Active", "colHead")]);
    const at: Record<string, number> = {};
    rows.forEach((r, i) => {
        const row = 4 + i;
        at[r.key] = row;
        s.row(row, [
            L(r.label),
            U(r.unit ?? (r.kind === "pct" ? "%" : r.kind === "mult" ? "x" : "")),
            { v: r.bear, s: IN_STYLE[r.kind] },
            { v: r.base, s: IN_STYLE[r.kind] },
            { v: r.bull, s: IN_STYLE[r.kind] },
            { f: `=CHOOSE($F$3,C${row + 1},D${row + 1},E${row + 1})`, s: r.kind },
        ]);
    });
    const sheet: SheetData = {
        id: "scenarios",
        name: "Scenarios",
        tabColor: "#2563eb",
        rowCount: 40,
        columnCount: 8,
        cellData: s.cellData,
        columnData: { 0: { w: 320 }, 1: { w: 56 }, 2: { w: 80 }, 3: { w: 80 }, 4: { w: 80 }, 5: { w: 90 } },
    };
    return { sheet, ref: (key: string) => `Scenarios!$F$${at[key] + 1}` };
}

// ─── Model sheet with named rows ────────────────────────────────────────────

type PlanEntry = string | { sec: string } | null;

class ModelSheet {
    b = new SheetBuilder();
    rows: Record<string, number> = {};
    years: number[];
    LAST: number;

    constructor(targetYear: number) {
        this.years = Array.from({ length: targetYear - START_YEAR + 1 }, (_, i) => START_YEAR + i);
        this.LAST = FIRST + this.years.length - 1;
    }

    /** Lay out rows (names, sections, blanks) starting at `start`; returns the next free row. */
    plan(start: number, entries: PlanEntry[]) {
        let r = start;
        for (const e of entries) {
            if (typeof e === "string") this.rows[e] = r;
            else if (e) this.band(r, e.sec);
            r++;
        }
        return r;
    }

    band(r: number, label: string) {
        this.b.row(r, [L(label, "section"), L("", "section"), L("", "section"), ...this.years.map(() => L("", "section"))]);
    }

    /** Relative A1 ref of a named row in a column, e.g. ref("rev", 4) → "E21". */
    ref = (name: string, col: number) => {
        if (!(name in this.rows)) throw new Error(`unknown row ${name}`);
        return a1(this.rows[name], col);
    };
    /** Absolute ref, e.g. "$D$33". */
    abs = (name: string, col: number) => {
        if (!(name in this.rows)) throw new Error(`unknown row ${name}`);
        return `$${colLetter(col)}$${this.rows[name] + 1}`;
    };

    line(
        name: string,
        label: string,
        unit: string,
        opts: { base?: SheetCell; proj?: (c: number, k: number) => SheetCell | null; labelStyle?: string }
    ) {
        const r = this.rows[name];
        this.b.row(r, [L(label, opts.labelStyle), U(unit)]);
        if (opts.base) this.b.set(r, BASE_COL, opts.base);
        if (opts.proj)
            for (let c = FIRST; c <= this.LAST; c++) {
                const cell = opts.proj(c, c - FIRST + 1);
                if (cell) this.b.set(r, c, cell);
            }
    }

    /** One value in column D (summary blocks). */
    single(name: string, label: string, unit: string, f: string, s: string, labelStyle?: string) {
        this.line(name, label, unit, { proj: (c) => (c === FIRST ? { f, s } : null), labelStyle });
    }

    header(title: string, note: string, baseLabel: SheetCell) {
        this.b.row(0, [L(title, "title")]);
        this.b.row(1, [L(note, "note")]);
        this.b.row(3, [L("US$ B unless noted", "colHeadL"), L("", "colHead"), baseLabel, ...this.years.map((y) => L(`${y}E`, "colHead"))]);
    }

    /** IRR grid: row heads in column C, column heads in D..H. */
    sensitivity(top: number, o: {
        title: string;
        note: string;
        corner: string;
        rowHeads: string[];
        rowStyle: string;
        colHeads: string[];
        colStyle: string;
        cell: (rowRef: string, colRef: string) => string;
    }) {
        this.band(top, o.title);
        this.b.row(top + 1, [L(o.note, "note")]);
        const hr = top + 2;
        this.b.row(hr, [L(o.corner, "colHeadL"), L("", "colHead"), L("", "colHead")]);
        o.colHeads.forEach((f, j) => this.b.set(hr, FIRST + j, { f, s: o.colStyle }));
        o.rowHeads.forEach((f, i) => {
            const r = hr + 1 + i;
            this.b.set(r, BASE_COL, { f, s: o.rowStyle });
            o.colHeads.forEach((_, j) => {
                const center = i === Math.floor(o.rowHeads.length / 2) && j === Math.floor(o.colHeads.length / 2);
                this.b.set(r, FIRST + j, {
                    f: o.cell(`$${colLetter(BASE_COL)}$${r + 1}`, `${colLetter(FIRST + j)}$${hr + 1}`),
                    s: center ? "sensCenter" : "sensCell",
                });
            });
        });
        return hr + 1 + o.rowHeads.length;
    }

    sheet(): SheetData {
        const cols: Record<number, { w: number }> = { 0: { w: 290 }, 1: { w: 56 } };
        for (let c = 2; c < 14; c++) cols[c] = { w: 88 };
        return {
            id: "model",
            name: "Model",
            tabColor: "#7c3aed",
            rowCount: 90,
            columnCount: 14,
            cellData: this.b.cellData,
            columnData: cols,
            freeze: { xSplit: 2, ySplit: 4, startRow: 4, startColumn: 2 },
        };
    }
}

function workbook(ticker: string, model: SheetData, scen: SheetData, links: SheetData): WorkbookData {
    return {
        id: `model-${ticker}`,
        name: `${ticker} model`,
        appVersion: "1.6.3",
        locale: "enUS",
        styles: STYLES,
        sheetOrder: ["model", "scenarios", "links"],
        sheets: { model, scenarios: scen, links },
    };
}

const NOTE = "Blue = input (edit freely) · Black = formula · Green = linked from the dashboard. Drivers come from the Scenarios sheet; projected columns copy the year to their left unless you overwrite them.";
const pctOf = (x: number) => Math.round(x * 10) / 1000; // 5.5 → 0.055

// ─── MA: growth-bridge drivers, year by year ────────────────────────────────

function buildMa(ctx: TemplateContext): WorkbookData {
    const br = ctx.bridge!;
    const S = scenarioSheet([
        { key: "mkt", label: "Nominal market growth (2027E+; 2026E = live PCE)", kind: "pct", bear: pctOf(br.marketGrowth - 1.5), base: pctOf(br.marketGrowth), bull: pctOf(br.marketGrowth + 1) },
        { key: "card", label: "Card penetration", kind: "pct", bear: pctOf(br.cardPenetration - 1), base: pctOf(br.cardPenetration), bull: pctOf(br.cardPenetration + 0.5) },
        { key: "xb", label: "Cross-border / mix", kind: "pct", bear: pctOf(br.crossBorderMix - 1), base: pctOf(br.crossBorderMix), bull: pctOf(br.crossBorderMix + 0.5) },
        { key: "yld", label: "Net yield expansion", kind: "pct", bear: pctOf(br.netYield - 0.5), base: pctOf(br.netYield), bull: pctOf(br.netYield + 0.5) },
        { key: "mgn", label: "Margin expansion", kind: "pct", bear: pctOf(br.marginExpansion - 1), base: pctOf(br.marginExpansion), bull: pctOf(br.marginExpansion + 0.5) },
        { key: "bb", label: "Net buyback yield", kind: "pct", bear: pctOf(br.netBuyback), base: pctOf(br.netBuyback), bull: pctOf(br.netBuyback) },
        { key: "div", label: "Dividend yield", kind: "pct", bear: pctOf(br.dividendYield), base: pctOf(br.dividendYield), bull: pctOf(br.dividendYield) },
        { key: "rer", label: "Multiple re-rate (P/E change per year)", kind: "pct", bear: pctOf(br.multipleRerate - 3), base: pctOf(br.multipleRerate), bull: pctOf(br.multipleRerate + 1) },
    ]);

    const m = new ModelSheet(ctx.targetYear);
    const { ref, abs } = m;
    const F = FIRST, Lc = m.LAST, n = m.years.length - 1;
    m.header(`${ctx.ticker} — IRR model`, NOTE, { f: `="FY"&${inRef("IN_FY")}&"A"`, s: "colHead" });
    const next = m.plan(5, [
        { sec: "DRIVERS (% per year)" }, "mkt", "card", "xb", "vol", "yld", "revg", "mgn", "oig", "bb", "epsg", "div", "rer", null,
        { sec: "P&L" }, "rev", "oi", "opm", null,
        { sec: "PER SHARE & VALUATION" }, "eps", "pe", "price", "dps", "cf", null,
        { sec: "RETURNS" }, "irr", "target", "upside", "epsCagr", "revCagr", "divc", null,
    ]);

    // Drivers: 2026E from the Scenarios sheet (market growth = live PCE), later years copy left.
    const driver = (key: string, label: string) =>
        m.line(key, label, "%", {
            proj: (c) =>
                c === F
                    ? key === "mkt"
                        ? { f: `=${inRef("IN_PCE")}`, s: "linkPct" }
                        : { f: `=${S.ref(key)}`, s: "pct" }
                    : key === "mkt" && c === F + 1
                        ? { f: `=${S.ref(key)}`, s: "pct" }
                        : { f: `=${ref(key, c - 1)}`, s: "pct" },
        });
    const total = (key: string, label: string, f: (c: number) => string) =>
        m.line(key, label, "%", { labelStyle: "totalLabel", proj: (c) => ({ f: f(c), s: "pctBold" }) });

    driver("mkt", "Nominal market growth");
    driver("card", "Card penetration");
    driver("xb", "Cross-border / mix");
    total("vol", "= Volume growth", (c) => `=${ref("mkt", c)}+${ref("card", c)}+${ref("xb", c)}`);
    driver("yld", "Net yield expansion");
    total("revg", "= Net revenue growth", (c) => `=${ref("vol", c)}+${ref("yld", c)}`);
    driver("mgn", "Margin expansion");
    total("oig", "= Operating income growth", (c) => `=${ref("revg", c)}+${ref("mgn", c)}`);
    driver("bb", "Net buyback yield");
    total("epsg", "= EPS growth", (c) => `=${ref("oig", c)}+${ref("bb", c)}`);
    driver("div", "Dividend yield");
    driver("rer", "Multiple re-rate (P/E change)");

    m.line("rev", "Net revenue", "US$ B", {
        base: { f: `=${inRef("IN_REV_FY")}`, s: "linkNum" },
        proj: (c) => ({ f: `=${ref("rev", c - 1)}*(1+${ref("revg", c)})`, s: "num" }),
    });
    m.line("oi", "Operating income", "US$ B", {
        base: { f: `=${inRef("IN_OPINC_FY")}`, s: "linkNum" },
        proj: (c) => ({ f: `=${ref("oi", c - 1)}*(1+${ref("oig", c)})`, s: "num" }),
    });
    m.line("opm", "Operating margin", "%", {
        base: { f: `=IFERROR(${ref("oi", BASE_COL)}/${ref("rev", BASE_COL)},0)`, s: "pct" },
        proj: (c) => ({ f: `=IFERROR(${ref("oi", c)}/${ref("rev", c)},0)`, s: "pct" }),
    });

    m.line("eps", "EPS (2026E = price ÷ forward P/E)", "US$", {
        proj: (c) => c === F
            ? { f: `=IFERROR(${inRef("IN_PRICE")}/${inRef("IN_FWD_PE")},0)`, s: "num" }
            : { f: `=${ref("eps", c - 1)}*(1+${ref("epsg", c)})`, s: "num" },
    });
    m.line("pe", "P/E", "x", {
        proj: (c) => c === F
            ? { f: `=${inRef("IN_FWD_PE")}`, s: "linkMult" }
            : { f: `=${ref("pe", c - 1)}*(1+${ref("rer", c)})`, s: "mult" },
    });
    m.line("price", "Share price", "US$", {
        proj: (c) => c === F ? { f: `=${inRef("IN_PRICE")}`, s: "linkNum" } : { f: `=${ref("eps", c)}*${ref("pe", c)}`, s: "num" },
    });
    m.line("dps", "Dividend per share", "US$", {
        proj: (c) => c === F ? null : { f: `=${ref("price", c - 1)}*${ref("div", c)}`, s: "num" },
    });
    m.line("cf", "Cash flow to shareholder", "US$", {
        labelStyle: "labelBold",
        proj: (c) => ({
            f: c === F ? `=-${ref("price", c)}` : c === Lc ? `=${ref("dps", c)}+${ref("price", c)}` : `=${ref("dps", c)}`,
            s: "numBold",
        }),
    });

    const P0 = abs("price", F);
    m.single("irr", "IRR (price + dividends)", "%", `=IRR(${ref("cf", F)}:${ref("cf", Lc)})`, "outPct", "labelBold");
    m.single("target", `Target price ${ctx.targetYear}E`, "US$", `=${ref("price", Lc)}`, "outUsd", "labelBold");
    m.single("upside", "Upside to target", "%", `=${ref("price", Lc)}/${P0}-1`, "pct");
    m.single("epsCagr", `EPS CAGR ${START_YEAR}–${ctx.targetYear}`, "%", `=(${ref("eps", Lc)}/${ref("eps", F)})^(1/${n})-1`, "pct");
    m.single("revCagr", "Revenue CAGR", "%", `=(${ref("rev", Lc)}/${ref("rev", F)})^(1/${n})-1`, "pct");
    m.single("divc", "Dividend contribution to IRR", "%", `=${abs("irr", F)}-((${abs("target", F)}/${P0})^(1/${n})-1)`, "pct");

    const exitPE = abs("pe", Lc), cagr = abs("epsCagr", F);
    m.sensitivity(next, {
        title: "SENSITIVITY — IRR",
        note: "Rows: exit P/E. Columns: EPS CAGR. Center cell = model IRR; other cells keep the model's dividend contribution.",
        corner: "Exit P/E ↓ · EPS CAGR →",
        rowHeads: [-6, -3, 0, 3, 6].map((d) => `=${exitPE}+(${d})`),
        rowStyle: "sensHeadMult",
        colHeads: [-0.04, -0.02, 0, 0.02, 0.04].map((d) => `=${cagr}+(${d})`),
        colStyle: "sensHead",
        cell: (r, c) => `=((${abs("eps", F)}*(1+${c})^${n}*${r})/${P0})^(1/${n})-1+${abs("divc", F)}`,
    });

    const M = (name: string, col = F) => `=Model!${abs(name, col)}`;
    const links = linkSheet([
        { key: "OUT_IRR", desc: "IRR (price + dividends)", f: M("irr"), s: "outPct" },
        { key: "OUT_TARGET", desc: `Target price ${ctx.targetYear}E`, f: M("target"), s: "outUsd" },
        { key: "OUT_UPSIDE", desc: "Upside to target", f: M("upside"), s: "outPct" },
        { key: "OUT_EPS_CAGR", desc: "EPS CAGR", f: M("epsCagr"), s: "outPct" },
        { key: "OUT_EXIT_PE", desc: `Exit P/E ${ctx.targetYear}E`, f: M("pe", Lc), s: "outMult" },
    ]);
    return workbook(ctx.ticker, m.sheet(), S.sheet, links);
}

// ─── META: SOTP — Family of Apps on EV/EBITDA, Reality Labs on EV/Revenue ───
// FY2025A figures from Meta's Q4/FY2025 earnings release (28-Jan-2026).

function buildMeta(ctx: TemplateContext): WorkbookData {
    const S = scenarioSheet([
        { key: "dapG", label: "Daily active people (DAP) growth", kind: "pct", bear: 0.01, base: 0.025, bull: 0.035 },
        { key: "arppG", label: "Revenue per DAP growth (ads pricing + engagement)", kind: "pct", bear: 0.04, base: 0.07, bull: 0.10 },
        { key: "foaMgn", label: `FoA operating margin, ${ctx.targetYear}E (linear path from 2025A)`, kind: "pct", bear: 0.42, base: 0.47, bull: 0.52 },
        { key: "rlG", label: "Reality Labs revenue growth", kind: "pct", bear: 0.0, base: 0.10, bull: 0.25 },
        { key: "rlLoss", label: `Reality Labs operating loss, ${ctx.targetYear}E (path from 2025A)`, kind: "num1", unit: "US$ B", bear: -25, base: -18, bull: -10 },
        { key: "capex26", label: "Capex 2026E (guide US$ 115–135 B)", kind: "num1", unit: "US$ B", bear: 135, base: 125, bull: 115 },
        { key: "capexInt", label: `Capex / revenue, ${ctx.targetYear}E (path from 2026E)`, kind: "pct", bear: 0.40, base: 0.32, bull: 0.25 },
        { key: "daLife", label: "D&A catch-up (years for D&A to close the gap to capex)", kind: "num1", unit: "years", bear: 6, base: 6, bull: 6 },
        { key: "tax", label: "Cash tax rate on operating income", kind: "pct", bear: 0.17, base: 0.17, bull: 0.17 },
        { key: "shareRed", label: "Net share count reduction per year", kind: "pct", bear: 0.005, base: 0.01, bull: 0.015 },
        { key: "dpsG", label: "Dividend per share growth", kind: "pct", bear: 0.05, base: 0.07, bull: 0.10 },
        { key: "foaMult", label: `FoA EV/EBITDA, ${ctx.targetYear}E`, kind: "mult", bear: 9, base: 12, bull: 15 },
        { key: "rlMult", label: `Reality Labs EV/Revenue, ${ctx.targetYear}E`, kind: "mult", bear: 0.5, base: 2, bull: 4 },
    ]);

    const m = new ModelSheet(ctx.targetYear);
    const { ref, abs } = m;
    const F = FIRST, Lc = m.LAST, C = BASE_COL;
    const N = m.years.length;       // ramps from 2025A to targetYear
    const n = m.years.length - 1;   // IRR horizon (2026E → targetYear)
    const p = (name: string, c: number) => ref(name, c - 1);
    m.header(`${ctx.ticker} — SOTP model`, NOTE, L("FY2025A", "colHead"));
    const next = m.plan(5, [
        { sec: "FAMILY OF APPS" }, "dap", "arpp", "foaRev", "foaRevG", "foaMgn", "foaOI", null,
        { sec: "REALITY LABS" }, "rlRev", "rlOI", null,
        { sec: "CONSOLIDATED" }, "rev", "revChk", "oi", "opm", "capex", "capexInt", "da", "ebitda", "nonCash", "fcf", "fcfRep", null,
        { sec: "PER SHARE & CAPITAL RETURN" }, "shares", "eps", "dps", "divs", "buyb", "netCash", "cf", null,
        { sec: `VALUATION — SOTP ${ctx.targetYear}E` }, "vEbitda", "vFoaMult", "vFoaEV", "vRlRev", "vRlMult", "vRlEV", "vNetCash", "vEquity", "vShares", "target", null,
        { sec: "RETURNS" }, "irr", "upside", "foaShare", "exitPE", "fcfYield", "revCagr", "divc", null,
    ]);
    const ramp = (name: string, target: string, style: string) => (_c: number, k: number): SheetCell =>
        ({ f: `=${abs(name, C)}+(${target}-${abs(name, C)})*${k}/${N}`, s: style });

    // Family of Apps
    m.line("dap", "Daily active people (Dec avg)", "B", {
        base: { v: 3.58, s: "inNum" },
        proj: (c) => ({ f: `=${p("dap", c)}*(1+${S.ref("dapG")})`, s: "num" }),
    });
    m.line("arpp", "Revenue per DAP", "US$", {
        base: { f: `=${ref("foaRev", C)}/${ref("dap", C)}`, s: "num" },
        proj: (c) => ({ f: `=${p("arpp", c)}*(1+${S.ref("arppG")})`, s: "num" }),
    });
    m.line("foaRev", "FoA revenue", "US$ B", {
        labelStyle: "labelBold",
        base: { v: 198.759, s: "inNum1" },
        proj: (c) => ({ f: `=${ref("dap", c)}*${ref("arpp", c)}`, s: "num1" }),
    });
    m.line("foaRevG", "  growth", "%", { proj: (c) => ({ f: `=${ref("foaRev", c)}/${p("foaRev", c)}-1`, s: "pct" }) });
    m.line("foaMgn", "FoA operating margin", "%", {
        base: { f: `=${ref("foaOI", C)}/${ref("foaRev", C)}`, s: "pct" },
        proj: ramp("foaMgn", S.ref("foaMgn"), "pct"),
    });
    m.line("foaOI", "FoA operating income", "US$ B", {
        labelStyle: "labelBold",
        base: { v: 102.469, s: "inNum1" },
        proj: (c) => ({ f: `=${ref("foaRev", c)}*${ref("foaMgn", c)}`, s: "num1" }),
    });

    // Reality Labs
    m.line("rlRev", "RL revenue", "US$ B", {
        base: { v: 2.207, s: "inNum1" },
        proj: (c) => ({ f: `=${p("rlRev", c)}*(1+${S.ref("rlG")})`, s: "num1" }),
    });
    m.line("rlOI", "RL operating income (loss)", "US$ B", {
        base: { v: -19.193, s: "inNum1" },
        proj: ramp("rlOI", S.ref("rlLoss"), "num1"),
    });

    // Consolidated
    m.line("rev", "Total revenue", "US$ B", {
        labelStyle: "totalLabel",
        base: { f: `=${ref("foaRev", C)}+${ref("rlRev", C)}`, s: "num1Bold" },
        proj: (c) => ({ f: `=${ref("foaRev", c)}+${ref("rlRev", c)}`, s: "num1Bold" }),
    });
    m.line("revChk", "  reported revenue (dashboard, check)", "US$ B", { base: { f: `=${inRef("IN_REV_FY")}`, s: "linkNum" } });
    m.line("oi", "Operating income", "US$ B", {
        labelStyle: "totalLabel",
        base: { f: `=${ref("foaOI", C)}+${ref("rlOI", C)}`, s: "num1Bold" },
        proj: (c) => ({ f: `=${ref("foaOI", c)}+${ref("rlOI", c)}`, s: "num1Bold" }),
    });
    m.line("opm", "Operating margin", "%", {
        base: { f: `=${ref("oi", C)}/${ref("rev", C)}`, s: "pct" },
        proj: (c) => ({ f: `=${ref("oi", c)}/${ref("rev", c)}`, s: "pct" }),
    });
    m.line("capex", "Capex (incl. finance leases)", "US$ B", {
        base: { v: 72.215, s: "inNum1" },
        proj: (c) => c === F
            ? { f: `=${S.ref("capex26")}`, s: "num1" }
            : { f: `=${ref("rev", c)}*${ref("capexInt", c)}`, s: "num1" },
    });
    m.line("capexInt", "  capex / revenue", "%", {
        base: { f: `=${ref("capex", C)}/${ref("rev", C)}`, s: "pct" },
        proj: (c, k) => c === F
            ? { f: `=${ref("capex", c)}/${ref("rev", c)}`, s: "pct" }
            : { f: `=${abs("capexInt", F)}+(${S.ref("capexInt")}-${abs("capexInt", F)})*${k - 1}/${N - 1}`, s: "pct" },
    });
    m.line("da", "D&A", "US$ B", {
        base: { v: 18.616, s: "inNum1" },
        proj: (c) => ({ f: `=${p("da", c)}+(${p("capex", c)}-${p("da", c)})/${S.ref("daLife")}`, s: "num1" }),
    });
    m.line("ebitda", "FoA EBITDA (all D&A in FoA)", "US$ B", {
        base: { f: `=${ref("foaOI", C)}+${ref("da", C)}`, s: "num1" },
        proj: (c) => ({ f: `=${ref("foaOI", c)}+${ref("da", c)}`, s: "num1" }),
    });
    // SBC, deferred tax and working capital: 2025A is the plug to reported FCF,
    // later years keep the same share of revenue.
    const coreFcf = (c: number) => `${ref("oi", c)}*(1-${S.ref("tax")})+${ref("da", c)}-${ref("capex", c)}`;
    m.line("nonCash", "SBC & other non-cash (2025A = plug to reported FCF)", "US$ B", {
        base: { f: `=${ref("fcfRep", C)}-(${coreFcf(C)})`, s: "num1" },
        proj: (c) => ({ f: `=${ref("rev", c)}*${abs("nonCash", C)}/${abs("rev", C)}`, s: "num1" }),
    });
    m.line("fcf", "Free cash flow", "US$ B", {
        labelStyle: "totalLabel",
        base: { f: `=${coreFcf(C)}+${ref("nonCash", C)}`, s: "num1Bold" },
        proj: (c) => ({ f: `=${coreFcf(c)}+${ref("nonCash", c)}`, s: "num1Bold" }),
    });
    m.line("fcfRep", "  reported FCF (OCF − capex − finance leases)", "US$ B", { base: { v: 43.585, s: "inNum1" } });

    // Per share & capital return
    const P0 = inRef("IN_PRICE");
    m.line("shares", "Diluted shares", "B", {
        base: { v: 2.574, s: "inNum" },
        proj: (c) => ({ f: `=${p("shares", c)}*(1-${S.ref("shareRed")})`, s: "num" }),
    });
    m.line("eps", "EPS (OI after tax; ignores interest income)", "US$", {
        base: { v: 23.49, s: "inNum" },
        proj: (c) => ({ f: `=${ref("oi", c)}*(1-${S.ref("tax")})/${ref("shares", c)}`, s: "num" }),
    });
    m.line("dps", "Dividend per share", "US$", {
        base: { f: `=${ref("divs", C)}/${ref("shares", C)}`, s: "num" },
        proj: (c) => ({ f: `=${p("dps", c)}*(1+${S.ref("dpsG")})`, s: "num" }),
    });
    m.line("divs", "Dividends paid", "US$ B", {
        base: { v: 5.324, s: "inNum1" },
        proj: (c) => ({ f: `=${ref("dps", c)}*${ref("shares", c)}`, s: "num1" }),
    });
    m.line("buyb", "Buybacks (shares retired × today's price)", "US$ B", {
        base: { v: 26.248, s: "inNum1" },
        proj: (c) => ({ f: `=(${p("shares", c)}-${ref("shares", c)})*${P0}`, s: "num1" }),
    });
    m.line("netCash", "Net cash (cash & securities − debt)", "US$ B", {
        base: { f: "=81.592-58.744", s: "inNum1" },
        proj: (c) => ({ f: `=${p("netCash", c)}+${ref("fcf", c)}-${ref("divs", c)}-${ref("buyb", c)}`, s: "num1" }),
    });
    m.line("cf", "Cash flow to shareholder", "US$", {
        labelStyle: "labelBold",
        proj: (c) => ({
            f: c === F ? `=-${P0}` : c === Lc ? `=${ref("dps", c)}+${abs("target", F)}` : `=${ref("dps", c)}`,
            s: "numBold",
        }),
    });

    // Valuation (column D)
    m.single("vEbitda", `FoA EBITDA ${ctx.targetYear}E`, "US$ B", `=${ref("ebitda", Lc)}`, "num1");
    m.single("vFoaMult", "× EV/EBITDA", "x", `=${S.ref("foaMult")}`, "mult");
    m.single("vFoaEV", "= FoA enterprise value", "US$ B", `=${abs("vEbitda", F)}*${abs("vFoaMult", F)}`, "num1", "labelBold");
    m.single("vRlRev", `RL revenue ${ctx.targetYear}E`, "US$ B", `=${ref("rlRev", Lc)}`, "num1");
    m.single("vRlMult", "× EV/Revenue", "x", `=${S.ref("rlMult")}`, "mult");
    m.single("vRlEV", "= RL enterprise value", "US$ B", `=${abs("vRlRev", F)}*${abs("vRlMult", F)}`, "num1", "labelBold");
    m.single("vNetCash", `+ Net cash ${ctx.targetYear}E`, "US$ B", `=${ref("netCash", Lc)}`, "num1");
    m.single("vEquity", "= Equity value", "US$ B", `=${abs("vFoaEV", F)}+${abs("vRlEV", F)}+${abs("vNetCash", F)}`, "num1Bold", "totalLabel");
    m.single("vShares", `÷ Shares ${ctx.targetYear}E`, "B", `=${ref("shares", Lc)}`, "num");
    m.single("target", `Target price ${ctx.targetYear}E`, "US$", `=${abs("vEquity", F)}/${abs("vShares", F)}`, "outUsd", "labelBold");

    // Returns
    m.single("irr", "IRR (price + dividends)", "%", `=IRR(${ref("cf", F)}:${ref("cf", Lc)})`, "outPct", "labelBold");
    m.single("upside", "Upside to target", "%", `=${abs("target", F)}/${P0}-1`, "pct");
    m.single("foaShare", "FoA share of enterprise value", "%", `=${abs("vFoaEV", F)}/(${abs("vFoaEV", F)}+${abs("vRlEV", F)})`, "pct");
    m.single("exitPE", `Implied P/E ${ctx.targetYear}E`, "x", `=${abs("target", F)}/${ref("eps", Lc)}`, "mult");
    m.single("fcfYield", `FCF yield at target, ${ctx.targetYear}E`, "%", `=${ref("fcf", Lc)}/(${abs("target", F)}*${ref("shares", Lc)})`, "pct");
    m.single("revCagr", `Revenue CAGR 2025–${ctx.targetYear}`, "%", `=(${ref("rev", Lc)}/${ref("rev", C)})^(1/${N})-1`, "pct");
    m.single("divc", "Dividend contribution to IRR", "%", `=${abs("irr", F)}-((${abs("target", F)}/${P0})^(1/${n})-1)`, "pct");

    const mult = abs("vFoaMult", F);
    m.sensitivity(next, {
        title: "SENSITIVITY — IRR",
        note: `Rows: FoA EV/EBITDA. Columns: FoA EBITDA ${ctx.targetYear}E vs. the model. Center cell = model IRR.`,
        corner: "EV/EBITDA ↓ · EBITDA vs model →",
        rowHeads: [-4, -2, 0, 2, 4].map((d) => `=${mult}+(${d})`),
        rowStyle: "sensHeadMult",
        colHeads: [-0.2, -0.1, 0, 0.1, 0.2].map((d) => `=${d}`),
        colStyle: "sensHead",
        cell: (r, c) =>
            `=((((${abs("vEbitda", F)}*(1+${c}))*${r}+${abs("vRlEV", F)}+${abs("vNetCash", F)})/${abs("vShares", F)})/${P0})^(1/${n})-1+${abs("divc", F)}`,
    });

    const M = (name: string) => `=Model!${abs(name, F)}`;
    const links = linkSheet([
        { key: "OUT_IRR", desc: "IRR (price + dividends)", f: M("irr"), s: "outPct" },
        { key: "OUT_TARGET", desc: `Target price ${ctx.targetYear}E`, f: M("target"), s: "outUsd" },
        { key: "OUT_UPSIDE", desc: "Upside to target", f: M("upside"), s: "outPct" },
        { key: "OUT_EXIT_PE", desc: `Implied P/E ${ctx.targetYear}E`, f: M("exitPE"), s: "outMult" },
        { key: "OUT_FCF_YIELD", desc: `FCF yield at target ${ctx.targetYear}E`, f: M("fcfYield"), s: "outPct" },
    ]);
    return workbook(ctx.ticker, m.sheet(), S.sheet, links);
}

// ─── BLK: AUM × fee rate + technology services → EPS × exit P/E ─────────────
// FY2025A figures from BlackRock's 4Q25 earnings release (15-Jan-2026), "as adjusted"
// where BlackRock reports both (operating income, net income, EPS).

function buildBlk(ctx: TemplateContext): WorkbookData {
    const S = scenarioSheet([
        { key: "org", label: "Organic AUM growth (net flows; 2025 organic base fee growth was 9%)", kind: "pct", bear: 0.03, base: 0.06, bull: 0.08 },
        { key: "mkt", label: "Market appreciation of AUM", kind: "pct", bear: 0.02, base: 0.05, bull: 0.07 },
        { key: "feeDrift", label: "Change in base fee rate per year (mix: ETFs vs. private markets)", kind: "pct", bear: -0.02, base: -0.005, bull: 0.01 },
        { key: "perfPct", label: "Performance fees as % of base fees (2025A: 7.4%)", kind: "pct", bear: 0.05, base: 0.07, bull: 0.09 },
        { key: "techG", label: "Technology services & subscription growth (2025 organic ACV +16%)", kind: "pct", bear: 0.08, base: 0.12, bull: 0.16 },
        { key: "mgn", label: `Adj. operating income / total revenue, ${ctx.targetYear}E (path from 2025A)`, kind: "pct", bear: 0.37, base: 0.41, bull: 0.44 },
        { key: "tax", label: "Effective tax rate (2025A as adjusted: 21.5%)", kind: "pct", bear: 0.22, base: 0.22, bull: 0.22 },
        { key: "shareRed", label: "Net share count reduction per year", kind: "pct", bear: 0.0, base: 0.005, bull: 0.01 },
        { key: "dpsG", label: "Dividend per share growth after 2026E", kind: "pct", bear: 0.06, base: 0.08, bull: 0.10 },
        { key: "exitPE", label: `Exit P/E, ${ctx.targetYear}E`, kind: "mult", bear: 16, base: 20, bull: 23 },
    ]);

    const m = new ModelSheet(ctx.targetYear);
    const { ref, abs } = m;
    const F = FIRST, Lc = m.LAST, C = BASE_COL;
    const N = m.years.length;       // ramps from 2025A to targetYear
    const n = m.years.length - 1;   // IRR horizon (2026E → targetYear)
    const p = (name: string, c: number) => ref(name, c - 1);
    m.header(`${ctx.ticker} — AUM & fees model`, NOTE, L("FY2025A", "colHead"));
    const next = m.plan(5, [
        { sec: "ASSETS UNDER MANAGEMENT" }, "aum", "aumAvg", "aumG", "feeRate", null,
        { sec: "REVENUE" }, "base", "perf", "tech", "other", "rev", "revG", "revChk", null,
        { sec: "EARNINGS (AS ADJUSTED)" }, "mgn", "oi", "nonOp", "ni", "shares", "eps", "epsG", null,
        { sec: "PER SHARE & VALUATION" }, "dps", "payout", "pe", "price", "cf", null,
        { sec: "RETURNS" }, "irr", "target", "upside", "epsCagr", "aumT", "divc", null,
    ]);

    // AUM
    m.line("aum", "AUM, end of year", "US$ B", {
        labelStyle: "labelBold",
        base: { v: 14041.518, s: "inNum1" },
        proj: (c) => ({ f: `=${p("aum", c)}*(1+${S.ref("org")}+${S.ref("mkt")})`, s: "num1" }),
    });
    m.line("aumAvg", "Average AUM", "US$ B", {
        base: { v: 12603.633, s: "inNum1" },
        proj: (c) => ({ f: `=(${p("aum", c)}+${ref("aum", c)})/2`, s: "num1" }),
    });
    m.line("aumG", "  AUM growth (organic + market)", "%", {
        base: { f: `=${ref("aum", C)}/11551.251-1`, s: "pct" },
        proj: (c) => ({ f: `=${ref("aum", c)}/${p("aum", c)}-1`, s: "pct" }),
    });
    m.line("feeRate", "Base fee rate (incl. securities lending) on avg AUM", "bps", {
        base: { f: `=${ref("base", C)}/${ref("aumAvg", C)}*10000`, s: "num1" },
        proj: (c) => ({ f: `=${p("feeRate", c)}*(1+${S.ref("feeDrift")})`, s: "num1" }),
    });

    // Revenue
    m.line("base", "Base fees & securities lending", "US$ B", {
        base: { v: 19.179, s: "inNum1" },
        proj: (c) => ({ f: `=${ref("aumAvg", c)}*${ref("feeRate", c)}/10000`, s: "num1" }),
    });
    m.line("perf", "Performance fees", "US$ B", {
        base: { v: 1.424, s: "inNum1" },
        proj: (c) => ({ f: `=${ref("base", c)}*${S.ref("perfPct")}`, s: "num1" }),
    });
    m.line("tech", "Technology services & subscription (Aladdin, Preqin)", "US$ B", {
        base: { v: 1.981, s: "inNum1" },
        proj: (c) => ({ f: `=${p("tech", c)}*(1+${S.ref("techG")})`, s: "num1" }),
    });
    m.line("other", "Distribution, advisory & other (same % of base fees)", "US$ B", {
        base: { f: "=1.355+0.277", s: "inNum1" },
        proj: (c) => ({ f: `=${ref("base", c)}*${abs("other", C)}/${abs("base", C)}`, s: "num1" }),
    });
    m.line("rev", "Total revenue", "US$ B", {
        labelStyle: "totalLabel",
        base: { f: `=${ref("base", C)}+${ref("perf", C)}+${ref("tech", C)}+${ref("other", C)}`, s: "num1Bold" },
        proj: (c) => ({ f: `=${ref("base", c)}+${ref("perf", c)}+${ref("tech", c)}+${ref("other", c)}`, s: "num1Bold" }),
    });
    m.line("revG", "  growth", "%", {
        base: { f: `=${ref("rev", C)}/20.407-1`, s: "pct" },
        proj: (c) => ({ f: `=${ref("rev", c)}/${p("rev", c)}-1`, s: "pct" }),
    });
    m.line("revChk", "  reported revenue (dashboard, check)", "US$ B", { base: { f: `=${inRef("IN_REV_FY")}`, s: "linkNum" } });

    // Earnings
    m.line("mgn", "Adj. operating income / total revenue (BLK's 44.1% uses net revenue)", "%", {
        base: { f: `=${ref("oi", C)}/${ref("rev", C)}`, s: "pct" },
        proj: (_c, k) => ({ f: `=${abs("mgn", C)}+(${S.ref("mgn")}-${abs("mgn", C)})*${k}/${N}`, s: "pct" }),
    });
    m.line("oi", "Operating income, as adjusted", "US$ B", {
        labelStyle: "labelBold",
        base: { v: 9.6, s: "inNum1" },
        proj: (c) => ({ f: `=${ref("rev", c)}*${ref("mgn", c)}`, s: "num1" }),
    });
    m.line("nonOp", "Nonoperating income, less NCI (as adjusted)", "US$ B", {
        base: { v: 0.251, s: "inNum1" },
        proj: (c) => ({ f: `=${p("nonOp", c)}`, s: "num1" }),
    });
    m.line("ni", "Net income, as adjusted", "US$ B", {
        labelStyle: "totalLabel",
        base: { v: 7.736, s: "inNum1" },
        proj: (c) => ({ f: `=(${ref("oi", c)}+${ref("nonOp", c)})*(1-${S.ref("tax")})`, s: "num1Bold" }),
    });
    m.line("shares", "Diluted shares (incl. Subco units)", "M", {
        base: { v: 160.9, s: "inNum1" },
        proj: (c) => ({ f: `=${p("shares", c)}*(1-${S.ref("shareRed")})`, s: "num1" }),
    });
    m.line("eps", "EPS, as adjusted", "US$", {
        labelStyle: "labelBold",
        base: { v: 48.09, s: "inNum" },
        proj: (c) => ({ f: `=${ref("ni", c)}*1000/${ref("shares", c)}`, s: "numBold" }),
    });
    m.line("epsG", "  growth", "%", { proj: (c) => ({ f: `=${ref("eps", c)}/${p("eps", c)}-1`, s: "pct" }) });

    // Per share & valuation
    const P0 = inRef("IN_PRICE");
    m.line("dps", "Dividend per share (2026E = 4 × $5.73 announced)", "US$", {
        base: { v: 20.84, s: "inNum" },
        proj: (c) => c === F ? { v: 22.92, s: "inNum" } : { f: `=${p("dps", c)}*(1+${S.ref("dpsG")})`, s: "num" },
    });
    m.line("payout", "  payout ratio", "%", {
        base: { f: `=${ref("dps", C)}/${ref("eps", C)}`, s: "pct" },
        proj: (c) => ({ f: `=${ref("dps", c)}/${ref("eps", c)}`, s: "pct" }),
    });
    m.line("pe", "P/E (2026E = today's price; straight line to exit P/E)", "x", {
        proj: (c, k) => c === F
            ? { f: `=${P0}/${ref("eps", c)}`, s: "mult" }
            : { f: `=${abs("pe", F)}+(${S.ref("exitPE")}-${abs("pe", F)})*${k - 1}/${N - 1}`, s: "mult" },
    });
    m.line("price", "Share price", "US$", {
        proj: (c) => c === F ? { f: `=${P0}`, s: "linkNum" } : { f: `=${ref("eps", c)}*${ref("pe", c)}`, s: "num" },
    });
    m.line("cf", "Cash flow to shareholder", "US$", {
        labelStyle: "labelBold",
        proj: (c) => ({
            f: c === F ? `=-${P0}` : c === Lc ? `=${ref("dps", c)}+${ref("price", c)}` : `=${ref("dps", c)}`,
            s: "numBold",
        }),
    });

    // Returns
    m.single("irr", "IRR (price + dividends)", "%", `=IRR(${ref("cf", F)}:${ref("cf", Lc)})`, "outPct", "labelBold");
    m.single("target", `Target price ${ctx.targetYear}E`, "US$", `=${ref("price", Lc)}`, "outUsd", "labelBold");
    m.single("upside", "Upside to target", "%", `=${abs("target", F)}/${P0}-1`, "pct");
    m.single("epsCagr", `EPS CAGR ${START_YEAR}–${ctx.targetYear}`, "%", `=(${ref("eps", Lc)}/${ref("eps", F)})^(1/${n})-1`, "pct");
    m.single("aumT", `AUM ${ctx.targetYear}E`, "US$ T", `=${ref("aum", Lc)}/1000`, "num1");
    m.single("divc", "Dividend contribution to IRR", "%", `=${abs("irr", F)}-((${abs("target", F)}/${P0})^(1/${n})-1)`, "pct");

    const exitPE = abs("pe", Lc), cagr = abs("epsCagr", F);
    m.sensitivity(next, {
        title: "SENSITIVITY — IRR",
        note: "Rows: exit P/E. Columns: EPS CAGR. Center cell = model IRR; other cells keep the model's dividend contribution.",
        corner: "Exit P/E ↓ · EPS CAGR →",
        rowHeads: [-4, -2, 0, 2, 4].map((d) => `=${exitPE}+(${d})`),
        rowStyle: "sensHeadMult",
        colHeads: [-0.04, -0.02, 0, 0.02, 0.04].map((d) => `=${cagr}+(${d})`),
        colStyle: "sensHead",
        cell: (r, c) => `=((${abs("eps", F)}*(1+${c})^${n}*${r})/${P0})^(1/${n})-1+${abs("divc", F)}`,
    });

    const M = (name: string, col = F) => `=Model!${abs(name, col)}`;
    const links = linkSheet([
        { key: "OUT_IRR", desc: "IRR (price + dividends)", f: M("irr"), s: "outPct" },
        { key: "OUT_TARGET", desc: `Target price ${ctx.targetYear}E`, f: M("target"), s: "outUsd" },
        { key: "OUT_UPSIDE", desc: "Upside to target", f: M("upside"), s: "outPct" },
        { key: "OUT_EPS_CAGR", desc: "EPS CAGR", f: M("epsCagr"), s: "outPct" },
        { key: "OUT_EXIT_PE", desc: `Exit P/E ${ctx.targetYear}E`, f: M("pe", Lc), s: "outMult" },
    ]);
    return workbook(ctx.ticker, m.sheet(), S.sheet, links);
}

// ─── Registry ───────────────────────────────────────────────────────────────

const TEMPLATES: Record<string, (ctx: TemplateContext) => WorkbookData> = {
    MA: buildMa,
    META: buildMeta,
    BLK: buildBlk,
};

export const hasSheetTemplate = (ticker: string) => ticker in TEMPLATES;

export function buildTemplate(ctx: TemplateContext): WorkbookData {
    const fn = TEMPLATES[ctx.ticker];
    if (!fn) throw new Error(`No sheet template for ${ctx.ticker}`);
    return fn(ctx);
}
