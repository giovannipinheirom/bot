import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture(autouse=True)
def _sem_cdi_da_internet(monkeypatch):
    """O ciclo busca o CDI no Banco Central: nos testes, taxa fixa (10% a.a.) sem rede nem cache em dados/."""
    from bot import precos
    monkeypatch.setattr(precos, "cdi_diario", lambda inicio, fallback_anual=0.10: pd.Series(
        1.10 ** (1 / 252) - 1, index=pd.bdate_range("2026-01-01", "2026-12-31")))
