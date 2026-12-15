"""
Daily ingestion for the Druck page (/druck): the indicators Stanley
Druckenmiller watches (liquidity, Fed/rates, credit, FX, commodities,
market internals, inflation, fiscal), from FRED + Yahoo Finance.

For each indicator it computes 1/3/6/12-month changes, a 3-month trend
signal adjusted by whether "up" is good for risk assets, an inflection flag
(last month against the 6-month trend) and the 10y percentile.

Uses the FRED API when FRED_API_KEY is set (CI), else the public
fredgraph.csv endpoint.

Usage:
    python backend/scripts/fetch_druck_data.py [out_path]

Default out_path: frontend/public/data/druck.json
"""
from __future__ import annotations

import io
import json
import os
import sys
import time
import datetime as dt
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = ROOT / "frontend" / "public" / "data" / "druck.json"
START = "2013-01-01"
UA = {"User-Agent": "curl/8.4.0"}  # fredgraph resets browser-like UAs
FRED_KEY = os.environ.get("FRED_API_KEY", "").strip()

# ---------------------------------------------------------------- blocos
BLOCKS = [
    ("liq", "Liquidez",
     "A variável que ele põe acima dos lucros: quando Fed e bancos centrais injetam, os ativos sobem; quando drenam, o vento vira."),
    ("juros", "Fed e juros",
     "O preço do dinheiro e o que o mercado espera do Fed nos próximos 12 a 24 meses."),
    ("credito", "Crédito",
     "Spreads e oferta de crédito costumam virar antes das ações."),
    ("fx", "Dólar e câmbio",
     "Dólar forte aperta a liquidez global. Ele começou a carreira operando moedas."),
    ("latam", "Moedas da América Latina",
     "O real contra os vizinhos, em unidades por dólar: subindo = moeda local perdendo valor. Só contexto, fora do placar."),
    ("cmd", "Commodities e ativos reais",
     "Cobre como termômetro de crescimento; ouro e bitcoin como termômetro de confiança na moeda e de liquidez."),
    ("mkt", "Leitura interna do mercado",
     "O mercado como economista: quem lidera (cíclicos, semis, construtoras, transportes) e quão ampla é a alta."),
    ("global", "Bolsas pelo mundo",
     "ETFs de país em dólar (inclui o efeito câmbio). Só contexto, fora do placar."),
    ("setores", "Setores do S&P 500 (GICS)",
     "Um SPDR por setor GICS. Quem lidera e quem fica para trás. Só contexto, fora do placar."),
    ("inf", "Inflação",
     "Inflação subindo amarra o Fed e encurta o ciclo de liquidez."),
    ("fiscal", "Fiscal",
     "Déficit e emissão de Treasuries pressionam o term premium e o juro longo."),
]

# unit -> modo de variação: pct (%), bp, pp, abs (US$ bi)
CHG_MODE = {"rate": "bp", "spread": "bp", "yoy": "pp", "pct_net": "pp",
            "pct_gdp": "pp", "usd_bn": "abs", "usd_tn": "pct", "px": "pct",
            "ratio": "pct", "gap": "pp", "idx": "num"}


def I(**k):
    k.setdefault("pol", 0)
    k.setdefault("dec", 2)
    k.setdefault("pre", "")
    k.setdefault("src", "fred")
    return k


