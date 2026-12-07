"""
Fundamentos POINT-IN-TIME a partir dos dados abertos da CVM (dados.cvm.gov.br).

- DFP (anuais) e ITR (trimestrais) desde 2010: balanço, DRE, fluxo de caixa e número de ações.
- Lucro, receita, EBIT e dividendos sempre nos ÚLTIMOS 12 MESES (TTM), atualizados a cada trimestre.
- Cada balanço só passa a "existir" para o bot na data em que foi ENTREGUE à CVM (DT_RECEB),
  não na data de referência. Assim o backtest nunca usa um número antes de ele ser público.
- Mapeamento ticker -> CNPJ pelo Formulário Cadastral (FCA); dá para forçar no config.yaml.

Arquivos baixados ficam em dados/cvm/ e o resultado processado em dados/cvm/fundamentos.csv.
"""
import io
import re
import unicodedata
import zipfile
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import requests

BASE = "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC"
PASTA = Path("dados/cvm")
SAIDA = PASTA / "fundamentos.csv"
CAMPOS = ["receita", "ebit", "lucro", "pl", "ativo", "divida", "dividendos", "acoes"]


# ------------------------------------------------------------------ utilitários
def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s.lower()).strip()


def _digitos(cnpj) -> str:
    return re.sub(r"\D", "", str(cnpj)).zfill(14)


def _nivel(cod: str) -> int:
    return str(cod).count(".")


def _zip_ok(arq: Path) -> bool:
    try:
        with zipfile.ZipFile(arq) as z:
            return z.testzip() is None
    except Exception:
        return False


def _baixar(tipo: str, ano: int, max_idade_s: float = 7 * 86400) -> Path | None:
    """Baixa o zip da CVM. Só guarda arquivo íntegro (página de erro/proxy ou download cortado não
    viram cache); um cache corrompido é apagado e baixado de novo. Sem arquivo válido: None."""
    PASTA.mkdir(parents=True, exist_ok=True)
    nome = f"{tipo.lower()}_cia_aberta_{ano}.zip"
    arq = PASTA / nome
    if arq.exists() and not _zip_ok(arq):
        print(f"[cvm] {nome} guardado está corrompido: apagando e baixando de novo")
        arq.unlink()
    # ano corrente e anterior podem receber novas entregas: rebaixa se tiver mais de `max_idade_s`
    velho = arq.exists() and ano >= date.today().year - 1 and \
        (pd.Timestamp.now().timestamp() - arq.stat().st_mtime) > max_idade_s
    if arq.exists() and not velho:
        return arq
    tmp = arq.with_suffix(".baixando")
    try:
        r = requests.get(f"{BASE}/{tipo}/DADOS/{nome}", timeout=300)
        if r.status_code == 404:
            return arq if arq.exists() else None
        r.raise_for_status()
        tmp.write_bytes(r.content)
        if not _zip_ok(tmp):
            inicio = r.content[:80].decode("latin-1", "replace").replace("\n", " ")
            raise ValueError(f"não veio um zip válido ({len(r.content)} bytes, começa com: {inicio!r})")
        tmp.replace(arq)
    except Exception as e:
        tmp.unlink(missing_ok=True)
        print(f"[cvm] falha ao baixar {nome}: {e.__class__.__name__}: {e}"
              + ("; usando a cópia anterior" if arq.exists() else "; ano fica de fora"))
        return arq if arq.exists() else None
    return arq


def _ler(z: zipfile.ZipFile, sufixo: str) -> pd.DataFrame:
    """Lê o CSV do zip cujo nome termina em `sufixo` (ex.: 'BPA_con_2020.csv')."""
    nomes = [n for n in z.namelist() if n.lower().endswith(sufixo.lower())]
    if not nomes:
        return pd.DataFrame()
    with z.open(nomes[0]) as f:
        return pd.read_csv(io.TextIOWrapper(f, encoding="latin-1"), sep=";", dtype=str)


