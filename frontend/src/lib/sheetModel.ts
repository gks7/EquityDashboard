// Spreadsheet model helpers — library-agnostic workbook JSON (Univer IWorkbookData
// shape) plus the "Dashboard" link contract:
//   • column A holds a key, column B a description, column C the value
//   • IN_*  rows are written by the site every time the sheet opens
//   • OUT_* rows are read by the site and shown as cards above the sheet
// Analysts can move rows around or add new OUT_* rows; only the keys matter.

export const LINK_SHEET = "Dashboard";

export type CellValue = string | number | boolean | null;

export interface SheetCell {
    v?: CellValue;
    f?: string;
    s?: string; // style id
}

export interface SheetData {
    id: string;
    name: string;
    tabColor?: string;
    rowCount: number;
    columnCount: number;
    cellData: Record<number, Record<number, SheetCell>>;
    columnData?: Record<number, { w: number }>;
    freeze?: { xSplit: number; ySplit: number; startRow: number; startColumn: number };
    showGridlines?: number;
}

export interface WorkbookData {
    id: string;
    name: string;
    appVersion: string;
    locale: string;
    styles: Record<string, Record<string, unknown>>;
    sheetOrder: string[];
    sheets: Record<string, SheetData>;
    resources?: unknown[];
}

// ─── Styles (blue = input, black = formula, green = linked to the site) ─────

const C = {
    input: "#1d4ed8",
    link: "#15803d",
    head: "#0f172a",
    muted: "#64748b",
    band: "#f1f5f9",
    total: "#e2e8f0",
};

export const STYLES: Record<string, Record<string, unknown>> = {
    title: { bl: 1, fs: 14, cl: { rgb: C.head } },
    note: { it: 1, fs: 9, cl: { rgb: C.muted } },
    section: { bl: 1, fs: 10, cl: { rgb: C.head }, bg: { rgb: C.band } },
    colHead: { bl: 1, ht: 3, cl: { rgb: C.head }, bg: { rgb: C.band } },
    colHeadL: { bl: 1, ht: 1, cl: { rgb: C.head }, bg: { rgb: C.band } },
    label: {},
    labelBold: { bl: 1 },
    unit: { fs: 9, cl: { rgb: C.muted } },
    key: { fs: 9, cl: { rgb: C.muted } },
    // inputs
    inPct: { cl: { rgb: C.input }, n: { pattern: "0.0%" } },
    inNum: { cl: { rgb: C.input }, n: { pattern: "#,##0.00" } },
    // linked from the site
    linkPct: { cl: { rgb: C.link }, n: { pattern: "0.0%" } },
    linkNum: { cl: { rgb: C.link }, n: { pattern: "#,##0.00" } },
    linkInt: { cl: { rgb: C.link }, n: { pattern: "0" } },
    linkMult: { cl: { rgb: C.link }, n: { pattern: '0.0"x"' } },
    inMult: { cl: { rgb: C.input }, n: { pattern: '0.0"x"' } },
    inNum1: { cl: { rgb: C.input }, n: { pattern: "#,##0.0" } },
    inText: { bl: 1, cl: { rgb: C.input } },
    // formulas
    num1: { n: { pattern: "#,##0.0" } },
    num1Bold: { bl: 1, n: { pattern: "#,##0.0" }, bg: { rgb: C.total } },
    sensHead: { bl: 1, ht: 2, cl: { rgb: C.head }, bg: { rgb: C.band }, n: { pattern: "0.0%" } },
    sensHeadMult: { bl: 1, ht: 2, cl: { rgb: C.head }, bg: { rgb: C.band }, n: { pattern: '0.0"x"' } },
    sensCell: { ht: 2, n: { pattern: "0.0%" } },
    sensCenter: { bl: 1, ht: 2, n: { pattern: "0.0%" }, bg: { rgb: "#ede9fe" } },
    pct: { n: { pattern: "0.0%" } },
    pctBold: { bl: 1, n: { pattern: "0.0%" }, bg: { rgb: C.total } },
    num: { n: { pattern: "#,##0.00" } },
    numBold: { bl: 1, n: { pattern: "#,##0.00" } },
    mult: { n: { pattern: '0.0"x"' } },
    usd: { n: { pattern: '"$"#,##0.00' } },
    usdBold: { bl: 1, n: { pattern: '"$"#,##0.00' } },
    totalLabel: { bl: 1, bg: { rgb: C.total } },
    outPct: { bl: 1, n: { pattern: "0.0%" } },
    outUsd: { bl: 1, n: { pattern: '"$"#,##0.00' } },
    outMult: { bl: 1, n: { pattern: '0.0"x"' } },
};

// ─── Small builder so templates read like a spreadsheet ─────────────────────

export class SheetBuilder {
    cellData: Record<number, Record<number, SheetCell>> = {};

    set(row: number, col: number, cell: SheetCell) {
        (this.cellData[row] ??= {})[col] = cell;
        return this;
    }

    /** Write a row starting at column 0; null entries are skipped. */
    row(row: number, cells: (SheetCell | null)[]) {
        cells.forEach((c, i) => c && this.set(row, i, c));
        return this;
    }
}

export const colLetter = (c: number) => String.fromCharCode(65 + c);
export const a1 = (row: number, col: number) => `${colLetter(col)}${row + 1}`;

// ─── Contract helpers ───────────────────────────────────────────────────────

export type SheetInputs = Record<string, number | null | undefined>;

function findLinkSheet(wb: WorkbookData): SheetData | undefined {
    return Object.values(wb.sheets).find((s) => s.name === LINK_SHEET);
}

/** Write IN_* values into the workbook JSON before it is opened. */
export function applyInputs(wb: WorkbookData, inputs: SheetInputs): WorkbookData {
    const copy: WorkbookData = JSON.parse(JSON.stringify(wb));
    const sheet = findLinkSheet(copy);
    if (!sheet) return copy;
    for (const [r, cols] of Object.entries(sheet.cellData)) {
        const key = cols?.[0]?.v;
        if (typeof key !== "string" || !key.startsWith("IN_")) continue;
        const val = inputs[key];
        if (val === undefined || val === null || !Number.isFinite(val)) continue;
        const prev = cols[2] ?? {};
        sheet.cellData[Number(r)][2] = { s: prev.s, v: val };
    }
    return copy;
}

/** Row indexes of OUT_* keys in the link sheet (read after recalculation). */
export function outputRows(wb: WorkbookData): { row: number; key: string }[] {
    const sheet = findLinkSheet(wb);
    if (!sheet) return [];
    return Object.entries(sheet.cellData)
        .map(([r, cols]) => ({ row: Number(r), key: cols?.[0]?.v }))
        .filter((x): x is { row: number; key: string } =>
            typeof x.key === "string" && x.key.startsWith("OUT_")
        )
        .sort((a, b) => a.row - b.row);
}
