"""
Universo cripto histórico SEM viés de sobrevivência.

Preços: Binance, pares em USDT (tratados como US$).
  - Arquivo público data.binance.vision: histórico diário de TODOS os pares que já existiram,
    inclusive os retirados (LUNA, FTT...). Usado para os pares que não negociam mais.
  - API pública /api/v3/klines: pares ainda negociados (mais rápido).
Composição: não há valor de mercado histórico gratuito, então o critério é LIQUIDEZ:
  no 1º dia de cada mês, as N moedas com maior mediana de volume diário (US$) nos 90 dias
  anteriores, com pelo menos 60 dias de negociação na janela. Ficam de fora stablecoins
  (lista + preço grudado em US$ 1), tokens alavancados (BTCUP, ETHBEAR...), tokens
  "embrulhados" (WBTC...) e moedas fiduciárias. Só usa dados ANTERIORES a cada mês.
Tickers no padrão do bot: BTCUSDT -> BTC-USD.
"""
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from .sp500 import ComposicaoSP

PASTA = Path("dados/cripto")
S3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
PREFIXO = "data/spot/monthly/klines/"
ARQ_MES = "https://data.binance.vision/data/spot/monthly/klines/{s}/1d/{s}-1d-{a}-{m:02d}.zip"
API = "https://api.binance.com/api/v3"

ESTAVEIS = {"USDT", "USDC", "BUSD", "TUSD", "USDP", "PAX", "DAI", "FDUSD", "USDS", "USDSB", "SUSD", "UST",
            "USTC", "GUSD", "FRAX", "LUSD", "USDD", "PYUSD", "EURI", "AEUR", "XUSD", "USD1", "BFUSD", "USDE"}
FIAT = {"EUR", "GBP", "AUD", "BRL", "TRY", "RUB", "NGN", "UAH", "BIDR", "IDRT", "BKRW", "ZAR", "JPY", "ARS",
        "MXN", "PLN", "RON", "COP", "CZK"}
EMBRULHADOS = {"WBTC", "WBETH", "BETH", "BBTC", "PAXG", "BTCST", "STETH", "WETH", "BNSOL", "WBNB"}
ALAVANCADOS = ("UP", "DOWN", "BULL", "BEAR")


def ticker(simbolo: str) -> str:
    return simbolo[:-4] + "-USD" if simbolo.endswith("USDT") else simbolo


def excluido(base: str, bases: set) -> bool:
    """Fora do universo: stable, fiat, embrulhado ou alavancado (BTCUP só se BTC existir: JUP fica)."""
    if base in ESTAVEIS or base in FIAT or base in EMBRULHADOS:
        return True
    for suf in ALAVANCADOS:
        if base.endswith(suf) and len(base) > len(suf) and base[:-len(suf)] in bases:
            return True
    return False


# ============================================================================ listagem
def simbolos_usdt(sessao=None) -> list[str]:
    """Todos os pares XXXUSDT que já existiram (listagem do arquivo público, com paginação)."""
    PASTA.mkdir(parents=True, exist_ok=True)
    cache = PASTA / "simbolos.txt"
    if cache.exists() and pd.Timestamp.now().timestamp() - cache.stat().st_mtime < 7 * 86400:
        return cache.read_text().split()
    s = sessao or requests.Session()
    simbolos, marcador = [], ""
    while True:
        r = s.get(S3, params={"delimiter": "/", "prefix": PREFIXO, "marker": marcador}, timeout=60)
        r.raise_for_status()
        raiz = ET.fromstring(r.content)
        ns = {"s": raiz.tag.split("}")[0].strip("{")} if raiz.tag.startswith("{") else {}
        q = (lambda tag: f"s:{tag}") if ns else (lambda tag: tag)
        prefixos = [p.text for p in raiz.findall(f".//{q('CommonPrefixes')}/{q('Prefix')}", ns)]
        simbolos += [p.rstrip("/").split("/")[-1] for p in prefixos]
        truncado = (raiz.findtext(q("IsTruncated"), default="false", namespaces=ns) or "").lower() == "true"
        if not truncado or not prefixos:
            break
        marcador = raiz.findtext(q("NextMarker"), default="", namespaces=ns) or prefixos[-1]
    out = sorted({x for x in simbolos if x.endswith("USDT")})
    cache.write_text("\n".join(out))
    return out


def negociados_hoje(sessao=None) -> set | None:
    try:
        r = (sessao or requests).get(f"{API}/exchangeInfo", timeout=30)
        r.raise_for_status()
        return {x["symbol"] for x in r.json()["symbols"] if x.get("status") == "TRADING"}
    except Exception:
        return None  # API bloqueada/indisponível: usa só o arquivo público