# ------------------------------------------------------------------ extração das contas
FLUXOS = ["receita", "ebit", "lucro", "dividendos"]   # somam no período -> precisam de 12 meses (TTM)
ESTOQUES = ["ativo", "pl", "divida"]                  # fotografia na data do balanço


def _valores(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["VL"] = pd.to_numeric(df["VL_CONTA"], errors="coerce")
    df.loc[df["ESCALA_MOEDA"].str.upper().str.startswith("MIL", na=False), "VL"] *= 1000
    df["DS"] = df["DS_CONTA"].map(_norm)
    df["CNPJ"] = df["CNPJ_CIA"].map(_digitos)
    # 'ÚLTIMO' = exercício atual; 'PENÚLTIMO' = comparativo do ano anterior (atenção: contém "LTIMO")
    df["ATUAL"] = ~df["ORDEM_EXERC"].fillna("").map(_norm).str.startswith("pen")
    return df


def _acumulado(df: pd.DataFrame) -> tuple[pd.DataFrame, str | None]:
    """DRE/DFC do ITR trazem o trimestre isolado E o acumulado do ano: fica com o acumulado
    (período que começa mais cedo). Devolve também a data de início do exercício."""
    if df.empty or "DT_INI_EXERC" not in df.columns or df["DT_INI_EXERC"].isna().all():
        return df, None
    ini = df["DT_INI_EXERC"].min()
    return df[df["DT_INI_EXERC"] == ini], ini


def _raso(linhas: pd.DataFrame) -> float:
    """Valor da conta mais 'alta' na árvore (menos pontos no código) entre as candidatas."""
    if linhas.empty:
        return np.nan
    linhas = linhas.assign(n=linhas["CD_CONTA"].map(_nivel)).sort_values(["n", "CD_CONTA"])
    return float(linhas["VL"].iloc[0])


def _estoques(bpa, bpp) -> dict:
    out = {"ativo": _raso(bpa[bpa["CD_CONTA"] == "1"]) if not bpa.empty else np.nan}
    if bpp.empty:
        return {**out, "pl": np.nan, "divida": np.nan}
    # patrimônio líquido da controladora (tira a parte dos minoritários se vier consolidado)
    pl_linhas = bpp[bpp["DS"].str.startswith("patrimonio liquido")]
    pl = _raso(pl_linhas)
    if not pl_linhas.empty:
        raiz = pl_linhas.assign(n=pl_linhas["CD_CONTA"].map(_nivel)).sort_values("n")["CD_CONTA"].iloc[0]
        minor = bpp[bpp["CD_CONTA"].str.startswith(raiz + ".") & bpp["DS"].str.contains("nao controladores")]
        if not minor.empty and not np.isnan(pl):
            pl -= _raso(minor)
    out["pl"] = pl
    emp = bpp[bpp["DS"].str.startswith("emprestimos e financiamentos") & (bpp["CD_CONTA"].map(_nivel) == 2)]
    out["divida"] = float(emp["VL"].sum()) if not emp.empty else np.nan
    return out


def _fluxos(dre, dfc) -> dict:
    out = {k: np.nan for k in FLUXOS}
    if not dre.empty:
        out["receita"] = _raso(dre[dre["CD_CONTA"] == "3.01"])
        out["ebit"] = _raso(dre[dre["DS"].str.startswith("resultado antes do resultado financeiro")])
        # lucro dos acionistas da controladora; se não houver, lucro do período
        ctrl = dre[dre["DS"].str.contains(r"atribu[a-z]* a socios da (?:empresa )?controladora", regex=True)]
        out["lucro"] = _raso(ctrl) if not ctrl.empty else \
            _raso(dre[dre["DS"].str.contains(r"^(?:lucro|resultado liquido).*(?:periodo|exercicio)", regex=True)
                      & dre["CD_CONTA"].str.startswith("3.")])
    if not dfc.empty:
        # dividendos + JCP pagos (fluxo de caixa de financiamento, valores negativos), sem contar pai+filho
        d = dfc[dfc["CD_CONTA"].str.startswith("6.03") &
                dfc["DS"].str.contains(r"dividend|juros sobre (?:o )?capital", regex=True)]
        cods = list(d["CD_CONTA"])
        folhas = d[[not any(o != c and o.startswith(c + ".") for o in cods) for c in cods]]
        out["dividendos"] = float(-folhas["VL"].clip(upper=0).sum()) if not folhas.empty else 0.0
    return out


def _processar_ano(arq: Path) -> pd.DataFrame:
    """Uma linha por documento (empresa x data de referência) com estoques e fluxos ACUMULADOS no ano
    (sufixo _ytd) e os do mesmo período do ano anterior (sufixo _ant, coluna comparativa do documento)."""
    z = zipfile.ZipFile(arq)
    doc = "ITR" if arq.name.lower().startswith("itr") else "DFP"
    ano = re.search(r"(\d{4})", arq.name).group(1)
    idx = _ler(z, f"{doc.lower()}_cia_aberta_{ano}.csv")
    cap = _ler(z, f"composicao_capital_{ano}.csv")
    tabs = {}
    for t in ("BPA", "BPP", "DRE", "DFC_MI", "DFC_MD"):
        for tipo in ("con", "ind"):
            d = _ler(z, f"{t}_{tipo}_{ano}.csv")
            tabs[(t, tipo)] = _valores(d) if not d.empty else d
    if tabs[("BPA", "con")].empty and tabs[("BPA", "ind")].empty:
        return pd.DataFrame()

    # data de entrega de cada documento (conservador: última versão entregue)
    receb = {}
    if not idx.empty:
        idx["CNPJ"] = idx["CNPJ_CIA"].map(_digitos)
        idx["DT_RECEB"] = pd.to_datetime(idx["DT_RECEB"], errors="coerce")
        receb = idx.groupby(["CNPJ", "DT_REFER"])["DT_RECEB"].max().to_dict()

    acoes = {}
    if not cap.empty:
        cap["CNPJ"] = cap["CNPJ_CIA"].map(_digitos)
        tot = pd.to_numeric(cap.get("QT_ACAO_TOTAL_CAP_INTEGR"), errors="coerce")
        tes = pd.to_numeric(cap.get("QT_ACAO_TOTAL_TESOURO"), errors="coerce").fillna(0)
        acoes = dict(zip(zip(cap["CNPJ"], cap["DT_REFER"]), tot - tes))

    grupos = {k: ({g: x for g, x in d.groupby(["CNPJ", "DT_REFER"])} if not d.empty else {})
              for k, d in tabs.items()}
    chaves = set(grupos[("BPA", "con")]) | set(grupos[("BPA", "ind")])
    vazio = pd.DataFrame(columns=["CD_CONTA", "DS", "VL", "ATUAL", "DT_INI_EXERC"])
    linhas = []
    for chave in chaves:
        tipo = "con" if chave in grupos[("BPA", "con")] else "ind"
        pega = lambda t: grupos[(t, tipo)].get(chave, vazio)
        dre, dfc = pega("DRE"), pega("DFC_MI")
        if dfc.empty:
            dfc = pega("DFC_MD")
        so = lambda d, atual: d[d["ATUAL"] == atual] if not d.empty else d
        dre_at, ini = _acumulado(so(dre, True))
        dfc_at, ini_dfc = _acumulado(so(dfc, True))
        dre_ant, _ = _acumulado(so(dre, False))
        dfc_ant, _ = _acumulado(so(dfc, False))
        cnpj, refer = chave
        disp = receb.get(chave)
        if disp is None or pd.isna(disp):
            disp = pd.Timestamp(refer) + pd.Timedelta(days=45 if doc == "ITR" else 90)
        linha = {"cnpj": cnpj, "dt_refer": refer, "doc": doc, "ini_exerc": ini or ini_dfc,
                 "disponivel": disp.date(), "acoes": acoes.get(chave, np.nan),
                 **_estoques(so(pega("BPA"), True), so(pega("BPP"), True))}
        for k, v in _fluxos(dre_at, dfc_at).items():
            linha[f"{k}_ytd"] = v
        for k, v in _fluxos(dre_ant, dfc_ant).items():
            linha[f"{k}_ant"] = v
        linhas.append(linha)
    return pd.DataFrame(linhas)


def montar_ttm(df: pd.DataFrame) -> pd.DataFrame:
    """
    Converte fluxos acumulados no ano em ÚLTIMOS 12 MESES:
      DFP (ano completo) -> o próprio valor
      ITR               -> acumulado do ano + ano anterior completo (DFP) - mesmo período do ano anterior
    """
    df = df.sort_values(["cnpj", "dt_refer"]).drop_duplicates(["cnpj", "dt_refer"], keep="last").reset_index(drop=True)
    df["dt_refer"] = df["dt_refer"].astype(str)
    anual = df[df["doc"] == "DFP"].set_index(["cnpj", "dt_refer"])
    out = df.copy()
    for k in FLUXOS:
        out[k] = np.where(out["doc"] == "DFP", out[f"{k}_ytd"], np.nan)
    itr = out.index[out["doc"] == "ITR"]
    for i in itr:
        r = out.loc[i]
        if not isinstance(r["ini_exerc"], str):
            continue
        fim_ant = (pd.Timestamp(r["ini_exerc"]) - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        if (r["cnpj"], fim_ant) not in anual.index:
            continue
        a = anual.loc[(r["cnpj"], fim_ant)]
        for k in FLUXOS:
            out.at[i, k] = r[f"{k}_ytd"] + a[f"{k}_ytd"] - r[f"{k}_ant"]
    # se faltar algum pedaço (ex.: 1º ITR sem DFP anterior), mantém os 12 meses do documento anterior
    out[FLUXOS] = out.groupby("cnpj")[FLUXOS].ffill()
    # dividendos acumulados no ano ficam guardados para reconstruir o que foi pago em cada trimestre
    return out[["cnpj", "dt_refer", "doc", "disponivel", "ini_exerc"] + FLUXOS + ESTOQUES +
               ["acoes", "dividendos_ytd"]]


def proventos_trimestrais(df: pd.DataFrame) -> pd.DataFrame:
    """
    Dividendos + JCP pagos em cada trimestre, POR AÇÃO, a partir do fluxo de caixa:
      trimestre = acumulado no ano até ele - acumulado até o trimestre anterior (4º tri = DFP - 3º ITR).
    Ano sem ITR (ex.: antes de 2011): o total anual é dividido igualmente pelos 4 trimestres.
    A CVM informa quando o dinheiro SAIU do caixa, não a data-com: o crédito vai no fim do trimestre.
    Devolve colunas: cnpj, data (fim do trimestre), por_acao.
    """
    need = {"cnpj", "dt_refer", "ini_exerc", "dividendos_ytd", "acoes"}
    if df is None or df.empty or not need <= set(df.columns):
        return pd.DataFrame(columns=["cnpj", "data", "por_acao"])
    d = df.dropna(subset=["ini_exerc", "dividendos_ytd"]).copy()
    d["dt"] = pd.to_datetime(d["dt_refer"])
    linhas = []
    for (cnpj, ini), g in d.sort_values("dt").groupby(["cnpj", "ini_exerc"]):
        g = g.drop_duplicates("dt", keep="last")
        if len(g) == 1 and g["doc"].iloc[0] == "DFP":   # só o anual: divide em 4
            r = g.iloc[0]
            for k in range(4):
                fim = pd.Timestamp(ini) + pd.DateOffset(months=3 * (k + 1)) - pd.Timedelta(days=1)
                linhas.append((cnpj, fim, r["dividendos_ytd"] / 4, r["acoes"]))
            continue
        anterior = 0.0
        for _, r in g.iterrows():
            pago = max(0.0, r["dividendos_ytd"] - anterior)  # revisão que reduz o acumulado: ignora
            anterior = max(anterior, r["dividendos_ytd"])
            linhas.append((cnpj, r["dt"], pago, r["acoes"]))
    out = pd.DataFrame(linhas, columns=["cnpj", "data", "valor", "acoes"])
    out = out[(out["valor"] > 0) & (out["acoes"] > 0)]
    out["por_acao"] = out["valor"] / out["acoes"]
    return out[["cnpj", "data", "por_acao"]].reset_index(drop=True)


def atualizar(ano_inicio: int = 2010, trimestral: bool = True) -> pd.DataFrame:
    partes = []
    for ano in range(ano_inicio, date.today().year + 1):
        for doc in (("DFP", "ITR") if trimestral else ("DFP",)):
            arq = _baixar(doc, ano)
            if arq:
                print(f"[cvm] processando {doc} {ano}...")
                try:
                    partes.append(_processar_ano(arq))
                except Exception as e:  # um ano ruim não derruba os outros
                    print(f"[cvm] {arq.name} ilegível ({e.__class__.__name__}: {e}); ano fica de fora")
    partes = [p for p in partes if not p.empty]
    if not partes:
        return pd.DataFrame()
    df = montar_ttm(pd.concat(partes, ignore_index=True))
    df.to_csv(SAIDA, index=False)
    return df


# ------------------------------------------------------------------ ticker -> CNPJ
def mapa_tickers(manual: dict | None = None) -> dict:
    """{ 'PETR4': '33000167000101', ... } a partir do FCA (valores mobiliários)."""
    mapa = {}
    for ano in range(date.today().year, 2009, -1):  # do mais recente pro mais antigo (tickers antigos também)
        arq = _baixar("FCA", ano)
        if not arq:
            continue
        try:
            vm = _ler(zipfile.ZipFile(arq), f"valor_mobiliario_{ano}.csv")
        except Exception as e:
            print(f"[cvm] {arq.name} ilegível ({e.__class__.__name__}); ano fica de fora")
            continue
        if vm.empty:
            continue
        col_cnpj = next((c for c in vm.columns if "cnpj" in c.lower()), None)
        col_tk = next((c for c in vm.columns if "negociacao" in _norm(c) and "codigo" in _norm(c)), None)
        if not col_cnpj or not col_tk:
            continue
        for c, t in zip(vm[col_cnpj], vm[col_tk]):
            if isinstance(t, str) and t.strip():
                mapa.setdefault(t.strip().upper(), _digitos(c))
    for t, c in (manual or {}).items():
        mapa[t.upper().replace(".SA", "")] = _digitos(c)
    return mapa


# ------------------------------------------------------------------ consulta point-in-time
class Fundamentos:
    """Consulta: qual era o último balanço PÚBLICO de um ticker numa data?"""

    def __init__(self, df: pd.DataFrame, mapa: dict):
        df = df.copy()
        df["disponivel"] = pd.to_datetime(df["disponivel"])
        df["cnpj"] = df["cnpj"].map(_digitos)
        df["dt_refer"] = df["dt_refer"].astype(str)
        df = df.sort_values(["cnpj", "dt_refer"])
        # crescimento do lucro de 12 meses vs. o mesmo ponto um ano antes (só com lucro anterior positivo)
        um_ano = df.assign(dt_refer=(pd.to_datetime(df["dt_refer"]) + pd.DateOffset(years=1)).dt.strftime("%Y-%m-%d"))
        ant = df[["cnpj", "dt_refer"]].merge(um_ano[["cnpj", "dt_refer", "lucro"]], how="left",
                                             on=["cnpj", "dt_refer"])["lucro"].to_numpy()
        df["cresc_lucro"] = np.where(ant > 0, df["lucro"].to_numpy() / ant - 1, np.nan)
        self.por_cnpj = {c: g.sort_values("disponivel").reset_index(drop=True) for c, g in df.groupby("cnpj")}
        self.mapa = mapa
        prov = proventos_trimestrais(df)
        self._proventos = {c: g.set_index("data")["por_acao"].sort_index() for c, g in prov.groupby("cnpj")}

    def proventos(self, ticker: str) -> pd.Series:
        """Dividendos + JCP por ação (R$ da época), creditados no fim do trimestre em que foram pagos."""
        return self._proventos.get(self.cnpj(ticker) or "", pd.Series(dtype=float))

    @classmethod
    def carregar(cls, manual: dict | None = None, atualizar_dados: bool = False, ano_inicio: int = 2010,
                 trimestral: bool = True):
        df = None
        if SAIDA.exists() and not atualizar_dados:
            df = pd.read_csv(SAIDA, dtype={"cnpj": str, "dt_refer": str})
            if "dividendos_ytd" not in df.columns or (trimestral and not (df["doc"] == "ITR").any()):
                df = None  # cache de versão antiga ou sem trimestrais: reprocessa
        if df is None:
            df = atualizar(ano_inicio, trimestral)
        if df is None or df.empty:
            raise RuntimeError("sem dados da CVM (verifique a internet)")
        return cls(df, mapa_tickers(manual))

    def cnpj(self, ticker: str):
        return self.mapa.get(ticker.upper().replace(".SA", ""))

    def em(self, ticker: str, data) -> pd.Series | None:
        g = self.por_cnpj.get(self.cnpj(ticker) or "")
        if g is None:
            return None
        i = g["disponivel"].searchsorted(pd.Timestamp(data), side="right") - 1
        return g.iloc[i] if i >= 0 else None

    def historico(self, ticker: str) -> pd.DataFrame:
        return self.por_cnpj.get(self.cnpj(ticker) or "", pd.DataFrame())


def indicadores(f: pd.Series, preco_bruto: float) -> dict:
    """Múltiplos usando o preço SEM ajuste de desdobramento (compatível com o nº de ações da época)."""
    if f is None or not preco_bruto or pd.isna(f.get("acoes")) or not f.get("acoes"):
        return {}
    vm = preco_bruto * f["acoes"]
    lucro, pl = f.get("lucro"), f.get("pl")
    d = {
        "valor_mercado": vm,
        "trailingPE": vm / lucro if lucro and lucro > 0 else None,
        "priceToBook": vm / pl if pl and pl > 0 else None,
        "returnOnEquity": lucro / pl if pl and pl > 0 and pd.notna(lucro) else None,
        "profitMargins": lucro / f["receita"] if f.get("receita") and pd.notna(lucro) else None,
        "debtToEquity": 100 * f["divida"] / pl if pd.notna(f.get("divida")) and pl and pl > 0 else None,
        "dividendYield": f["dividendos"] / vm if pd.notna(f.get("dividendos")) else None,
        "earningsGrowth": f.get("cresc_lucro") if pd.notna(f.get("cresc_lucro")) else None,
        "ebit_ev": f["ebit"] / (vm + (f["divida"] if pd.notna(f.get("divida")) else 0))
        if pd.notna(f.get("ebit")) else None,
    }
    if d["trailingPE"] and d["earningsGrowth"] and d["earningsGrowth"] > 0:
        d["pegRatio"] = d["trailingPE"] / (d["earningsGrowth"] * 100)
    # sanidade: múltiplos absurdos costumam indicar erro de unidade/ações — descarta
    if d["priceToBook"] and not (0.02 < d["priceToBook"] < 100):
        return {}
    return d
