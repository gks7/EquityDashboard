"use client";

/**
 * Red Flags contábeis: capital de giro, backlog, capex e qualidade do lucro de cada
 * empresa do S&P 500, a partir dos 10-Q/10-K na SEC (backend/scripts/sp500/redflags.py,
 * refeito toda noite junto com a página S&P 500). O arquivo cobre o índice inteiro; o
 * filtro por carteira / watchlist acontece aqui no navegador, para nenhuma posição ir
 * parar no repositório.
 */

import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, ChevronDown, ChevronRight, RefreshCcw, Search } from "lucide-react";
import { authFetch } from "@/lib/authFetch";
import { Card, Kpi, Segmented } from "@/components/sp500/charts";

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

// Rows of the per-company history grid.
const SERIES: { key: string; label: string; fmt: "d" | "pct" | "x"; hint: string }[] = [
  { key: "dso", label: "DSO (dias)", fmt: "d", hint: "Contas a receber ÷ receita do trimestre × 91" },
  { key: "unbilled_days", label: "Não faturado (dias)", fmt: "d", hint: "Contract assets ÷ receita × 91" },
  { key: "allow_pct", label: "PDD % recebíveis", fmt: "pct", hint: "Provisão para devedores duvidosos ÷ recebíveis brutos" },
  { key: "dio", label: "DIO (dias)", fmt: "d", hint: "Estoque ÷ CPV × 91" },
  { key: "dpo", label: "DPO (dias)", fmt: "d", hint: "Contas a pagar ÷ CPV × 91" },
  { key: "rev_yoy", label: "Receita a/a", fmt: "pct", hint: "Receita do trimestre vs mesmo trimestre do ano anterior" },
  { key: "defrev_yoy", label: "Receita diferida a/a", fmt: "pct", hint: "Contract liabilities vs um ano antes" },
  { key: "rpo_yoy", label: "RPO (backlog) a/a", fmt: "pct", hint: "Remaining performance obligations vs um ano antes" },
  { key: "cfo_ni", label: "Caixa op. ÷ lucro (12m)", fmt: "x", hint: "Abaixo de 1 de forma persistente = lucro sem caixa" },
  { key: "da_capex", label: "D&A ÷ capex (12m)", fmt: "x", hint: "Bem abaixo de 1 = depreciação futura vai pesar" },
  { key: "dep_rate", label: "D&A ÷ imobilizado bruto", fmt: "pct", hint: "Queda pode indicar vida útil mais longa" },
  { key: "sbc_rev", label: "SBC ÷ receita (12m)", fmt: "pct", hint: "Remuneração em ações" },
  { key: "nonop_share", label: "Não operacional ÷ LAIR (12m)", fmt: "pct", hint: "Parcela do lucro antes de IR que não vem da operação" },
];

const fmt = (f: "d" | "pct" | "x", v: Num | undefined) =>
  v === null || v === undefined
    ? "–"
    : f === "d"
      ? v.toFixed(0)
      : f === "pct"
        ? `${(v * 100).toFixed(Math.abs(v) < 0.1 ? 1 : 0)}%`
        : `${v.toFixed(2)}x`;

