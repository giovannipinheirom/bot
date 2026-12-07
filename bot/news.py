"""Notícias via RSS (Google News) — gratuito, sem chave."""
from urllib.parse import quote
import feedparser


def manchetes(ticker: str, n: int = 8) -> list[str]:
    termo = ticker.replace(".SA", "").replace("-USD", " crypto")
    lang = "hl=pt-BR&gl=BR&ceid=BR:pt-419" if ticker.endswith(".SA") else "hl=en-US&gl=US&ceid=US:en"
    url = f"https://news.google.com/rss/search?q={quote(termo + ' when:3d')}&{lang}"
    try:
        feed = feedparser.parse(url)
        return [e.title for e in feed.entries[:n]]
    except Exception:
        return []
