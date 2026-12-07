"""Orquestra: universo -> dados -> indicadores -> mestres + LLM -> decisão com gestão de risco.

Tudo em R$: preço de ação dos EUA e de cripto é convertido pelo dólar do momento (como no backtest).
Universo:
  modo fixo     as listas de `ativos` do config.yaml.
  modo indices  os membros ATUAIS dos índices escolhidos (Ibovespa, S&P 500, top cripto), pela mesma
                regra do backtest. Posição em papel que saiu do índice é vendida no ciclo seguinte.
O LLM (lento) só analisa as posições abertas e os `max_llm` melhores candidatos pelos mestres.
"""
from datetime import date

from . import data, indicators, news, strategies, universo
from .aprendizado import Aprendizado, mercado
from .llm import LLM
from .noticias import Noticias
from .portfolio import Carteira

AVISO_MOEDAS = """
O banco {banco} é de uma versão antiga do bot, que guardava preço de ação dos EUA e de cripto
em US$ e somava com R$ (o patrimônio dele está errado). Agora tudo é em R$.
Para recomeçar a simulação, troque `banco:` no config.yaml (ex.: simulacao_v2.db) ou apague {banco}.
"""


class Motor:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.r = cfg["risco"]
        self.pesos = cfg["pesos"]
        self.llm = LLM(**{k: cfg["llm"][k] for k in ("url", "modelo", "ativo")})
        self.cart = Carteira(cfg["banco"], cfg["capital_inicial"], self.r["taxa_corretagem"])
        if self.cart.misturou_moedas():
            raise SystemExit(AVISO_MOEDAS.format(banco=cfg["banco"]))
        u = cfg.get("universo") or {}
        self.modo = u.get("modo", "fixo")
        self.indices = list(u.get("indices", universo.INDICES))
        self.max_llm = int(u.get("max_llm", 15))
        self.apr = Aprendizado(self.cart.db, cfg)
        self.noticias = Noticias(self.cart.db, cfg, self.llm)
        self.pesos_mkt = self.apr.pesos_atuais() if self.apr.ativo else {}

    def pesos_de(self, ticker: str | None) -> dict:
        """Pesos aprendidos do mercado do ativo (aprendizado ligado); senão os do config."""
        if ticker and self.pesos_mkt.get(mercado(ticker)):
            return {**self.pesos, **self.pesos_mkt[mercado(ticker)]}
        return self.pesos

    def score(self, sinais: dict, ticker: str | None = None) -> float:
        pesos = self.pesos_de(ticker)
        num = sum(pesos.get(m, 1.0) * s for m, (s, _) in sinais.items() if s != 0)
        den = sum(pesos.get(m, 1.0) for m, (s, _) in sinais.items() if s != 0)
        return num / den if den else 0.0

    # ------------------------------------------------------------------ universo
    def universo(self, log=print) -> tuple[list[str], dict]:
        """(tickers que podem ser comprados, {índice: membros} — vazio no modo fixo)."""
        if self.modo == "indices":
            mapa = universo.atual(self.cfg, self.indices, log)
            if not mapa:
                log("[universo] nenhum índice disponível: este ciclo só cuida das posições abertas")
            return sorted(set().union(*mapa.values())) if mapa else [], mapa
        if self.modo != "fixo":
            log(f"[universo] modo desconhecido '{self.modo}'; usando a lista fixa")
        return list(self.cfg["ativos"]["acoes"]) + list(self.cfg["ativos"]["cripto"]), {}

    @staticmethod
    def fora_do_indice(posicoes, mapa: dict) -> dict:
        """{ticker: índice} das posições que saíram do índice. Só julga com o índice carregado:
        se a fonte falhou (ou o índice não está no config), a posição fica e segue as regras normais."""
        out = {}
        for tk in posicoes:
            ind = universo.indice_de(tk)
            if mapa.get(ind) and tk not in mapa[ind]:
                out[tk] = ind
        return out

    # ------------------------------------------------------------------ análise
    def preparar(self, ticker: str, df):
        """Indicadores + fundamentos + mestres (sem o LLM). Indicadores na moeda do ativo."""
        t = indicators.calcular(df)
        f = data.fundamentos(ticker, t["preco"])
        return t, strategies.avaliar(ticker, t, f)

    def analisar(self, ticker: str):
        """Um ativo só, completo (com LLM). Útil para inspecionar."""
        df = data.historico(ticker)
        if len(df) < 60:
            return None
        t, sinais = self.preparar(ticker, df)
        sinais["noticias_llm"] = self.llm.sentimento(ticker, news.manchetes(ticker), t)
        return t, sinais, self.score(sinais, ticker)

    def render_caixa(self, log=print):
        """Caixa parado rende CDI (taxa diária do Banco Central; sem internet, a taxa de reserva do config)."""
        try:
            from . import precos as px_bc
            bt = self.cfg.get("backtest") or {}
            taxas = px_bc.cdi_diario(str(bt.get("inicio", "2019-01-01")), float(bt.get("cdi_fallback_anual", 0.10)))
            ganho, n = self.cart.render_cdi(taxas)
            if n:
                log(f"[caixa] rendeu R$ {ganho:,.2f} de CDI ({n} dia(s) útil(eis))")
        except Exception as e:
            log(f"[caixa] CDI indisponível ({e.__class__.__name__}: {e}): caixa sem rendimento neste ciclo")

    def ciclo(self, verbose=True):
        log = print if verbose else (lambda *a, **k: None)
        if self.apr.ativo:
            try:  # 1x por dia: corrige previsões vencidas e recalcula os pesos
                self.pesos_mkt = self.apr.atualizar(log=log)
            except Exception as e:
                log(f"[aprendizado] falhou ({e.__class__.__name__}: {e}); seguindo com os pesos anteriores")
        self.render_caixa(log)
        compraveis, mapa = self.universo(log)
        pos = self.cart.posicoes()
        todos = list(dict.fromkeys(compraveis + list(pos)))
        hist = data.historicos(todos, log=log)
        fx = data.dolar_hoje() if any(not t.endswith(".SA") for t in todos) else 1.0
        if fx is None:
            log("[câmbio] dólar indisponível: ativos dos EUA e cripto ficam fora deste ciclo")
        data.preparar_fundamentos([t for t in todos if t in hist])

        analises = {}
        for tk in todos:
            df = hist.get(tk)
            if df is None or len(df) < 60 or (fx is None and not tk.endswith(".SA")):
                continue
            try:
                t, sinais = self.preparar(tk, df)
            except Exception as e:
                log(f"[{tk}] erro: {e}")
                continue
            t["preco_brl"] = t["preco"] * (1.0 if tk.endswith(".SA") else fx)
            analises[tk] = (t, sinais)

        # LLM: posições abertas + os melhores candidatos pelos mestres
        pre = sorted(analises, key=lambda k: -self.score(analises[k][1], k))
        com_llm = [k for k in pre if k in pos] + [k for k in pre if k not in pos][:self.max_llm]
        if self.llm.ativo:
            # gatilho: fato relevante novo ou notícia de feed geral sobre qualquer ativo do universo
            try:
                gat = self.noticias.gatilhos(compraveis, log) | self.noticias.pendentes()
            except Exception as e:
                log(f"[notícias] gatilhos indisponíveis ({e.__class__.__name__}: {e})")
                gat = set()
            com_llm += [k for k in pre if k in gat and k not in com_llm][:int(self.noticias.p["max_gatilhos"])]
            try:  # busca (pelo nome) só do que é novo e o LLM lê cada notícia nova uma vez
                self.noticias.coletar(com_llm, log)
                self.noticias.analisar(com_llm, {k: analises[k][0] for k in com_llm}, log)
            except Exception as e:
                log(f"[notícias] falha na coleta/análise ({e.__class__.__name__}: {e})")
        for tk in com_llm:
            t, sinais = analises[tk]
            sinais["noticias_llm"] = self.noticias.voto(tk, self.pesos_de(tk)) if self.llm.ativo \
                else (0.0, "LLM desligado")
            self.cart.registrar_sinais(tk, sinais)
        scores = {tk: self.score(s, tk) for tk, (_, s) in analises.items()}
        precos = {tk: t["preco_brl"] for tk, (t, _) in analises.items()}

        # quem saiu do índice é vendido (no backtest a estratégia também deixa de enxergá-lo)
        vendidos = set()
        for tk, ind in self.fora_do_indice(pos, mapa).items():
            if tk in precos:
                self.cart.vender(tk, precos[tk], scores.get(tk, 0.0), f"saiu do índice {ind}")
                vendidos.add(tk)
                log(f"{tk:10s} VENDA: saiu do índice {ind}")
            else:
                log(f"{tk:10s} saiu do índice {ind}, mas está sem preço: fica para o próximo ciclo")

        total = self.cart.valor_total(precos)
        pos = self.cart.posicoes()
        ok_compra = set(compraveis)
        mostrar = set(com_llm)
        for tk in sorted(analises, key=lambda k: -scores[k]):
            if tk in vendidos:
                continue
            t, sinais = analises[tk]
            p, sc = t["preco_brl"], scores[tk]
            motivo = "; ".join(f"{m}:{s:+.2f}" for m, (s, _) in sinais.items() if s)
            agiu = False
            if tk in pos:
                q, pm = pos[tk]
                var = p / pm - 1
                if var <= -self.r["stop_loss"]:
                    self.cart.vender(tk, p, sc, f"STOP LOSS {var:.1%}")
                    agiu = True
                elif var >= self.r["take_profit"]:
                    self.cart.vender(tk, p, sc, f"TAKE PROFIT {var:.1%} (metade)", fracao=0.5)
                    agiu = True
                elif sc <= self.r["limiar_venda"]:
                    self.cart.vender(tk, p, sc, motivo)
                    agiu = True
            if sc >= self.r["limiar_compra"] and tk in ok_compra and not agiu:
                atual = self.cart.posicoes().get(tk, (0, 0))[0] * p
                alvo = total * self.r["max_por_posicao"] * min(1.0, sc)
                if alvo - atual > total * 0.01 and self.cart.caixa >= 10:
                    self.cart.comprar(tk, alvo - atual, p, sc, motivo)
                    agiu = True
            if verbose and (agiu or tk in mostrar):
                print(f"{tk:10s} R$ {p:>10.2f} score={sc:+.2f}  {motivo[:90]}")

        total = self.cart.valor_total(precos)
        self.cart.registrar_precos(precos, scores)
        # diário de previsões: voto de cada mestre/LLM e o score final ("_score" = o sistema todo)
        votos = {tk: {**{m: v for m, (v, _) in s.items()}, "_score": scores[tk]} for tk, (_, s) in analises.items()}
        self.apr.registrar_dia(str(date.today()), votos, precos)
        self.cart.registrar_patrimonio(total)
        if verbose:
            n_idx = ", ".join(f"{k} {len(v)}" for k, v in mapa.items())
            print(f"\nAnalisados: {len(analises)} ativos" + (f" (índices: {n_idx})" if mapa else "")
                  + f" | LLM em {len(com_llm)}" + (f" | dólar R$ {fx:.4f}" if fx and fx != 1.0 else ""))
            ref = self.cart.ref_cdi()
            print(f"Caixa: R$ {self.cart.caixa:,.2f} | Patrimônio: R$ {total:,.2f}"
                  + (f" | se estivesse todo no CDI: R$ {ref:,.2f} ({total / ref - 1:+.2%})" if ref else ""))
        return total
