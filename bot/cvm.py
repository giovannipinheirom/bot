"""
Fundamentos POINT-IN-TIME a partir dos dados abertos da CVM (dados.cvm.gov.br).

- DFP (demonstrações anuais) desde 2010: balanço, DRE, fluxo de caixa e número de ações.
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


def _baixar(tipo: str, ano: int) -> Path | None:
    PASTA.mkdir(parents=True, exist_ok=True)
    nome = f"{tipo.lower()}_cia_aberta_{ano}.zip"
    arq = PASTA / nome
    # ano corrente e anterior podem receber novas entregas: rebaixa se tiver mais de 7 dias
    velho = arq.exists() and ano >= date.today().year - 1 and \
        (pd.Timestamp.now().timestamp() - arq.stat().st_mtime) > 7 * 86400
    if arq.exists() and not velho:
        return arq
    try:
        r = requests.get(f"{BASE}/{tipo}/DADOS/{nome}", timeout=300)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        arq.write_bytes(r.content)
    except Exception as e:
        print(f"[cvm] falha ao baixar {nome}: {e.__class__.__name__}")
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
def _valores(df: pd.DataFrame) -> pd.DataFrame:
    df = df[df["ORDEM_EXERC"].str.contains("LTIMO", na=False)].copy()  # 'ÚLTIMO' = exercício atual
    df["VL"] = pd.to_numeric(df["VL_CONTA"], errors="coerce")
    df.loc[df["ESCALA_MOEDA"].str.upper().str.startswith("MIL", na=False), "VL"] *= 1000
    df["DS"] = df["DS_CONTA"].map(_norm)
    df["CNPJ"] = df["CNPJ_CIA"].map(_digitos)
    return df


def _raso(linhas: pd.DataFrame) -> float:
    """Valor da conta mais 'alta' na árvore (menos pontos no código) entre as candidatas."""
    if linhas.empty:
        return np.nan
    linhas = linhas.assign(n=linhas["CD_CONTA"].map(_nivel)).sort_values(["n", "CD_CONTA"])
    return float(linhas["VL"].iloc[0])


def _extrair(bpa, bpp, dre, dfc) -> dict:
    out = {}
    out["ativo"] = _raso(bpa[bpa["CD_CONTA"] == "1"])
    out["receita"] = _raso(dre[dre["CD_CONTA"] == "3.01"])
    out["ebit"] = _raso(dre[dre["DS"].str.startswith("resultado antes do resultado financeiro")])

    # lucro dos acionistas da controladora; se não houver, lucro do período
    ctrl = dre[dre["DS"].str.contains(r"atribu[a-z]* a socios da (?:empresa )?controladora", regex=True)]
    out["lucro"] = _raso(ctrl) if not ctrl.empty else \
        _raso(dre[dre["DS"].str.contains(r"^(?:lucro|resultado liquido).*(?:periodo|exercicio)", regex=True)
                  & dre["CD_CONTA"].str.startswith("3.")])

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

    # dividendos + JCP pagos (fluxo de caixa de financiamento, valores negativos)
    if dfc.empty:
        out["dividendos"] = np.nan
    else:
        d = dfc[dfc["CD_CONTA"].str.startswith("6.03") &
                dfc["DS"].str.contains(r"dividend|juros sobre (?:o )?capital", regex=True)]
        cods = list(d["CD_CONTA"])
        folhas = d[[not any(o != c and o.startswith(c + ".") for o in cods) for c in cods]]
        out["dividendos"] = float(-folhas["VL"].clip(upper=0).sum()) if not folhas.empty else 0.0
    return out


def _processar_ano(arq: Path) -> pd.DataFrame:
    z = zipfile.ZipFile(arq)
    ano = re.search(r"(\d{4})", arq.name).group(1)
    idx = _ler(z, f"dfp_cia_aberta_{ano}.csv")
    cap = _ler(z, f"composicao_capital_{ano}.csv")
    tabs = {}
    for t in ("BPA", "BPP", "DRE", "DFC_MI", "DFC_MD"):
        for tipo in ("con", "ind"):
            d = _ler(z, f"{t}_{tipo}_{ano}.csv")
            tabs[(t, tipo)] = _valores(d) if not d.empty else d
    if tabs[("BPA", "con")].empty and tabs[("BPA", "ind")].empty:
        return pd.DataFrame()

    # data de entrega de cada documento
    receb = {}
    if not idx.empty:
        idx["CNPJ"] = idx["CNPJ_CIA"].map(_digitos)
        idx["DT_RECEB"] = pd.to_datetime(idx["DT_RECEB"], errors="coerce")
        idx["VERSAO"] = pd.to_numeric(idx["VERSAO"], errors="coerce")
        for (c, r), g in idx.groupby(["CNPJ", "DT_REFER"]):
            receb[(c, r)] = g.sort_values("VERSAO")["DT_RECEB"].max()  # conservador: última entrega

    acoes = {}
    if not cap.empty:
        cap["CNPJ"] = cap["CNPJ_CIA"].map(_digitos)
        tot = pd.to_numeric(cap.get("QT_ACAO_TOTAL_CAP_INTEGR"), errors="coerce")
        tes = pd.to_numeric(cap.get("QT_ACAO_TOTAL_TESOURO"), errors="coerce").fillna(0)
        for c, r, v in zip(cap["CNPJ"], cap["DT_REFER"], tot - tes):
            acoes[(c, r)] = v

    linhas = []
    base = tabs[("BPA", "con")] if not tabs[("BPA", "con")].empty else tabs[("BPA", "ind")]
    chaves = set(zip(tabs[("BPA", "con")].get("CNPJ", []), tabs[("BPA", "con")].get("DT_REFER", []))) | \
        set(zip(tabs[("BPA", "ind")].get("CNPJ", []), tabs[("BPA", "ind")].get("DT_REFER", [])))
    grupos = {k: {} for k in tabs}
    for k, d in tabs.items():
        if not d.empty:
            grupos[k] = {g: x for g, x in d.groupby(["CNPJ", "DT_REFER"])}
    vazio = base.iloc[0:0]
    for chave in chaves:
        tipo = "con" if chave in grupos[("BPA", "con")] else "ind"
        pega = lambda t: grupos[(t, tipo)].get(chave, vazio)
        dfc = pega("DFC_MI")
        if dfc.empty:
            dfc = pega("DFC_MD")
        v = _extrair(pega("BPA"), pega("BPP"), pega("DRE"), dfc)
        cnpj, refer = chave
        disp = receb.get(chave)
        if disp is None or pd.isna(disp):
            disp = pd.Timestamp(refer) + pd.Timedelta(days=90)
        linhas.append({"cnpj": cnpj, "dt_refer": refer, "disponivel": disp.date(),
                       "acoes": acoes.get(chave, np.nan), **v})
    return pd.DataFrame(linhas)


def atualizar(ano_inicio: int = 2010) -> pd.DataFrame:
    partes = []
    for ano in range(ano_inicio, date.today().year + 1):
        arq = _baixar("DFP", ano)
        if arq:
            print(f"[cvm] processando DFP {ano}...")
            partes.append(_processar_ano(arq))
    df = pd.concat([p for p in partes if not p.empty], ignore_index=True) if partes else pd.DataFrame()
    if not df.empty:
        df = df.sort_values(["cnpj", "dt_refer"]).drop_duplicates(["cnpj", "dt_refer"], keep="last")
        df.to_csv(SAIDA, index=False)
    return df


# ------------------------------------------------------------------ ticker -> CNPJ
def mapa_tickers(manual: dict | None = None) -> dict:
    """{ 'PETR4': '33000167000101', ... } a partir do FCA (valores mobiliários)."""
    mapa = {}
    for ano in range(date.today().year, 2017, -1):  # do mais recente pro mais antigo
        arq = _baixar("FCA", ano)
        if not arq:
            continue
        vm = _ler(zipfile.ZipFile(arq), f"valor_mobiliario_{ano}.csv")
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
        df = df.sort_values(["cnpj", "dt_refer"])
        # crescimento do lucro vs. ano anterior (só faz sentido com lucro anterior positivo)
        ant = df.groupby("cnpj")["lucro"].shift()
        df["cresc_lucro"] = np.where(ant > 0, df["lucro"] / ant - 1, np.nan)
        self.por_cnpj = {c: g.sort_values("disponivel").reset_index(drop=True) for c, g in df.groupby("cnpj")}
        self.mapa = mapa

    @classmethod
    def carregar(cls, manual: dict | None = None, atualizar_dados: bool = False, ano_inicio: int = 2010):
        df = atualizar(ano_inicio) if atualizar_dados or not SAIDA.exists() else \
            pd.read_csv(SAIDA, dtype={"cnpj": str, "dt_refer": str})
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