IND = [
    # Liquidez
    I(id="netliq", block="liq", name="Liquidez líquida do Fed", src="calc", unit="usd_tn", pol=1,
      why="Balanço do Fed − conta do Tesouro (TGA) − reverse repo. É o que de fato fica no sistema; a série que mais acompanha o S&P desde 2020."),
    I(id="WALCL", block="liq", name="Balanço do Fed", unit="usd_tn", scale=1e-6, pol=1,
      why="QE expande, QT contrai. A tendência importa mais que o nível."),
    I(id="RRPONTSYD", block="liq", name="Reverse repo (RRP)", unit="usd_bn", dec=0, pol=-1,
      why="Caixa estacionado no Fed. Quando cai, esse dinheiro volta ao mercado; perto de zero, o colchão acabou."),
    I(id="WTREGEN", block="liq", name="Conta do Tesouro (TGA)", unit="usd_bn", scale=1e-3, dec=0, pol=-1,
      why="Tesouro enchendo a TGA (ex.: após teto da dívida) drena reservas dos bancos."),
    I(id="M2SL", block="liq", name="M2 EUA (a/a)", unit="yoy", tf="yoy", dec=1, pol=1,
      why="Crescimento da base monetária ampla. Ele comparou M2 negativo em 2022–23 a um sinal raro de aperto."),
    I(id="g3bs", block="liq", name="Balanço Fed + BCE + BoJ", src="calc", unit="usd_tn", dec=1, pol=1,
      why="Liquidez global em dólares. Inclui o efeito câmbio: dólar forte encolhe o balanço de BCE e BoJ medido em US$."),
    I(id="m2ip", block="liq", name="M2 − produção industrial (a/a)", src="calc", unit="gap", dec=1, pol=1,
      why="Dinheiro criado além do que a economia real absorve. Quando o M2 cresce bem acima da produção, o excesso tende a ir para ativos financeiros."),
    # Juros
    I(id="DFF", block="juros", name="Fed funds efetivo", unit="rate", pol=-1,
      why="O juro de política. Ciclo de alta drena liquidez; de corte, devolve."),
    I(id="DGS2", block="juros", name="Treasury 2 anos", unit="rate", pol=-1,
      why="O melhor resumo do que o mercado espera do Fed. Caindo = cortes sendo precificados."),
    I(id="DFII10", block="juros", name="Juro real 10 anos (TIPS)", unit="rate", pol=-1,
      why="Juro real negativo foi o combustível de 2020–21; subida rápida de juro real é o que mais machuca múltiplos."),
    I(id="DGS10", block="juros", name="Treasury 10 anos", unit="rate",
      why="Contexto. Juro longo subindo com Fed cortando é sinal de problema fiscal ou de inflação."),
    I(id="T10Y2Y", block="juros", name="Curva 10a − 2a", unit="spread",
      why="Inversão sinaliza aperto; a reinclinação vinda de inversão costuma coincidir com a recessão, não com o fim do risco."),
    I(id="T10Y3M", block="juros", name="Curva 10a − 3m", unit="spread",
      why="A versão da curva com melhor histórico como preditor de recessão."),
    I(id="ngdpff", block="juros", name="PIB nominal (a/a) − Fed funds", src="calc", unit="gap", dec=1, pol=1,
      why="O teste dele de 2003: Fed a 1% com o PIB nominal crescendo muito mais = dinheiro barato demais. Gap positivo e subindo = política frouxa; perto de zero ou negativo = Fed apertado de verdade."),
    I(id="IEF", block="juros", name="Treasury 7–10 anos (IEF)", src="yf", unit="px", dec=2, pre="US$ ",
      why="ETF da iShares de Treasuries de 7 a 10 anos. Preço sobe quando o juro cai: cada 1 pp no juro move o preço em cerca de duration % no sentido oposto."),
    I(id="VGIT", block="juros", name="Treasury intermediário 3–10 anos (VGIT)", src="yf", unit="px", dec=2, pre="US$ ",
      why="ETF da Vanguard de Treasuries de 3 a 10 anos. Mais curto que o IEF, logo menos sensível ao juro: cada 1 pp move o preço em cerca de duration %."),
    # Crédito
    I(id="BAMLH0A0HYM2", block="credito", name="Spread high yield", unit="spread", pol=-1,
      why="O alarme mais rápido. Spreads abrindo com bolsa subindo é divergência que ele não ignora."),
    I(id="BAMLC0A0CM", block="credito", name="Spread grau de investimento", unit="spread", pol=-1,
      why="Custo de financiamento das empresas grandes."),
    I(id="cccbb", block="credito", name="Spread CCC − BB", src="calc", unit="spread", pol=-1,
      why="Prêmio do pior crédito sobre o melhor do high yield. Muito comprimido = investidor aceitando qualquer papel, como na emissão de 2015 que ele criticou; abrindo = a ponta fraca já sente."),
    I(id="DRTSCILM", block="credito", name="Bancos apertando crédito (SLOOS)", unit="pct_net", dec=1, pol=-1,
      why="% líquido de bancos endurecendo crédito a empresas. Pesquisa trimestral; antecede investimento e emprego."),
    I(id="BUSLOANS", block="credito", name="Empréstimos C&I (a/a)", unit="yoy", tf="yoy", dec=1, pol=1,
      why="Se o crédito bancário está de fato chegando às empresas."),
    I(id="debtprof", block="credito", name="Dívida corporativa / lucro (anos)", src="calc", unit="ratio", dec=1, pol=-1,
      why="Dívida das empresas não financeiras sobre o lucro anual depois de impostos. Dívida crescendo mais que o lucro foi o alerta dele em 2015–18. Fonte: Fed (Z.1) e BEA, trimestral."),
    I(id="spnetdebt", block="credito", name="Emissão líquida de dívida, S&P 500 (12m)", src="calc", unit="usd_bn", dec=0,
      why="Dívida emitida menos amortizada pelas empresas do S&P nos últimos 4 trimestres (SEC, mesma base da página S&P 500). Contexto: emissão forte é crédito disponível; em excesso, sinal de fim de ciclo."),
    I(id="KRE/SPY", block="credito", name="Bancos regionais vs S&P", src="ratio", a="KRE", b="SPY", unit="ratio", dec=3, pol=1,
      why="Termômetro de estresse bancário (2023). Bancos fracos = crédito mais curto à frente."),
    # Câmbio
    I(id="DX-Y.NYB", block="fx", name="Índice do dólar (DXY)", src="yf", unit="px", dec=1, pol=-1,
      why="Dólar subindo aperta quem tem dívida em dólar e encolhe a liquidez global."),
    I(id="JPY=X", block="fx", name="USD/JPY", src="yf", unit="px", dec=1,
      why="Iene é a moeda de funding do carry trade; valorização brusca do iene (USD/JPY caindo rápido) desmonta posições alavancadas."),
    I(id="EURUSD=X", block="fx", name="EUR/USD", src="yf", unit="px", dec=4,
      why="O cruzamento mais líquido do mundo e o maior peso do DXY (~58%). Subindo = dólar fraco; reflete o diferencial Fed × BCE. Fora do placar para não contar o dólar duas vezes."),
    I(id="CEW", block="fx", name="Moedas emergentes (CEW)", src="yf", unit="px", dec=2, pre="US$ ", pol=1,
      why="Cesta de moedas emergentes. Subindo = dólar fraco e apetite a risco global."),
    # América Latina (Yahoo "XXX=X" = unidades da moeda por US$)
    I(id="BRL=X", block="latam", name="USD/BRL (real)", src="yf", unit="px", dec=4,
      why="A referência. Compare a variação com a dos vizinhos para separar o que é Brasil do que é dólar global."),
    I(id="MXN=X", block="latam", name="USD/MXN (peso mexicano)", src="yf", unit="px", dec=3,
      why="A moeda emergente mais líquida da região e a mais ligada aos EUA (comércio, nearshoring)."),
    I(id="CLP=X", block="latam", name="USD/CLP (peso chileno)", src="yf", unit="px", dec=1,
      why="Muito ligado ao cobre e à China."),
    I(id="COP=X", block="latam", name="USD/COP (peso colombiano)", src="yf", unit="px", dec=0,
      why="Ligado ao petróleo e ao risco fiscal colombiano."),
    I(id="PEN=X", block="latam", name="USD/PEN (sol peruano)", src="yf", unit="px", dec=3,
      why="Banco central que intervém muito: a moeda de menor volatilidade da região."),
    I(id="ARS=X", block="latam", name="USD/ARS (peso argentino, oficial)", src="yf", unit="px", dec=0,
      why="Câmbio oficial, com desvalorização administrada. Leia a tendência, não o dia a dia."),
    # Commodities
    I(id="HG=F", block="cmd", name="Cobre (US$/lb)", src="yf", unit="px", dec=2, pre="US$ ", pol=1,
      why="O metal mais ligado a crescimento global e investimento."),
    I(id="cuau", block="cmd", name="Razão cobre/ouro (×1000)", src="calc", unit="ratio", dec=3, pol=1,
      why="Crescimento vs medo. Costuma andar junto com o Treasury de 10 anos; divergência entre os dois merece atenção."),
    I(id="GC=F", block="cmd", name="Ouro (US$/oz)", src="yf", unit="px", dec=0, pre="US$ ",
      why="Posição que ele já declarou. Proteção contra excesso fiscal e perda de confiança nos bancos centrais."),
    I(id="CL=F", block="cmd", name="Petróleo WTI", src="yf", unit="px", dec=1, pre="US$ ",
      why="Choque de petróleo é imposto sobre o consumo e pressão sobre a inflação."),
    I(id="BTC-USD", block="cmd", name="Bitcoin", src="yf", unit="px", dec=0, pre="US$ ", pol=1,
      why="O ativo mais sensível à liquidez marginal. Ele já disse que o vê como reserva de valor."),
    # Mercado
    I(id="SPY", block="mkt", name="S&P 500 (SPY)", src="yf", unit="px", dec=0, pre="US$ ", pol=1,
      why="O resultado. O resto do bloco diz se a alta é saudável."),
    I(id="XLY/XLP", block="mkt", name="Consumo discricionário vs básico", src="ratio", a="XLY", b="XLP", unit="ratio", dec=3, pol=1,
      why="Cíclico vs defensivo. Caindo = o mercado está se protegendo antes dos dados."),
    I(id="SMH/SPY", block="mkt", name="Semicondutores vs S&P", src="ratio", a="SMH", b="SPY", unit="ratio", dec=3, pol=1,
      why="Semis lideram o ciclo nas duas direções."),
    I(id="XHB/SPY", block="mkt", name="Construtoras vs S&P", src="ratio", a="XHB", b="SPY", unit="ratio", dec=3, pol=1,
      why="Habitação é a primeira a sentir juro e a primeira a sair da recessão."),
    I(id="IYT/SPY", block="mkt", name="Transportes vs S&P", src="ratio", a="IYT", b="SPY", unit="ratio", dec=3, pol=1,
      why="Frete e logística refletem a economia física."),
    I(id="XRT/SPY", block="mkt", name="Varejo vs S&P", src="ratio", a="XRT", b="SPY", unit="ratio", dec=3, pol=1,
      why="Saúde do consumidor médio, não só do topo da pirâmide."),
    I(id="IWM/SPY", block="mkt", name="Small caps vs S&P", src="ratio", a="IWM", b="SPY", unit="ratio", dec=3, pol=1,
      why="Small caps dependem de crédito e juro curto; são as mais sensíveis à liquidez."),
    I(id="RSP/SPY", block="mkt", name="Equal weight vs S&P (amplitude)", src="ratio", a="RSP", b="SPY", unit="ratio", dec=3, pol=1,
      why="Alta concentrada em poucos nomes é alta frágil."),
    I(id="adline", block="mkt", name="Linha avanço/declínio (S&P 500)", src="calc", unit="idx", dec=0, pol=1, ma=True,
      why="Soma acumulada de ações em alta menos em queda a cada dia. Índice na máxima com a linha caindo foi o alerta dele em 2000, 2018 e nov/2026. Usa os membros atuais do S&P (viés de sobrevivência no passado)."),
    I(id="above200", block="mkt", name="% do S&P acima da média de 200 dias", src="calc", unit="pct_net", dec=0, pol=1,
      why="Quantas ações estão em tendência de alta. Índice subindo com esse número caindo = alta sustentada por poucos."),
    I(id="nhnl", block="mkt", name="Novas máximas − mínimas 52 sem. (% do S&P)", src="calc", unit="pct_net", dec=1, pol=1,
      why="Saldo de ações em máxima de 52 semanas menos em mínima, média de 10 dias. Em jan/2000 ele viu 13 máximas contra 242 mínimas com o índice no topo."),
    I(id="eygap", block="mkt", name="Lucro/preço do S&P − Treasury 10a", src="calc", unit="gap", dec=1, pol=1,
      why="Quanto a bolsa rende em lucro acima do título do governo. Em jan/2025 ele notou que era o pior em 20 anos. Lucro 12m das empresas do S&P (SEC), nível ancorado no P/L do SPY."),
    # Bolsas pelo mundo (ETFs em US$)
    I(id="EWZ", block="global", name="Brasil (EWZ)", src="yf", unit="px", dec=2, pre="US$ ",
      why="Bolsa brasileira em dólar: soma Ibovespa e câmbio."),
    I(id="EWJ", block="global", name="Japão (EWJ)", src="yf", unit="px", dec=2, pre="US$ ",
      why="Japão em dólar. Iene fraco ajuda as exportadoras mas pesa no ETF em dólar."),
    I(id="VGK", block="global", name="Europa (VGK)", src="yf", unit="px", dec=2, pre="US$ ",
      why="Europa desenvolvida (FTSE Developed Europe), em dólar."),
    I(id="EWY", block="global", name="Coreia do Sul (EWY)", src="yf", unit="px", dec=2, pre="US$ ",
      why="Pesada em semicondutores e memória (Samsung, SK Hynix): termômetro do ciclo de chips e do comércio global."),
    I(id="MCHI", block="global", name="China (MCHI)", src="yf", unit="px", dec=2, pre="US$ ",
      why="China ampla (MSCI China), inclusive ações listadas em Hong Kong."),
    I(id="EWT", block="global", name="Taiwan (EWT)", src="yf", unit="px", dec=2, pre="US$ ",
      why="Quase metade em TSMC: a ponta de produção do ciclo de IA."),
    I(id="INDA", block="global", name="Índia (INDA)", src="yf", unit="px", dec=2, pre="US$ ",
      why="A grande emergente que mais depende de fluxo doméstico."),
    I(id="EWW", block="global", name="México (EWW)", src="yf", unit="px", dec=2, pre="US$ ",
      why="O par natural do EWZ na América Latina."),
    # Setores GICS (SPDR)
    I(id="XLK", block="setores", name="Tecnologia (XLK)", src="yf", unit="px", dec=2, pre="US$ ", why="Information Technology."),
    I(id="XLC", block="setores", name="Comunicação (XLC)", src="yf", unit="px", dec=2, pre="US$ ", why="Communication Services."),
    I(id="XLY", block="setores", name="Consumo discricionário (XLY)", src="yf", unit="px", dec=2, pre="US$ ", why="Consumer Discretionary."),
    I(id="XLP", block="setores", name="Consumo básico (XLP)", src="yf", unit="px", dec=2, pre="US$ ", why="Consumer Staples."),
    I(id="XLF", block="setores", name="Financeiro (XLF)", src="yf", unit="px", dec=2, pre="US$ ", why="Financials."),
    I(id="XLV", block="setores", name="Saúde (XLV)", src="yf", unit="px", dec=2, pre="US$ ", why="Health Care."),
    I(id="XLI", block="setores", name="Industrial (XLI)", src="yf", unit="px", dec=2, pre="US$ ", why="Industrials."),
    I(id="XLE", block="setores", name="Energia (XLE)", src="yf", unit="px", dec=2, pre="US$ ", why="Energy."),
    I(id="XLB", block="setores", name="Materiais (XLB)", src="yf", unit="px", dec=2, pre="US$ ", why="Materials."),
    I(id="XLU", block="setores", name="Utilities (XLU)", src="yf", unit="px", dec=2, pre="US$ ", why="Utilities."),
    I(id="XLRE", block="setores", name="Imobiliário (XLRE)", src="yf", unit="px", dec=2, pre="US$ ", why="Real Estate."),
    # Inflação
    I(id="CPILFESL", block="inf", name="Core CPI (a/a)", unit="yoy", tf="yoy", pol=-1,
      why="O dado que o mercado mais negocia."),
    I(id="PCEPILFE", block="inf", name="Core PCE (a/a)", unit="yoy", tf="yoy", pol=-1,
      why="A medida que o Fed usa como meta."),
    I(id="CES0500000003", block="inf", name="Salário/hora (a/a)", unit="yoy", tf="yoy", dec=1, pol=-1,
      why="Inflação de salários é a parte persistente."),
    I(id="T5YIE", block="inf", name="Inflação implícita 5 anos", unit="rate", pol=-1,
      why="Expectativa de inflação negociada no mercado."),
    I(id="T5YIFR", block="inf", name="Inflação implícita 5a daqui a 5a", unit="rate", pol=-1,
      why="Se as expectativas de longo prazo se desancoram, o Fed perde margem."),
    # Fiscal
    # Monthly Treasury Statement (FRED) + Treasury Fiscal Data API; 12m sums smooth
    # the tax-calendar seasonality of single months.
    I(id="def12", block="fiscal", name="Resultado federal 12m (% PIB)", src="calc", unit="pct_gdp", dec=1,
      why="Déficit acumulado em 12 meses sobre o PIB nominal. Déficit grande fora de recessão é o tema que ele mais repete: injeta no curto prazo, cobra no longo."),
    I(id="rcpt12", block="fiscal", name="Receitas federais 12m (a/a)", src="calc", unit="yoy", dec=1,
      why="Arrecadação acumulada em 12 meses contra o ano anterior. Receita fraca costuma antecipar desaceleração da economia."),
    I(id="outl12", block="fiscal", name="Despesas federais 12m (a/a)", src="calc", unit="yoy", dec=1,
      why="Gasto acumulado em 12 meses contra o ano anterior. Gasto acelerando com economia cheia é o estímulo fiscal fora de hora."),
    I(id="int12", block="fiscal", name="Juros líquidos da dívida 12m", src="calc", unit="usd_tn", dec=2,
      why="Juros pagos ao mercado nos últimos 12 meses: juros da dívida pública menos o que o Tesouro credita aos próprios fundos (Social Security etc.). Fonte: MTS, tabela 5."),
    I(id="intrev", block="fiscal", name="Juros / receita federal (12m)", src="calc", unit="pct_net", dec=1, pol=-1,
      why="Quanto da arrecadação vai para juros. Subindo = dinâmica da dívida piorando e mais oferta de Treasuries à frente."),
    I(id="avgrate", block="fiscal", name="Custo médio da dívida negociável", src="calc", unit="rate",
      why="Taxa média que o Tesouro paga no estoque de títulos negociáveis. Sobe devagar conforme a dívida antiga é rolada a juros mais altos."),
    I(id="THREEFYTP10", block="fiscal", name="Term premium 10 anos", unit="rate", pol=-1,
      why="Prêmio que o mercado exige para carregar Treasury longo. Sobe com excesso de oferta e risco fiscal."),
]