function Chip({ f, title }: { f: Flag; title: string }) {
  const tone =
    f.level === "high"
      ? "bg-rose-50 text-rose-700 border-rose-200 dark:bg-rose-900/30 dark:text-rose-300 dark:border-rose-900/60"
      : "bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-900/25 dark:text-amber-300 dark:border-amber-900/60";
  return (
    <span title={f.detail} className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded border text-[11px] font-medium whitespace-nowrap ${tone}`}>
      {title}
      {f.new && <span className="px-1 rounded bg-slate-900 text-white dark:bg-white dark:text-slate-900 text-[9.5px] font-bold">NOVO</span>}
    </span>
  );
}

export default function RedFlagsPage() {
  const [data, setData] = useState<Payload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [universe, setUniverse] = useState<Universe>("portfolio");
  const [held, setHeld] = useState<string[] | null>(null);
  const [watch, setWatch] = useState<string[] | null>(null);
  const [onlyNew, setOnlyNew] = useState(false);
  const [onlyFlagged, setOnlyFlagged] = useState(true);
  const [code, setCode] = useState("all");
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<string | null>(null);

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
        setHeld(
          Array.from(new Set(
            rows
              .filter((h) => h.asset_type === "Equity" || h.stock_details)
              .map((h) => baseTicker(h.stock_details?.ticker || h.ticker))
              .filter(Boolean)
          ))
        );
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

  const pool = useMemo(() => {
    if (!data) return [];
    if (universe === "all") return data.companies;
    const list = universe === "portfolio" ? held : watch;
    return (list ?? []).map((t) => byTicker.get(t)).filter((c): c is Company => !!c);
  }, [data, universe, held, watch, byTicker]);

  // holdings / watchlist names with no SEC 10-Q data (foreign filers, ETFs, non-S&P)
  const uncovered = useMemo(() => {
    if (universe === "all") return [];
    const list = universe === "portfolio" ? held : watch;
    return (list ?? []).filter((t) => !byTicker.has(t)).sort();
  }, [universe, held, watch, byTicker]);

  const rows = useMemo(() => {
    const s = q.trim().toLowerCase();
    return pool
      .filter((c) => !s || c.ticker.toLowerCase().includes(s) || c.name.toLowerCase().includes(s))
      .filter((c) => code === "all" || c.flags.some((f) => f.code === code))
      .filter((c) => !onlyNew || c.flags.some((f) => f.new))
      .filter((c) => !onlyFlagged || c.flags.length > 0 || universe !== "all")
      .sort((a, b) => b.score - a.score || a.ticker.localeCompare(b.ticker));
  }, [pool, q, code, onlyNew, onlyFlagged, universe]);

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

  const rules = data.rules;
  const flagged = pool.filter((c) => c.flags.length);
  const highs = pool.reduce((n, c) => n + c.flags.filter((f) => f.level === "high").length, 0);
  const fresh = pool.filter((c) => c.flags.some((f) => f.new) && (daysAgo(c.filed) ?? 999) <= 45);
  const loadingList = universe !== "all" && (universe === "portfolio" ? held : watch) === null;

  return (
    <div className="max-w-7xl mx-auto pb-12 space-y-4">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-slate-900 dark:text-white flex items-center gap-2">
            <AlertTriangle className="w-5 h-5 text-amber-500" />
            Red Flags contábeis
          </h1>
          <p className="text-[13px] text-slate-500 dark:text-slate-400 mt-0.5">
            Recebíveis, estoques, receita diferida, backlog, depreciação e qualidade do lucro, a partir dos 10-Q/10-K na SEC.
            Atualizado toda noite · {formatRelative(data.generated_at)}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Segmented
            value={universe}
            onChange={(u) => { setUniverse(u); setOpen(null); }}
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

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <Kpi label="Empresas cobertas" value={loadingList ? "…" : String(pool.length)} sub={uncovered.length ? `${uncovered.length} sem dados SEC` : undefined} />
        <Kpi label="Com algum flag" value={String(flagged.length)} sub={pool.length ? `${Math.round((100 * flagged.length) / pool.length)}% do universo` : undefined} />
        <Kpi label="Flags altos" value={String(highs)} tone={highs ? "down" : null} />
        <Kpi label="Novos no último filing" value={String(fresh.length)} sub="arquivados nos últimos 45 dias" tone={fresh.length ? "down" : null} />
      </div>

      <Card
        title="Empresas"
        subtitle={`${rows.length} de ${pool.length} · último trimestre reportado de cada empresa vs o mesmo trimestre um ano antes`}
        right={
          <div className="flex flex-wrap items-center gap-2 text-[12.5px]">
            <label className="inline-flex items-center gap-1.5 text-slate-600 dark:text-slate-300">
              <input type="checkbox" checked={onlyNew} onChange={(e) => setOnlyNew(e.target.checked)} />
              Só novos
            </label>
            {universe === "all" && (
              <label className="inline-flex items-center gap-1.5 text-slate-600 dark:text-slate-300">
                <input type="checkbox" checked={onlyFlagged} onChange={(e) => setOnlyFlagged(e.target.checked)} />
                Só com flag
              </label>
            )}
            <select
              value={code}
              onChange={(e) => setCode(e.target.value)}
              className="rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-300 px-2 py-1.5"
            >
              <option value="all">Todos os flags</option>
              {Object.entries(rules).map(([k, r]) => <option key={k} value={k}>{r.title}</option>)}
            </select>
            <label className="relative">
              <Search className="w-3.5 h-3.5 absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
              <input
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder="Ticker ou nome"
                className="pl-7 pr-2 py-1.5 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-800 dark:text-slate-200 w-40"
              />
            </label>
          </div>
        }
        foot={
          uncovered.length > 0 && (
            <>Sem dados de 10-Q na SEC (ETFs, empresas estrangeiras com 20-F/IFRS, fora do S&amp;P 500): {uncovered.join(", ")}.</>
          )
        }
      >
        <div className="overflow-auto max-h-[720px] px-2">
          <table className="w-full text-[12.5px]">
            <thead className="sticky top-0 bg-white dark:bg-slate-900 z-10 text-slate-500 text-[11px] uppercase tracking-wider">
              <tr>
                <th className="px-2 py-2 text-left font-medium">Empresa</th>
                <th className="px-2 py-2 text-left font-medium">Tri</th>
                <th className="px-2 py-2 text-left font-medium">Arquivado</th>
                <th className="px-2 py-2 text-right font-medium" title="Alto = 2, atenção = 1">Score</th>
                <th className="px-2 py-2 text-left font-medium">Flags</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((c) => {
                const isOpen = open === c.ticker;
                const ago = daysAgo(c.filed);
                return (
                  <Fragment key={c.ticker}>
                    <tr
                      onClick={() => setOpen(isOpen ? null : c.ticker)}
                      className="border-t border-slate-100 dark:border-slate-800 hover:bg-slate-50 dark:hover:bg-slate-800/50 cursor-pointer align-top"
                    >
                      <td className="px-2 py-2 whitespace-nowrap">
                        <span className="inline-flex items-center gap-1">
                          {isOpen ? <ChevronDown className="w-3.5 h-3.5 text-slate-400" /> : <ChevronRight className="w-3.5 h-3.5 text-slate-400" />}
                          <span className="font-semibold text-slate-900 dark:text-white">{c.ticker}</span>
                          <span className="text-slate-500 dark:text-slate-400 truncate max-w-[220px]">{c.name}</span>
                        </span>
                      </td>
                      <td className="px-2 py-2 text-slate-600 dark:text-slate-300">{c.last_quarter}</td>
                      <td className="px-2 py-2 text-slate-600 dark:text-slate-300 whitespace-nowrap">
                        {c.filed ?? "–"}
                        {ago !== null && ago <= 14 && <span className="ml-1 text-[10.5px] text-sky-600 dark:text-sky-400">({ago} d)</span>}
                      </td>
                      <td className="px-2 py-2 text-right tabular-nums font-semibold text-slate-900 dark:text-white">{c.score || "–"}</td>
                      <td className="px-2 py-2">
                        <div className="flex flex-wrap gap-1">
                          {c.flags.length === 0 && <span className="text-slate-400">nenhum</span>}
                          {c.flags.map((f) => <Chip key={f.code} f={f} title={rules[f.code]?.title ?? f.code} />)}
                        </div>
                      </td>
                    </tr>
                    {isOpen && (
                      <tr className="bg-slate-50/60 dark:bg-slate-800/30">
                        <td colSpan={5} className="px-4 py-3">
                          <Detail c={c} rules={rules} />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
              {rows.length === 0 && (
                <tr>
                  <td colSpan={5} className="px-2 py-6 text-center text-slate-400">
                    {loadingList ? "Carregando a lista…" : "Nenhuma empresa com esses filtros."}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </Card>

      <Card title="O que cada flag verifica" subtitle="Último trimestre contra o mesmo trimestre um ano antes, para tirar a sazonalidade">
        <dl className="grid grid-cols-1 md:grid-cols-2 gap-x-6 gap-y-2.5 px-2 pb-2 text-[12.5px]">
          {Object.entries(rules).map(([k, r]) => (
            <div key={k}>
              <dt className="font-semibold text-slate-800 dark:text-slate-200">{r.title}</dt>
              <dd className="text-slate-500 dark:text-slate-400">{r.rule}</dd>
            </div>
          ))}
        </dl>
      </Card>

      <footer className="text-[11.5px] text-slate-500 dark:text-slate-400 leading-relaxed max-w-4xl">
        Fonte: SEC EDGAR XBRL (10-Q e 10-K), os mesmos dados da página S&amp;P 500. Trimestres fiscais mapeados para o
        trimestre-calendário. &ldquo;Novo&rdquo; = o flag aparece no último trimestre e não aparecia no anterior. Os sinais são
        quantitativos: o motivo (prazo estendido por contrato, aquisição, mudança de estimativa) está nas notas do filing.
        Bancos e seguradoras não têm os testes de caixa e de estoque. Empresas fora do S&amp;P 500 e estrangeiras (20-F) ainda
        não entram.
      </footer>
    </div>
  );
}

function Detail({ c, rules }: { c: Company; rules: Payload["rules"] }) {
  const shown = SERIES.filter((s) => (c.series[s.key] ?? []).some((v) => v !== null));
  return (
    <div className="space-y-3">
      {c.flags.length > 0 && (
        <ul className="space-y-1.5">
          {c.flags.map((f) => (
            <li key={f.code} className="text-[12.5px]">
              <span className={`font-semibold ${f.level === "high" ? "text-rose-600 dark:text-rose-400" : "text-amber-700 dark:text-amber-400"}`}>
                {rules[f.code]?.title ?? f.code}
                {f.new ? " (novo)" : ""}:
              </span>{" "}
              <span className="text-slate-700 dark:text-slate-300">{f.detail}</span>
            </li>
          ))}
        </ul>
      )}
      <div className="overflow-x-auto">
        <table className="text-[12px] tabular-nums">
          <thead className="text-slate-500 text-[11px]">
            <tr>
              <th className="pr-4 py-1 text-left font-medium">{c.sector}</th>
              {c.q.map((q, i) => (
                <th key={q} className={`px-2 py-1 text-right font-medium ${i === c.q.length - 1 ? "text-slate-900 dark:text-white" : ""}`}>{q}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((s) => (
              <tr key={s.key} className="border-t border-slate-200/70 dark:border-slate-700/60">
                <td className="pr-4 py-1 text-slate-600 dark:text-slate-300 whitespace-nowrap" title={s.hint}>{s.label}</td>
                {(c.series[s.key] ?? []).map((v, i) => (
                  <td key={i} className={`px-2 py-1 text-right ${i === c.q.length - 1 ? "font-semibold text-slate-900 dark:text-white" : "text-slate-600 dark:text-slate-400"}`}>
                    {fmt(s.fmt, v)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <a
        href={`https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&ticker=${encodeURIComponent(c.ticker)}&type=10-&dateb=&owner=include&count=40`}
        target="_blank"
        rel="noreferrer"
        className="inline-block text-[12px] text-sky-600 dark:text-sky-400 hover:underline"
      >
        Abrir filings na SEC ↗
      </a>
    </div>
  );
}
