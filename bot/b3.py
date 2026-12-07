"""
Composição histórica do Ibovespa SEM viés de sobrevivência.

1) Série histórica oficial da B3 (COTAHIST): todos os negócios de todos os papéis desde sempre,
   inclusive empresas que já saíram da bolsa (falências, OPAs, incorporações).
   A especificação do papel traz as marcas da B3 de data ex (ED/EJ/EDJ): usadas como data-com.
2) Carteira de cada quadrimestre (jan-abr, mai-ago, set-dez) RECONSTRUÍDA pela metodologia do
   Ibovespa, usando só os 12 meses anteriores ao início do quadrimestre:
     - Índice de Negociabilidade IN = (n/N)^(1/3) * (v/V)^(2/3), dentro dos 85% acumulados;
     - presença em >= 95% dos pregões; volume >= 0,1% do total; preço >= R$ 1 (não ser penny stock).
   É uma aproximação: a B3 tem regras extras (recuperação judicial, ajustes de free float, etc.).
3) Carteiras OFICIAIS, quando disponíveis, substituem a reconstruída no mesmo quadrimestre:
     - importadas de arquivos CSV baixados do site da B3 (python main.py ibov --importar arq.csv ...)
     - capturadas da API da B3 (carteira atual), acumulando histórico daqui para frente.
"""
import base64
import io
import json
import re
import zipfile
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import requests

PASTA = Path("dados/b3")
URL_COTAHIST = "https://bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_A{ano}.ZIP"
URL_CARTEIRA = "https://sistemaswebb3-listados.b3.com.br/indexProxy/indexCall/GetPortfolioDay/{q}"
TICKER_RE = re.compile(r"^[A-Z]{4}\d{1,2}$")

# Layout oficial do COTAHIST (posições 1-indexadas, inclusivas) -> fatias Python
LAYOUT = {
    "tipreg": (1, 2), "data": (3, 10), "codbdi": (11, 12), "ticker": (13, 24), "tpmerc": (25, 27),
    "especi": (40, 49), "fech": (109, 121), "negocios": (148, 152), "quantidade": (153, 170),
    "volume": (171, 188), "fatcot": (211, 217),
}
_F = {k: slice(a - 1, b) for k, (a, b) in LAYOUT.items()}


# ============================================================================ COTAHIST
def _parse_linha(l: str):
    """Só ações/units no mercado à vista, lote padrão. Retorna None para o resto."""
    if l[_F["tipreg"]] != "01" or l[_F["tpmerc"]] != "010" or l[_F["codbdi"]] != "02":
        return None
    especi = l[_F["especi"]].strip()
    if not especi.startswith(("ON", "PN", "UNT")):  # fora: ETFs (CI), BDRs (DR), recibos, direitos
        return None
    fat = int(l[_F["fatcot"]]) or 1
    return (l[_F["data"]], l[_F["ticker"]].strip(), int(l[_F["fech"]]) / 100 / fat,
            int(l[_F["negocios"]]), int(l[_F["quantidade"]]), int(l[_F["volume"]]) / 100,
            re.sub(r"\s+", " ", especi))


def ler_cotahist(arquivo) -> pd.DataFrame:
    with zipfile.ZipFile(arquivo) as z:
        nome = z.namelist()[0]
        with z.open(nome) as f:
            linhas = (_parse_linha(l) for l in io.TextIOWrapper(f, encoding="latin-1"))
            df = pd.DataFrame([x for x in linhas if x],
                              columns=["data", "ticker", "fech", "negocios", "quantidade", "volume", "especi"])
    df["data"] = pd.to_datetime(df["data"], format="%Y%m%d")
    return df


def cotahist(ano: int) -> pd.DataFrame:
    """Um ano de pregões (cache compacto em dados/b3/cotahist_<ano>.csv.gz)."""
    PASTA.mkdir(parents=True, exist_ok=True)
    cache = PASTA / f"cotahist_{ano}.csv.gz"
    corrente = ano >= date.today().year
    if cache.exists() and not (corrente and pd.Timestamp.now().timestamp() - cache.stat().st_mtime > 86400):
        df = pd.read_csv(cache, parse_dates=["data"])
        if "especi" in df.columns:   # cache de versão antiga (sem marcas ex): baixa de novo
            return df
    zarq = PASTA / f"COTAHIST_A{ano}.ZIP"
    try:
        r = requests.get(URL_COTAHIST.format(ano=ano), timeout=600)
        r.raise_for_status()
        zarq.write_bytes(r.content)
    except Exception as e:
        print(f"[b3] falha ao baixar COTAHIST {ano}: {e.__class__.__name__}")
        if cache.exists():
            return pd.read_csv(cache, parse_dates=["data"])
        if not zarq.exists():
            return pd.DataFrame()
    print(f"[b3] processando COTAHIST {ano}...")
    df = ler_cotahist(zarq)
    df.to_csv(cache, index=False)
    zarq.unlink(missing_ok=True)  # o zip é grande; o cache compacto basta
    return df


