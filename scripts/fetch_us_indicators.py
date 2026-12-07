#!/usr/bin/env python3
"""
Trae el último valor de cada indicador de EE.UU. que muestra la página y lo
guarda en data/us-indicators.json, para mostrarlo como número al lado del
título de cada gráfico.

No necesita API key. Para cada serie prueba, en orden, hasta que una funcione:
  1. API oficial de FRED (solo si existe el secreto FRED_API_KEY)
  2. CSV público de FRED (el mismo del botón "Download")
  3. Fuente alternativa: Yahoo Finance (VIX, tasa 10 años, WTI, Brent) o
     la API pública del BLS (inflación, desempleo, empleo)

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
#   yahoo: símbolo de Yahoo Finance (alternativa para series diarias)
#   bls:   id de serie del BLS (alternativa para series mensuales)
SERIES = {
    "VIXCLS":        {"fred": "VIXCLS", "calc": "level", "yahoo": "^VIX"},
    "DGS10":         {"fred": "DGS10", "calc": "level", "yahoo": "^TNX"},
    "DCOILWTICO":    {"fred": "DCOILWTICO", "calc": "level", "yahoo": "CL=F"},
    "DCOILBRENTEU":  {"fred": "DCOILBRENTEU", "calc": "level", "yahoo": "BZ=F"},
    "CPI_YOY":       {"fred": "CPIAUCSL", "calc": "yoy", "per": 12, "bls": "CUUR0000SA0"},
    "T10Y3M":        {"fred": "T10Y3M", "calc": "level"},
    "T10Y2YM":       {"fred": "T10Y2YM", "calc": "level"},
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
    raw = get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={start}")
    rows = list(csv.reader(io.StringIO(raw)))
    if not rows or "DATE" not in rows[0][0].upper():
        raise ValueError("respuesta inesperada")
    return [(r[0], float(r[1])) for r in rows[1:] if len(r) >= 2 and r[1] not in ("", ".")]


def from_yahoo(symbol):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range=1mo&interval=1d"
    res = json.loads(get(url))["chart"]["result"][0]
    ts, closes = res["timestamp"], res["indicators"]["quote"][0]["close"]
    obs = [(datetime.fromtimestamp(t, timezone.utc).date().isoformat(), float(c))
           for t, c in zip(ts, closes) if c is not None]
    price = res.get("meta", {}).get("regularMarketPrice")
    if price is not None:
        d = datetime.fromtimestamp(res["meta"].get("regularMarketTime", ts[-1]), timezone.utc).date().isoformat()
        obs = [o for o in obs if o[0] != d] + [(d, float(price))]
    return obs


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
        if "yahoo" in cfg:
            attempts.append(("Yahoo", from_yahoo, cfg["yahoo"]))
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
