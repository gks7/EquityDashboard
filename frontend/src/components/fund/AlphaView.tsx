"use client";

/**
 * IGF TR — retorno do fundo contra o neutro (BMA3070 Index = 30% B500T + 70% US Agg, rebalanceado
 * todo mês). Cascata do neutro até a cota, alpha mês a mês e a tabela mensal.
 *
 * Os meses vêm prontos do motor (payload.alpha.rows, backend/finance/perf/alpha.py), já encadeados
 * dia a dia por Carino. Aqui os meses são encadeados do mesmo jeito para o período escolhido, de
 * modo que as parcelas somam exatamente a diferença entre a cota e o neutro.
 */
import { useMemo, useState } from "react";
import {
  ResponsiveContainer, BarChart, Bar, ComposedChart, Line, Cell, XAxis, YAxis, CartesianGrid, Tooltip, ReferenceLine,
} from "recharts";

export interface AlphaRow {
  m: string; fund: number; bench: number; alloc: number; sel_eq: number; sel_fi: number; rep: number; other: number;
  eq_bm: number; fi_bm: number; eq_r: number; fi_r: number; w_eq: number; w_fi: number; est: boolean; days: number;
}
export interface AlphaData {
  rows: AlphaRow[]; info: string[]; neutral: string; last_close?: string | null;
  legs?: { eq: string; fi: string; w_eq: number };
}

const MES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"];
const pct = (v: number | null | undefined, d = 2) => v == null || !isFinite(v) ? "–" : `${v > 0 ? "+" : ""}${(v * 100).toFixed(d).replace(".", ",")}%`;
const pp = (v: number | null | undefined, d = 2) => v == null || !isFinite(v) ? "–" : `${v > 0 ? "+" : ""}${(v * 100).toFixed(d).replace(".", ",")}`;
const dBR = (s?: string | null) => s ? `${s.slice(8, 10)}/${s.slice(5, 7)}/${s.slice(0, 4)}` : "";
const mon = (m: string) => `${MES[+m.slice(5, 7) - 1]}/${m.slice(2, 4)}`;
const tone = (v: number | null | undefined) => v == null ? "" : v > 0 ? "text-emerald-600 dark:text-emerald-400" : v < 0 ? "text-rose-600 dark:text-rose-400" : "";

const card = "rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-[#111827] shadow-sm";
const seg = (on: boolean) => `px-3 py-1.5 text-xs font-semibold rounded-md transition-all ${on ? "bg-white dark:bg-[#111827] text-slate-900 dark:text-white shadow-sm" : "text-slate-500 hover:text-slate-700 dark:hover:text-slate-300"}`;
const segWrap = "flex flex-wrap items-center gap-1 bg-slate-100 dark:bg-slate-800 p-1 rounded-lg";
const h2 = "text-sm sm:text-base font-bold text-slate-900 dark:text-white";
const tip = { fontSize: 12, borderRadius: 8 };
const axis = { fontSize: 11, fill: "#94a3b8" };

const C = { alloc: "#3b82f6", sel_eq: "#f97316", sel_fi: "#14b8a6", fees: "#94a3b8", total: "#64748b", POS: "#10b981", NEG: "#f43f5e" };
const EFF = ["alloc", "sel_eq", "sel_fi", "rep", "other"] as const;
type Eff = typeof EFF[number];
const LABEL: Record<string, string> = { alloc: "Alocação", sel_eq: "Seleção em ações", sel_fi: "Seleção em renda fixa", fees: "Taxas, caixa e outros" };

/** Carino: compounded returns over the months and each effect scaled so the effects add up to fund − neutral. */
function link(rows: AlphaRow[]) {
  const k = (a: number, b: number) => Math.abs(a - b) > 1e-12 ? (Math.log1p(a) - Math.log1p(b)) / (a - b) : 1 / (1 + a);
  const Rp = rows.reduce((p, r) => p * (1 + r.fund), 1) - 1, Rb = rows.reduce((p, r) => p * (1 + r.bench), 1) - 1;
  const K = k(Rp, Rb);
  const e = Object.fromEntries(EFF.map(x => [x, rows.reduce((s, r) => s + r[x] * k(r.fund, r.bench) / K, 0)])) as Record<Eff, number>;
  return { fund: Rp, bench: Rb, ...e, alpha: e.alloc + e.sel_eq + e.sel_fi, fees: e.other + e.rep };
}

