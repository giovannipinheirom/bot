"""
Imposto de renda de PESSOA FÍSICA no Brasil, para o backtest.

Regras modeladas (configuráveis em config.yaml -> impostos; confira a legislação vigente):
- Ações B3, swing trade: 15% sobre o resultado líquido do mês; ISENTO se as vendas de ações
  no mês somarem até R$ 20 mil; prejuízo é acumulado e compensa lucros futuros.
- ETFs da B3 (usados nas referências Ibovespa/S&P): 15%, sem isenção, com compensação.
- Cripto em exchange brasileira (ganho de capital): isento se as vendas do mês somarem até
  R$ 35 mil; acima, 15% até R$ 5 mi de lucro, 17,5% até 10 mi, 20% até 30 mi, 22,5% acima.
  Prejuízo NÃO compensa (cada venda com lucro é tributada).
- Ações/cripto no exterior (Lei 14.754/2023): 15% sobre o resultado do ANO, em reais, com
  compensação de prejuízos; dividendos de ações americanas: 30% retidos nos EUA.
- Caixa em renda fixa (CDI): alíquota sobre o rendimento (15% = aplicação acima de 2 anos).
- Dividendos de ações B3: isentos por padrão (desde 2026, 10% acima de R$ 50 mil/mês por empresa).

O imposto mensal é pago no 1º dia do mês seguinte (o DARF vence no fim do mês; é levemente
conservador). O do exterior, no 1º dia do ano seguinte.
"""
import copy
from dataclasses import dataclass, field

INF = float("inf")


ETFS_B3 = {"BOVA11.SA", "IVVB11.SA", "SMAL11.SA", "HASH11.SA", "DIVO11.SA", "SPXI11.SA", "NASD11.SA"}


def categoria(ticker: str) -> str:
    """Units (TAEE11, KLBN11...) são ações; só ETFs conhecidos ficam sem a isenção de R$ 20 mil."""
    if ticker.endswith(".SA"):
        return "etf" if ticker in ETFS_B3 else "br"
    if ticker.endswith("-USD"):
        return "cripto"
    return "exterior"


@dataclass
class Regras:
    ativo: bool = True
    acoes_br: float = 0.15
    isencao_acoes_br: float = 20_000
    etf: float = 0.15
    cripto_regime: str = "nacional"          # nacional (exchange brasileira) | exterior
    cripto_faixas: list = field(default_factory=lambda: [[5e6, 0.15], [10e6, 0.175], [30e6, 0.20], [INF, 0.225]])
    isencao_cripto: float = 35_000
    cripto_compensa_prejuizo: bool = False
    exterior: float = 0.15
    dividendos_br: float = 0.0
    dividendos_exterior: float = 0.30
    renda_fixa: float = 0.15

    @classmethod
    def de_config(cls, d: dict | None, ativo: bool = True):
        d = dict(d or {})
        d["ativo"] = ativo and d.get("ativo", True)
        if "cripto_faixas" in d:
            d["cripto_faixas"] = [[INF if lim in (None, "inf") else float(lim), a] for lim, a in d["cripto_faixas"]]
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})

    def aliq_dividendos(self, cat: str) -> float:
        return {"br": self.dividendos_br, "exterior": self.dividendos_exterior}.get(cat, 0.0) if self.ativo else 0.0

    def aliq_renda_fixa(self) -> float:
        return self.renda_fixa if self.ativo else 0.0


def _progressivo(ganho: float, faixas) -> float:
    imposto, piso = 0.0, 0.0
    for limite, aliq in faixas:
        if ganho <= piso:
            break
        imposto += (min(ganho, limite) - piso) * aliq
        piso = limite
    return imposto


class Fisco:
    """Acompanha o resultado das vendas e calcula o imposto devido em reais."""

    def __init__(self, regras: Regras):
        self.r = regras
        self.prejuizo = {"br": 0.0, "etf": 0.0, "cripto": 0.0, "exterior": 0.0}
        self._zerar_mes()
        self.ano_exterior = 0.0
        self.pago = 0.0

    def _zerar_mes(self):
        self.res_mes = {"br": 0.0, "etf": 0.0, "cripto": 0.0}
        self.vendas_mes = {"br": 0.0, "etf": 0.0, "cripto": 0.0}
        self.lucros_cripto_mes = 0.0  # sem compensação: soma só as vendas com lucro

    def _cat(self, cat):
        return "exterior" if cat == "cripto" and self.r.cripto_regime == "exterior" else cat

    def venda(self, cat: str, valor: float, ganho: float):
        """valor = quanto foi vendido (R$); ganho = valor líquido de custos - custo de aquisição."""
        if not self.r.ativo:
            return
        cat = self._cat(cat)
        if cat == "exterior":
            self.ano_exterior += ganho
            return
        self.res_mes[cat] += ganho
        self.vendas_mes[cat] += valor
        if cat == "cripto" and ganho > 0:
            self.lucros_cripto_mes += ganho

    def _compensar(self, cat, resultado, aliq, isento=False) -> float:
        if resultado < 0:
            self.prejuizo[cat] += -resultado
            return 0.0
        if isento or resultado == 0:
            return 0.0
        base = resultado - self.prejuizo[cat]
        if base <= 0:
            self.prejuizo[cat] = -base
            return 0.0
        self.prejuizo[cat] = 0.0
        return base * aliq

    def fechar_mes(self) -> float:
        if not self.r.ativo:
            return 0.0
        imp = self._compensar("br", self.res_mes["br"], self.r.acoes_br,
                              isento=self.vendas_mes["br"] <= self.r.isencao_acoes_br)
        imp += self._compensar("etf", self.res_mes["etf"], self.r.etf)
        if self.vendas_mes["cripto"] > self.r.isencao_cripto:
            if self.r.cripto_compensa_prejuizo:
                res = self.res_mes["cripto"]
                if res > 0:
                    base = max(0.0, res - self.prejuizo["cripto"])
                    self.prejuizo["cripto"] = max(0.0, self.prejuizo["cripto"] - res)
                    imp += _progressivo(base, self.r.cripto_faixas)
                else:
                    self.prejuizo["cripto"] += -res
            else:
                imp += _progressivo(self.lucros_cripto_mes, self.r.cripto_faixas)
        elif self.r.cripto_compensa_prejuizo and self.res_mes["cripto"] < 0:
            self.prejuizo["cripto"] += -self.res_mes["cripto"]
        self._zerar_mes()
        self.pago += imp
        return imp

    def fechar_ano(self) -> float:
        if not self.r.ativo:
            return 0.0
        imp = self._compensar("exterior", self.ano_exterior, self.r.exterior)
        self.ano_exterior = 0.0
        self.pago += imp
        return imp

    def resgate_total(self, vendas: list[tuple[str, float, float]]) -> float:
        """Imposto se tudo fosse vendido agora (sem alterar o estado real)."""
        f = copy.deepcopy(self)
        for cat, valor, ganho in vendas:
            f.venda(cat, valor, ganho)
        return f.fechar_mes() + f.fechar_ano()