def historico(ano_ini: int, ano_fim: int | None = None) -> pd.DataFrame:
    partes = [cotahist(a) for a in range(ano_ini, (ano_fim or date.today().year) + 1)]
    partes = [p for p in partes if not p.empty]
    return pd.concat(partes, ignore_index=True) if partes else pd.DataFrame()


# ============================================================================ desdobramentos
RAZOES = [2, 3, 4, 5, 6, 8, 10, 15, 20, 25, 30, 40, 50, 100]


def desdobramentos(fech: pd.Series, qtd: pd.Series, tol: float = 0.03) -> list[tuple]:
    """
    COTAHIST traz preço cru: um desdobramento 1:2 parece uma queda de 50%. Detecta saltos que
    (a) batem com uma razão "redonda" e (b) vêm com a quantidade negociada mudando na proporção
    inversa. Devolve [(data, fator)] com fator = preço novo / preço antigo.
    """
    r = (fech / fech.shift()).dropna()
    achados = []
    for d, x in r[(r < 0.6) | (r > 1.6)].items():
        cands = [1 / k for k in RAZOES] + list(RAZOES)
        alvo = min(cands, key=lambda c: abs(x / c - 1))
        if abs(x / alvo - 1) > tol:
            continue
        antes = qtd[qtd.index < d].tail(20).median()
        depois = qtd[qtd.index >= d].head(20).median()
        if antes and depois and 0.5 < (depois / antes) * alvo < 2:
            achados.append((d, alvo))
    return achados


def ajustar_desdobramentos(fech: pd.Series, qtd: pd.Series) -> tuple[pd.Series, list]:
    s = fech.copy()
    eventos = desdobramentos(fech, qtd)
    for d, fator in eventos:
        s[s.index < d] *= fator
    return s, eventos


def precos(df: pd.DataFrame, tickers=None) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """(preço ajustado só por desdobramento, preço cru, {ticker: eventos detectados})."""
    if tickers is not None:
        df = df[df["ticker"].isin(set(tickers))]
    cru = df.pivot_table(index="data", columns="ticker", values="fech", aggfunc="last").sort_index()
    qtd = df.pivot_table(index="data", columns="ticker", values="quantidade", aggfunc="sum").sort_index()
    aj, eventos = {}, {}
    for t in cru.columns:
        s, ev = ajustar_desdobramentos(cru[t].dropna(), qtd[t].dropna())
        aj[t] = s
        if ev:
            eventos[t] = ev
    return pd.DataFrame(aj), cru, eventos


# ============================================================================ proventos
_EX_RE = re.compile(r"^E[A-Z]{0,3}$")


def _marca_ex_proventos(especi: str) -> bool:
    """'PN  EDJ N2' -> True. Marcas da B3 no 1º pregão ex: ED (dividendo), EJ (juros s/ capital),
    EDJ, e combinações com bonificação (EDB...). EB/ES/EG (bonificação, subscrição, grupamento) não contam."""
    for tok in str(especi).split():
        if _EX_RE.match(tok) and ("D" in tok[1:] or "J" in tok[1:]):
            return True
    return False


def datas_ex(hist: pd.DataFrame) -> dict:
    """{ticker: [datas ex]} = pregões em que a marca ED/EJ/EDJ aparece (e não estava no pregão anterior).
    A data-com é o pregão imediatamente anterior."""
    if hist.empty or "especi" not in hist.columns:
        return {}
    h = hist[["data", "ticker", "especi"]].sort_values(["ticker", "data"])
    h = h.assign(ex=h["especi"].map(_marca_ex_proventos))
    h["novo"] = h["ex"] & ~h.groupby("ticker")["ex"].shift(fill_value=False)
    return {t: list(g["data"]) for t, g in h[h["novo"]].groupby("ticker")}


