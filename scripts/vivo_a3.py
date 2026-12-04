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
import urllib3

urllib3.disable_warnings()  # el certificado del BCRA a veces viene con la cadena incompleta

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
URL = "https://api.marketdata.mae.com.ar/api/mercado/datos/FOR"
URL_FERIADOS = "https://api.marketdata.mae.com.ar/api/mercado/feriados"
URL_BCRA = "https://api.bcra.gob.ar/estadisticas/v4.0/monetarias/5"
URL_GRAFICO = "https://api.marketdata.mae.com.ar/api/mercado/datosgrafico"
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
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
    # Próximos feriados según A3 (vienen como "7 de diciembre"; se les pone el año que corresponda).
    feriados = []
    try:
        for x in requests.get(URL_FERIADOS, headers=HDR, timeout=30).json():
            dia, _, mes = str(x.get("date_text", "")).partition(" de ")
            if mes.strip().lower() in MESES and dia.strip().isdigit():
                d = dt.date(ahora.year, MESES.index(mes.strip().lower()) + 1, int(dia))
                if d < ahora.date() - dt.timedelta(days=31):
                    d = d.replace(year=ahora.year + 1)
                feriados.append({"fecha": d.isoformat(), "nombre": x.get("tooltip_title_holiday", "Feriado")})
    except Exception as e:  # noqa: BLE001
        print(f"Feriados: {e}")
    # Operaciones del día (precio y monto de cada una) para el gráfico intradiario.
    # A3 informa la hora local de Buenos Aires como si fuera UTC.
    series = {}
    for tk in ("UST$T", "USMEP"):
        for pl in ("000", "001"):
            o = {"plazo": pl, "segmento": "M", "moneda": "T", "tipoFecha": "D", "fecha": ahora.date().isoformat(),
                 "fechaHasta": ahora.date().isoformat(), "tipoNegociacion": "FOR", "codTitulo": tk, "tipoEmision": tk}
            try:
                j = requests.get(URL_GRAFICO, params={"oTitulo": json.dumps(o, separators=(",", ":"))}, headers=HDR, timeout=30).json()
                vols = j.get("volumenes") or []
                series[f"{tk}-{pl}"] = [
                    [dt.datetime.fromtimestamp(p["time"], dt.timezone.utc).strftime("%H:%M:%S"), p["value"],
                     round((vols[i].get("value") or 0) / 1e6, 2) if i < len(vols) else None]
                    for i, p in enumerate(j.get("precios") or []) if p.get("value") is not None]
            except Exception as e:  # noqa: BLE001
                print(f"Gráfico {tk} {pl}: {e}")
    # A3500 del BCRA: la última publicada antes de hoy (base de la variación de la proyección) y la de hoy si ya salió.
    a3500 = {}
    try:
        desde = (ahora.date() - dt.timedelta(days=15)).isoformat()
        det = requests.get(URL_BCRA, params={"desde": desde, "hasta": ahora.date().isoformat(), "limit": 100},
                           timeout=30, verify=False).json()["results"][0]["detalle"]
        det = sorted(det, key=lambda x: x["fecha"])
        prev = [x for x in det if x["fecha"] < ahora.date().isoformat()]
        if prev:
            a3500["anterior"] = {"fecha": prev[-1]["fecha"], "valor": prev[-1]["valor"]}
        hoy = [x for x in det if x["fecha"] == ahora.date().isoformat()]
        if hoy:
            a3500["hoy"] = hoy[-1]["valor"]
    except Exception as e:  # noqa: BLE001
        print(f"BCRA: {e}")
    # En feriados A3 sigue devolviendo la última rueda: no se publica nada para no mostrarla como del día.
    if any(x["fecha"] == ahora.date().isoformat() for x in feriados):
        print(f"Hoy es feriado ({ahora.date()}): no se publica.")
        sys.exit(3)
    with open(salida, "w", encoding="utf-8") as f:
        json.dump({"actualizado": ahora.isoformat(timespec="seconds"), "fecha": ahora.date().isoformat(), "filas": filas,
                   "feriados": feriados, "series": series, "a3500": a3500},
                  f, ensure_ascii=False, separators=(",", ":"))
    print(f"{len(filas)} filas · {ahora:%H:%M:%S}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "vivo_a3.json")