EXTRA_FRED = ["ECBASSETSW", "JPNASSETS", "DEXUSEU", "DEXJPUS",
              "MTSDS133FMS", "MTSR133FMS", "MTSO133FMS", "GDP",
              "INDPRO", "BCNSDODNS", "NFCPATAX", "BAMLH0A3HYC", "BAMLH0A1HYBB"]

TREASURY = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service"
# query -> (endpoint, extra filter, value field, {classification_desc: series name} or series name).
# Both MTS interest lines come in one query: the API is slow and flaky, fewer calls fare better.
TREASURY_QUERIES = {
    "mts_interest": (
        "v1/accounting/mts/mts_table_5",
        "classification_desc:in:(Total--Interest on the Public Debt,Total--Interest Received by Trust Funds)",
        "current_month_gross_outly_amt",
        {"Total--Interest on the Public Debt": "interest",
         # negative: interest the Treasury pays its own trust funds (Social Security etc.)
         "Total--Interest Received by Trust Funds": "trustint"},
    ),
    "avgrate": ("v2/accounting/od/avg_interest_rates",
                "security_desc:eq:Total Marketable", "avg_interest_rate_amt", "avgrate"),
}
EXTRA_YF = ["KRE", "XLY", "XLP", "SMH", "XHB", "IYT", "XRT", "IWM", "RSP", "SPY", "GC=F", "HG=F", "^GSPC"]
# Member list and SEC quarterly financials, from the S&P 500 page's own daily file.
SP500_JSON = ROOT / "frontend" / "public" / "data" / "sp500.json"


