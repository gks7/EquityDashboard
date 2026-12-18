"use client";

/**
 * Red Flags contábeis: capital de giro, backlog, capex e qualidade do lucro de cada
 * empresa do S&P 500, a partir dos 10-Q/10-K na SEC (backend/scripts/sp500/redflags.py,
 * refeito toda noite junto com a página S&P 500). O arquivo cobre o índice inteiro; o
 * filtro por carteira / watchlist acontece aqui no navegador, para nenhuma posição ir
 * parar no repositório.
 *
 * Layout: um mapa de calor empresa × tema (cinco temas agrupam as 16 regras) e, para a
 * empresa escolhida, mini-gráficos dos indicadores com a linha de um ano antes.
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, RefreshCcw, Search } from "lucide-react";
import { Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { authFetch } from "@/lib/authFetch";
import { Segmented, usePalette } from "@/components/sp500/charts";

type Num = number | null;
type Level = "high" | "watch";

interface Flag {
  code: string;
  level: Level;
  detail: string;
  value: Num;
  new: boolean;
}

interface Company {
  ticker: string;
  name: string;
  sector: string;
  last_quarter: string;
  report_date: string | null;
  filed: string | null;
  score: number;
  flags: Flag[];
  q: string[];
  series: Record<string, Num[]>;
}

interface Payload {
  generated_at: string;
  as_of: string;
  rules: Record<string, { title: string; rule: string }>;
  companies: Company[];
}

type Universe = "portfolio" | "watchlist" | "all";

const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

// Status colours (dataviz status palette): never reused for series, always with a label.
const STATUS = { high: "#dc3c3d", watch: "#fbb315" } as const;
const LEVEL_LABEL: Record<Level, string> = { high: "Alto", watch: "Atenção" };

// The 16 rules grouped into the five columns of the heat map.
const THEMES: { key: string; label: string; codes: string[] }[] = [
  { key: "rec", label: "Recebíveis", codes: ["dso", "unbilled", "allow"] },
  { key: "inv", label: "Estoque e fornecedores", codes: ["dio", "dpo", "inv_wd"] },
  { key: "fut", label: "Receita futura", codes: ["defrev", "rpo"] },
  { key: "cap", label: "Capex e depreciação", codes: ["dep_rate", "capex_gap", "purch_oblig", "impair"] },
  { key: "qual", label: "Qualidade do lucro", codes: ["cfo_ni", "nonop", "sbc", "dilution"] },
];

// Mini charts for the selected company: which series, how to format, which flags light them up.
type Fmt = "d" | "pct" | "x";
// core: always drawn when there is data; the others only when one of their flags fired.
const CHARTS: { key: string; title: string; fmt: Fmt; codes: string[]; core?: boolean; second?: { key: string; name: string }; firstName?: string }[] = [
  { key: "dso", title: "Dias de recebíveis (DSO)", fmt: "d", codes: ["dso"], core: true },
  { key: "dio", title: "Dias de estoque (DIO)", fmt: "d", codes: ["dio"], core: true },
  { key: "dpo", title: "Dias de fornecedores (DPO)", fmt: "d", codes: ["dpo"] },
  { key: "cfo_ni", title: "Caixa operacional ÷ lucro (12m)", fmt: "x", codes: ["cfo_ni"], core: true },
  {
    key: "rev_yoy", title: "Receita vs receita diferida (a/a)", fmt: "pct", codes: ["defrev"], core: true,
    firstName: "Receita", second: { key: "defrev_yoy", name: "Receita diferida" },
  },
  { key: "rpo_yoy", title: "Backlog / RPO (a/a)", fmt: "pct", codes: ["rpo"] },
  { key: "dep_rate", title: "D&A ÷ imobilizado bruto", fmt: "pct", codes: ["dep_rate"] },
  { key: "da_capex", title: "D&A ÷ capex (12m)", fmt: "x", codes: ["capex_gap"] },
  { key: "nonop_share", title: "Não operacional ÷ lucro antes de IR", fmt: "pct", codes: ["nonop"] },
  { key: "sbc_rev", title: "SBC ÷ receita (12m)", fmt: "pct", codes: ["sbc"] },
];

/** Bloomberg / yfinance style ticker -> S&P style ("NVDA US Equity" -> "NVDA", "BRK/B" -> "BRK.B"). */
const baseTicker = (t: string | null | undefined) =>
  (t || "").toUpperCase().trim().split(/\s+/)[0].replace("/", ".");

