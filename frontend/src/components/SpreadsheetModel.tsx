"use client";

// Excel-like model inside the Modeling tab (Univer, Apache-2.0).
// The workbook is saved per ticker in ValuationModel.model_data.sheet; the
// "Dashboard" sheet links it to the site (IN_* written, OUT_* read), and its
// SCENARIO cell lets the site run Bear / Base / Bull side by side.

import { useCallback, useEffect, useRef, useState } from "react";
import { useTheme } from "next-themes";
import { Save, RotateCcw, Info, Table2, Layers } from "lucide-react";
import { authFetch } from "@/lib/authFetch";
import type { MacroPayload } from "@/lib/macroColors";
import type { BridgeDefaults } from "./GrowthBridgeTab";
import { applyInputs, LINK_SHEET, type SheetInputs, type WorkbookData } from "@/lib/sheetModel";
import { buildTemplate, SCENARIOS } from "@/lib/sheetTemplates";
import "@univerjs/preset-sheets-core/lib/index.css";

const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

interface FinancialRow {
    date: string;
    revenue: number;
    op_income: number;
}

interface Props {
    ticker: string;
    currentPrice: number;
    forwardPE?: number | null;
    financials?: FinancialRow[];
    bridgeDefaults?: BridgeDefaults;
    targetYear: number;
}

interface OutputCard {
    key: string;
    label: string;
    display: string;
}

// Minimal shape of the Univer facade we use (keeps the dynamic import untyped-safe).
type FUniverLike = {
    createWorkbook: (data: WorkbookData) => {
        save: () => WorkbookData;
        getSheetByName: (n: string) => {
            getMaxRows: () => number;
            getRange: (r: number, c: number, nr: number, nc: number) => {
                getValue: () => unknown;
                setValue: (v: unknown) => unknown;
                getValues: () => unknown[][];
                getDisplayValues: () => string[][];
            };
        } | null;
    };
    getActiveWorkbook: () => ReturnType<FUniverLike["createWorkbook"]> | null;
    getFormula: () => {
        calculationEnd: (cb: () => void) => { dispose: () => void };
        onCalculationResultApplied: (timeout?: number) => Promise<void>;
    };
    addEvent: (name: string, cb: () => void) => { dispose: () => void };
    Event: { SheetValueChanged: string; SheetEditEnded: string; ClipboardPasted: string };
    toggleDarkMode: (dark: boolean) => void;
};

function latestMacro(payload: MacroPayload | null, name: string): number | null {
    if (!payload) return null;
    for (const s of payload.sections) {
        for (const i of s.indicators) {
            if (i.name !== name) continue;
            for (let k = i.cells.length - 1; k >= 0; k--) {
                const v = i.cells[k].value;
                if (v !== null) return v;
            }
        }
    }
    return null;
}