# ---------------------------------------------------------------- fetch
def _fred_api(sid: str) -> pd.Series:
    r = requests.get(
        "https://api.stlouisfed.org/fred/series/observations",
        params={"series_id": sid, "api_key": FRED_KEY, "file_type": "json",
                "observation_start": START},
        timeout=45,
    )
    r.raise_for_status()
    obs = r.json()["observations"]
    s = pd.Series([o["value"] for o in obs], index=pd.to_datetime([o["date"] for o in obs]))
    return pd.to_numeric(s, errors="coerce")


def _fred_csv(sid: str) -> pd.Series:
    r = requests.get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={START}",
                     headers=UA, timeout=45)
    r.raise_for_status()
    if not r.text.lstrip().lower().startswith(("observation_date", "date")):
        raise ValueError("response is not CSV")
    df = pd.read_csv(io.StringIO(r.text))
    s = pd.to_numeric(df.iloc[:, 1], errors="coerce")
    s.index = pd.to_datetime(df.iloc[:, 0])
    return s


def fetch_fred(sid: str) -> pd.Series | None:
    for attempt in range(3):
        try:
            s = (_fred_api if FRED_KEY else _fred_csv)(sid).dropna().sort_index()
            s.name = sid
            return s
        except Exception as e:  # noqa: BLE001
            err = e
            time.sleep(2 * (attempt + 1))
    print(f"  FRED {sid}: FAILED ({err})", file=sys.stderr)
    return None


