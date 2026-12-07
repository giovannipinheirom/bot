"""
Notícias com memória: cada notícia é lida e avaliada pelo LLM UMA vez, e o voto do ativo junta as notícias
recentes (as mais novas pesam mais).

Fontes
  CVM (IPE)       fatos relevantes, comunicados ao mercado e avisos aos acionistas de todas as companhias
                  abertas (arquivo público diário da CVM; o PDF do documento é lido). Só B3.
  Google Notícias busca pelo NOME da empresa (não só pelo código), português para B3, inglês para o resto.
  Yahoo Finance   RSS por papel dos EUA (links diretos: dá para ler o texto).
  Feeds gerais    InfoMoney, Money Times, CoinDesk... (config) varridos atrás de nomes/códigos do universo.

Gatilho: fato relevante novo ou notícia de feed geral que cite um ativo do universo coloca o ativo na fila
do LLM mesmo que os mestres não o tenham escolhido.

Cada notícia recebe do LLM: relevante?, tipo de evento, sentimento, confiança e resumo. O aprendizado mede
o acerto do LLM POR TIPO de evento, e o peso de cada tipo entra no voto.
"""
import hashlib
import io
import json
import re
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import numpy as np
import pandas as pd
import requests

TIPOS = ("resultado", "dividendos", "divida", "aquisicao", "processo", "gestao", "operacional",
         "setor_macro", "outro")
CATEGORIAS_CVM = ("fato relevante", "comunicado ao mercado", "aviso aos acionistas")
ARQ_NOMES = Path("dados/nomes.json")
UA = {"User-Agent": "Mozilla/5.0 (bot de pesquisa; leitura de notícias)"}
PADRAO = {"dias": 3, "meia_vida_horas": 36, "max_por_ciclo": 40, "ler_texto": True, "max_caracteres": 4000,
          "fatos_relevantes": True, "gatilho": True, "max_gatilhos": 10, "por_ativo": 8,
          "feeds_gerais": [
              "https://news.google.com/rss/search?q=a%C3%A7%C3%B5es+OR+Ibovespa+OR+B3+when:1d"
              "&hl=pt-BR&gl=BR&ceid=BR:pt-419",
              "https://www.infomoney.com.br/feed/",
              "https://www.moneytimes.com.br/feed/",
              "https://www.coindesk.com/arc/outboundfeeds/rss/"],
          "nomes": {}}
# palavras comuns que também são nomes de empresas: nos feeds gerais só valem pelo código (VALE3, OIBR3...)
AMBIGUOS = {"vale", "oi", "rede", "via", "gol", "azul", "time", "target", "gap", "visa", "meta", "block",
            "match", "ball", "general", "public", "global", "energia", "brasil", "banco"}


def params(cfg: dict) -> dict:
    return {**PADRAO, **(cfg.get("noticias") or {})}


