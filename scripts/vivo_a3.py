"""Último operado del mercado de cambios de A3 (dólar transferencia UST$T y MEP USMEP).

Corre en GitHub Actions cada 5 minutos en horario de mercado y deja el resultado en vivo_a3.json,
que se publica en la rama 'vivo' (así no se rearma la página en cada corrida).
"""

import datetime as dt
import json
import sys
import time
from zoneinfo import ZoneInfo

import requests

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
URL = "https://api.marketdata.mae.com.ar/api/mercado/datos/FOR"
HDR = {"User-Agent": "Mozilla/5.0 (spot-futuros)", "Accept": "application/json",
       "Origin": "https://marketdata.mae.com.ar", "Referer": "https://marketdata.mae.com.ar/forex"}


def main(salida):
    ultimo_error = None
    for i in range(4):
        try:
            r = requests.get(URL, headers=HDR, timeout=30)
            r.raise_for_status()
            datos = r.json()
            break
        except Exception as e:  # noqa: BLE001
            ultimo_error = e
            time.sleep(3 * (i + 1))
    else:
        raise SystemExit(f"A3 no respondió: {ultimo_error}")
    filas = []
    for x in datos:
        if x.get("ticker") not in ("UST$T", "USMEP"):
            continue
        filas.append({
            "ticker": x["ticker"], "plazo": x.get("codigoPlazo") or x.get("plazo"), "segmento": x.get("segmento"),
            "ultimo": x.get("ultimo"), "variacion": x.get("variacion"), "minimo": x.get("minimo"),
            "maximo": x.get("maximo"), "volumen": x.get("volumen"),
        })
    ahora = dt.datetime.now(TZ)
    with open(salida, "w", encoding="utf-8") as f:
        json.dump({"actualizado": ahora.isoformat(timespec="seconds"), "fecha": ahora.date().isoformat(), "filas": filas},
                  f, ensure_ascii=False, separators=(",", ":"))
    print(f"{len(filas)} filas · {ahora:%H:%M:%S}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "vivo_a3.json")