const daysAgo = (iso: string | null) => (iso ? Math.floor((Date.now() - new Date(iso).getTime()) / 86400000) : null);

const formatRelative = (iso: string) => {
  const mins = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (mins < 60) return `${Math.max(mins, 0)} min atrás`;
  const hrs = Math.round(mins / 60);
  if (hrs < 24) return `${hrs} h atrás`;
  return `${Math.round(hrs / 24)} d atrás`;
};

const fmt = (f: Fmt, v: Num | undefined) =>
  v === null || v === undefined
    ? "–"
    : f === "d"
      ? `${v.toFixed(0)} d`
      : f === "pct"
        ? `${(v * 100).toFixed(Math.abs(v) < 0.1 ? 1 : 0)}%`
        : `${v.toFixed(2)}x`;

const worst = (flags: Flag[]): Level | null =>
  flags.some((f) => f.level === "high") ? "high" : flags.length ? "watch" : null;

export default function RedFlagsPage() {
  const [data, setData] = useState<Payload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [universe, setUniverse] = useState<Universe>("portfolio");
  const [held, setHeld] = useState<string[] | null>(null);
  const [watch, setWatch] = useState<string[] | null>(null);
  const [onlyNew, setOnlyNew] = useState(false);
  const [q, setQ] = useState("");
  const [sel, setSel] = useState<string | null>(null);

  const load = useCallback(async () => {
    setRefreshing(true);
    setError(null);
    try {
      const r = await fetch(`/data/redflags.json?ts=${Date.now()}`, { cache: "no-store" });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      setData(await r.json());
    } catch (e) {
      setError(String(e));
    } finally {
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    load();
    (async () => {
      try {
        const r = await authFetch(`${API}/api/portfolio/`);
        const rows: { ticker?: string; asset_type?: string; stock_details?: { ticker?: string } | null }[] = await r.json();
        setHeld(Array.from(new Set(
          rows
            .filter((h) => h.asset_type === "Equity" || h.stock_details)
            .map((h) => baseTicker(h.stock_details?.ticker || h.ticker))
            .filter(Boolean)
        )));
      } catch {
        setHeld([]);
      }
      try {
        const r = await authFetch(`${API}/api/stocks/`);
        const rows: { ticker: string }[] = await r.json();
        setWatch(Array.from(new Set(rows.map((s) => baseTicker(s.ticker)).filter(Boolean))));
      } catch {
        setWatch([]);
      }
    })();
  }, [load]);

  const byTicker = useMemo(() => new Map((data?.companies ?? []).map((c) => [c.ticker, c])), [data]);
  const list = universe === "portfolio" ? held : universe === "watchlist" ? watch : null;

  const pool = useMemo(() => {
    if (!data) return [];
    if (universe === "all") return data.companies;
    return (list ?? []).map((t) => byTicker.get(t)).filter((c): c is Company => !!c);
  }, [data, universe, list, byTicker]);

  // holdings / watchlist names with no SEC 10-Q data (foreign filers, ETFs, non-S&P)
  const uncovered = useMemo(
    () => (universe === "all" ? [] : (list ?? []).filter((t) => !byTicker.has(t)).sort()),
    [universe, list, byTicker]
  );

  const rows = useMemo(() => {
    const s = q.trim().toLowerCase();
    return pool
      .filter((c) => !s || c.ticker.toLowerCase().includes(s) || c.name.toLowerCase().includes(s))
      .filter((c) => !onlyNew || c.flags.some((f) => f.new))
      // the whole index is long: there, only companies with something to look at
      .filter((c) => universe !== "all" || s || c.flags.length > 0)
      .sort((a, b) => b.score - a.score || a.ticker.localeCompare(b.ticker));
  }, [pool, q, onlyNew, universe]);

  const selected = (sel && rows.find((c) => c.ticker === sel)) || rows[0] || null;

  if (error) {
    return (
      <div className="max-w-7xl mx-auto pb-12">
        <div className="p-4 rounded-lg border border-rose-200 dark:border-rose-900/50 bg-rose-50 dark:bg-rose-900/20 text-sm text-rose-700 dark:text-rose-300">
          Falha ao carregar os red flags: {error}
        </div>
      </div>
    );
  }
  if (!data) {
    return <div className="max-w-7xl mx-auto pb-12 animate-pulse h-64 rounded-xl bg-slate-100 dark:bg-slate-800" />;
  }

  const flagged = pool.filter((c) => c.flags.length).length;
  const fresh = pool.filter((c) => c.flags.some((f) => f.new)).length;
  const loadingList = universe !== "all" && list === null;

  return (
    <div className="max-w-7xl mx-auto pb-12 space-y-4">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-slate-900 dark:text-white flex items-center gap-2">
            <AlertTriangle className="w-5 h-5 text-amber-500" />
            Red Flags contábeis
          </h1>
          <p className="text-[13px] text-slate-500 dark:text-slate-400 mt-0.5">
            {loadingList ? "Carregando…" : (
              <>
                <b className="text-slate-800 dark:text-slate-200">{flagged}</b> de {pool.length} empresas com algum sinal
                {fresh > 0 && <> · <b className="text-slate-800 dark:text-slate-200">{fresh}</b> com sinal novo no último 10-Q</>}
                {" · "}SEC, atualizado {formatRelative(data.generated_at)}
              </>
            )}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <label className="relative">
            <Search className="w-3.5 h-3.5 absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="Ticker"
              className="pl-7 pr-2 py-1.5 text-[12.5px] rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-800 dark:text-slate-200 w-28"
            />
          </label>
          <label className="inline-flex items-center gap-1.5 text-[12.5px] text-slate-600 dark:text-slate-300">
            <input type="checkbox" checked={onlyNew} onChange={(e) => setOnlyNew(e.target.checked)} />
            Só novos
          </label>
          <Segmented
            value={universe}
            onChange={(u) => { setUniverse(u); setSel(null); }}
            options={[
              { key: "portfolio", label: "Carteira" },
              { key: "watchlist", label: "Watchlist" },
              { key: "all", label: "S&P 500" },
            ]}
          />
          <button
            type="button"
            onClick={load}
            className="p-1.5 rounded-md border border-slate-200 dark:border-slate-700 text-slate-500 hover:text-slate-900 dark:hover:text-white"
            title="Recarregar"
          >
            <RefreshCcw className={`w-4 h-4 ${refreshing ? "animate-spin" : ""}`} />
          </button>
        </div>
      </header>

      <div className="grid grid-cols-1 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)] gap-4 items-start">
        <HeatMap rows={rows} selected={selected?.ticker ?? null} onSelect={setSel} rules={data.rules}
          empty={loadingList ? "Carregando a lista…" : "Nenhuma empresa com esses filtros."}
          uncovered={uncovered} />
        {selected && <CompanyPanel c={selected} rules={data.rules} />}
      </div>

      <details className="text-[12.5px] text-slate-600 dark:text-slate-400">
        <summary className="cursor-pointer select-none font-medium text-slate-700 dark:text-slate-300">Como cada sinal é calculado</summary>
        <div className="mt-2 grid grid-cols-1 md:grid-cols-2 gap-x-6 gap-y-2">
          {THEMES.map((t) => (
            <div key={t.key}>
              <div className="font-semibold text-slate-800 dark:text-slate-200 mt-1">{t.label}</div>
              {t.codes.map((k) => data.rules[k] && (
                <p key={k} className="mt-1"><b className="font-medium text-slate-700 dark:text-slate-300">{data.rules[k].title}.</b> {data.rules[k].rule}</p>
              ))}
            </div>
          ))}
        </div>
        <p className="mt-3 text-[11.5px]">
          Fonte: SEC EDGAR XBRL (10-Q e 10-K), os mesmos dados da página S&amp;P 500. Cada regra compara o último trimestre com
          o mesmo trimestre do ano anterior. &ldquo;Novo&rdquo; = apareceu no último trimestre e não aparecia no anterior. O
          motivo (prazo contratual, aquisição, mudança de estimativa) está nas notas do filing. Bancos e seguradoras não
          passam pelos testes de caixa e de estoque.
        </p>
      </details>
    </div>
  );
}

/* ------------------------------------------------------------------ heat map */
function HeatMap({ rows, selected, onSelect, rules, empty, uncovered }: {
  rows: Company[];
  selected: string | null;
  onSelect: (t: string) => void;
  rules: Payload["rules"];
  empty: string;
  uncovered: string[];
}) {
  return (
    <section className="bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 shadow-sm min-w-0">
      <header className="flex items-center justify-between gap-2 px-4 pt-3.5 pb-2">
        <h3 className="text-sm font-semibold text-slate-900 dark:text-white">Mapa de sinais</h3>
        <div className="flex items-center gap-3 text-[11.5px] text-slate-500 dark:text-slate-400">
          {(["high", "watch"] as Level[]).map((l) => (
            <span key={l} className="inline-flex items-center gap-1.5">
              <span className="w-2.5 h-2.5 rounded-sm" style={{ background: STATUS[l] }} />
              {LEVEL_LABEL[l]}
            </span>
          ))}
          <span className="inline-flex items-center gap-1.5">
            <span className="w-1.5 h-1.5 rounded-full bg-slate-900 dark:bg-white" />
            Novo
          </span>
        </div>
      </header>
      <div className="overflow-auto max-h-[620px] px-3 pb-3">
        <table className="w-full border-separate" style={{ borderSpacing: "2px" }}>
          <thead className="sticky top-0 bg-white dark:bg-slate-900 z-10">
            <tr className="text-[10.5px] text-slate-500 dark:text-slate-400 align-bottom">
              <th className="text-left font-medium px-1 pb-1 w-16"></th>
              {THEMES.map((t) => (
                <th key={t.key} className="font-medium px-1 pb-1 leading-tight">{t.label}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((c) => {
              const isSel = c.ticker === selected;
              return (
                <tr
                  key={c.ticker}
                  onClick={() => onSelect(c.ticker)}
                  className="cursor-pointer group"
                  aria-selected={isSel}
                >
                  <td className={`px-2 py-1.5 rounded-md whitespace-nowrap text-[12.5px] ${isSel ? "bg-slate-100 dark:bg-slate-800" : "group-hover:bg-slate-50 dark:group-hover:bg-slate-800/60"}`}>
                    <span className="font-semibold text-slate-900 dark:text-white" title={c.name}>{c.ticker}</span>
                  </td>
                  {THEMES.map((t) => {
                    const fl = c.flags.filter((f) => t.codes.includes(f.code));
                    const lv = worst(fl);
                    const isNew = fl.some((f) => f.new);
                    return (
                      <td key={t.key} className="relative p-0 group/cell">
                        <div
                          className={`h-8 min-w-[64px] rounded-md flex items-center justify-center gap-1 text-[11px] font-semibold whitespace-nowrap ${lv ? "text-slate-900" : "bg-slate-100 dark:bg-slate-800/70"} ${isSel ? "ring-2 ring-slate-400/60 dark:ring-slate-500/60" : ""}`}
                          style={lv ? { background: STATUS[lv] } : undefined}
                        >
                          {lv && (fl.length > 1 ? `${LEVEL_LABEL[lv]} ×${fl.length}` : LEVEL_LABEL[lv])}
                          {isNew && <span className="w-1.5 h-1.5 rounded-full bg-slate-900" aria-label="novo" />}
                        </div>
                        {fl.length > 0 && (
                          <div className="pointer-events-none absolute z-20 left-1/2 -translate-x-1/2 top-full mt-1 w-72 hidden group-hover/cell:block rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-lg p-2.5 text-left">
                            {fl.map((f) => (
                              <p key={f.code} className="text-[11.5px] text-slate-700 dark:text-slate-300 mb-1 last:mb-0">
                                <span className="font-semibold text-slate-900 dark:text-white">{rules[f.code]?.title ?? f.code}{f.new ? " (novo)" : ""}.</span>{" "}
                                {f.detail}
                              </p>
                            ))}
                          </div>
                        )}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
            {rows.length === 0 && (
              <tr><td colSpan={THEMES.length + 1} className="px-2 py-6 text-center text-[12.5px] text-slate-400">{empty}</td></tr>
            )}
          </tbody>
        </table>
      </div>
      {uncovered.length > 0 && (
        <p className="px-4 pb-3 text-[11.5px] text-slate-500 dark:text-slate-400">
          Sem dados de 10-Q na SEC (ETFs, estrangeiras com 20-F, fora do S&amp;P 500): {uncovered.join(", ")}.
        </p>
      )}
    </section>
  );
}

/* ------------------------------------------------------------- company panel */
function CompanyPanel({ c, rules }: { c: Company; rules: Payload["rules"] }) {
  const ago = daysAgo(c.filed);
  const charts = CHARTS.filter((ch) => {
    const flaggedHere = c.flags.some((f) => ch.codes.includes(f.code));
    const has = (k: string) => (c.series[k] ?? []).filter((v) => v !== null).length >= 3;
    return has(ch.key) && (flaggedHere || ch.core);
  });
  // flagged charts first, then the rest in their fixed order
  charts.sort((a, b) => Number(c.flags.some((f) => b.codes.includes(f.code))) - Number(c.flags.some((f) => a.codes.includes(f.code))));
  const unplotted = c.flags.filter((f) => !charts.some((ch) => ch.codes.includes(f.code)));

  return (
    <section className="bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 shadow-sm min-w-0">
      <header className="flex flex-wrap items-baseline justify-between gap-2 px-4 pt-3.5 pb-1">
        <div>
          <h3 className="text-base font-semibold text-slate-900 dark:text-white">
            {c.ticker} <span className="font-normal text-slate-500 dark:text-slate-400 text-[13px]">{c.name}</span>
          </h3>
          <p className="text-[12px] text-slate-500 dark:text-slate-400">
            {c.sector} · {c.last_quarter} · 10-Q/10-K de {c.filed ?? "–"}{ago !== null && ago <= 30 ? ` (${ago} d)` : ""}
          </p>
        </div>
        <a
          href={`https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&ticker=${encodeURIComponent(c.ticker)}&type=10-&dateb=&owner=include&count=40`}
          target="_blank"
          rel="noreferrer"
          className="text-[12px] text-sky-600 dark:text-sky-400 hover:underline"
        >
          Filings na SEC ↗
        </a>
      </header>

      {c.flags.length === 0 && (
        <p className="px-4 pt-1 text-[12.5px] text-slate-500 dark:text-slate-400">Nenhum sinal no último trimestre.</p>
      )}
      {unplotted.length > 0 && (
        <ul className="px-4 pt-2 space-y-1">
          {unplotted.map((f) => <FlagLine key={f.code} f={f} title={rules[f.code]?.title ?? f.code} />)}
        </ul>
      )}

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 p-3">
        {charts.map((ch) => (
          <MiniChart key={ch.key} c={c} spec={ch} flags={c.flags.filter((f) => ch.codes.includes(f.code))} rules={rules} />
        ))}
      </div>
    </section>
  );
}

function FlagLine({ f, title }: { f: Flag; title: string }) {
  return (
    <li className="text-[12px] text-slate-700 dark:text-slate-300 flex gap-1.5">
      <span className="mt-1 w-2 h-2 rounded-sm shrink-0" style={{ background: STATUS[f.level] }} />
      <span>
        <b className="font-semibold text-slate-900 dark:text-white">{title}</b>
        <span className="text-slate-500"> · {LEVEL_LABEL[f.level]}{f.new ? " · novo" : ""}.</span> {f.detail}
      </span>
    </li>
  );
}

function MiniChart({ c, spec, flags, rules }: {
  c: Company;
  spec: (typeof CHARTS)[number];
  flags: Flag[];
  rules: Payload["rules"];
}) {
  const p = usePalette();
  const a = c.series[spec.key] ?? [];
  const b = spec.second ? c.series[spec.second.key] ?? [] : [];
  const rows = c.q.map((q, i) => ({ q, a: a[i] ?? null, b: b[i] ?? null }));
  const n = rows.length;
  const cur = a[n - 1] ?? null;
  const yearAgo = n > 4 ? a[n - 5] ?? null : null;
  const lv = worst(flags);
  const delta = cur !== null && yearAgo !== null ? cur - yearAgo : null;

  return (
    <div
      className="rounded-lg border p-2.5 pb-1 min-w-0"
      style={{ borderColor: lv ? STATUS[lv] : undefined, borderWidth: lv ? 2 : 1 }}
    >
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-[11.5px] font-medium text-slate-600 dark:text-slate-300 truncate">{spec.title}</span>
        {lv && (
          <span className="text-[10.5px] font-semibold text-slate-700 dark:text-slate-200 inline-flex items-center gap-1 shrink-0">
            <span className="w-2 h-2 rounded-sm" style={{ background: STATUS[lv] }} />
            {LEVEL_LABEL[lv]}{flags.some((f) => f.new) ? " · novo" : ""}
          </span>
        )}
      </div>
      {spec.second ? (
        <div className="flex items-center gap-3 mt-0.5 text-[11px] text-slate-600 dark:text-slate-400">
          <span className="inline-flex items-center gap-1"><span className="w-3 h-0.5 rounded" style={{ background: p.s1 }} />{spec.firstName} <b className="text-slate-900 dark:text-white">{fmt(spec.fmt, cur)}</b></span>
          <span className="inline-flex items-center gap-1"><span className="w-3 h-0.5 rounded" style={{ background: p.s2 }} />{spec.second.name} <b className="text-slate-900 dark:text-white">{fmt(spec.fmt, b[n - 1] ?? null)}</b></span>
        </div>
      ) : (
        <div className="flex items-baseline gap-2 mt-0.5">
          <span className="text-lg font-semibold text-slate-900 dark:text-white tabular-nums">{fmt(spec.fmt, cur)}</span>
          {delta !== null && (
            <span className="text-[11px] text-slate-500 dark:text-slate-400 tabular-nums">
              {spec.fmt === "d" ? `${delta >= 0 ? "+" : ""}${delta.toFixed(0)} d` : spec.fmt === "pct" ? `${delta >= 0 ? "+" : ""}${(delta * 100).toFixed(1)} pp` : `${delta >= 0 ? "+" : ""}${delta.toFixed(2)}x`} vs 1 ano
            </span>
          )}
        </div>
      )}
      <div className="h-[92px] -mx-1">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={rows} margin={{ top: 6, right: 6, bottom: 0, left: 6 }}>
            <XAxis dataKey="q" tick={{ fontSize: 9.5, fill: p.axis }} tickLine={false} axisLine={{ stroke: p.grid }}
              interval={0} tickFormatter={(v: string, i: number) => (i === 0 || i === n - 1 || i === n - 5 ? v : "")} />
            <YAxis hide domain={["auto", "auto"]} />
            {!spec.second && yearAgo !== null && (
              <ReferenceLine y={yearAgo} stroke={p.axis} strokeDasharray="3 3" strokeOpacity={0.6} />
            )}
            {spec.second && <ReferenceLine y={0} stroke={p.grid} />}
            <Tooltip
              cursor={{ stroke: p.axis, strokeOpacity: 0.4 }}
              contentStyle={{ fontSize: 11.5, borderRadius: 8, padding: "6px 8px" }}
              labelStyle={{ fontWeight: 600 }}
              formatter={(v: number | undefined, name: string | undefined) => [fmt(spec.fmt, v ?? null), name === "a" ? (spec.firstName ?? spec.title) : spec.second?.name ?? ""]}
            />
            <Line dataKey="a" type="monotone" stroke={p.s1} strokeWidth={2} dot={false} connectNulls
              activeDot={{ r: 4, strokeWidth: 2, stroke: "var(--background, #fff)" }} isAnimationActive={false} />
            {spec.second && (
              <Line dataKey="b" type="monotone" stroke={p.s2} strokeWidth={2} dot={false} connectNulls
                activeDot={{ r: 4, strokeWidth: 2, stroke: "var(--background, #fff)" }} isAnimationActive={false} />
            )}
          </LineChart>
        </ResponsiveContainer>
      </div>
      {flags.map((f) => (
        <p key={f.code} className="text-[11px] text-slate-600 dark:text-slate-400 leading-snug pb-1">
          {rules[f.code] && flags.length > 1 && <b className="font-semibold text-slate-800 dark:text-slate-200">{rules[f.code].title}. </b>}
          {f.detail}
        </p>
      ))}
    </div>
  );
}
