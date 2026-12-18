"""Compras / ventas de divisas del BCRA y reservas internacionales, desde la API pública del BCRA.

Escribe data/bcra.json con dos series diarias (millones de US$):
  compras:  variación de reservas por compra de divisas (positivo = el BCRA compró, negativo = vendió)
  reservas: reservas internacionales brutas (cifras provisorias)
El BCRA publica estas series con uno o dos días hábiles de demora respecto del dato que difunde en sus redes.
"""
import json, os, sys
from datetime import date, timedelta
import requests

API = "https://api.bcra.gob.ar/estadisticas/v4.0/monetarias/{}"
SERIES = {"reservas": 1, "compras": 78}
DESDE = "2024-01-01"
DATA = os.path.join(os.path.dirname(__file__), "..", "data")


def bajar(var):
    filas, offset = [], 0
    hasta = (date.today() + timedelta(days=1)).isoformat()
    while True:
        url = API.format(var)
        params = {"desde": DESDE, "hasta": hasta, "limit": 3000, "offset": offset}
        try:
            r = requests.get(url, params=params, timeout=40)
        except requests.exceptions.SSLError:          # el certificado del BCRA a veces falla
            requests.packages.urllib3.disable_warnings()
            r = requests.get(url, params=params, timeout=40, verify=False)
        r.raise_for_status()
        j = r.json()
        res = j.get("results") or []
        det = res[0].get("detalle", []) if res and isinstance(res[0], dict) and "detalle" in res[0] else res
        filas += [(x["fecha"][:10], x.get("valor")) for x in det if x.get("fecha")]
        total = ((j.get("metadata") or {}).get("resultset") or {}).get("count", len(filas))
        offset += 3000
        if offset >= total or not det:
            break
    return sorted({f: (0 if v is None else round(float(v), 2)) for f, v in filas}.items())


def main():
    doc = {"fuente": "BCRA, API de estadísticas monetarias (variables 1 y 78)"}
    for nombre, var in SERIES.items():
        doc[nombre] = [list(x) for x in bajar(var)]
        print(f"BCRA {nombre}: {len(doc[nombre])} datos, último {doc[nombre][-1] if doc[nombre] else '—'}")
    if not doc["reservas"]:
        sys.exit("BCRA: sin datos de reservas")
    ruta = os.path.join(DATA, "bcra.json")
    viejo = None
    if os.path.exists(ruta):
        with open(ruta, encoding="utf-8") as f:
            viejo = json.load(f)
    if viejo and viejo.get("reservas") == doc["reservas"] and viejo.get("compras") == doc["compras"]:
        print("BCRA: sin cambios")
        return
    from datetime import datetime, timezone
    doc["actualizado"] = datetime.now(timezone(timedelta(hours=-3))).isoformat(timespec="minutes")
    os.makedirs(DATA, exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    main()
