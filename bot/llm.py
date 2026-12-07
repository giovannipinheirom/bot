"""IA local via Ollama (Llama). Analisa notícias e devolve sentimento estruturado."""
import json
import requests

PROMPT = """Você é um analista financeiro cético. Analise as manchetes recentes sobre {ticker}.
Indicadores: {tecnico}
Manchetes:
{manchetes}

Responda SOMENTE em JSON: {{"sentimento": <número de -1 a 1>, "confianca": <0 a 1>, "resumo": "<1 frase>"}}"""



PROMPT_NOTICIA = """Você é um analista financeiro cético. Avalie UMA notícia sobre {nome} ({ticker}).
Fonte: {fonte}. Publicada em: {publicado}.
Título: {titulo}
Texto (pode estar incompleto):
{texto}

Indicadores recentes do ativo: {tecnico}

Regras:
- "relevante": true só se a notícia for sobre ESTA empresa/ativo e puder afetar o preço dele.
- "tipo": exatamente um de {tipos}.
- "sentimento": de -1 (muito ruim para o preço) a 1 (muito bom). Notícia já esperada pelo mercado = perto de 0.
- "confianca": de 0 a 1, quanto você tem certeza do efeito.
Responda SOMENTE em JSON: {{"relevante": true, "tipo": "...", "sentimento": 0.0, "confianca": 0.0, "resumo": "<1 frase em português>"}}"""



class LLM:
    def __init__(self, url: str, modelo: str, ativo: bool = True):
        self.url, self.modelo, self.ativo = url.rstrip("/"), modelo, ativo

    def sentimento(self, ticker: str, manchetes: list[str], tecnico: dict) -> tuple[float, str]:
        if not self.ativo or not manchetes:
            return 0.0, "sem LLM/notícias"
        resumo_tec = {k: round(v, 3) for k, v in tecnico.items() if k in ("rsi", "ret_1m", "ret_3m", "drawdown")}
        prompt = PROMPT.format(ticker=ticker, tecnico=resumo_tec, manchetes="\n".join(f"- {m}" for m in manchetes))
        try:
            r = requests.post(f"{self.url}/api/generate", timeout=120, json={
                "model": self.modelo, "prompt": prompt, "stream": False, "format": "json",
                "options": {"temperature": 0.1}})
            d = json.loads(r.json()["response"])
            s = float(d.get("sentimento", 0)) * float(d.get("confianca", 0.5))
            return max(-1.0, min(1.0, s)), d.get("resumo", "")
        except Exception as e:
            return 0.0, f"erro LLM: {e.__class__.__name__}"


    def avaliar_noticia(self, ticker, nome, titulo, texto, fonte, publicado, tecnico) -> dict | None:
        """Uma notícia -> {relevante, tipo, sentimento, confianca, resumo}. None se o LLM não respondeu."""
        from .noticias import TIPOS
        if not self.ativo:
            return None
        resumo_tec = {k: round(v, 3) for k, v in (tecnico or {}).items()
                      if k in ("rsi", "ret_1m", "ret_3m", "drawdown") and v is not None}
        prompt = PROMPT_NOTICIA.format(nome=nome, ticker=ticker, fonte=fonte or "?", publicado=publicado or "?",
                                       titulo=titulo, texto=(texto or "(só o título disponível)")[:6000],
                                       tecnico=resumo_tec, tipos=", ".join(TIPOS))
        try:
            r = requests.post(f"{self.url}/api/generate", timeout=180, json={
                "model": self.modelo, "prompt": prompt, "stream": False, "format": "json",
                "options": {"temperature": 0.1, "num_ctx": 4096}})
            d = json.loads(r.json()["response"])
        except Exception:
            return None
        tipo = str(d.get("tipo", "outro")).strip().lower()
        tipo = next((t for t in TIPOS if t == tipo or t in tipo), "outro")
        rel = d.get("relevante", True)
        rel = rel if isinstance(rel, bool) else str(rel).strip().lower() in ("true", "sim", "1", "yes")
        try:
            sent = max(-1.0, min(1.0, float(d.get("sentimento", 0))))
            conf = max(0.0, min(1.0, float(d.get("confianca", 0.5))))
        except (TypeError, ValueError):
            sent, conf = 0.0, 0.0
        return {"relevante": rel, "tipo": tipo, "sentimento": sent, "confianca": conf,
                "resumo": str(d.get("resumo", ""))[:300]}
