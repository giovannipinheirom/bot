"""
Universo do modo ao vivo pelos ÍNDICES: os mesmos critérios do backtest, aplicados a hoje.

  ibov   carteira oficial do dia (API da B3); se falhar, a última carteira oficial/reconstruída
         guardada em dados/b3/ que ainda vale; se não houver, reconstrói o quadrimestre vigente
         pelo COTAHIST (mesma regra do `backtest ibov`).
  sp500  lista atual da Wikipédia (mesma fonte do `backtest sp500`).
  cripto top N por mediana de volume nos 90 dias antes do 1º dia do mês, só pares vivos da
         Binance (mesma regra do `backtest cripto_hist`; as retiradas não negociam mais mesmo).

Guardado em dados/universo_atual.json: Ibovespa e S&P 500 1x por dia, cripto 1x por mês (a regra
só muda a composição na virada do mês). Se a fonte falhar, usa a última lista com até 40 dias.
"""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import pandas as pd

ARQ = Path("dados/universo_atual.json")
INDICES = ("ibov", "sp500", "cripto")
VALIDADE_DIAS = 40


def indice_de(ticker: str) -> str:
    """A que índice um ticker pertenceria: .SA -> ibov, -USD -> cripto, o resto -> sp500."""
    if ticker.endswith(".SA"):
        return "ibov"
    if ticker.endswith("-USD"):
        return "cripto"
    return "sp500"


def _chave(indice: str, hoje: date) -> str:
    return f"{hoje:%Y-%m}" if indice == "cripto" else str(hoje)


# ============================================================================ fontes
def ibov_atual(hoje: date, log=print) -> tuple[set, str]:
    from . import b3
    try:
        of = b3.carteira_atual_b3()
        if len(of) >= 30:
            b3.salvar_oficiais(of)
            return {f"{t}.SA" for t in of["ticker"]}, "carteira oficial B3 do dia"
    except Exception as e:
        log(f"[universo] carteira oficial da B3 indisponível ({e.__class__.__name__})")
    partes = {}
    for nome in ("ibov_reconstruida.csv", "ibov_oficial.csv"):
        arq = b3.PASTA / nome
        if arq.exists():
            partes[nome] = pd.read_csv(arq)
    if partes:
        comp = b3.Composicao(b3.Composicao.combinar(partes.get("ibov_reconstruida.csv", pd.DataFrame()),
                                                    partes.get("ibov_oficial.csv", pd.DataFrame())))
        m = comp.em(pd.Timestamp(hoje))
        if m:
            return m, "carteira guardada em dados/b3"
    ini = b3.inicio_quadrimestre(pd.Timestamp(hoje))
    log("[universo] reconstruindo o Ibovespa do quadrimestre pelo COTAHIST (demora na 1ª vez)...")
    hist = b3.historico(ini.year - 1)
    if hist.empty:
        raise RuntimeError("sem o COTAHIST da B3")
    rec = b3.reconstruir(hist, ini)
    return (b3.Composicao(rec).em(pd.Timestamp(hoje)) if not rec.empty else set()), "reconstruída (COTAHIST)"


def sp500_atual(renomeados: dict | None = None, log=print) -> tuple[set, str]:
    from . import sp500
    atuais, _ = sp500.ler_wikipedia(sp500.baixar_html(), renomeados)
    return set(atuais), "Wikipédia (lista atual)"


def cripto_atual(hoje: date, top: int = 20, janela: int = 90, workers: int = 8, log=print) -> tuple[set, str]:
    """Top N do mês corrente, só com os pares vivos (baixa só a janela necessária, não a história)."""
    import requests
    from . import cripto
    sess = requests.Session()
    vivos = cripto.negociados_hoje(sess)
    if not vivos:
        raise RuntimeError("API da Binance indisponível")
    mes = pd.Timestamp(hoje).replace(day=1)
    ini = str((mes - pd.Timedelta(days=janela + 5)).date())
    pares = sorted(s for s in vivos if s.endswith("USDT"))

    def um(s):
        try:
            return cripto.klines_api(s, ini, sess).assign(ticker=cripto.ticker(s))
        except Exception:
            return pd.DataFrame()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        partes = [d for d in ex.map(um, pares) if not d.empty]
    if not partes:
        raise RuntimeError("sem candles da Binance")
    hist = pd.concat(partes, ignore_index=True)
    comp = cripto.reconstruir(hist, str(mes.date()), top=top, janela=janela, log=None)
    return comp.em(pd.Timestamp(hoje)), f"top {top} por volume (Binance)"


# ============================================================================ cache
def _ler() -> dict:
    try:
        return json.loads(ARQ.read_text(encoding="utf-8"))
    except Exception:
        return {}


def atual(cfg: dict, indices=INDICES, log=print, hoje: date | None = None) -> dict[str, set]:
    """{indice: membros de hoje}. Índice que não deu para obter (nem do cache) fica de fora."""
    hoje = hoje or date.today()
    cache, mudou, out = _ler(), False, {}
    cc = cfg.get("cripto_hist") or {}
    fontes = {
        "ibov": lambda: ibov_atual(hoje, log),
        "sp500": lambda: sp500_atual((cfg.get("sp500") or {}).get("renomeados"), log),
        "cripto": lambda: cripto_atual(hoje, cc.get("top", 20), cc.get("janela_dias", 90), log=log),
    }
    for ind in indices:
        if ind not in fontes:
            log(f"[universo] índice desconhecido: {ind} (use {', '.join(INDICES)})")
            continue
        velho = cache.get(ind) or {}
        if velho.get("chave") == _chave(ind, hoje) and velho.get("membros"):
            out[ind] = set(velho["membros"])
            continue
        try:
            membros, fonte = fontes[ind]()
        except Exception as e:
            membros, fonte = set(), f"erro: {e.__class__.__name__}: {e}"
        if membros:
            cache[ind] = {"chave": _chave(ind, hoje), "atualizado": str(hoje), "fonte": fonte,
                          "membros": sorted(membros)}
            mudou = True
            out[ind] = set(membros)
            log(f"[universo] {ind}: {len(membros)} ativos ({fonte})")
            continue
        idade = (hoje - date.fromisoformat(velho["atualizado"])).days if velho.get("atualizado") else None
        if idade is not None and idade <= VALIDADE_DIAS and velho.get("membros"):
            out[ind] = set(velho["membros"])
            log(f"[universo] {ind}: fonte falhou ({fonte}); usando a lista de {idade} dia(s) atrás")
        else:
            log(f"[universo] {ind}: indisponível ({fonte}); fica fora deste ciclo")
    if mudou:
        ARQ.parent.mkdir(parents=True, exist_ok=True)
        ARQ.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    return out
