"""Carteira simulada (paper trading) persistida em SQLite.

Caixa rende CDI (como no backtest e na vida real: dinheiro parado fica na renda fixa). Ao lado, uma carteira
"sombra" 100% CDI mostra se o bot está ganhando da renda fixa ou só correndo risco à toa.
"""
import sqlite3
from datetime import date, datetime


class Carteira:
    def __init__(self, caminho: str, capital: float, taxa: float):
        self.db = sqlite3.connect(caminho)
        self.taxa = taxa
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS estado(chave TEXT PRIMARY KEY, valor REAL);
        CREATE TABLE IF NOT EXISTS posicoes(ticker TEXT PRIMARY KEY, qtd REAL, preco_medio REAL);
        CREATE TABLE IF NOT EXISTS operacoes(ts TEXT, ticker TEXT, lado TEXT, qtd REAL, preco REAL, score REAL, motivo TEXT);
        CREATE TABLE IF NOT EXISTS patrimonio(ts TEXT, valor REAL);
        CREATE TABLE IF NOT EXISTS sinais(ts TEXT, ticker TEXT, mestre TEXT, score REAL, motivo TEXT);
        CREATE TABLE IF NOT EXISTS ultimos_precos(ticker TEXT PRIMARY KEY, preco REAL, score REAL, ts TEXT);
        CREATE TABLE IF NOT EXISTS ref_cdi(ts TEXT, valor REAL);
        """)
        self.db.execute("INSERT OR IGNORE INTO estado VALUES('caixa', ?)", (capital,))
        self.db.execute("INSERT OR IGNORE INTO estado VALUES('capital_inicial', ?)", (capital,))
        # versões antigas guardavam preço de ativo dos EUA/cripto em US$ e somavam com R$
        if not self._tem("precos_em_reais") and not self.misturou_moedas():
            self.db.execute("INSERT INTO estado VALUES('precos_em_reais', 1)")
        self.db.commit()

    def _tem(self, chave) -> bool:
        return self.db.execute("SELECT 1 FROM estado WHERE chave=?", (chave,)).fetchone() is not None

    def misturou_moedas(self) -> bool:
        """Banco de versão antiga com operações em US$ (EUA/cripto) misturadas com R$."""
        if self._tem("precos_em_reais"):
            return False
        return self.db.execute("SELECT 1 FROM operacoes WHERE ticker NOT LIKE '%.SA' LIMIT 1").fetchone() is not None

    @property
    def caixa(self) -> float:
        return self.db.execute("SELECT valor FROM estado WHERE chave='caixa'").fetchone()[0]

    def _set_caixa(self, v):
        self.db.execute("UPDATE estado SET valor=? WHERE chave='caixa'", (v,))

    def posicoes(self) -> dict:
        return {t: (q, p) for t, q, p in self.db.execute("SELECT * FROM posicoes WHERE qtd > 0")}

    def comprar(self, ticker, valor, preco, score, motivo):
        valor = min(valor, self.caixa)
        if valor < 10:
            return
        qtd = valor * (1 - self.taxa) / preco
        q0, p0 = self.posicoes().get(ticker, (0.0, 0.0))
        novo_pm = (q0 * p0 + qtd * preco) / (q0 + qtd)
        self.db.execute("INSERT OR REPLACE INTO posicoes VALUES(?,?,?)", (ticker, q0 + qtd, novo_pm))
        self._set_caixa(self.caixa - valor)
        self._log(ticker, "COMPRA", qtd, preco, score, motivo)

    def vender(self, ticker, preco, score, motivo, fracao=1.0):
        q, _ = self.posicoes().get(ticker, (0.0, 0.0))
        if q <= 0:
            return
        qv = q * fracao
        self.db.execute("UPDATE posicoes SET qtd=? WHERE ticker=?", (q - qv, ticker))
        self._set_caixa(self.caixa + qv * preco * (1 - self.taxa))
        self._log(ticker, "VENDA", qv, preco, score, motivo)

    def _log(self, *a):
        self.db.execute("INSERT INTO operacoes VALUES(?,?,?,?,?,?,?)", (datetime.now().isoformat(timespec="seconds"), *a))
        self.db.commit()

    def registrar_sinais(self, ticker, sinais: dict):
        ts = datetime.now().isoformat(timespec="seconds")
        self.db.executemany("INSERT INTO sinais VALUES(?,?,?,?,?)",
                            [(ts, ticker, m, s, mot) for m, (s, mot) in sinais.items()])
        self.db.commit()

    def valor_total(self, precos: dict) -> float:
        """Sem preço agora (internet caiu, papel sem negociação): último preço conhecido; senão o preço médio."""
        ultimos = dict(self.db.execute("SELECT ticker, preco FROM ultimos_precos"))
        return self.caixa + sum(q * precos.get(t, ultimos.get(t, p)) for t, (q, p) in self.posicoes().items())

    def registrar_precos(self, precos: dict, scores: dict | None = None):
        """Último preço (R$) e score de cada ativo analisado: o painel usa para avaliar as posições."""
        ts = datetime.now().isoformat(timespec="seconds")
        self.db.executemany("INSERT OR REPLACE INTO ultimos_precos VALUES(?,?,?,?)",
                            [(t, p, (scores or {}).get(t), ts) for t, p in precos.items()])
        self.db.commit()

    def _est(self, chave, padrao=None):
        r = self.db.execute("SELECT valor FROM estado WHERE chave=?", (chave,)).fetchone()
        return r[0] if r else padrao

    def _set(self, chave, v):
        self.db.execute("INSERT OR REPLACE INTO estado VALUES(?,?)", (chave, v))

    def render_cdi(self, taxas, hoje: date | None = None) -> tuple[float, int]:
        """Credita no caixa o CDI dos dias úteis desde a última vez (taxas: Series data -> fração do dia, ex.
        0.0004). Só dias já encerrados (antes de hoje) e com taxa publicada; o que faltar entra depois.
        Também corrige a carteira sombra 100% CDI. Devolve (R$ creditado, nº de dias)."""
        hoje = hoje or date.today()
        ate = self._est("cdi_ate")
        if ate is None:  # 1ª vez (banco novo ou de versão antiga): conta a partir de hoje, sem retroativo
            self._set("cdi_ate", float(hoje.toordinal() - 1))
            self._set("cdi_indice", 1.0)
            self.db.commit()
            return 0.0, 0
        dias = [(d.date() if hasattr(d, "date") else d, float(t)) for d, t in taxas.items()]
        dias = sorted((d, t) for d, t in dias if ate < d.toordinal() < hoje.toordinal() and t == t)
        if not dias:
            return 0.0, 0
        fator = 1.0
        for _, t in dias:
            fator *= 1 + t
        ganho = self.caixa * (fator - 1)
        self._set_caixa(self.caixa + ganho)
        self._set("cdi_indice", self._est("cdi_indice", 1.0) * fator)
        self._set("cdi_ate", float(dias[-1][0].toordinal()))
        self._set("cdi_rendido", self._est("cdi_rendido", 0.0) + ganho)
        self.db.commit()
        return ganho, len(dias)

    def ref_cdi(self) -> float | None:
        """Quanto o patrimônio valeria se tivesse ficado todo no CDI desde que o bot passou a medir."""
        base = self._est("cdi_base")
        return None if base is None else base * self._est("cdi_indice", 1.0)

    def registrar_patrimonio(self, valor):
        ts = datetime.now().isoformat(timespec="seconds")
        self.db.execute("INSERT INTO patrimonio VALUES(?,?)", (ts, valor))
        if self._est("cdi_ate") is not None:
            if self._est("cdi_base") is None:  # a sombra CDI parte do patrimônio do 1º ciclo medido
                self._set("cdi_base", valor / self._est("cdi_indice", 1.0))
            self.db.execute("INSERT INTO ref_cdi VALUES(?,?)", (ts, self.ref_cdi()))
        self.db.commit()
