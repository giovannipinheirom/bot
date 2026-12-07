"""
Composição histórica do S&P 500.

Fonte automática: página da Wikipédia "List of S&P 500 companies":
  - tabela 1: composição ATUAL;
  - tabela 2: mudanças (data, quem entrou, quem saiu).
Partindo da lista de hoje e desfazendo as mudanças para trás, chega-se à composição de qualquer data.
A tabela de mudanças é mais completa a partir dos anos 2000; antes disso, a composição fica imprecisa.

Fonte alternativa: arquivo com fotografias diárias (ex.: repositório público fja05680/sp500 no GitHub,
"S&P 500 Historical Components & Changes(...).csv", colunas date,tickers) via `--importar`.

Tickers trocados (FB -> META) são normalizados para o símbolo atual, que no Yahoo traz o histórico
inteiro. Classes com ponto (BRK.B) viram hífen (BRK-B), como no Yahoo.
"""
import io
import re
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import requests

PASTA = Path("dados/sp500")
URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"

# Mudança de ticker da MESMA empresa (o histórico de preço no Yahoo fica no símbolo novo).
# Fusões em que a empresa some NÃO entram aqui. Confira/complete em config.yaml -> sp500.renomeados.
# Atenção: o mapa vale para todas as datas e segue cadeias (CBS -> VIAC -> PARA). Se um ticker antigo
# foi reaproveitado por outra empresa, a renomeação pode juntar as duas: confira os avisos.
RENOMEADOS = {
    "FB": "META", "ANTM": "ELV", "FISV": "FI", "PKI": "RVTY", "WLTW": "WTW", "RE": "EG",
    "CDAY": "DAY", "FLT": "CPAY", "ABC": "COR", "PEAK": "DOC", "BLL": "BALL", "DISCA": "WBD",
    "CBS": "VIAC", "VIAC": "PARA",
}


def yahoo(t: str) -> str:
    return str(t).strip().upper().replace(".", "-")


def normalizar(t: str, renomeados: dict | None = None) -> str:
    mapa = {yahoo(k): yahoo(v) for k, v in {**RENOMEADOS, **(renomeados or {})}.items()}
    t, vistos = yahoo(t), set()
    while t in mapa and t not in vistos:  # cadeias: CBS -> VIAC -> PARA
        vistos.add(t)
        t = mapa[t]
    return t


# ============================================================================ Wikipédia
def baixar_html() -> str:
    PASTA.mkdir(parents=True, exist_ok=True)
    arq = PASTA / "wikipedia.html"
    if arq.exists() and pd.Timestamp.now().timestamp() - arq.stat().st_mtime < 7 * 86400:
        return arq.read_text(encoding="utf-8")
    try:
        r = requests.get(URL, timeout=60, headers={"User-Agent": "bot-backtest/1.0"})
        r.raise_for_status()
        arq.write_text(r.text, encoding="utf-8")
        return r.text
    except Exception as e:
        if arq.exists():
            print(f"[sp500] usando cópia antiga da Wikipédia ({e.__class__.__name__})")
            return arq.read_text(encoding="utf-8")
        raise


def _achatar(df: pd.DataFrame) -> pd.DataFrame:
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [" ".join(str(x) for x in c if not str(x).startswith("Unnamed")).strip() for c in df.columns]
    df.columns = [re.sub(r"\[.*?\]", "", str(c)).strip() for c in df.columns]
    return df


def ler_wikipedia(html: str, renomeados: dict | None = None) -> tuple[list[str], pd.DataFrame]:
    """(tickers atuais, mudanças com colunas data, entrou, saiu)."""
    tabelas = [_achatar(t) for t in pd.read_html(io.StringIO(html))]
    atual = next(t for t in tabelas if "Symbol" in t.columns)
    atuais = sorted({normalizar(x, renomeados) for x in atual["Symbol"].dropna()})

    mud = next(t for t in tabelas if any("Added" in c for c in t.columns) and any("Removed" in c for c in t.columns))
    col_data = next(c for c in mud.columns if "date" in c.lower())
    col_add = next(c for c in mud.columns if "Added" in c and ("Ticker" in c or "Symbol" in c))
    col_rem = next(c for c in mud.columns if "Removed" in c and ("Ticker" in c or "Symbol" in c))
    m = pd.DataFrame({"data": pd.to_datetime(mud[col_data], errors="coerce"),
                      "entrou": mud[col_add], "saiu": mud[col_rem]}).dropna(subset=["data"])
    for c in ("entrou", "saiu"):
        m[c] = m[c].map(lambda x: normalizar(x, renomeados) if isinstance(x, str) and x.strip() else None)
    return atuais, m.reset_index(drop=True)