def alocar_ex(pagamentos: pd.Series, exs: list, validade_dias: int = 365) -> list[tuple]:
    """
    Distribui os pagamentos trimestrais da CVM (data = fim do trimestre do pagamento) entre as
    datas ex reais. Cada pagamento vai para as datas ex ainda não pagas até o fim daquele trimestre
    (divididas igualmente). Sem data ex nova nos últimos 12 meses: fica no fim do trimestre.
    Retorna [(data_credito, valor_por_acao, casou_com_data_ex)].
    """
    exs = sorted(pd.Timestamp(e) for e in exs)
    pendentes, i, out = [], 0, []
    for fim, valor in pagamentos.sort_index().items():
        while i < len(exs) and exs[i] <= fim:
            pendentes.append(exs[i])
            i += 1
        limite = fim - pd.Timedelta(days=validade_dias)
        pendentes = [e for e in pendentes if e > limite]
        if pendentes:
            for e in pendentes:
                out.append((e, valor / len(pendentes), True))
            pendentes = []
        else:
            # sem data ex nova observada: NÃO reaproveita uma data ex antiga (isso jogaria para trás
            # um dinheiro pago depois -> olhar o futuro). Fica no fim do trimestre: atrasa, nunca adianta.
            out.append((fim, valor, False))
    return out


def com_proventos(px_aj: pd.DataFrame, cru: pd.DataFrame, fund, exs: dict | None = None, max_dy: float = 0.25):
    """
    Soma dividendos/JCP (valor pela CVM) aos preços da B3, que vêm sem proventos.
    - Com data ex real (marca ED/EJ do COTAHIST): crédito NO DIA EX; yield = valor ÷ fechamento da
      data-com (pregão anterior), no preço cru da época (mesma base de ações do valor por ação).
      Vale mesmo que o dinheiro tenha sido pago depois de o papel sair da bolsa.
    - Sem data ex: crédito no último pregão do trimestre do pagamento, enquanto negociado.
    Retorna (preços com proventos reinvestidos, dividend yield diário, resumo por ticker).
    """
    tr, dy_cols, resumo, suspeitos = {}, {}, {}, []
    for t in px_aj.columns:
        s = px_aj[t].dropna()
        prov = fund.proventos(t) if fund is not None else pd.Series(dtype=float)
        dy = pd.Series(0.0, index=s.index)
        casados = total = 0
        if len(s) and len(prov):
            c = cru[t].reindex(s.index).ffill() if t in cru else s
            ex_t = (exs or {}).get(t.replace(".SA", ""), [])
            for data, valor, casou in alocar_ex(prov, ex_t):
                if data <= s.index[0] or data > s.index[-1]:
                    continue  # antes de o papel existir na série ou depois de sair da bolsa
                k = s.index.searchsorted(data, side="left" if casou else "right")
                if casou:
                    if k >= len(s) or k == 0:
                        continue
                    dia, base = s.index[k], c.iloc[k - 1]   # crédito no dia ex; preço da data-com
                else:
                    dia = s.index[k - 1]
                    base = c[dia]
                y = valor / base if base else np.nan
                if not np.isfinite(y) or y <= 0:
                    continue
                if y > max_dy:  # >25% de uma vez: quase sempre erro de nº de ações/unidade
                    suspeitos.append((t, dia.date(), y))
                    continue
                dy[dia] += y
                total += 1
                casados += casou
        tr[t] = s * (1 + dy).cumprod()
        dy_cols[t] = dy
        anos = max((s.index[-1] - s.index[0]).days / 365.25, 0.25) if len(s) else 1
        resumo[t] = {"yield_anual": dy.sum() / anos, "pagamentos": total, "com_data_ex": casados}
    if suspeitos:
        print(f"[b3] {len(suspeitos)} proventos ignorados por yield > {max_dy:.0%} de uma vez (confira): "
              + ", ".join(f"{t} {d} {y:.0%}" for t, d, y in suspeitos[:8]))
    return pd.DataFrame(tr), pd.DataFrame(dy_cols).fillna(0.0), resumo


# ============================================================================ carteiras
def inicio_quadrimestre(d) -> pd.Timestamp:
    """Ibovespa: carteiras de janeiro-abril, maio-agosto e setembro-dezembro."""
    d = pd.Timestamp(d)
    return pd.Timestamp(d.year, 1 if d.month <= 4 else 5 if d.month <= 8 else 9, 1)


def quadrimestres(inicio, fim) -> list[pd.Timestamp]:
    q, out = inicio_quadrimestre(inicio), []
    while q <= pd.Timestamp(fim):
        out.append(q)
        q = q + pd.DateOffset(months=4)
    return out


