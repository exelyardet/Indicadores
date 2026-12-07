#!/usr/bin/env python3
"""
Trae el último valor de cada indicador de EE.UU. que muestra la página y lo
guarda en data/us-indicators.json, para mostrarlo como número al lado del
título de cada gráfico.

No necesita API key. Para cada serie prueba, en orden, hasta que una funcione:
  1. API oficial de FRED (solo si existe el secreto FRED_API_KEY)
  2. CSV público de FRED (el mismo del botón "Download")
  3. Fuentes oficiales alternativas: CBOE (VIX), Tesoro de EE.UU. (tasa a
     10 años y spreads de la curva), Stooq / EIA (petróleo) y la API pública
     del BLS (inflación, desempleo, empleo)

Las series que solo publica FRED (ingresos reales, ventas minoristas,
producción industrial) necesitan el secreto FRED_API_KEY.

Se ejecuta automáticamente vía GitHub Actions (ver .github/workflows/update-data.yml).
Para probarlo a mano:
    python3 scripts/fetch_us_indicators.py
"""
import csv
import io
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

API_KEY = os.environ.get("FRED_API_KEY", "").strip()
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}

# clave en el json -> configuración
#   fred:  id de FRED
#   calc:  "level" (último valor), "yoy" (% interanual), "diff" (cambio vs dato anterior)
#   per:   observaciones por año (para yoy)
#   alt:   fuentes alternativas [(nombre, id)] para series diarias
#   bls:   id de serie del BLS (alternativa para series mensuales)
SERIES = {
    "VIXCLS":        {"fred": "VIXCLS", "calc": "level", "alt": [("CBOE", "VIX")]},
    "DGS10":         {"fred": "DGS10", "calc": "level", "alt": [("Tesoro", "10Y")]},
    "DCOILWTICO":    {"fred": "DCOILWTICO", "calc": "level", "alt": [("Stooq", "cl.f"), ("EIA", "RWTC")]},
    "DCOILBRENTEU":  {"fred": "DCOILBRENTEU", "calc": "level", "alt": [("Stooq", "cb.f"), ("EIA", "RBRTE")]},
    "CPI_YOY":       {"fred": "CPIAUCSL", "calc": "yoy", "per": 12, "bls": "CUUR0000SA0"},
    "T10Y3M":        {"fred": "T10Y3M", "calc": "level", "alt": [("Tesoro", "10Y-3M")]},
    "T10Y2YM":       {"fred": "T10Y2YM", "calc": "level", "alt": [("Tesoro", "10Y-2Y")]},
    "W875RX1":       {"fred": "W875RX1", "calc": "yoy", "per": 12},
    "PAYEMS":        {"fred": "PAYEMS", "calc": "diff", "bls": "CES0000000001"},
    "MRTSSM44X72USS": {"fred": "MRTSSM44X72USS", "calc": "yoy", "per": 12},
    "INDPRO":        {"fred": "INDPRO", "calc": "yoy", "per": 12},
    "CE16OV":        {"fred": "CE16OV", "calc": "level", "bls": "LNS12000000"},
    "UNRATE":        {"fred": "UNRATE", "calc": "level", "bls": "LNS14000000"},
}


def get(url, data=None, headers=None, timeout=25):
    h = dict(UA)
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


# ---------- fuentes: cada una devuelve [(YYYY-MM-DD, float)] de más viejo a más nuevo ----------

def from_fred_api(sid):
    if not API_KEY:
        raise RuntimeError("sin FRED_API_KEY")
    params = {"series_id": sid, "api_key": API_KEY, "file_type": "json",
              "sort_order": "desc", "limit": 30}
    payload = json.loads(get("https://api.stlouisfed.org/fred/series/observations?" + urllib.parse.urlencode(params)))
    obs = [(o["date"], float(o["value"])) for o in payload.get("observations", [])
           if o.get("value") not in (None, ".", "")]
    return list(reversed(obs))


def from_fred_csv(sid):
    start = (date.today() - timedelta(days=3 * 365)).isoformat()
    raw = get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={start}", timeout=8)
    rows = list(csv.reader(io.StringIO(raw)))
    if not rows or "DATE" not in rows[0][0].upper():
        raise ValueError("respuesta inesperada")
    return [(r[0], float(r[1])) for r in rows[1:] if len(r) >= 2 and r[1] not in ("", ".")]


def from_cboe(index):
    raw = get(f"https://cdn.cboe.com/api/global/us_indices/daily_prices/{index}_History.csv")
    rows = list(csv.DictReader(io.StringIO(raw)))
    return [(datetime.strptime(r["DATE"], "%m/%d/%Y").date().isoformat(), float(r["CLOSE"]))
            for r in rows[-60:] if r.get("CLOSE")]


_treasury_cache = []