export default function SpreadsheetModel({
    ticker,
    currentPrice,
    forwardPE,
    financials,
    bridgeDefaults,
    targetYear,
}: Props) {
    const containerRef = useRef<HTMLDivElement>(null);
    const apiRef = useRef<FUniverLike | null>(null);
    const savedRef = useRef<WorkbookData | null>(null);
    const bridgeRef = useRef<BridgeDefaults | undefined>(bridgeDefaults);
    const runningRef = useRef(false);
    const rerunTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
    const [scenarioGrid, setScenarioGrid] = useState<Record<string, OutputCard[]> | null>(null);
    const [scenarioBusy, setScenarioBusy] = useState(false);
    const [phase, setPhase] = useState<"loading" | "ready" | "error">("loading");
    const [fromTemplate, setFromTemplate] = useState(false);
    const [outputs, setOutputs] = useState<OutputCard[]>([]);
    const [saveStatus, setSaveStatus] = useState<"idle" | "saving" | "success" | "error">("idle");
    const [reloadKey, setReloadKey] = useState(0);
    const forceTemplate = useRef(false);
    const { resolvedTheme } = useTheme();

    // ── Values the site pushes into IN_* cells ───────────────────────────
    const buildInputs = useCallback(
        (macro: MacroPayload | null): SheetInputs => {
            const fy = financials?.length ? financials[financials.length - 1] : null;
            const pct = (v: number | null) => (v === null ? null : v / 100);
            return {
                IN_PRICE: currentPrice || null,
                IN_FWD_PE: forwardPE ?? null,
                IN_FY: fy ? Number(fy.date.slice(0, 4)) : null,
                IN_REV_FY: fy ? fy.revenue / 1e9 : null,
                IN_OPINC_FY: fy ? fy.op_income / 1e9 : null,
                IN_PCE: pct(latestMacro(macro, "Nominal PCE")),
                IN_GDP: pct(latestMacro(macro, "Real GDP")),
                IN_RETAIL: pct(latestMacro(macro, "Retail Sales")),
                IN_CPI: pct(latestMacro(macro, "CPI")),
            };
        },
        [currentPrice, forwardPE, financials]
    );

    // Scan the link sheet: OUT_* cards and the SCENARIO row.
    const scanLinks = useCallback(() => {
        const wb = apiRef.current?.getActiveWorkbook();
        const sheet = wb?.getSheetByName(LINK_SHEET);
        if (!sheet) return null;
        const n = Math.min(sheet.getMaxRows(), 200);
        const range = sheet.getRange(0, 0, n, 3);
        const vals = range.getValues();
        const disp = range.getDisplayValues();
        const cards: OutputCard[] = [];
        let scenarioRow = -1;
        vals.forEach((row, i) => {
            const key = row[0];
            if (key === "SCENARIO") scenarioRow = i;
            if (typeof key === "string" && key.startsWith("OUT_")) {
                cards.push({ key, label: String(row[1] ?? key), display: disp[i][2] || "—" });
            }
        });
        return { sheet, cards, scenarioRow };
    }, []);

    const readOutputs = useCallback(() => {
        if (runningRef.current) return;
        const scan = scanLinks();
        if (scan) setOutputs(scan.cards);
    }, [scanLinks]);

    // Flip the SCENARIO cell through Bear / Base / Bull, read OUT_* each time, restore.
    const runScenarios = useCallback(async () => {
        const api = apiRef.current;
        const scan = scanLinks();
        if (runningRef.current) return;
        if (!api || !scan || scan.scenarioRow < 0) {
            setScenarioGrid(null);
            return;
        }
        runningRef.current = true;
        setScenarioBusy(true);
        const cell = scan.sheet.getRange(scan.scenarioRow, 2, 1, 1);
        const original = cell.getValue();
        const formula = api.getFormula();
        const settle = async () => {
            await formula.onCalculationResultApplied(5000).catch(() => undefined);
            await new Promise((r) => setTimeout(r, 30));
        };
        const grid: Record<string, OutputCard[]> = {};
        try {
            for (const sc of SCENARIOS) {
                if (String(cell.getValue()) !== sc) {
                    cell.setValue(sc);
                    await settle();
                }
                grid[sc] = scanLinks()?.cards.filter((c) => c.key !== "OUT_SCENARIO") ?? [];
            }
            if (String(cell.getValue()) !== String(original)) {
                cell.setValue(original as string);
                await settle();
            }
            setScenarioGrid(grid);
        } catch (e) {
            console.error("Scenario run failed", e);
        } finally {
            runningRef.current = false;
            setScenarioBusy(false);
            readOutputs();
        }
    }, [scanLinks, readOutputs]);

    // ── Boot Univer ──────────────────────────────────────────────────────
    useEffect(() => {
        let disposed = false;
        let dispose: (() => void) | null = null;

        (async () => {
            setPhase("loading");
            try {
                const [modelRes, macro, presets, core, enUS] = await Promise.all([
                    authFetch(`${API}/api/stocks/${ticker}/get_model/`)
                        .then((r) => (r.ok ? r.json() : null))
                        .catch(() => null),
                    fetch("/data/macro.json", { cache: "no-store" })
                        .then((r) => (r.ok ? (r.json() as Promise<MacroPayload>) : null))
                        .catch(() => null),
                    import("@univerjs/presets"),
                    import("@univerjs/preset-sheets-core"),
                    import("@univerjs/preset-sheets-core/locales/en-US"),
                ]);
                if (disposed || !containerRef.current) return;

                const md = modelRes?.model_data ?? null;
                if (md?.bridge && bridgeDefaults) bridgeRef.current = { ...bridgeDefaults, ...md.bridge };
                const saved: WorkbookData | null =
                    !forceTemplate.current && md?.sheet && typeof md.sheet === "object" ? md.sheet : null;
                forceTemplate.current = false;
                setFromTemplate(!saved);
                const base = saved ?? buildTemplate({ ticker, bridge: bridgeRef.current, targetYear });
                const data = applyInputs(base, buildInputs(macro));
                savedRef.current = data;

                const { univer, univerAPI } = presets.createUniver({
                    locale: presets.LocaleType.EN_US,
                    locales: { [presets.LocaleType.EN_US]: presets.mergeLocales(enUS.default) },
                    darkMode: resolvedTheme === "dark",
                    presets: [
                        core.UniverSheetsCorePreset({
                            container: containerRef.current,
                            header: true,
                            toolbar: true,
                            footer: { sheetBar: true, statisticBar: true, zoomSlider: false, menus: false },
                            formula: { initialFormulaComputing: 0 /* FORCED: inputs change each load */ },
                        }),
                    ],
                });
                const api = univerAPI as unknown as FUniverLike;
                api.createWorkbook(data);
                apiRef.current = api;

                // Re-run the scenario comparison a moment after the user edits or pastes.
                const scheduleRerun = () => {
                    if (runningRef.current) return;
                    if (rerunTimer.current) clearTimeout(rerunTimer.current);
                    rerunTimer.current = setTimeout(() => void runScenarios(), 1200);
                };
                const subs = [
                    api.getFormula().calculationEnd(() => readOutputs()),
                    api.addEvent(api.Event.SheetValueChanged, () => readOutputs()),
                    api.addEvent(api.Event.SheetEditEnded, scheduleRerun),
                    api.addEvent(api.Event.ClipboardPasted, scheduleRerun),
                ];
                setTimeout(readOutputs, 300);
                setTimeout(() => void runScenarios(), 600);
                setPhase("ready");

                dispose = () => {
                    if (rerunTimer.current) clearTimeout(rerunTimer.current);
                    subs.forEach((s) => s.dispose());
                    apiRef.current = null;
                    // Univer unmounts its own React root; defer so it doesn't run inside our commit.
                    setTimeout(() => univer.dispose(), 0);
                };
                if (disposed) dispose();
            } catch (e) {
                console.error("Spreadsheet failed to load", e);
                if (!disposed) setPhase("error");
            }
        })();

        return () => {
            disposed = true;
            dispose?.();
        };
        // resolvedTheme handled by the effect below; rebuild only on ticker/reset
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [ticker, reloadKey]);

    useEffect(() => {
        apiRef.current?.toggleDarkMode(resolvedTheme === "dark");
    }, [resolvedTheme]);

    const save = useCallback(async () => {
        const wb = apiRef.current?.getActiveWorkbook();
        if (!wb) return;
        setSaveStatus("saving");
        try {
            const res = await authFetch(`${API}/api/stocks/${ticker}/save_model/`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ model_data: { sheet: wb.save() }, merge: true }),
            });
            setSaveStatus(res.ok ? "success" : "error");
            if (res.ok) setFromTemplate(false);
        } catch {
            setSaveStatus("error");
        } finally {
            setTimeout(() => setSaveStatus("idle"), 2500);
        }
    }, [ticker]);

    const resetToTemplate = useCallback(() => {
        if (!confirm("Discard the sheet on screen and start again from the template? The saved version is only replaced when you click Save.")) return;
        forceTemplate.current = true;
        setReloadKey((k) => k + 1);
    }, []);

    return (
        <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 overflow-hidden">
            <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-4 border-b border-slate-200 dark:border-slate-800">
                <div>
                    <h3 className="text-base font-bold text-slate-900 dark:text-white flex items-center gap-2">
                        <Table2 className="w-4 h-4 text-violet-500" />
                        Model sheet ({ticker})
                    </h3>
                    <p className="text-xs text-slate-500 dark:text-slate-400">
                        {fromTemplate
                            ? "Started from the template — nothing saved yet for this name."
                            : "Saved workbook for this name. Green cells refresh from the dashboard every time it opens."}
                    </p>
                </div>
                <div className="flex items-center gap-2">
                    <button
                        onClick={resetToTemplate}
                        className="flex items-center gap-1.5 px-3 py-2 text-sm font-medium rounded-lg border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800"
                    >
                        <RotateCcw className="w-4 h-4" /> Template
                    </button>
                    <button
                        onClick={save}
                        disabled={phase !== "ready" || saveStatus === "saving"}
                        className={`flex items-center gap-1.5 px-3 py-2 text-sm font-semibold rounded-lg text-white disabled:opacity-50 ${
                            saveStatus === "success" ? "bg-emerald-600" : saveStatus === "error" ? "bg-rose-600" : "bg-blue-600 hover:bg-blue-700"
                        }`}
                    >
                        <Save className="w-4 h-4" />
                        {saveStatus === "saving" ? "Saving…" : saveStatus === "success" ? "Saved" : saveStatus === "error" ? "Error" : "Save"}
                    </button>
                </div>
            </div>

            {outputs.length > 0 && (
                <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-2 px-5 py-3 border-b border-slate-200 dark:border-slate-800 bg-slate-50/60 dark:bg-slate-800/30">
                    {outputs.map((o) => (
                        <div key={o.key} className="rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 px-3 py-2">
                            <div className="text-[10px] uppercase tracking-wide text-slate-500 truncate" title={o.key}>
                                {o.label}
                            </div>
                            <div className="text-lg font-bold text-slate-900 dark:text-white tabular-nums">{o.display}</div>
                        </div>
                    ))}
                </div>
            )}

            {scenarioGrid && (
                <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 overflow-x-auto">
                    <div className="flex items-center justify-between mb-2">
                        <span className="text-xs font-bold text-slate-700 dark:text-slate-200 flex items-center gap-1.5">
                            <Layers className="w-3.5 h-3.5 text-violet-500" /> Scenarios side by side
                        </span>
                        <button
                            onClick={() => void runScenarios()}
                            disabled={scenarioBusy}
                            className="text-[11px] text-violet-600 dark:text-violet-400 hover:underline disabled:opacity-50"
                        >
                            {scenarioBusy ? "Running…" : "Recalculate"}
                        </button>
                    </div>
                    <table className="w-full text-sm tabular-nums">
                        <thead>
                            <tr className="text-[10px] uppercase tracking-wide text-slate-500">
                                <th className="text-left font-medium py-1"></th>
                                {SCENARIOS.map((sc) => (
                                    <th key={sc} className={`text-right font-semibold py-1 px-3 ${sc === "Bear" ? "text-rose-500" : sc === "Bull" ? "text-emerald-600" : "text-slate-700 dark:text-slate-200"}`}>
                                        {sc}
                                    </th>
                                ))}
                            </tr>
                        </thead>
                        <tbody>
                            {(scenarioGrid.Base ?? []).map((row, i) => (
                                <tr key={row.key} className="border-t border-slate-100 dark:border-slate-800">
                                    <td className="py-1 text-xs text-slate-500">{row.label}</td>
                                    {SCENARIOS.map((sc) => (
                                        <td key={sc} className={`py-1 px-3 text-right ${sc === "Base" ? "font-bold text-slate-900 dark:text-white" : "text-slate-700 dark:text-slate-300"}`}>
                                            {scenarioGrid[sc]?.[i]?.display ?? "—"}
                                        </td>
                                    ))}
                                </tr>
                            ))}
                        </tbody>
                    </table>
                </div>
            )}

            <div className="relative" style={{ height: 640 }}>
                <div ref={containerRef} key={reloadKey} className="absolute inset-0" />
                {phase !== "ready" && (
                    <div className="absolute inset-0 flex items-center justify-center text-sm text-slate-500 bg-white/70 dark:bg-slate-900/70">
                        {phase === "loading" ? "Loading spreadsheet…" : "Could not load the spreadsheet."}
                    </div>
                )}
            </div>

            <div className="flex items-start gap-2 px-5 py-3 text-xs text-slate-500 dark:text-slate-400 border-t border-slate-200 dark:border-slate-800">
                <Info className="w-3.5 h-3.5 mt-0.5 shrink-0" />
                <span>
                    The <b>Dashboard</b> sheet is the link to the site: <code>IN_</code> rows (price, forward P/E, last FY, FRED macro) are
                    refreshed on every open, <code>SCENARIO</code> picks Bear / Base / Bull, and every <code>OUT_</code> row appears as a
                    card above and in the scenario table. Edit scenario drivers on the <b>Scenarios</b> sheet.
                </span>
            </div>
        </div>
    );
}
