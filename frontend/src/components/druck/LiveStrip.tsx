"use client";

import React from "react";
import { Info } from "lucide-react";
import { type LivePayload, type LiveQuote, type LiveSpec, liveChg, liveVal } from "@/lib/druck";
import { MiniSpark } from "./MiniSpark";

// The strip is in English (labels, times and number format).
const hhmm = (s: number) =>
  new Date(s * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });

const UP = "#10b981"; // emerald-500
const DOWN = "#f43f5e"; // rose-500
const FLAT = "#94a3b8"; // slate-400

const ROW = "grid grid-cols-[minmax(0,1fr)_56px_76px_64px_54px_54px] items-center gap-2 px-3 py-1.5";

/** Same rule as the 1D pill: green up, red down. */
const tone = (c: number | null) => {
  if (c == null || Math.abs(c) < 1e-4) return "text-slate-500 dark:text-slate-400";
  return c > 0 ? "text-emerald-600 dark:text-emerald-400" : "text-rose-600 dark:text-rose-400";
};

interface Props {
  live: LivePayload | null;
  error: string | null;
  /** Bond ETF duration (years) by ticker, from the daily file. */
  dur?: Record<string, number>;
}

type Group = { name: string; items: LiveSpec[] };

const Row: React.FC<{ s: LiveSpec; q: LiveQuote | undefined; now: number; dur?: number }> = ({ s, q, now, dur }) => {
  if (!q) {
    return (
      <div className={ROW}>
        <span className="truncate text-[12.5px] text-slate-500">{s.name}</span>
        <span />
        <span className="text-[12.5px] text-slate-400 text-right">—</span>
        <span className="text-[11px] text-slate-400 text-center">no data</span>
        <span />
        <span />
      </div>
    );
  }
  const ch = liveChg(s, q);
  const m1 = liveChg(s, q, q.m1, 1);
  const ytd = liveChg(s, q, q.y0, 1);
  const dir = ch.c == null || Math.abs(ch.c) < 1e-4 ? 0 : Math.sign(ch.c);
  const color = dir > 0 ? UP : dir < 0 ? DOWN : FLAT;
  const closed = now - q.time > 3 * 3600;
  return (
    <div className={`${ROW} hover:bg-slate-50 dark:hover:bg-slate-800/40 transition-colors`}
      title={q.time ? `Last trade at ${hhmm(q.time)}` : undefined}>
      <span className="min-w-0">
        <span className="block truncate text-[12.5px] text-slate-700 dark:text-slate-300">{s.name}</span>
        {(closed || dur != null) && (
          <span className="block text-[10px] text-slate-400">
            {dur != null && `duration ${dur.toFixed(1)} yrs`}
            {dur != null && closed && " · "}
            {closed && `closed · ${hhmm(q.time)}`}
          </span>
        )}
      </span>
      {/* Always occupy the cell: MiniSpark renders nothing without intraday points,
          which would shift every later column one slot left. */}
      <span className="block w-[56px] h-[24px]">
        <MiniSpark points={q.intraday} width={56} height={24} refValue={q.prev} color={color} endDot={false} area />
      </span>
      <span className="text-[13px] font-semibold tabular-nums text-right text-slate-900 dark:text-white">
        {liveVal(s, q.last)}
      </span>
      <span
        className={`justify-self-end inline-flex justify-center min-w-[64px] rounded-md px-1.5 py-0.5 text-[11.5px] font-semibold tabular-nums ${
          dir > 0
            ? "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400"
            : dir < 0
              ? "bg-rose-500/10 text-rose-600 dark:text-rose-400"
              : "bg-slate-500/10 text-slate-500 dark:text-slate-400"
        }`}
      >
        {ch.txt}
      </span>
      <span className={`text-[11.5px] tabular-nums text-right ${tone(m1.c)}`}>{m1.txt}</span>
      <span className={`text-[11.5px] tabular-nums text-right ${tone(ytd.c)}`}>{ytd.txt}</span>
    </div>
  );
};

const GroupCard: React.FC<{ g: Group; live: LivePayload; dur?: Record<string, number> }> = ({ g, live, dur }) => (
  <div className="rounded-lg ring-1 ring-slate-200 dark:ring-slate-800 overflow-hidden">
    <div className={`${ROW} text-[10px] font-semibold uppercase tracking-wider text-slate-500 bg-slate-50 dark:bg-slate-800/50 border-b border-slate-200 dark:border-slate-800`}>
      <span className="truncate">{g.name}</span>
      <span />
      <span />
      <span className="text-center">1D</span>
      <span className="text-right">1M</span>
      <span className="text-right">YTD</span>
    </div>
    <div className="divide-y divide-slate-100 dark:divide-slate-800/70">
      {g.items.map((s) => (
        <Row key={s.id} s={s} q={live.quotes[s.id]} now={live.asof} dur={dur?.[s.id]} />
      ))}
    </div>
  </div>
);

/**
 * Intraday quote board in two columns: equities on the left; rates, credit, FX and
 * commodities on the right. Colour follows the day's move (green up, red down) on the
 * 1D pill, the intraday line, 1M and YTD; the grey hairline is the previous close.
 */
export const LiveStrip: React.FC<Props> = ({ live, error, dur }) => {
  const cols: Record<"L" | "R", Group[]> = { L: [], R: [] };
  live?.spec.forEach((s) => {
    const col = cols[s.col ?? "L"];
    let g = col.find((x) => x.name === s.grp);
    if (!g) col.push((g = { name: s.grp, items: [] }));
    g.items.push(s);
  });
  const on = !!live && !error;

  return (
    <div className="bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 shadow-sm mb-6">
      <div className="flex items-center justify-between gap-3 px-4 py-3 border-b border-slate-200 dark:border-slate-800">
        <h2 className="flex items-center gap-2 text-sm font-semibold text-slate-900 dark:text-white">
          <span className="relative flex w-2 h-2">
            {on && <span className="absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-60 animate-ping" />}
            <span className={`relative inline-flex w-2 h-2 rounded-full ${on ? "bg-emerald-500" : "bg-slate-400"}`} />
          </span>
          Live
        </h2>
        <span
          className="inline-flex items-center gap-1.5 text-[11px] text-slate-500 dark:text-slate-400"
          title="Yahoo Finance, refreshed every 60 s; some quotes are delayed up to 15 min. 1D vs previous close (grey line on the chart); 1M vs the close a month ago; YTD vs last year's final close, including dividends. Rates in bp."
        >
          {error ? `Unavailable now (${error})` : live ? `Updated at ${hhmm(live.asof)}` : "Loading…"}
          <Info className="w-3.5 h-3.5" />
        </span>
      </div>

      {!live && !error && (
        <div className="p-4 grid gap-4 lg:grid-cols-2 animate-pulse">
          {Array.from({ length: 4 }).map((_, i) => (
            <div key={i} className="h-24 rounded-lg bg-slate-100 dark:bg-slate-800" />
          ))}
        </div>
      )}

      {live && (
        <div className="p-4 grid gap-4 lg:grid-cols-2 items-start">
          {(["L", "R"] as const).map((c) => (
            <div key={c} className="flex flex-col gap-4 min-w-0">
              {cols[c].map((g) => <GroupCard key={g.name} g={g} live={live} dur={dur} />)}
            </div>
          ))}
        </div>
      )}
    </div>
  );
};