# ============================================================================ composição
class ComposicaoSP:
    """Mesma interface da composição do Ibovespa: em(data), todos, tickers()."""

    def __init__(self, inicios: list, membros: list[set], fonte: str = "wikipedia"):
        ordem = np.argsort(np.array(inicios, dtype="datetime64[ns]"))
        self._inicios = np.array(inicios, dtype="datetime64[ns]")[ordem]
        self._membros = [membros[i] for i in ordem]
        self.todos = set().union(*self._membros) if self._membros else set()
        self.fonte = fonte

    def em(self, data) -> set:
        i = np.searchsorted(self._inicios, np.datetime64(pd.Timestamp(data), "ns"), side="right") - 1
        return self._membros[i] if i >= 0 else set()

    def tickers(self) -> list[str]:
        return sorted(self.todos)

    def resumo(self) -> pd.DataFrame:
        return pd.DataFrame({"inicio": pd.to_datetime(self._inicios), "membros": [len(m) for m in self._membros]})

    def desde(self, inicio) -> "ComposicaoSP":
        """Só os períodos que importam a partir de `inicio` (o vigente nessa data e os seguintes)."""
        i = max(0, np.searchsorted(self._inicios, np.datetime64(pd.Timestamp(inicio), "ns"), side="right") - 1)
        return ComposicaoSP(list(self._inicios[i:]), self._membros[i:], self.fonte)


def reconstruir(atuais: list[str], mudancas: pd.DataFrame, log=print) -> ComposicaoSP:
    """Desfaz as mudanças de trás para frente: antes de D = (depois de D) - entraram + saíram."""
    membros = set(atuais)
    inicios, conjuntos, problemas = [], [], []
    for d, g in sorted(mudancas.groupby("data"), key=lambda x: x[0], reverse=True):
        inicios.append(d)
        conjuntos.append(set(membros))
        entraram = {t for t in g["entrou"] if t}
        sairam = {t for t in g["saiu"] if t}
        problemas += [(d.date(), t) for t in entraram - membros]  # entrou mas não está na lista seguinte
        membros = (membros - entraram) | sairam
    inicios.append(pd.Timestamp("1900-01-01"))
    conjuntos.append(set(membros))
    if problemas and log:
        log(f"[sp500] {len(problemas)} entradas sem correspondência (ticker trocado? complete sp500.renomeados): "
            + ", ".join(f"{t} ({d})" for d, t in problemas[:10]))
    return ComposicaoSP(inicios, conjuntos)


def importar_fotografias(arquivo, renomeados: dict | None = None) -> ComposicaoSP:
    """CSV com colunas date,tickers (tickers separados por vírgula), uma linha por data."""
    df = pd.read_csv(arquivo)
    df.columns = [c.strip().lower() for c in df.columns]
    inicios, conjuntos, anterior = [], [], None
    for d, tks in zip(pd.to_datetime(df["date"]), df["tickers"]):
        s = {normalizar(t, renomeados) for t in str(tks).split(",") if t.strip()}
        if s != anterior:  # guarda só quando muda
            inicios.append(d)
            conjuntos.append(s)
            anterior = s
    return ComposicaoSP(inicios, conjuntos, fonte="importada")


def carregar(renomeados: dict | None = None, log=print) -> ComposicaoSP:
    """Composição importada (se houver em dados/sp500/importada.csv) ou reconstruída pela Wikipédia."""
    imp = PASTA / "importada.csv"
    if imp.exists():
        return importar_fotografias(imp, renomeados)
    atuais, mud = ler_wikipedia(baixar_html(), renomeados)
    return reconstruir(atuais, mud, log)


def cobertura(comp: ComposicaoSP, px: pd.DataFrame, datas) -> pd.DataFrame:
    """Que fração do índice tinha preço em cada data (o resto é o viés de sobrevivência que sobrou)."""
    out = []
    for d in datas:
        m = comp.em(d)
        if not m:
            continue
        linha = px.loc[:d].iloc[-1] if len(px.loc[:d]) else pd.Series(dtype=float)
        com = [t for t in m if t in px.columns and pd.notna(linha.get(t))]
        out.append({"data": pd.Timestamp(d).date(), "membros": len(m), "com_preco": len(com),
                    "cobertura": len(com) / len(m), "sem_preco": " ".join(sorted(m - set(com))[:10])})
    return pd.DataFrame(out)