def selecionar(janela: pd.DataFrame, corte_in=0.85, presenca=0.95, vol_min=0.001, preco_min=1.0) -> pd.DataFrame:
    """Aplica os critérios do Ibovespa a 12 meses de pregões. Devolve os escolhidos com o IN."""
    if janela.empty:
        return pd.DataFrame(columns=["ticker", "IN"])
    pregoes = janela["data"].nunique()
    g = janela.groupby("ticker").agg(n=("negocios", "sum"), v=("volume", "sum"),
                                     dias=("data", "nunique"), ultimo=("fech", "last"))
    g["IN"] = (g["n"] / g["n"].sum()) ** (1 / 3) * (g["v"] / g["v"].sum()) ** (2 / 3)
    g = g.sort_values("IN", ascending=False)
    acum = g["IN"].cumsum() / g["IN"].sum()
    g = g[acum.shift(fill_value=0) < corte_in]                  # inclui o ativo que cruza os 85%
    g = g[(g["dias"] / pregoes >= presenca) & (g["v"] / janela["volume"].sum() >= vol_min)
          & (g["ultimo"] >= preco_min)]
    return g.reset_index()[["ticker", "IN"]]


def reconstruir(df: pd.DataFrame, inicio, fim=None) -> pd.DataFrame:
    """Carteiras de cada quadrimestre: colunas inicio, fim, ticker, peso (IN normalizado), fonte."""
    df = df.sort_values("data")
    linhas = []
    for q in quadrimestres(inicio, fim or date.today()):
        janela = df[(df["data"] >= q - pd.DateOffset(months=12)) & (df["data"] < q)]
        if janela["data"].nunique() < 200:  # menos de ~10 meses de dados: não dá para selecionar
            continue
        sel = selecionar(janela)
        fim_q = q + pd.DateOffset(months=4) - pd.Timedelta(days=1)
        for t, w in zip(sel["ticker"], sel["IN"] / sel["IN"].sum()):
            linhas.append({"inicio": q.date(), "fim": fim_q.date(), "ticker": t, "peso": w, "fonte": "reconstruida"})
    return pd.DataFrame(linhas)


# ---------------------------------------------------------------------------- oficiais
def _num_br(x) -> float:
    try:
        return float(str(x).strip().replace(".", "").replace(",", "."))
    except ValueError:
        return np.nan


def importar_csv_b3(arquivo) -> pd.DataFrame:
    """
    Lê o CSV de carteira baixado do site da B3 (Índices > Ibovespa > Carteira do dia / teórica).
    A 1ª linha traz a data ("Carteira do Dia 07/12/26") ou a vigência ("... 01/09/26 a 31/12/26").
    Também aceita um CSV simples com colunas data,ticker[,peso].
    """
    txt = Path(arquivo).read_bytes().decode("latin-1")
    linhas = [l for l in txt.splitlines() if l.strip()]
    if linhas and re.match(r"^\s*data\s*[,;]\s*ticker", linhas[0], re.I):
        sep = ";" if ";" in linhas[0] else ","
        df = pd.read_csv(io.StringIO("\n".join(linhas)), sep=sep)
        df.columns = [c.strip().lower() for c in df.columns]
        out = []
        for d, g in df.groupby("data"):
            q = inicio_quadrimestre(pd.to_datetime(d, dayfirst="/" in str(d)))
            pesos = g["peso"].map(_num_br) if "peso" in g else pd.Series(np.nan, index=g.index)
            for t, p in zip(g["ticker"], pesos):
                out.append({"inicio": q.date(), "fim": (q + pd.DateOffset(months=4) - pd.Timedelta(days=1)).date(),
                            "ticker": str(t).strip().upper().replace(".SA", ""), "peso": p, "fonte": "oficial"})
        return pd.DataFrame(out)
    datas = re.findall(r"(\d{2}/\d{2}/\d{2,4})", linhas[0] if linhas else "")
    if not datas:
        raise ValueError(f"{arquivo}: não achei a data da carteira na 1ª linha")
    d0 = pd.to_datetime(datas[0], dayfirst=True)
    q = inicio_quadrimestre(d0)
    fim = q + pd.DateOffset(months=4) - pd.Timedelta(days=1)
    out = []
    for l in linhas[1:]:
        c = [x.strip() for x in l.split(";")]
        if c and TICKER_RE.match(c[0]):
            out.append({"inicio": q.date(), "fim": fim.date(), "ticker": c[0],
                        "peso": _num_br(c[4]) / 100 if len(c) > 4 else np.nan, "fonte": "oficial"})
    return pd.DataFrame(out)


