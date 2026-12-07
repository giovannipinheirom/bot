"""Carteira simulada (paper trading) persistida em SQLite."""
import sqlite3
from datetime import datetime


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

    def registrar_patrimonio(self, valor):
        self.db.execute("INSERT INTO patrimonio VALUES(?,?)", (datetime.now().isoformat(timespec="seconds"), valor))
        self.db.commit()
