"""IA local via Ollama (Llama). Analisa notícias e devolve sentimento estruturado."""
import json
import requests

PROMPT = """Você é um analista financeiro cético. Analise as manchetes recentes sobre {ticker}.
Indicadores: {tecnico}
Manchetes:
{manchetes}

Responda SOMENTE em JSON: {{"sentimento": <número de -1 a 1>, "confianca": <0 a 1>, "resumo": "<1 frase>"}}"""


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