def fetch_treasury(query: str) -> dict[str, pd.Series]:
    """Series from one Treasury Fiscal Data API query (no key needed), all pages."""
    path, filt, field, names = TREASURY_QUERIES[query]
    split = isinstance(names, dict)
    flt = f"record_date:gte:{START}" + (f",{filt}" if filt else "")
    fields = f"record_date,{field}" + (",classification_desc" if split else "")
    err: Exception | None = None
    for attempt in range(3):
        try:
            rows, page = [], 1
            while True:
                r = requests.get(f"{TREASURY}/{path}", timeout=45, headers=UA, params={  # stalls on python-requests UA
                    "filter": flt, "fields": fields, "sort": "record_date",
                    "page[size]": 1000, "page[number]": page})
                r.raise_for_status()
                j = r.json()
                rows += j["data"]
                if page >= int(j.get("meta", {}).get("total-pages", 1) or 1):
                    break
                page += 1
            df = pd.DataFrame(rows)
            df["v"] = pd.to_numeric(df[field], errors="coerce")
            df["d"] = pd.to_datetime(df["record_date"])
            groups = ({names[k]: g for k, g in df.groupby("classification_desc") if k in names}
                      if split else {names: df})
            out = {}
            for name, g in groups.items():
                ser = g.set_index("d")["v"].dropna().sort_index()
                ser = ser[~ser.index.duplicated(keep="last")]
                if not ser.empty:
                    ser.name = name
                    out[name] = ser
            if not out:
                raise ValueError("no rows")
            return out
        except Exception as e:  # noqa: BLE001
            err = e
            time.sleep(3 * (attempt + 1))
    print(f"  Treasury {query}: FAILED ({err})", file=sys.stderr)
    return {}


def monthly(s: pd.Series) -> pd.Series:
    """Index a monthly series by month start (MTS on FRED is month-start, Treasury is month-end)."""
    return s.groupby(s.index.to_period("M")).last().to_timestamp()


def _yf_close(tickers: list[str]) -> pd.DataFrame:
    import yfinance as yf
    df = yf.download(tickers, start=START, auto_adjust=True, progress=False, threads=True)
    if df is None or df.empty:
        return pd.DataFrame()
    df = df["Close"]
    if isinstance(df, pd.Series):
        df = df.to_frame(tickers[0])
    df.index = pd.to_datetime(df.index)
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


def fetch_yf(tickers: list[str]) -> dict[str, pd.Series]:
    out: dict[str, pd.Series] = {}
    try:
        df = _yf_close(tickers)
    except Exception as e:  # noqa: BLE001
        print(f"  yfinance batch failed ({e})", file=sys.stderr)
        df = pd.DataFrame()
    for t in tickers:
        s = df[t].dropna() if t in df.columns else pd.Series(dtype=float)
        if s.empty:  # one retry per missing ticker
            try:
                time.sleep(1)
                d1 = _yf_close([t])
                s = d1.iloc[:, 0].dropna() if not d1.empty else s
            except Exception as e:  # noqa: BLE001
                print(f"  yfinance {t}: {e}", file=sys.stderr)
        if s.empty:
            print(f"  yfinance {t}: no data", file=sys.stderr)
            continue
        s.name = t
        out[t] = s
    return out


BROWSER_UA = {"User-Agent": "Mozilla/5.0"}


def _dur_ishares(url: str) -> tuple[float, str]:
    """Effective duration from an iShares product page (embedded JSON, HTML-escaped)."""
    import html
    import re
    t = html.unescape(requests.get(url, headers=BROWSER_UA, timeout=45).text)
    m = re.search(r'"modelOad":\{[^{}]*?"asOfDate":(\d{8})[^{}]*?"value":([\d.]+)', t)
    if not m:
        raise ValueError("modelOad not found")
    d = m.group(1)
    return float(m.group(2)), f"{d[:4]}-{d[4:6]}-{d[6:]}"


def _dur_vanguard(ticker: str) -> tuple[float, str]:
    """Average duration from Vanguard's fund characteristics API ("4.8 years")."""
    r = requests.get(f"https://investor.vanguard.com/vmf/api/{ticker}/characteristic",
                     headers=BROWSER_UA, timeout=45)
    r.raise_for_status()
    f = r.json()["fixedIncomeCharacteristic"]["fund"]
    return float(f["averageDuration"].split()[0]), f["averageDurationDate"][:10]


# Bond ETF duration, from the issuer: id -> (fetcher, arg, label)
DURATION = {
    "IEF": (_dur_ishares, "https://www.ishares.com/us/products/239456/ishares-710-year-treasury-bond-etf",
            "Duration efetiva (iShares)"),
    "VGIT": (_dur_vanguard, "VGIT", "Duration média (Vanguard)"),
}


def fetch_duration(tid: str) -> dict | None:
    fn, arg, label = DURATION[tid]
    for attempt in range(3):
        try:
            v, d = fn(arg)
            return {"v": v, "date": d, "label": label}
        except Exception as e:  # noqa: BLE001
            err = e
            time.sleep(2 * (attempt + 1))
    print(f"  duration {tid}: FAILED ({err})", file=sys.stderr)
    return None


