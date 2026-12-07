"""Trava de arquivo: impede dois ciclos ao mesmo tempo mexendo na mesma carteira (loop + botão do painel)."""
import os
import time
from contextlib import contextmanager
from pathlib import Path

ARQ = Path("dados/ciclo.lock")


class Ocupado(RuntimeError):
    pass


@contextmanager
def trava(arq: Path = ARQ, max_idade_s: float = 2 * 3600):
    """Cria o arquivo de forma atômica; se já existir e for recente, outro ciclo está rodando.
    Trava mais velha que `max_idade_s` é de um processo que morreu sem limpar: é descartada."""
    arq = Path(arq)
    arq.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(arq, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                idade = time.time() - arq.stat().st_mtime
            except FileNotFoundError:
                continue
            if idade < max_idade_s:
                raise Ocupado(f"outro ciclo em andamento desde {time.strftime('%H:%M', time.localtime(arq.stat().st_mtime))} "
                              f"(se nenhum estiver rodando, apague {arq})")
            arq.unlink(missing_ok=True)
    else:
        raise Ocupado(f"não foi possível criar {arq}")
    try:
        os.write(fd, f"{os.getpid()} {time.strftime('%Y-%m-%d %H:%M:%S')}".encode())
        os.close(fd)
        yield
    finally:
        arq.unlink(missing_ok=True)


def ocupada(arq: Path = ARQ, max_idade_s: float = 2 * 3600) -> bool:
    try:
        return time.time() - Path(arq).stat().st_mtime < max_idade_s
    except FileNotFoundError:
        return False