export default function AlphaView({ alpha, asof }: { alpha?: AlphaData; asof: string }) {
  const rows = useMemo(() => alpha?.rows ?? [], [alpha]);
  const years = useMemo(() => [...new Set(rows.map(r => r.m.slice(0, 4)))].sort().reverse(), [rows]);
  const [per, setPer] = useState<string>(asof.slice(0, 4));
  const sel = useMemo(() => per === "12m" ? rows.slice(-12) : per === "inicio" ? rows : rows.filter(r => r.m.startsWith(per)), [rows, per]);

  if (!alpha || !rows.length) {
    return (
      <div className={`${card} p-4 sm:p-5`}>
        <h2 className={h2}>Retorno vs neutro (BMA3070)</h2>
        <p className="text-sm text-slate-500 mt-2">{alpha?.info?.[0] ?? "Decomposição ainda não calculada: clique em Recalcular."}</p>
      </div>
    );
  }
  const T = link(sel);
  const est = sel.some(r => r.est);
  const span = sel.length ? `${mon(sel[0].m)} a ${mon(sel[sel.length - 1].m)}` : "";

  const steps: { l: string; v: number; total?: boolean; c: string }[] = [
    { l: "Neutro (BMA3070)", v: T.bench, total: true, c: "#94a3b8" },
    { l: "Alocação", v: T.alloc, c: C.alloc },
    { l: "Seleção ações", v: T.sel_eq, c: C.sel_eq },
    { l: "Seleção RF", v: T.sel_fi, c: C.sel_fi },
    { l: "Taxas e outros", v: T.fees, c: C.fees },
    { l: "Cota", v: T.fund, total: true, c: "#3b82f6" },
  ];
  let run = 0;
  const wf = steps.map(s => {
    const r = s.total ? [0, s.v * 100] : [run * 100, (run + s.v) * 100];
    run = s.total ? s.v : run + s.v;
    return { l: s.l, r, v: s.v, c: s.c, neg: !s.total && s.v < 0, total: !!s.total };
  });
  const lo = Math.min(0, ...wf.flatMap(d => d.r)), hi = Math.max(0, ...wf.flatMap(d => d.r));
  const pad = Math.max(0.2, (hi - lo) * 0.08);
  const dom: [number, number] = [Math.floor((lo - pad) * 2) / 2, Math.ceil((hi + pad) * 2) / 2];
  const mo = sel.map(r => ({ m: mon(r.m) + (r.est ? "*" : ""), alloc: r.alloc * 100, sel_eq: r.sel_eq * 100, sel_fi: r.sel_fi * 100, alpha: (r.alloc + r.sel_eq + r.sel_fi) * 100 }));
  const kpis = [
    { l: "Neutro (BMA3070)", v: T.bench, sub: "30% ações EUA + 70% US Agg" },
    { l: "Cota", v: T.fund, sub: `diferença ${pp(T.fund - T.bench)} p.p.` },
    { l: "Alpha antes de taxas", v: T.alpha, sub: "alocação + seleção", pp: true },
    { l: "Taxas, caixa e outros", v: T.fees, sub: "adm., performance, despesas", pp: true },
  ];

  return (
    <div className="space-y-5 sm:space-y-6">
      <div className={`${card} p-4 sm:p-5`}>
        <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
          <h2 className={h2}>Retorno vs neutro <span className="font-normal text-slate-500">{span}{est ? " · *estimado" : ""}</span></h2>
          <div className={segWrap}>
            {years.map(y => <button key={y} onClick={() => setPer(y)} className={seg(per === y)}>{y}</button>)}
            <button onClick={() => setPer("12m")} className={seg(per === "12m")}>12 meses</button>
            <button onClick={() => setPer("inicio")} className={seg(per === "inicio")}>Início</button>
          </div>
        </div>

        <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 mb-5">
          {kpis.map(k => (
            <div key={k.l} className="rounded-lg bg-slate-50 dark:bg-slate-800/50 p-3">
              <div className="text-[11px] uppercase tracking-wide text-slate-500">{k.l}</div>
              <div className={`text-xl font-bold tabular-nums ${k.pp ? tone(k.v) : "text-slate-900 dark:text-white"}`}>{k.pp ? `${pp(k.v)} p.p.` : pct(k.v)}</div>
              <div className="text-[11px] text-slate-500">{k.sub}</div>
            </div>
          ))}
        </div>

        <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
          <div>
            <div className="text-xs text-slate-500 mb-1">Do neutro até a cota (p.p.)</div>
            <div className="h-64">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={wf} margin={{ top: 16, right: 8, left: 0, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#94a3b833" vertical={false} />
                  <XAxis dataKey="l" tick={{ ...axis, fontSize: 10 }} interval={0} />
                  <YAxis tick={axis} width={36} domain={dom} allowDataOverflow tickFormatter={(v: number) => v.toFixed(1).replace(".", ",")} />
                  <Tooltip formatter={(_v, _n, p) => { const d = (p as { payload?: { v: number; total: boolean } }).payload; return [d ? (d.total ? pct(d.v) : `${pp(d.v)} p.p.`) : "", ""]; }} contentStyle={tip} />
                  <ReferenceLine y={0} stroke="#94a3b8" />
                  <Bar dataKey="r" radius={3} isAnimationActive={false}>
                    {wf.map((d, i) => <Cell key={i} fill={d.c} fillOpacity={d.neg ? 0.55 : 1} />)}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </div>
            <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-500 mt-1">
              {wf.map(d => <span key={d.l}>{d.l}: <span className={`tabular-nums ${d.total ? "text-slate-700 dark:text-slate-200" : tone(d.v)}`}>{d.total ? pct(d.v) : pp(d.v)}</span></span>)}
            </div>
          </div>
          <div>
            <div className="text-xs text-slate-500 mb-1">Alpha por mês, antes de taxas (p.p.)</div>
            <div className="h-64">
              <ResponsiveContainer width="100%" height="100%">
                <ComposedChart data={mo} stackOffset="sign" margin={{ top: 16, right: 8, left: 0, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#94a3b833" vertical={false} />
                  <XAxis dataKey="m" tick={axis} interval={sel.length > 14 ? "preserveStartEnd" : 0} />
                  <YAxis tick={axis} width={36} tickFormatter={(v: number) => v.toFixed(1).replace(".", ",")} />
                  <Tooltip formatter={(v, n) => [`${pp(Number(v) / 100)} p.p.`, n === "alpha" ? "Alpha do mês" : LABEL[String(n)]]} contentStyle={tip} />
                  <ReferenceLine y={0} stroke="#94a3b8" />
                  <Bar dataKey="alloc" stackId="a" fill={C.alloc} maxBarSize={22} isAnimationActive={false} />
                  <Bar dataKey="sel_eq" stackId="a" fill={C.sel_eq} maxBarSize={22} isAnimationActive={false} />
                  <Bar dataKey="sel_fi" stackId="a" fill={C.sel_fi} maxBarSize={22} isAnimationActive={false} />
                  <Line dataKey="alpha" stroke={C.total} strokeWidth={2} dot={{ r: 2.5 }} isAnimationActive={false} />
                </ComposedChart>
              </ResponsiveContainer>
            </div>
            <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-500 mt-1">
              {(["alloc", "sel_eq", "sel_fi"] as const).map(k => <span key={k} className="inline-flex items-center gap-1"><span className="w-2.5 h-2.5 rounded-sm" style={{ background: C[k] }} />{LABEL[k]}</span>)}
              <span className="inline-flex items-center gap-1"><span className="w-3 h-0.5" style={{ background: C.total }} />Alpha do mês</span>
            </div>
          </div>
        </div>
      </div>

      <div className={`${card} p-4 sm:p-5`}>
        <h2 className={`${h2} mb-3`}>Mês a mês <span className="font-normal text-slate-500">(retornos em %, parcelas em p.p. da cota)</span></h2>
        <div className="overflow-x-auto">
          <table className="w-full text-xs tabular-nums">
            <thead className="text-slate-500">
              <tr>
                {["Mês", "Cota", "Neutro", "Diferença", "Alocação", "Seleção ações", "Seleção RF", "Taxas e outros", "Peso ações", "Livro ações", "Índice ações", "Livro RF", "US Agg"].map(h =>
                  <th key={h} className={`px-1.5 py-1.5 font-medium font-sans ${h === "Mês" ? "text-left" : "text-right"}`}>{h}</th>)}
              </tr>
            </thead>
            <tbody>
              {sel.map(r => (
                <tr key={r.m} className="border-b border-slate-100 dark:border-slate-800/60">
                  <td className="px-1.5 py-1 font-sans">{mon(r.m)}{r.est ? "*" : ""}</td>
                  <td className={`px-1.5 py-1 text-right font-semibold ${tone(r.fund)}`}>{pct(r.fund)}</td>
                  <td className={`px-1.5 py-1 text-right ${tone(r.bench)}`}>{pct(r.bench)}</td>
                  <td className={`px-1.5 py-1 text-right ${tone(r.fund - r.bench)}`}>{pp(r.fund - r.bench)}</td>
                  <td className={`px-1.5 py-1 text-right ${tone(r.alloc)}`}>{pp(r.alloc)}</td>
                  <td className={`px-1.5 py-1 text-right ${tone(r.sel_eq)}`}>{pp(r.sel_eq)}</td>
                  <td className={`px-1.5 py-1 text-right ${tone(r.sel_fi)}`}>{pp(r.sel_fi)}</td>
                  <td className={`px-1.5 py-1 text-right ${tone(r.other + r.rep)}`}>{pp(r.other + r.rep)}</td>
                  <td className="px-1.5 py-1 text-right text-slate-500">{pct(r.w_eq, 0).replace("+", "")}</td>
                  <td className={`px-1.5 py-1 text-right ${tone(r.eq_r)}`}>{pct(r.eq_r)}</td>
                  <td className={`px-1.5 py-1 text-right ${tone(r.eq_bm)}`}>{pct(r.eq_bm)}</td>
                  <td className={`px-1.5 py-1 text-right ${tone(r.fi_r)}`}>{pct(r.fi_r)}</td>
                  <td className={`px-1.5 py-1 text-right ${tone(r.fi_bm)}`}>{pct(r.fi_bm)}</td>
                </tr>
              ))}
              <tr className="bg-slate-50 dark:bg-slate-800/50 font-semibold">
                <td className="px-1.5 py-1 font-sans">Período</td>
                <td className={`px-1.5 py-1 text-right ${tone(T.fund)}`}>{pct(T.fund)}</td>
                <td className={`px-1.5 py-1 text-right ${tone(T.bench)}`}>{pct(T.bench)}</td>
                <td className={`px-1.5 py-1 text-right ${tone(T.fund - T.bench)}`}>{pp(T.fund - T.bench)}</td>
                <td className={`px-1.5 py-1 text-right ${tone(T.alloc)}`}>{pp(T.alloc)}</td>
                <td className={`px-1.5 py-1 text-right ${tone(T.sel_eq)}`}>{pp(T.sel_eq)}</td>
                <td className={`px-1.5 py-1 text-right ${tone(T.sel_fi)}`}>{pp(T.sel_fi)}</td>
                <td className={`px-1.5 py-1 text-right ${tone(T.fees)}`}>{pp(T.fees)}</td>
                <td colSpan={5} />
              </tr>
            </tbody>
          </table>
        </div>
        <div className="text-[11px] text-slate-500 mt-3 space-y-1">
          <p><b>Neutro</b> = BMA3070 Index: 30% B500T (ações EUA, com dividendos) + 70% US Aggregate, rebalanceado todo mês. <b>Alocação</b> = ganho ou perda por ter pesos diferentes de 30/70 (o caixa conta como 0% no neutro e rende SOFR). <b>Seleção</b> = quanto o nosso livro de ações e o de renda fixa renderam acima do índice da própria classe, no peso que o fundo tinha. A seleção em renda fixa inclui a aposta em high yield contra o US Agg.</p>
          <p><b>Taxas e outros</b> = cota menos o resto: taxa de administração, provisão de performance, despesas, rendimento do caixa contra o SOFR, dividendos de ações que só entram na cota oficial do mês e ajustes entre o motor e a cota do administrador. Não é só taxa. Inclui também a diferença entre o BMA3070 e a réplica 30/70 pelas duas pernas ({pp(T.rep)} p.p. no período).</p>
          <p>Calculado dia a dia e encadeado (Carino): as parcelas somam exatamente a diferença entre a cota e o neutro.{alpha.last_close && rows.some(r => r.est) ? ` *Meses depois de ${dBR(alpha.last_close)} usam IVV e AGG (com dividendos) no lugar dos índices Bloomberg.` : ""}</p>
          {alpha.info.filter(t => !t.startsWith("Depois de")).map((t, i) => <p key={i} className="text-amber-600 dark:text-amber-400">{t}</p>)}
        </div>
      </div>
    </div>
  );
}