# ============================================================================ candles
def _tabela(linhas) -> pd.DataFrame:
    """Colunas da Binance: abertura, open, high, low, close, volume, fechamento, volume em US$..."""
    df = pd.DataFrame(linhas).iloc[:, [0, 4, 7]]
    df.columns = ["t", "fech", "volume"]
    df = df[pd.to_numeric(df["t"], errors="coerce").notna()]  # pula cabeçalho, se houver
    t = pd.to_numeric(df["t"]).astype("int64").to_numpy()
    ms = np.where(t > 10 ** 14, t // 1000, t)  # a partir de 2025 o arquivo usa microssegundos
    datas = pd.to_datetime(ms, unit="ms").normalize()
    return pd.DataFrame({"data": datas, "fech": pd.to_numeric(df["fech"]).to_numpy(),
                         "volume": pd.to_numeric(df["volume"]).to_numpy()})


def klines_arquivo(simbolo: str, inicio: str, sessao=None) -> pd.DataFrame:
    """Mês a mês no arquivo público. Para depois de 3 meses seguidos sem arquivo (par retirado)."""
    s = sessao or requests.Session()
    partes, vazios, achou = [], 0, False
    mes = pd.Timestamp(inicio).to_period("M")
    ultimo = (pd.Timestamp(date.today()) - pd.DateOffset(months=1)).to_period("M")
    while mes <= ultimo:
        r = s.get(ARQ_MES.format(s=simbolo, a=mes.year, m=mes.month), timeout=60)
        if r.status_code == 200:
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                partes.append(_tabela(pd.read_csv(z.open(z.namelist()[0]), header=None).values.tolist()))
            achou, vazios = True, 0
        else:
            vazios += 1
            if achou and vazios >= 3:
                break
        mes += 1
    return pd.concat(partes, ignore_index=True) if partes else pd.DataFrame(columns=["data", "fech", "volume"])


def klines_api(simbolo: str, inicio: str, sessao=None) -> pd.DataFrame:
    s = sessao or requests.Session()
    ini = int(pd.Timestamp(inicio).timestamp() * 1000)
    partes = []
    while True:
        r = s.get(f"{API}/klines", params={"symbol": simbolo, "interval": "1d", "startTime": ini, "limit": 1000},
                  timeout=30)
        r.raise_for_status()
        dados = r.json()
        if not dados:
            break
        partes.append(_tabela(dados))
        if len(dados) < 1000:
            break
        ini = int(dados[-1][0]) + 86_400_000
    return pd.concat(partes, ignore_index=True) if partes else pd.DataFrame(columns=["data", "fech", "volume"])


def _um(simbolo: str, inicio: str, ativo: bool | None) -> pd.DataFrame:
    arq = PASTA / f"{simbolo}.csv.gz"
    morto = arq.with_suffix(".morto")
    idade = pd.Timestamp.now().timestamp() - arq.stat().st_mtime if arq.exists() else 1e18
    if arq.exists() and (morto.exists() or idade < 20 * 3600):
        return pd.read_csv(arq, parse_dates=["data"])  # retirado não muda; ativo: 1x por dia
    s = requests.Session()
    try:
        df = klines_api(simbolo, inicio, s) if ativo else klines_arquivo(simbolo, inicio, s)
    except Exception:
        df = klines_arquivo(simbolo, inicio, s) if ativo else pd.DataFrame()
    if df.empty:
        return pd.read_csv(arq, parse_dates=["data"]) if arq.exists() else df
    df = df.drop_duplicates("data").sort_values("data")
    df.to_csv(arq, index=False)
    if ativo is False and df["data"].max() < pd.Timestamp(date.today()) - pd.Timedelta(days=60):
        morto.touch()
    return df


def historico(inicio: str = "2017-08-01", workers: int = 8, log=print) -> pd.DataFrame:
    """Todos os pares em USDT (vivos e retirados): data, ticker, fech (US$), volume (US$)."""
    PASTA.mkdir(parents=True, exist_ok=True)
    sess = requests.Session()
    simbolos = simbolos_usdt(sess)
    vivos = negociados_hoje(sess)
    log(f"[cripto] {len(simbolos)} pares em USDT na história da Binance"
        + (f"; {len([x for x in simbolos if x in vivos])} ainda negociados" if vivos else ""))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        res = list(ex.map(lambda s: (s, _um(s, inicio, (s in vivos) if vivos is not None else None)), simbolos))
    partes = [df.assign(ticker=ticker(s)) for s, df in res if not df.empty]
    return pd.concat(partes, ignore_index=True) if partes else pd.DataFrame()


# ============================================================================ composição
def reconstruir(hist: pd.DataFrame, inicio: str, top: int = 20, janela: int = 90, min_dias: int = 60,
                log=print) -> ComposicaoSP:
    """No 1º dia de cada mês: as `top` mais negociadas nos `janela` dias ANTERIORES."""
    h = hist[hist["data"] >= pd.Timestamp(inicio) - pd.Timedelta(days=janela)]
    bases = {t.replace("-USD", "") for t in h["ticker"].unique()}
    vol = h.pivot_table(index="data", columns="ticker", values="volume", aggfunc="last").sort_index()
    preco = h.pivot_table(index="data", columns="ticker", values="fech", aggfunc="last").sort_index()
    ok_nome = [t for t in vol.columns if not excluido(t.replace("-USD", ""), bases)]
    inicios, membros = [], []
    for mes in pd.date_range(pd.Timestamp(inicio), pd.Timestamp(date.today()), freq="MS"):
        jan = (vol.index >= mes - pd.Timedelta(days=janela)) & (vol.index < mes)
        v, p = vol.loc[jan, ok_nome], preco.loc[jan, ok_nome]
        if v.empty:
            continue
        dias = v.notna().sum()
        estavel = ((p > 0.97) & (p < 1.03)).sum() / dias.replace(0, np.nan) > 0.9  # grudada em US$ 1
        cand = v.median()[(dias >= min_dias) & ~estavel.fillna(False)].sort_values(ascending=False)
        if len(cand):
            inicios.append(mes)
            membros.append(set(cand.index[:top]))
    comp = ComposicaoSP(inicios, membros, fonte=f"top {top} por volume (Binance)")
    if log and inicios:
        log(f"[cripto] {len(inicios)} meses, {len(comp.todos)} moedas passaram pelo top {top}")
    return comp


def precos(hist: pd.DataFrame, tickers=None) -> pd.DataFrame:
    h = hist if tickers is None else hist[hist["ticker"].isin(set(tickers))]
    return h.pivot_table(index="data", columns="ticker", values="fech", aggfunc="last").sort_index()
