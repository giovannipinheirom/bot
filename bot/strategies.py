"""
10 "mestres" — regras INSPIRADAS nos princípios públicos de investidores conhecidos.
Não são as carteiras reais deles; são heurísticas que traduzem a filosofia em números.
Cada função devolve um score em [-1, 1] (vender ... comprar) e um motivo.
"""

def _clip(x):
    return max(-1.0, min(1.0, x))


def _n(v):
    return v if isinstance(v, (int, float)) else None


# ---------------- AÇÕES ----------------
def buffett(t, f):
    """Qualidade + preço razoável: ROE alto, dívida baixa, margem boa, P/L não absurdo."""
    roe, de, pm, pe = _n(f.get("returnOnEquity")), _n(f.get("debtToEquity")), _n(f.get("profitMargins")), _n(f.get("trailingPE"))
    if roe is None or pe is None:
        return 0.0, "sem fundamentos"
    s = (0.4 if roe > 0.15 else -0.2) + (0.2 if de is not None and de < 80 else -0.1)
    s += 0.2 if pm and pm > 0.10 else 0
    s += 0.3 if 0 < pe < 20 else (-0.3 if pe > 35 or pe < 0 else 0)
    s += 0.2 if t["drawdown"] < -0.15 else 0  # "seja ganancioso quando os outros têm medo"
    return _clip(s), f"ROE={roe:.0%} P/L={pe:.1f}"


def graham(t, f):
    """Margem de segurança: P/L * P/VP < 22,5."""
    pe, pb = _n(f.get("trailingPE")), _n(f.get("priceToBook"))
    if not pe or not pb or pe <= 0:
        return 0.0, "sem fundamentos"
    g = pe * pb
    return _clip((22.5 - g) / 22.5), f"P/L*P/VP={g:.1f}"


def lynch(t, f):
    """PEG < 1 = crescimento barato."""
    pe, g = _n(f.get("trailingPE")), _n(f.get("earningsGrowth"))
    peg = _n(f.get("pegRatio")) or (pe / (g * 100) if pe and g and g > 0 else None)
    if not peg or peg <= 0:
        return 0.0, "PEG indisponível"
    return _clip(1 - peg), f"PEG={peg:.2f}"


def barsi(t, f):
    """Dividendos consistentes, comprar em queda (estilo Luiz Barsi)."""
    dy = _n(f.get("dividendYield"))
    if dy is None:
        return 0.0, "sem DY"
    dy = dy / 100 if dy > 1 else dy
    s = (dy - 0.05) * 10 + (0.2 if t["drawdown"] < -0.10 else 0)
    return _clip(s), f"DY={dy:.1%}"


def oneil(t, f):
    """CAN SLIM / momentum: perto da máxima de 52s, acima das médias, volume subindo."""
    perto_max = t["preco"] / t["maxima_52s"]
    s = (0.4 if perto_max > 0.9 else -0.2) + (0.3 if t["preco"] > t["sma50"] > t["sma200"] else -0.3)
    s += 0.2 if t["volume_rel"] > 1.2 else 0
    s += -0.5 if t["preco"] < t["sma50"] * 0.92 else 0  # corta perdas rápido
    return _clip(s), f"{perto_max:.0%} da máx 52s"


def dalio(t, f):
    """Paridade de risco: penaliza ativos muito voláteis, favorece estabilidade."""
    v = t["vol_anual"]
    return _clip(0.5 - v * 1.5 + (0.2 if t["ret_6m"] > 0 else -0.2)), f"vol={v:.0%}"


# ---------------- CRIPTO (e tendência geral) ----------------
def tudor_jones(t, f):
    """'Nada de bom acontece abaixo da média de 200 dias.'"""
    d = t["preco"] / t["sma200"] - 1
    return _clip(d * 4), f"{d:+.0%} vs MM200"


def saylor(t, f, ticker=""):
    """Acumular BTC sempre, mais forte em quedas."""
    if not ticker.startswith("BTC"):
        return 0.0, "só BTC"
    s = 0.3 + (0.5 if t["drawdown"] < -0.25 else 0) + (0.2 if t["rsi"] < 35 else 0)
    return _clip(s), f"DD={t['drawdown']:.0%}"


def cathie_wood(t, f):
    """Inovação disruptiva: crescimento forte, tolera volatilidade, compra fraqueza em tendência longa."""
    g = _n(f.get("revenueGrowth")) or 0
    s = g * 2 + (0.3 if t["ret_12m"] > 0.3 else 0) + (0.2 if t["rsi"] < 40 and t["ret_12m"] > 0 else 0)
    return _clip(s), f"cresc.receita={g:.0%}"


def raoul_pal(t, f):
    """Macro/momentum de médio prazo + MACD."""
    s = t["ret_3m"] * 2 + (0.3 if t["macd_hist"] > 0 else -0.3) + (-0.3 if t["rsi"] > 78 else 0)
    return _clip(s), f"3m={t['ret_3m']:+.0%}"


ACOES = {"buffett": buffett, "graham": graham, "lynch": lynch, "barsi": barsi,
         "oneil": oneil, "dalio": dalio, "tudor_jones": tudor_jones}
CRIPTO = {"tudor_jones": tudor_jones, "saylor": saylor, "cathie_wood": cathie_wood,
          "raoul_pal": raoul_pal, "dalio": dalio, "oneil": oneil}


def avaliar(ticker, t, f):
    tabela = CRIPTO if ticker.endswith("-USD") else ACOES
    out = {}
    for nome, fn in tabela.items():
        out[nome] = fn(t, f, ticker) if nome == "saylor" else fn(t, f)
    return out