# ============================================================================ banco
def criar_tabelas(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS noticias(id TEXT, ticker TEXT, fonte TEXT, titulo TEXT, link TEXT,
        publicado TEXT, visto_em TEXT, texto TEXT, gatilho INTEGER DEFAULT 0, analisado_em TEXT,
        relevante INTEGER, tipo TEXT, sentimento REAL, confianca REAL, resumo TEXT, PRIMARY KEY(id, ticker));
    CREATE INDEX IF NOT EXISTS ix_noticias_ticker ON noticias(ticker, publicado);
    """)
    db.commit()


def _id(*partes) -> str:
    return hashlib.sha1("|".join(str(p) for p in partes).encode()).hexdigest()[:20]


def guardar(db, ticker: str, itens: list[dict], gatilho: bool = False) -> int:
    """Grava as notícias que ainda não existem (memória: a mesma notícia nunca é lida duas vezes)."""
    agora = datetime.now().isoformat(timespec="seconds")
    antes = db.total_changes
    db.executemany("INSERT OR IGNORE INTO noticias(id, ticker, fonte, titulo, link, publicado, visto_em, texto, "
                   "gatilho) VALUES(?,?,?,?,?,?,?,?,?)",
                   [(it.get("id") or _id(_norm_titulo(it["titulo"])), ticker, it.get("fonte", ""), it["titulo"],
                     it.get("link", ""), it.get("publicado") or agora, agora, it.get("texto"), int(gatilho))
                    for it in itens if it.get("titulo")])
    db.commit()
    return db.total_changes - antes


def _norm_titulo(t: str) -> str:
    """O mesmo título em sites diferentes ('... - InfoMoney') vira a mesma notícia."""
    t = re.sub(r"\s+[-–|]\s+[^-–|]{2,40}$", "", str(t))
    return re.sub(r"\W+", " ", t.lower()).strip()


# ============================================================================ nomes
def limpar_nome(nome: str) -> str:
    n = re.sub(r"\s+(ON|PN|PNA|PNB|UNT|UNIT|N1|N2|NM|MA|MB|ED|EJ|EDJ|ES|EX|DRN|INT|ATZ)\b.*$", "", str(nome).strip(),
               flags=re.I)
    n = re.sub(r"[,.]?\s+(S\.?A\.?|S/A|Inc\.?|Incorporated|Corporation|Corp\.?|Company|Co\.?|Holdings?|plc|"
               r"Ltd\.?|Limited|Group|N\.V\.|SE|AG)\s*$", "", n, flags=re.I)
    n = re.sub(r"\s+USD$", "", n).strip(" .,-")
    return re.sub(r"\s+", " ", n).title() if n.isupper() else re.sub(r"\s+", " ", n)


def nomes(tickers: list[str], manual: dict | None = None, workers: int = 8) -> dict:
    """{ticker: nome comum}. Yahoo (shortName) 1x e guardado em dados/nomes.json; config tem prioridade."""
    try:
        cache = json.loads(ARQ_NOMES.read_text(encoding="utf-8"))
    except Exception:
        cache = {}
    falta = [t for t in tickers if t not in cache and t not in (manual or {})]

    def um(t):
        try:
            import yfinance as yf
            info = yf.Ticker(t).info
            return t, limpar_nome(info.get("shortName") or info.get("longName") or "")
        except Exception:
            return t, ""
    if falta:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for t, n in ex.map(um, falta):
                if n:
                    cache[t] = n
        ARQ_NOMES.parent.mkdir(parents=True, exist_ok=True)
        ARQ_NOMES.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    out = {t: cache.get(t) or codigo(t) for t in tickers}
    out.update({t: n for t, n in (manual or {}).items() if t in out})
    return out


def codigo(ticker: str) -> str:
    return ticker.replace(".SA", "").replace("-USD", "")


# ============================================================================ texto
def _limpar_html(html: str) -> str:
    try:
        from lxml import html as lh
        doc = lh.fromstring(html)
        for ruim in doc.xpath("//script|//style|//nav|//footer|//header|//aside"):
            ruim.drop_tree()
        paras = [p.text_content().strip() for p in doc.xpath("//p")]
        return "\n".join(p for p in paras if len(p) > 40)
    except Exception:
        return ""


def ler_texto(link: str, max_caracteres: int = 4000, sessao=None) -> str:
    """Texto da página (parágrafos) ou do PDF. Paywall/bloqueio/link do Google que não redireciona: ''."""
    if not link:
        return ""
    try:
        r = (sessao or requests).get(link, timeout=15, headers=UA, allow_redirects=True)
        if r.status_code != 200 or "news.google.com" in r.url:
            return ""
        tipo = r.headers.get("Content-Type", "")
        if "pdf" in tipo or r.content[:4] == b"%PDF":
            return texto_pdf(r.content, max_caracteres)
        return _limpar_html(r.text)[:max_caracteres]
    except Exception:
        return ""


def texto_pdf(conteudo: bytes, max_caracteres: int = 6000) -> str:
    try:
        from pypdf import PdfReader
        leitor = PdfReader(io.BytesIO(conteudo))
        partes, total = [], 0
        for pg in leitor.pages[:8]:
            t = pg.extract_text() or ""
            partes.append(t)
            total += len(t)
            if total > max_caracteres:
                break
        return re.sub(r"[ \t]+", " ", "\n".join(partes)).strip()[:max_caracteres]
    except Exception:
        return ""


# ============================================================================ fontes
def _rss(url: str, n: int = 30) -> list[dict]:
    import feedparser
    try:
        feed = feedparser.parse(url, request_headers=UA)
    except Exception:
        return []
    out = []
    for e in feed.entries[:n]:
        pub = None
        for campo in ("published_parsed", "updated_parsed"):
            if getattr(e, campo, None):
                pub = datetime(*getattr(e, campo)[:6]).isoformat(timespec="seconds")
                break
        resumo = _limpar_html(f"<p>{e.get('summary', '')}</p>") or re.sub(r"<[^>]+>", " ", e.get("summary", ""))
        fonte = (e.get("source") or {}).get("title") if isinstance(e.get("source"), dict) else None
        out.append({"titulo": e.get("title", "").strip(), "link": e.get("link", ""), "publicado": pub,
                    "fonte": fonte or re.sub(r"^https?://(www\.)?([^/]+).*", r"\2", url), "resumo": resumo.strip()})
    return out


def google(ticker: str, nome: str, dias: int, n: int = 8) -> list[dict]:
    termo = f'"{nome}"' if nome and nome != codigo(ticker) else codigo(ticker)
    if ticker.endswith("-USD"):
        termo += " crypto"
    elif nome and nome != codigo(ticker):
        termo = f"{termo} OR {codigo(ticker)}"
    lang = "hl=pt-BR&gl=BR&ceid=BR:pt-419" if ticker.endswith(".SA") else "hl=en-US&gl=US&ceid=US:en"
    return _rss(f"https://news.google.com/rss/search?q={quote(termo + f' when:{dias}d')}&{lang}", n)


def yahoo(ticker: str, n: int = 8) -> list[dict]:
    if ticker.endswith((".SA", "-USD")):
        return []
    return [{**x, "fonte": x["fonte"] if x["fonte"] != "feeds.finance.yahoo.com" else "Yahoo Finance"}
            for x in _rss(f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={ticker}&region=US&lang=en-US", n)]


def coletar(ticker: str, nome: str, p: dict) -> list[dict]:
    """Notícias de um ativo (Google pelo nome + Yahoo para EUA), sem repetir títulos."""
    vistos, out = set(), []
    for it in yahoo(ticker, p["por_ativo"]) + google(ticker, nome, p["dias"], p["por_ativo"]):
        k = _norm_titulo(it["titulo"])
        if k and k not in vistos:
            vistos.add(k)
            out.append(it)
    return out


def fatos_relevantes(mapa_cnpj: dict, dias: int, sessao=None, hoje=None) -> list[tuple[str, dict]]:
    """[(ticker, item)] dos documentos IPE (fato relevante, comunicado, aviso) entregues nos últimos `dias`.
    mapa_cnpj: {cnpj (14 dígitos): [tickers .SA]}. A CVM informa a DATA de entrega (sem hora)."""
    from . import cvm
    hoje = pd.Timestamp(hoje or datetime.now()).normalize()
    linhas = []
    for ano in sorted({hoje.year, (hoje - pd.Timedelta(days=dias)).year}):
        arq = cvm._baixar("IPE", ano, max_idade_s=3 * 3600)
        if not arq:
            continue
        with zipfile.ZipFile(arq) as z:
            nome = next((n for n in z.namelist() if n.lower().endswith(".csv")), None)
            if nome:
                linhas.append(pd.read_csv(z.open(nome), sep=";", encoding="latin-1", dtype=str))
    if not linhas:
        return []
    df = pd.concat(linhas, ignore_index=True)
    col = {c.lower(): c for c in df.columns}
    g = lambda *ks: next((col[k] for k in ks if k in col), None)  # noqa: E731
    c_cnpj, c_cat, c_data = g("cnpj_companhia", "cnpj_cia"), g("categoria"), g("data_entrega")
    c_ass, c_link, c_prot = g("assunto"), g("link_download"), g("protocolo_entrega")
    c_tipo, c_esp = g("tipo"), g("especie")
    if not all([c_cnpj, c_cat, c_data]):
        return []
    df["_data"] = pd.to_datetime(df[c_data], errors="coerce")
    df = df[(df["_data"] >= hoje - pd.Timedelta(days=dias))
            & df[c_cat].str.lower().str.strip().isin(CATEGORIAS_CVM)]
    out = []
    for r in df.to_dict("records"):
        cnpj = re.sub(r"\D", "", str(r.get(c_cnpj, ""))).zfill(14)
        for t in mapa_cnpj.get(cnpj, []):
            assunto = " / ".join(str(r.get(c, "")) for c in (c_tipo, c_esp, c_ass) if c and pd.notna(r.get(c)))
            out.append((t, {"id": f"cvm-{r.get(c_prot) or _id(cnpj, assunto, r[c_data])}",
                            "titulo": f"{r[c_cat]}: {assunto or 'sem assunto'}", "link": r.get(c_link) or "",
                            "publicado": pd.Timestamp(r["_data"]).isoformat(), "fonte": "CVM"}))
    return out


def citados(itens: list[dict], nomes_: dict) -> list[tuple[str, dict]]:
    """[(ticker, item)] dos itens de feed geral que citam um ativo: pelo código (PETR4, AAPL) ou pelo nome
    (palavra inteira; nomes curtos ou ambíguos como 'Vale' só valem pelo código)."""
    regras = []
    for t, nome in nomes_.items():
        cod = codigo(t)
        pads = [rf"\b{re.escape(cod)}\b"] if len(cod) >= 4 or t.endswith(".SA") else []
        if nome and len(nome) >= 4 and nome.lower() not in AMBIGUOS and nome.upper() != cod:
            pads.append(rf"(?i:\b{re.escape(nome)}\b)")      # nome: maiúsc./minúsc. tanto faz
        if pads:
            regras.append((t, re.compile("|".join(pads))))       # código: só em MAIÚSCULAS (META ≠ meta)
    out = []
    for it in itens:
        texto = f"{it['titulo']} {it.get('resumo', '')}"
        for t, rx in regras:
            if rx.search(texto):
                out.append((t, it))
    return out


# ============================================================================ coleta + análise
class Noticias:
    def __init__(self, db, cfg: dict, llm):
        self.db, self.cfg, self.p, self.llm = db, cfg, params(cfg), llm
        criar_tabelas(db)
        self._mapa_cnpj = None

    def _cnpjs(self, tickers) -> dict:
        if self._mapa_cnpj is None:
            try:
                from . import cvm
                mapa = cvm.mapa_tickers((self.cfg.get("cvm") or {}).get("cnpj_manual"))
                self._mapa_cnpj = {}
                for tk, c in mapa.items():
                    self._mapa_cnpj.setdefault(c, []).append(f"{tk}.SA")
            except Exception as e:
                print(f"[notícias] mapa CNPJ indisponível ({e.__class__.__name__}): sem fatos relevantes")
                self._mapa_cnpj = {}
        alvo = set(tickers)
        return {c: [t for t in ts if t in alvo] for c, ts in self._mapa_cnpj.items() if any(t in alvo for t in ts)}

    def gatilhos(self, universo: list[str], log=print) -> set:
        """Varre fontes que cobrem o universo inteiro e grava o que for novo. Devolve os ativos com novidade."""
        if not self.p["gatilho"]:
            return set()
        novos = set()
        b3 = [t for t in universo if t.endswith(".SA")]
        if self.p["fatos_relevantes"] and b3:
            try:
                for t, it in fatos_relevantes(self._cnpjs(b3), self.p["dias"]):
                    if guardar(self.db, t, [it], gatilho=True):
                        novos.add(t)
            except Exception as e:
                log(f"[notícias] fatos relevantes da CVM indisponíveis ({e.__class__.__name__}: {e})")
        itens = []
        for url in self.p["feeds_gerais"] or []:
            itens += _rss(url, 50)
        if itens:
            nomes_ = nomes(universo, self.p.get("nomes"))
            for t, it in citados(itens, nomes_):
                if guardar(self.db, t, [it], gatilho=True):
                    novos.add(t)
        if novos and log:
            log(f"[notícias] gatilho: novidades sobre {len(novos)} ativo(s) fora da lista dos mestres: "
                + " ".join(codigo(t) for t in sorted(novos)[:15]))
        return novos

    def pendentes(self) -> set:
        return {t for (t,) in self.db.execute("SELECT DISTINCT ticker FROM noticias WHERE analisado_em IS NULL")}

    def coletar(self, tickers: list[str], log=print) -> int:
        nomes_ = nomes(tickers, self.p.get("nomes"))
        with ThreadPoolExecutor(max_workers=6) as ex:
            res = list(ex.map(lambda t: (t, coletar(t, nomes_.get(t, codigo(t)), self.p)), tickers))
        return sum(guardar(self.db, t, itens) for t, itens in res)

    def analisar(self, prioridade: list[str], tecnicos: dict, log=print) -> int:
        """Manda ao LLM as notícias novas (CVM e gatilhos primeiro, depois a ordem de `prioridade`)."""
        limite = pd.Timestamp.now() - pd.Timedelta(days=self.p["dias"])
        fila = pd.read_sql_query("SELECT rowid AS rid, * FROM noticias WHERE analisado_em IS NULL", self.db)
        if fila.empty:
            return 0
        fila["pub"] = pd.to_datetime(fila["publicado"], errors="coerce")
        velhas = fila[fila["pub"] < limite]
        if not velhas.empty:  # velhas demais para importar: marca como vistas sem gastar LLM
            self.db.executemany("UPDATE noticias SET analisado_em=?, relevante=0, resumo='antiga' WHERE rowid=?",
                                [(datetime.now().isoformat(timespec="seconds"), int(r)) for r in velhas["rid"]])
            self.db.commit()
        fila = fila[~fila["rid"].isin(velhas["rid"])]
        ordem = {t: i for i, t in enumerate(prioridade)}
        fila["_o"] = [(0 if f == "CVM" else 1 if g else 2, ordem.get(t, 999)) for f, g, t in
                      zip(fila["fonte"], fila["gatilho"], fila["ticker"])]
        fila = fila.sort_values("_o").head(int(self.p["max_por_ciclo"]))
        nomes_ = nomes(list(fila["ticker"].unique()), self.p.get("nomes"))
        sess = requests.Session()
        feitos = 0
        for r in fila.itertuples():
            texto = r.texto or ""
            if not texto and self.p["ler_texto"]:
                texto = ler_texto(r.link, int(self.p["max_caracteres"]), sess)
            av = self.llm.avaliar_noticia(r.ticker, nomes_.get(r.ticker, codigo(r.ticker)), r.titulo, texto,
                                          r.fonte, r.publicado, tecnicos.get(r.ticker, {}))
            if av is None:  # LLM fora do ar: tenta no próximo ciclo
                continue
            self.db.execute("UPDATE noticias SET analisado_em=?, texto=?, relevante=?, tipo=?, sentimento=?, "
                            "confianca=?, resumo=? WHERE rowid=?",
                            (datetime.now().isoformat(timespec="seconds"), texto[:20000], int(av["relevante"]),
                             av["tipo"], av["sentimento"], av["confianca"], av["resumo"], int(r.rid)))
            self.db.commit()
            feitos += 1
        if feitos and log:
            log(f"[notícias] {feitos} notícia(s) nova(s) lida(s) pelo LLM; {len(self.pendentes())} ativo(s) com fila")
        return feitos

    def voto(self, ticker: str, pesos_tipo: dict | None = None, agora=None) -> tuple[float, str]:
        """Junta as notícias analisadas e relevantes dos últimos `dias`: cada uma vale sentimento x confiança,
        pesada pela idade (meia-vida) e pelo peso aprendido do seu tipo. 0,5 no denominador puxa para zero
        quando há só uma notícia fraca."""
        agora = pd.Timestamp(agora or datetime.now())
        df = pd.read_sql_query("SELECT * FROM noticias WHERE ticker=? AND relevante=1 AND analisado_em IS NOT NULL",
                               self.db, params=(ticker,))
        if df.empty:
            return 0.0, "sem notícias relevantes"
        df["pub"] = pd.to_datetime(df["publicado"], errors="coerce").fillna(pd.to_datetime(df["visto_em"]))
        df = df[df["pub"] >= agora - pd.Timedelta(days=self.p["dias"])]
        if df.empty:
            return 0.0, "sem notícias recentes"
        idade_h = ((agora - df["pub"]).dt.total_seconds() / 3600).clip(lower=0)
        dec = 0.5 ** (idade_h / float(self.p["meia_vida_horas"]))
        pt = df["tipo"].map(lambda t: (pesos_tipo or {}).get(f"llm:{t}", 1.0)).astype(float)
        impacto = df["sentimento"].astype(float) * df["confianca"].astype(float)
        v = float(np.clip((dec * pt * impacto).sum() / (dec.sum() + 0.5), -1, 1))
        top = df.assign(_i=(dec * impacto).abs()).sort_values("_i", ascending=False).iloc[0]
        return v, f"{len(df)} notícia(s); principal [{top['tipo']}|{top['fonte']}]: {top['resumo']}"

    def votos_por_noticia(self) -> pd.DataFrame:
        """Para o aprendizado: data, ticker, tipo, voto (sentimento x confiança) de cada notícia relevante."""
        df = pd.read_sql_query("SELECT ticker, tipo, publicado, visto_em, sentimento * confianca AS voto "
                               "FROM noticias WHERE relevante=1 AND analisado_em IS NOT NULL", self.db)
        if df.empty:
            return df
        df["data"] = pd.to_datetime(df["publicado"], errors="coerce").fillna(pd.to_datetime(df["visto_em"]))
        return df[["data", "ticker", "tipo", "voto"]]
