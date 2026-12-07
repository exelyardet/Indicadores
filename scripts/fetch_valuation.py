#!/usr/bin/env python3
"""
Trae el CAPE (P/E de Shiller, ajustado por ciclo) y el P/E trailing (12 meses)
del S&P 500 desde multpl.com y los guarda en data/valuation.json.

FRED no publica estas series, por eso van aparte del script de FRED y no
necesitan API key. Guarda:
  - valor actual (el último mes, que multpl marca como estimación)
  - promedio y mediana de TODA la historia disponible (desde 1871)
  - historia mensual de los últimos 30 años para dibujar el gráfico

Se ejecuta automáticamente vía GitHub Actions (ver .github/workflows/update-data.yml).
Para probarlo a mano:
    python3 scripts/fetch_valuation.py
"""
import html
import json
import os
import re
import statistics
import sys
import urllib.request
from datetime import datetime, timezone

SOURCES = {
    "CAPE": "https://www.multpl.com/shiller-pe/table/by-month",
    "PE": "https://www.multpl.com/s-p-500-pe-ratio/table/by-month",
}
HISTORY_YEARS = 30

ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
CELL_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S | re.I)
TAG_RE = re.compile(r"<[^>]+>")
NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


def fetch_html(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Accept": "text/html",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="replace")


def parse_table(raw):
    """Devuelve [(YYYY-MM-DD, valor, es_estimacion)] ordenado de más viejo a más nuevo."""
    out = []
    for row in ROW_RE.findall(raw):
        cells = CELL_RE.findall(row)
        if len(cells) < 2:
            continue
        date_txt = html.unescape(TAG_RE.sub("", cells[0])).strip()
        val_html = cells[1]
        val_txt = html.unescape(TAG_RE.sub("", val_html)).replace(",", "").strip()
        m = NUM_RE.search(val_txt)
        if not m:
            continue
        try:
            d = datetime.strptime(date_txt, "%b %d, %Y").date()
        except ValueError:
            continue
        estimate = "estimate" in val_html.lower() or "†" in val_txt
        out.append((d.isoformat(), float(m.group()), estimate))
    out.sort(key=lambda r: r[0])
    if len(out) < 24:
        raise ValueError(f"Tabla con muy pocas filas ({len(out)}); ¿cambió el formato de la página?")
    return out


def summarize(rows):
    values = [v for _, v, _ in rows]
    last_date, last_val, last_est = rows[-1]
    cutoff_year = int(last_date[:4]) - HISTORY_YEARS
    history = [[d[:7], round(v, 2)] for d, v, _ in rows if int(d[:4]) >= cutoff_year]
    return {
        "value": round(last_val, 2),
        "date": last_date,
        "estimate": last_est,
        "mean": round(statistics.fmean(values), 2),
        "median": round(statistics.median(values), 2),
        "since": rows[0][0][:4],
        "history": history,
    }


def main():
    out = {"updated": datetime.now(timezone.utc).isoformat(), "source": "multpl.com"}
    errors = []
    for key, url in SOURCES.items():
        try:
            out[key] = summarize(parse_table(fetch_html(url)))
        except Exception as e:  # noqa: BLE001
            errors.append(f"{key}: {e}")
            out[key] = {"value": None}

    # Si falló todo, no pisamos el archivo anterior (mejor un dato de ayer que ninguno)
    if errors and len(errors) == len(SOURCES) and os.path.exists("data/valuation.json"):
        print("Fallaron todas las fuentes; se conserva data/valuation.json anterior:", errors, file=sys.stderr)
        return

    if errors:
        out["errors"] = errors
        print("Errores:", errors, file=sys.stderr)

    os.makedirs("data", exist_ok=True)
    with open("data/valuation.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print({k: (v if not isinstance(v, dict) else {kk: vv for kk, vv in v.items() if kk != "history"})
           for k, v in out.items()})


if __name__ == "__main__":
    main()
