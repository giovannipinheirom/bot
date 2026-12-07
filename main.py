"""
Uso:
  python main.py ciclo       # roda uma análise + decisões simuladas
  python main.py loop        # roda continuamente (deixe 3 meses)
  python main.py relatorio   # desempenho, operações e ranking dos mestres
"""
import sys
import time
import sqlite3
import yaml

from bot.engine import Motor


def relatorio(cfg):
    db = sqlite3.connect(cfg["banco"])
    ini = cfg["capital_inicial"]
    pat = db.execute("SELECT ts, valor FROM patrimonio ORDER BY ts").fetchall()
    if not pat:
        print("Sem dados ainda. Rode: python main.py ciclo")
        return
    v = pat[-1][1]
    pico, dd = ini, 0.0
    for _, x in pat:
        pico = max(pico, x)
        dd = min(dd, x / pico - 1)
    print(f"Início: {pat[0][0]}  |  Última: {pat[-1][0]}  |  Ciclos: {len(pat)}")
    print(f"Patrimônio: {v:,.2f}  ({v / ini - 1:+.2%})  |  Drawdown máx: {dd:.2%}\n")
    print("Últimas operações:")
    for r in db.execute("SELECT ts,ticker,lado,round(qtd,4),round(preco,2),round(score,2) FROM operacoes ORDER BY ts DESC LIMIT 15"):
        print("  ", *r)
    print("\nScore médio por mestre (use para recalibrar os pesos no config.yaml):")
    for m, n, avg in db.execute("SELECT mestre, COUNT(*), AVG(score) FROM sinais WHERE score != 0 GROUP BY mestre ORDER BY 3 DESC"):
        print(f"   {m:14s} sinais={n:5d}  média={avg:+.2f}")


def main():
    cfg = yaml.safe_load(open("config.yaml", encoding="utf-8"))
    cmd = sys.argv[1] if len(sys.argv) > 1 else "ciclo"
    if cmd == "relatorio":
        return relatorio(cfg)
    motor = Motor(cfg)
    if cmd == "loop":
        while True:
            try:
                motor.ciclo()
            except Exception as e:
                print("erro no ciclo:", e)
            time.sleep(cfg["intervalo_minutos"] * 60)
    else:
        motor.ciclo()


if __name__ == "__main__":
    main()
