#!/usr/bin/env python3
"""
Calcula el CAPE (P/E de Shiller, ajustado por ciclo) y el P/E trailing (12 meses)
del S&P 500 y los guarda en data/valuation.json.

Fuente: datos mensuales de Robert Shiller (Yale) tal como los publica el repo
github.com/datasets/s-and-p-500 (se actualiza solo y GitHub Actions lo puede
leer sin problemas; multpl.com bloquea las conexiones desde GitHub).
  - CAPE = columna PE10
  - P/E  = precio / ganancias por acción de los últimos 12 meses. Las ganancias
    se publican con ~3 meses de atraso, así que el P/E actual usa el último
    precio sobre las últimas ganancias informadas (se marca como estimación).

Guarda el valor actual, promedio y mediana de toda la historia y la serie
mensual de los últimos 30 años para el gráfico. No necesita API key.

Se ejecuta automáticamente vía GitHub Actions (ver .github/workflows/update-data.yml).
Para probarlo a mano:
    python3 scripts/fetch_valuation.py
"""
import csv
import io
import json
import os
import statistics
import sys
import urllib.request
from datetime import datetime, timezone

CSV_URL = "https://raw.githubusercontent.com/datasets/s-and-p-500/main/data/data.csv"
HISTORY_YEARS = 30


def fnum(x):
    try:
        return float(x) if x not in (None, "") else None
    except ValueError:
        return None


def load_rows():
    req = urllib.request.Request(CSV_URL, headers={"User-Agent": "indicadores-app/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    rows = []
    for r in csv.DictReader(io.StringIO(raw)):
        rows.append({
            "date": r["Date"][:10],
            "price": fnum(r.get("SP500")),
            "eps": fnum(r.get("Earnings")),
            "cape": fnum(r.get("PE10")),
        })
    rows.sort(key=lambda r: r["date"])
    if len(rows) < 120:
        raise ValueError(f"CSV con muy pocas filas ({len(rows)}); ¿cambió el formato?")
    return rows


def summarize(series, current_value, current_date, estimate):
    """series: [(YYYY-MM-DD, valor)] de más viejo a más nuevo."""
    values = [v for _, v in series]
    cutoff = int(current_date[:4]) - HISTORY_YEARS
    history = [[d[:7], round(v, 2)] for d, v in series if int(d[:4]) >= cutoff]
    if history and history[-1][0] != current_date[:7]:
        history.append([current_date[:7], round(current_value, 2)])
    return {
        "value": round(current_value, 2),
        "date": current_date,
        "estimate": estimate,
        "mean": round(statistics.fmean(values), 2),
        "median": round(statistics.median(values), 2),
        "since": series[0][0][:4],
        "history": history,
    }


def main():
    out = {"updated": datetime.now(timezone.utc).isoformat(),
           "source": "Robert Shiller (Yale) vía github.com/datasets/s-and-p-500"}
    try:
        rows = load_rows()

        cape = [(r["date"], r["cape"]) for r in rows if r["cape"]]
        out["CAPE"] = summarize(cape, cape[-1][1], cape[-1][0], estimate=False)

        pe = [(r["date"], r["price"] / r["eps"]) for r in rows if r["price"] and r["eps"]]
        last_price = next(r for r in reversed(rows) if r["price"])
        last_eps = next(r for r in reversed(rows) if r["eps"])
        current_pe = last_price["price"] / last_eps["eps"]
        out["PE"] = summarize(pe, current_pe, last_price["date"],
                              estimate=last_price["date"] != last_eps["date"])
        out["PE"]["eps_date"] = last_eps["date"]
    except Exception as e:  # noqa: BLE001
        print("Error al traer la valuación:", e, file=sys.stderr)
        if os.path.exists("data/valuation.json"):
            try:
                with open("data/valuation.json", encoding="utf-8") as f:
                    if json.load(f).get("CAPE", {}).get("value") is not None:
                        print("Se conserva el data/valuation.json anterior.", file=sys.stderr)
                        return
            except Exception:  # noqa: BLE001
                pass
        out["errors"] = [str(e)]
        out["CAPE"] = {"value": None}
        out["PE"] = {"value": None}

    os.makedirs("data", exist_ok=True)
    with open("data/valuation.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print({k: (v if not isinstance(v, dict) else {kk: vv for kk, vv in v.items() if kk != "history"})
           for k, v in out.items()})


if __name__ == "__main__":
    main()