def carteira_atual_b3() -> pd.DataFrame:
    """Carteira do dia do Ibovespa pela API pública do site da B3."""
    q = base64.b64encode(json.dumps({"language": "pt-br", "pageNumber": 1, "pageSize": 200,
                                     "index": "IBOV", "segment": "1"}).encode()).decode()
    r = requests.get(URL_CARTEIRA.format(q=q), timeout=30)
    r.raise_for_status()
    res = r.json().get("results", [])
    hoje = pd.Timestamp(date.today())
    qd = inicio_quadrimestre(hoje)
    return pd.DataFrame([{"inicio": qd.date(), "fim": (qd + pd.DateOffset(months=4) - pd.Timedelta(days=1)).date(),
                          "ticker": x.get("cod", "").strip(), "peso": _num_br(x.get("part", "")) / 100,
                          "fonte": "oficial"} for x in res if TICKER_RE.match(str(x.get("cod", "")).strip())])


def salvar_oficiais(novas: pd.DataFrame) -> pd.DataFrame:
    arq = PASTA / "ibov_oficial.csv"
    PASTA.mkdir(parents=True, exist_ok=True)
    atual = pd.read_csv(arq) if arq.exists() else pd.DataFrame(columns=novas.columns)
    if not novas.empty:
        novas = novas.astype({"inicio": str, "fim": str})
        atual = atual[~atual["inicio"].astype(str).isin(set(novas["inicio"]))]  # o novo substitui o período
        atual = pd.concat([atual, novas], ignore_index=True)
        atual.to_csv(arq, index=False)
    return atual


# ============================================================================ consulta
class Composicao:
    """Quem estava no Ibovespa em cada data (tickers com sufixo .SA, como no resto do bot)."""

    def __init__(self, periodos: pd.DataFrame):
        p = periodos.copy()
        p["inicio"], p["fim"] = pd.to_datetime(p["inicio"]), pd.to_datetime(p["fim"])
        p["ticker"] = p["ticker"].astype(str).str.upper().str.replace(".SA", "", regex=False) + ".SA"
        self.periodos = p.sort_values("inicio").reset_index(drop=True)
        self._inicios = np.array(sorted(self.periodos["inicio"].unique()), dtype="datetime64[ns]")
        self._por_inicio = {np.datetime64(i, "ns"): set(g["ticker"]) for i, g in self.periodos.groupby("inicio")}
        self._fim = {np.datetime64(i, "ns"): g["fim"].max() for i, g in self.periodos.groupby("inicio")}
        self.todos = set(self.periodos["ticker"])

    def em(self, data) -> set:
        d = pd.Timestamp(data)
        i = np.searchsorted(self._inicios, np.datetime64(d, "ns"), side="right") - 1
        if i < 0:
            return set()
        ini = self._inicios[i]
        # tolerância: se faltar a carteira seguinte, a atual vale por mais alguns dias
        return self._por_inicio[ini] if d <= self._fim[ini] + pd.Timedelta(days=7) else set()

    def tickers(self) -> list[str]:
        return sorted(self.periodos["ticker"].unique())

    def resumo(self) -> pd.DataFrame:
        return self.periodos.groupby(["inicio", "fonte"]).size().unstack(fill_value=0)

    @staticmethod
    def combinar(reconstruida: pd.DataFrame, oficial: pd.DataFrame) -> pd.DataFrame:
        """Oficial manda no quadrimestre em que existir; reconstruída preenche o resto."""
        if oficial is None or oficial.empty:
            return reconstruida
        if reconstruida is None or reconstruida.empty:
            return oficial
        of_ini = set(pd.to_datetime(oficial["inicio"]).dt.date.astype(str))
        rec = reconstruida[~pd.to_datetime(reconstruida["inicio"]).dt.date.astype(str).isin(of_ini)]
        return pd.concat([rec, oficial], ignore_index=True)


def comparar(reconstruida: pd.DataFrame, oficial: pd.DataFrame) -> pd.DataFrame:
    """Precisão da reconstrução nos quadrimestres com carteira oficial."""
    out = []
    rec = reconstruida.assign(inicio=pd.to_datetime(reconstruida["inicio"]))
    of = oficial.assign(inicio=pd.to_datetime(oficial["inicio"]))
    for ini, g in of.groupby("inicio"):
        r = set(rec.loc[rec["inicio"] == ini, "ticker"])
        o = set(g["ticker"])
        if r:
            out.append({"quadrimestre": ini.date(), "oficial": len(o), "reconstruida": len(r),
                        "em_comum": len(o & r), "acerto": len(o & r) / len(o),
                        "faltaram": " ".join(sorted(o - r)[:8]), "sobraram": " ".join(sorted(r - o)[:8])})
    return pd.DataFrame(out)