def from_treasury(what):
    if not _treasury_cache:
        rows = []
        for year in (date.today().year - 1, date.today().year):
            url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                   f"daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve"
                   f"&field_tdr_date_value={year}&page&_format=csv")
            try:
                rows += list(csv.DictReader(io.StringIO(get(url))))
            except Exception:  # noqa: BLE001
                if year == date.today().year:
                    raise
        for r in rows:
            try:
                d = datetime.strptime(r["Date"], "%m/%d/%Y").date().isoformat()
                _treasury_cache.append((d, float(r["10 Yr"]), float(r["3 Mo"]), float(r["2 Yr"])))
            except (KeyError, ValueError):
                continue
        _treasury_cache.sort()
        if not _treasury_cache:
            raise ValueError("CSV del Tesoro sin datos")
    idx = {"10Y": lambda t: t[1], "10Y-3M": lambda t: t[1] - t[2], "10Y-2Y": lambda t: t[1] - t[3]}[what]
    return [(t[0], round(idx(t), 2)) for t in _treasury_cache]


def from_stooq(symbol):
    raw = get(f"https://stooq.com/q/d/l/?s={symbol}&i=d")
    rows = list(csv.DictReader(io.StringIO(raw)))
    obs = [(r["Date"], float(r["Close"])) for r in rows[-60:] if r.get("Close") not in (None, "")]
    if not obs:
        raise ValueError(raw[:60].strip() or "vacío")
    return obs


def from_eia(series):
    import xlrd  # se instala en el workflow
    req = urllib.request.Request(f"https://www.eia.gov/dnav/pet/hist_xls/{series}d.xls", headers=UA)
    with urllib.request.urlopen(req, timeout=25) as resp:
        book = xlrd.open_workbook(file_contents=resp.read())
    sh = book.sheet_by_name("Data 1")
    obs = []
    for i in range(3, sh.nrows):
        d, v = sh.cell_value(i, 0), sh.cell_value(i, 1)
        if isinstance(d, float) and v not in ("", None):
            obs.append((xlrd.xldate_as_datetime(d, book.datemode).date().isoformat(), float(v)))
    return obs[-60:]


ALT = {"CBOE": from_cboe, "Tesoro": from_treasury, "Stooq": from_stooq, "EIA": from_eia}


_bls_cache = {}


def from_bls(sid):
    if not _bls_cache:
        ids = sorted({c["bls"] for c in SERIES.values() if "bls" in c})
        body = json.dumps({"seriesid": ids}).encode()
        payload = json.loads(get("https://api.bls.gov/publicAPI/v1/timeseries/data/", data=body,
                                 headers={"Content-Type": "application/json"}))
        if payload.get("status") != "REQUEST_SUCCEEDED":
            raise RuntimeError(f"BLS: {payload.get('message')}")
        for s in payload["Results"]["series"]:
            obs = []
            for o in s["data"]:
                if not o["period"].startswith("M") or o["period"] == "M13" or o["value"] in ("-", ""):
                    continue
                obs.append((f"{o['year']}-{o['period'][1:]}-01", float(o["value"].replace(",", ""))))
            _bls_cache[s["seriesID"]] = sorted(obs)
    return _bls_cache[sid]


def compute(obs, cfg):
    if not obs:
        raise ValueError("sin observaciones")
    d, v = obs[-1]
    out = {"date": d}
    if cfg["calc"] == "level":
        out["value"] = round(v, 2)
    elif cfg["calc"] == "diff":
        out["value"] = round(v - obs[-2][1], 1)
        out["level"] = round(v, 1)
    elif cfg["calc"] == "yoy":
        per = cfg["per"]
        if len(obs) <= per:
            raise ValueError("faltan datos para la variación interanual")
        out["value"] = round((v / obs[-1 - per][1] - 1) * 100, 1)
        out["level"] = round(v, 2)
    return out


def main():
    out = {"updated": datetime.now(timezone.utc).isoformat()}
    errors = []
    for key, cfg in SERIES.items():
        attempts = [("FRED API", from_fred_api, cfg["fred"]), ("FRED CSV", from_fred_csv, cfg["fred"])]
        for name, sid in cfg.get("alt", []):
            attempts.append((name, ALT[name], sid))
        if "bls" in cfg:
            attempts.append(("BLS", from_bls, cfg["bls"]))
        fails = []
        for name, fn, sid in attempts:
            try:
                out[key] = compute(fn(sid), cfg)
                out[key]["source"] = name
                break
            except Exception as e:  # noqa: BLE001
                fails.append(f"{name}: {str(e)[:80]}")
        else:
            out[key] = {"value": None, "date": None}
            errors.append(f"{key} -> " + " | ".join(fails))

    if errors:
        out["errors"] = errors
        print("Series sin dato:", *errors, sep="\n  ", file=sys.stderr)

    os.makedirs("data", exist_ok=True)
    with open("data/us-indicators.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