def load_sp500() -> dict | None:
    try:
        return json.loads(SP500_JSON.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        print(f"  sp500.json: {e}", file=sys.stderr)
        return None


def fetch_breadth(members: list[str]) -> dict[str, pd.Series]:
    """A/D line, % above the 200-day average and net 52-week highs, over current S&P members."""
    tickers = sorted({t.replace(".", "-") for t in members})  # BRK.B -> BRK-B
    try:
        px = _yf_close(tickers)
    except Exception as e:  # noqa: BLE001
        print(f"  breadth download failed ({e})", file=sys.stderr)
        return {}
    px = px.dropna(axis=1, how="all")
    if px.shape[1] < 0.8 * len(tickers):
        print(f"  breadth: only {px.shape[1]}/{len(tickers)} members downloaded, skipping", file=sys.stderr)
        return {}
    n = px.notna().sum(axis=1)
    px = px[n >= 0.8 * n.max()]  # drop days most members did not trade (partial rows)
    ret = px.pct_change(fill_method=None)
    ad = ((ret > 0).sum(axis=1) - (ret < 0).sum(axis=1)).iloc[1:].cumsum()
    ma = px.rolling(200, min_periods=200).mean()
    v200 = ma.notna() & px.notna()
    above = ((px > ma) & v200).sum(axis=1) / v200.sum(axis=1).replace(0, np.nan) * 100
    hi = px.rolling(252, min_periods=252).max()
    lo = px.rolling(252, min_periods=252).min()
    v52 = hi.notna() & px.notna()
    net = ((px >= hi) & v52).sum(axis=1) - ((px <= lo) & v52).sum(axis=1)
    nhnl = (net / v52.sum(axis=1).replace(0, np.nan) * 100).rolling(10).mean()
    print(f"  breadth: {px.shape[1]} members, {len(px)} days")
    return {"adline": ad.astype(float), "above200": above.dropna(), "nhnl": nhnl.dropna()}


def _q_end(label: str) -> pd.Timestamp:  # "3Q26" -> 2026-09-30
    return pd.Timestamp(year=2000 + int(label[2:]), month=3 * int(label[0]), day=1) + pd.offsets.MonthEnd(0)


def sp500_earnings(d: dict) -> pd.Series | None:
    """12-month net income summed over members with complete history, dated 45 days after
    quarter end (about when the quarter is reported). US$ millions."""
    q = d["quarters"]
    last = q.index(d["as_of_quarter"]) if d.get("as_of_quarter") in q else len(q) - 1
    mat = [[np.nan if x is None else float(x) for x in c["series"]["ni"][: last + 1]]
           for c in d["companies"] if len((c.get("series") or {}).get("ni") or []) > last]
    if not mat:
        return None
    ttm = pd.DataFrame(mat).T.rolling(4).sum().iloc[3:]  # rows = quarters, cols = companies
    ttm = ttm.loc[:, ttm.notna().all()]
    idx = [_q_end(x) + pd.Timedelta(days=45) for x in q[3: last + 1]]
    return pd.Series(ttm.sum(axis=1).values, index=pd.DatetimeIndex(idx))


def sp500_net_debt(d: dict) -> pd.Series | None:
    v = (d.get("aggregate") or {}).get("net_debt_issuance_bn")
    if not v:
        return None
    s = pd.Series(v, index=pd.DatetimeIndex([_q_end(x) for x in d["quarters"][: len(v)]]), dtype=float)
    return s.rolling(4).sum().dropna()


def spy_trailing_pe() -> float | None:
    import yfinance as yf
    for attempt in range(3):
        try:
            pe = yf.Ticker("SPY").info.get("trailingPE")
            if pe and pe > 0:
                return float(pe)
        except Exception as e:  # noqa: BLE001
            print(f"  SPY P/E: {e}", file=sys.stderr)
        time.sleep(2 * (attempt + 1))
    return None


# ---------------------------------------------------------------- análise
def native_days(s: pd.Series) -> float:
    return float(pd.Series(s.index[-60:]).diff().dt.days.median())


def freq_class(s: pd.Series) -> str:
    d = native_days(s)
    if d <= 3: return "D"
    if d <= 8: return "W"
    if d <= 35: return "M"
    if d <= 100: return "Q"
    return "A"


PPY = {"D": 252, "W": 52, "M": 12, "Q": 4, "A": 1}
STALE_DAYS = {"D": 7, "W": 16, "M": 75, "Q": 200, "A": 800}  # anual do FRED é datado em 1º/jan
HORIZONS = {"D": [1, 3, 6, 12], "W": [1, 3, 6, 12], "M": [1, 3, 6, 12], "Q": [3, 6, 12], "A": [12]}


def change(last: float, past: float, mode: str) -> float | None:
    if past is None or np.isnan(past):
        return None
    if mode == "pct":
        return None if past == 0 else (last / past - 1) * 100
    if mode == "bp":
        return (last - past) * 100
    return last - past


def chg_at(s: pd.Series, months: int, mode: str, fc: str = "") -> float | None:
    if fc == "Q":  # by position: from Jun 30, "3 months ago" is Mar 30, which asof maps to Dec 31
        k = months // 3
        return change(float(s.iloc[-1]), float(s.iloc[-1 - k]), mode) if len(s) > k else None
    t = s.index[-1]
    past = s.asof(t - pd.DateOffset(months=months))
    return change(float(s.iloc[-1]), past, mode)


def chg_sigma(s: pd.Series, months: int, mode: str) -> float:
    m = s.resample("ME").last().ffill().dropna()
    m = m[m.index >= m.index[-1] - pd.DateOffset(years=10)]
    prev = m.shift(months)
    if mode == "pct":
        c = (m / prev - 1) * 100
    elif mode == "bp":
        c = (m - prev) * 100
    else:
        c = m - prev
    c = c.replace([np.inf, -np.inf], np.nan).dropna()
    return float(c.std()) if len(c) > 5 else float("nan")


def direction(c: float | None, sig: float) -> int:
    if c is None or np.isnan(sig) or sig == 0:
        return 0 if c is None else int(np.sign(c))
    return 0 if abs(c) < 0.25 * sig else int(np.sign(c))


def compact(s: pd.Series, daily: bool) -> list:
    s = s.dropna()
    s = s[s.index >= s.index[-1] - pd.DateOffset(years=10)]
    if daily:
        cut = s.index[-1] - pd.DateOffset(years=2)
        old = s[s.index < cut].resample("W-FRI").last().dropna()
        s = pd.concat([old, s[s.index >= cut]])
    days = s.index.values.astype("datetime64[D]").astype(np.int64)
    return [[int(d), float(f"{v:.5g}")] for d, v in zip(days, s.values)]


def ffill_to(s: pd.Series, idx: pd.DatetimeIndex) -> pd.Series:
    return s.reindex(s.index.union(idx)).ffill().reindex(idx)


def main(out_path: Path = DEFAULT_OUT) -> None:
    fred_ids = sorted({i["id"] for i in IND if i["src"] == "fred"} | set(EXTRA_FRED)
                      | {"WALCL", "WTREGEN", "RRPONTSYD"})
    yf_ids = sorted({i["id"] for i in IND if i["src"] == "yf"} | set(EXTRA_YF))
    print(f"Fetching {len(fred_ids)} FRED series ({'API' if FRED_KEY else 'fredgraph'}) and {len(yf_ids)} Yahoo tickers...")
    with ThreadPoolExecutor(max_workers=6) as ex:
        fred = dict(zip(fred_ids, ex.map(fetch_fred, fred_ids)))
    fred = {k: v for k, v in fred.items() if v is not None}
    yfd = fetch_yf(yf_ids)
    tsy: dict[str, pd.Series] = {}
    for q in TREASURY_QUERIES:  # one at a time: the API chokes on parallel calls
        tsy.update(fetch_treasury(q))
    durs = {t: fetch_duration(t) for t in DURATION}
    sp = load_sp500()
    brd =fetch_breadth([c["ticker"] for c in sp["companies"]]) if sp else {}

    raw: dict[str, pd.Series] = {}
    # séries diretas
    for ind in IND:
        if ind["src"] == "fred" and ind["id"] in fred:
            raw[ind["id"]] = fred[ind["id"]] * ind.get("scale", 1)
        elif ind["src"] == "yf" and ind["id"] in yfd:
            raw[ind["id"]] = yfd[ind["id"]]
        elif ind["src"] == "ratio" and ind["a"] in yfd and ind["b"] in yfd:
            a, b = yfd[ind["a"]], yfd[ind["b"]]
            j = pd.concat([a, b], axis=1, join="inner").dropna()
            raw[ind["id"]] = j.iloc[:, 0] / j.iloc[:, 1]
    # calculadas
    if {"WALCL", "WTREGEN", "RRPONTSYD"} <= fred.keys():
        w = fred["WALCL"]
        raw["netliq"] = (w - ffill_to(fred["WTREGEN"], w.index)
                         - ffill_to(fred["RRPONTSYD"], w.index) * 1e3) / 1e6
    if {"WALCL", "ECBASSETSW", "JPNASSETS", "DEXUSEU", "DEXJPUS"} <= fred.keys():
        w = fred["WALCL"]
        ecb = ffill_to(fred["ECBASSETSW"], w.index) * ffill_to(fred["DEXUSEU"], w.index)
        boj = ffill_to(fred["JPNASSETS"], w.index) * 100 / ffill_to(fred["DEXJPUS"], w.index)
        raw["g3bs"] = ((w + ecb + boj) / 1e6).dropna()
    if {"HG=F", "GC=F"} <= yfd.keys():
        j = pd.concat([yfd["HG=F"], yfd["GC=F"]], axis=1, join="inner").dropna()
        raw["cuau"] = j.iloc[:, 0] / j.iloc[:, 1] * 1000
    # fiscal (MTS values are US$ millions per month; GDP is US$ billions SAAR)
    sum12 = lambda s: monthly(s).rolling(12).sum().dropna()  # noqa: E731
    def yoy(s: pd.Series) -> pd.Series:  # vs last value on or before the same date a year ago
        pos = s.index.searchsorted(s.index - pd.DateOffset(years=1), side="right") - 1
        prev = np.where(pos >= 0, s.values[np.clip(pos, 0, None)], np.nan)
        return (s / prev - 1) * 100
    if {"MTSDS133FMS", "GDP"} <= fred.keys():
        d12 = sum12(fred["MTSDS133FMS"])
        raw["def12"] = (d12 / (ffill_to(fred["GDP"], d12.index) * 1e3) * 100).dropna()
    if "MTSR133FMS" in fred:
        raw["rcpt12"] = yoy(sum12(fred["MTSR133FMS"])).dropna()
    if "MTSO133FMS" in fred:
        raw["outl12"] = yoy(sum12(fred["MTSO133FMS"])).dropna()
    if {"interest", "trustint"} <= tsy.keys():
        # net of what the Treasury pays its own trust funds = interest paid to the market
        g12, t12 = sum12(tsy["interest"]), sum12(tsy["trustint"])
        i12 = (g12 + t12.reindex(g12.index)).dropna()  # US$
        raw["int12"] = i12 / 1e12
        if "MTSR133FMS" in fred:
            r12 = sum12(fred["MTSR133FMS"]) * 1e6
            j = pd.concat([i12, r12], axis=1, join="inner").dropna()
            raw["intrev"] = j.iloc[:, 0] / j.iloc[:, 1] * 100
    if "avgrate" in tsy:
        raw["avgrate"] = monthly(tsy["avgrate"])
    # Druck's macro gaps
    if {"M2SL", "INDPRO"} <= fred.keys():
        m2 = monthly(fred["M2SL"]).pct_change(12) * 100
        ip = monthly(fred["INDPRO"]).pct_change(12) * 100
        raw["m2ip"] = (m2 - ip.reindex(m2.index)).dropna()
    if {"GDP", "DFF"} <= fred.keys():
        gy = (fred["GDP"].pct_change(4) * 100).dropna()
        gy.index = gy.index + pd.DateOffset(months=3)  # a quarter is known about a month after it ends
        dff = fred["DFF"]
        ff = dff.groupby(dff.index.to_period("M")).mean().to_timestamp()
        raw["ngdpff"] = (ffill_to(gy, ff.index) - ff).dropna()
    if {"BAMLH0A3HYC", "BAMLH0A1HYBB"} <= fred.keys():
        j = pd.concat([fred["BAMLH0A3HYC"], fred["BAMLH0A1HYBB"]], axis=1, join="inner").dropna()
        raw["cccbb"] = j.iloc[:, 0] - j.iloc[:, 1]
    if {"BCNSDODNS", "NFCPATAX"} <= fred.keys():  # US$ millions / (US$ billions, annualized)
        j = pd.concat([fred["BCNSDODNS"], fred["NFCPATAX"] * 1e3], axis=1, join="inner").dropna()
        dp = j.iloc[:, 0] / j.iloc[:, 1]
        dp.index = dp.index + pd.offsets.QuarterEnd(0)  # Z.1 dates a quarter by its first day
        raw["debtprof"] = dp
    raw.update(brd)
    if sp:
        nd = sp500_net_debt(sp)
        if nd is not None:
            raw["spnetdebt"] = nd
        earn = sp500_earnings(sp)
        pe = spy_trailing_pe() if earn is not None else None
        if pe and "^GSPC" in yfd and "DGS10" in fred:
            # E/P path from SEC earnings and the index level, anchored on SPY's trailing P/E today
            px = yfd["^GSPC"]
            px = px[px.index >= earn.index[0]]
            e = ffill_to(earn, px.index)
            ey = 100 / pe * (e / e.iloc[-1]) / (px / px.iloc[-1])
            raw["eygap"] = (ey - ffill_to(fred["DGS10"], px.index)).dropna()

    today = pd.Timestamp(dt.date.today())
    # Last good rows: if a source is down today, keep yesterday's row instead of dropping it.
    try:
        prev_rows = {r["id"]: r for r in json.loads(out_path.read_text(encoding="utf-8"))["rows"]}
    except Exception:  # noqa: BLE001
        prev_rows = {}
    rows, missing = [], []
    for ind in IND:
        s = raw.get(ind["id"])
        if s is None or s.dropna().empty:
            if ind["id"] in prev_rows:
                r = prev_rows[ind["id"]]
                r["stale"] = (today - pd.Timestamp(r["date"])).days > STALE_DAYS[r["freq"]]
                rows.append(r)
                print(f"  {ind['id']}: source down, kept previous row ({r['date']})", file=sys.stderr)
            else:
                missing.append(ind["name"])
            continue
        s = s.dropna().sort_index()
        fc = freq_class(s)
        if ind.get("tf") == "yoy":
            s = (s.pct_change(PPY[fc]) * 100).dropna()
        mode = CHG_MODE[ind["unit"]]
        hz = HORIZONS[fc]
        chg = {h: chg_at(s, h, mode, fc) for h in hz}
        # 1 day (daily series only) and year to date (vs the last value of last year)
        d1 = change(float(s.iloc[-1]), float(s.iloc[-2]), mode) if fc == "D" and len(s) > 1 else None
        base = s[s.index < pd.Timestamp(year=s.index[-1].year, month=1, day=1)]
        ytd = change(float(s.iloc[-1]), float(base.iloc[-1]), mode) if len(base) else None
        sig_h = 3 if 3 in hz else 12
        sigmas = {h: chg_sigma(s, h, mode) for h in hz}
        d = direction(chg[sig_h], sigmas[sig_h])
        signal = d * ind["pol"] if ind["pol"] else None
        # inflexão: curto prazo contra a tendência de 6-12m
        short_h, long_h = (1, 6) if 1 in hz else ((3, 12) if 3 in hz else (None, None))
        inflex = False
        if short_h:
            ds, dl = direction(chg[short_h], sigmas[short_h]), direction(chg[long_h], sigmas[long_h])
            inflex = ds != 0 and dl != 0 and ds != dl
        s10 = s[s.index >= s.index[-1] - pd.DateOffset(years=10)]
        pctl = float((s10 < s.iloc[-1]).mean() * 100)
        hist_years = round((s10.index[-1] - s10.index[0]).days / 365.25, 1)
        ma = None
        if ind["src"] in ("yf", "ratio") or ind["id"] == "cuau" or ind.get("ma"):
            ma = compact(s.rolling(200).mean().dropna(), True)
        last_date = s.index[-1]
        rows.append({
            "id": ind["id"], "block": ind["block"], "name": ind["name"], "why": ind["why"],
            "src": ind["src"], "a": ind.get("a"), "b": ind.get("b"),
            "unit": ind["unit"], "mode": mode, "dec": ind["dec"], "pre": ind["pre"], "pol": ind["pol"],
            "freq": fc, "last": float(s.iloc[-1]), "date": last_date.strftime("%Y-%m-%d"),
            "stale": (today - last_date).days > STALE_DAYS[fc],
            "chg": {"1d": d1, **{str(h): chg.get(h) for h in [1, 3, 6, 12]}, "ytd": ytd}, "sigH": sig_h,
            "dir": d, "signal": signal, "inflex": inflex, "pctl": pctl, "histY": hist_years,
            "series": compact(s, fc == "D"), "ma": ma,
            # issuer down today: keep the last duration we had
            "dur": durs.get(ind["id"]) or prev_rows.get(ind["id"], {}).get("dur"),
        })

    blocks = []
    for bid, bname, bdesc in BLOCKS:
        sigs = [r["signal"] for r in rows if r["block"] == bid and r["signal"] is not None]
        score = float(np.mean(sigs)) if sigs else 0.0
        blocks.append({"id": bid, "name": bname, "desc": bdesc, "score": score,
                       "pos": sum(1 for x in sigs if x > 0), "neg": sum(1 for x in sigs if x < 0),
                       "n": len(sigs)})

    if missing:
        print("No data:", ", ".join(missing))
    stale = [r["name"] for r in rows if r["stale"]]
    if stale:
        print("Stale:", ", ".join(stale))
    # A source outage should not wipe the page: keep yesterday's file instead.
    if len(rows) < 0.75 * len(IND):
        print(f"Only {len(rows)}/{len(IND)} indicators; not writing {out_path}", file=sys.stderr)
        sys.exit(1)

    payload = {"generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
               "blocks": blocks, "rows": rows, "missing": missing}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                        encoding="utf-8")
    print(f"OK: {len(rows)} indicators -> {out_path} ({out_path.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUT)
