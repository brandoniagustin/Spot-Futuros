"""Actualiza los datos del reporte Curva Rofex.

Corre en GitHub Actions de lunes a viernes. Baja:
  - Precios de ajuste, volumen e interés abierto de los futuros de dólar (A3 / Matba Rofex)
  - Tipo de cambio de referencia Comunicación A 3500 (API de estadísticas del BCRA, variable 5)
  - Cierres de AL30, AL30C y AL30D a 24 hs (Open BYMA Data)

Si una fuente falla, deja los datos que ya había y lo anota en data/status.json.
El script se puede correr varias veces el mismo día: no duplica filas.
"""

import calendar
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import urllib3

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
DATA = Path(__file__).resolve().parent.parent / "data"
DESDE = "2025-12-01"
UA = {"User-Agent": "Mozilla/5.0 (curva-rofex; +https://github.com)", "Accept": "application/json"}

mensajes = []
estado = {}


def log(msg):
    print(msg, flush=True)
    mensajes.append(msg)


def leer(nombre, defecto):
    p = DATA / f"{nombre}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else defecto


def guardar(nombre, datos):
    (DATA / f"{nombre}.json").write_text(json.dumps(datos, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def pedir(metodo, url, intentos=4, **kw):
    """HTTP con reintentos. BYMA responde 400 al azar cuando está cargado."""
    kw.setdefault("timeout", 40)
    headers = {**UA, **kw.pop("headers", {})}
    ultimo = None
    for i in range(intentos):
        try:
            r = requests.request(metodo, url, headers=headers, **kw)
            if r.status_code in (400, 408, 429) or r.status_code >= 500:
                ultimo = f"HTTP {r.status_code}"
            else:
                r.raise_for_status()
                return r
        except requests.RequestException as e:
            ultimo = str(e)
        time.sleep(3 * (i + 1))
    raise RuntimeError(f"{url}: {ultimo}")


def cierre_mensual(serie, hoy_iso):
    """De una serie diaria [(fecha, valor)] deja el último dato de cada mes, más el último disponible."""
    por_mes = {}
    for f, v in sorted(serie):
        if f >= "2025-12-01" and f <= hoy_iso:
            por_mes[f[:7]] = (f, v)
    return [por_mes[m] for m in sorted(por_mes)]


# ---------------------------------------------------------------- BCRA

def bcra_a3500(hoy_iso):
    url = "https://api.bcra.gob.ar/estadisticas/v4.0/monetarias/5"
    params = {"desde": DESDE, "hasta": hoy_iso, "limit": 3000}
    try:
        r = pedir("GET", url, params=params)
    except Exception:
        # El certificado del BCRA a veces viene con la cadena incompleta.
        urllib3.disable_warnings()
        r = pedir("GET", url, params=params, verify=False)
    det = r.json()["results"][0]["detalle"]
    return sorted((d["fecha"][:10], float(d["valor"])) for d in det)


# ---------------------------------------------------------------- A3 / Matba Rofex

def _campo(reg, *nombres):
    bajos = {k.lower(): v for k, v in reg.items()}
    for n in nombres:
        if n.lower() in bajos and bajos[n.lower()] not in (None, ""):
            return bajos[n.lower()]
    return None


def a3_ajustes(hoy_iso):
    url = "https://apicem.matbarofex.com.ar/api/v2/closing-prices"
    params = {
        "product": "DLR", "segment": "Monedas", "type": "FUT", "excludeEmptyVol": "false",
        "from": hoy_iso, "to": hoy_iso, "page": 1, "pageSize": 500, "sortDir": "ASC", "market": "ROFX",
    }
    r = pedir("GET", url, params=params)
    js = r.json()
    regs = js.get("data", js) if isinstance(js, dict) else js
    if isinstance(regs, dict):
        regs = regs.get("items") or regs.get("content") or []
    filas = {}
    for reg in regs or []:
        sim = str(_campo(reg, "symbol", "ticker", "instrument", "simbolo") or "")
        m = re.fullmatch(r"DLR/([A-Z]{3})(\d{2})", sim.strip())
        if not m:
            continue
        fecha = str(_campo(reg, "dateTime", "date", "tradeDate", "fecha") or hoy_iso)[:10]
        if fecha != hoy_iso:
            continue
        precio = _campo(reg, "settlement", "settlementPrice", "ajuste", "precioAjuste", "closingPrice")
        if precio is None:
            continue
        filas[sim] = {
            "contrato": sim,
            "precio": float(precio),
            "volumen": int(float(_campo(reg, "volume", "tradeVolume", "volumen") or 0)),
            "interesAbierto": int(float(_campo(reg, "openInterest", "interesAbierto", "oi") or 0)),
        }
    if not filas and regs:
        log(f"A3: llegaron {len(regs)} registros pero ninguno se pudo leer. Ejemplo: {json.dumps(regs[0])[:400]}")
    return filas


MESES = ["ENE", "FEB", "MAR", "ABR", "MAY", "JUN", "JUL", "AGO", "SEP", "OCT", "NOV", "DIC"]


def vencimiento(contrato, conocidos):
    if contrato in conocidos:
        return conocidos[contrato]
    mes, anio = contrato[4:7], 2000 + int(contrato[7:9])
    m = MESES.index(mes) + 1
    d = dt.date(anio, m, calendar.monthrange(anio, m)[1])
    while d.weekday() >= 5:  # último día hábil (sin contar feriados)
        d -= dt.timedelta(days=1)
    return d.isoformat()


# ---------------------------------------------------------------- BYMA

BYMA = "https://open.bymadata.com.ar/vanoms-be-core/rest/api/bymadata/free"


def byma_historia(simbolo, hoy):
    desde = int(dt.datetime(2025, 12, 1, tzinfo=TZ).timestamp())
    hasta = int((dt.datetime.combine(hoy, dt.time(23, 59), TZ)).timestamp())
    urllib3.disable_warnings()  # el certificado de BYMA suele venir con la cadena incompleta
    r = pedir("GET", f"{BYMA}/chart/historical-series/history",
              params={"symbol": f"{simbolo} 24HS", "resolution": "D", "from": desde, "to": hasta}, verify=False)
    js = r.json()
    if js.get("s") != "ok" or not js.get("t"):
        raise RuntimeError(f"BYMA {simbolo}: respuesta sin datos ({str(js)[:200]})")
    return {dt.datetime.fromtimestamp(t, TZ).date().isoformat(): float(c) for t, c in zip(js["t"], js["c"]) if c}


def byma_hoy(hoy_iso):
    """Plan B: foto del panel de títulos públicos (solo da el día)."""
    urllib3.disable_warnings()
    body = {"excludeZeroPxAndQty": True, "T1": True, "T0": False, "Content-Type": "application/json"}
    r = pedir("POST", f"{BYMA}/public-bonds", json=body, verify=False)
    js = r.json()
    regs = js.get("data", js) if isinstance(js, dict) else js
    out = {}
    for reg in regs or []:
        sim = str(_campo(reg, "symbol") or "")
        plazo = str(_campo(reg, "settlementType", "settlement") or "")
        if sim in ("AL30", "AL30C", "AL30D") and plazo in ("2", "24HS", "24hs"):
            p = _campo(reg, "closingPrice", "trade", "lastPrice")
            if p:
                out[sim.lower()] = float(p)
    return out


# ---------------------------------------------------------------- main

def main():
    ahora = dt.datetime.now(TZ)
    hoy = ahora.date()
    hoy_iso = hoy.isoformat()
    if hoy.weekday() >= 5 and "--forzar" not in sys.argv:
        print("Fin de semana: no hay rueda.")
        return

    historico = leer("historico", [])
    a3500 = leer("a3500", [])
    ccl = leer("ccl", [])

    # BCRA
    serie_bcra = []
    try:
        serie_bcra = bcra_a3500(hoy_iso)
        a3500 = [{"fecha": f, "a3500": round(v, 4)} for f, v in cierre_mensual(serie_bcra, hoy_iso)]
        estado["bcra"] = "ok"
        print(f"BCRA: último A3500 {serie_bcra[-1]}")
    except Exception as e:
        estado["bcra"] = "error"
        log(f"BCRA: {e}")

    # A3
    ya_esta = any(r["fecha"] == hoy_iso for r in historico)
    if ya_esta:
        estado["a3"] = "ok"
        print("A3: la rueda de hoy ya estaba cargada.")
    else:
        try:
            ajustes = a3_ajustes(hoy_iso)
            spot = dict(serie_bcra).get(hoy_iso)
            previas = [v for f, v in serie_bcra if f < hoy_iso]
            if not ajustes:
                estado["a3"] = "sin_datos"
                log("A3: todavía no publicó los precios de ajuste de hoy (o hoy no hubo rueda).")
            elif spot is None:
                estado["a3"] = "sin_spot"
                log("A3 publicó, pero el BCRA todavía no informó el A3500 de hoy. Se reintenta en la próxima corrida.")
            else:
                conocidos = {r["contrato"]: r["vencimiento"] for r in historico}
                nuevas = []
                for c, f in sorted(ajustes.items(), key=lambda kv: vencimiento(kv[0], conocidos)):
                    venc = vencimiento(c, conocidos)
                    if venc < hoy_iso:
                        continue
                    nuevas.append({"fecha": hoy_iso, "contrato": c, "vencimiento": venc, "precio": f["precio"],
                                   "spot": round(spot, 4), "spotAnterior": round(previas[-1], 4) if previas else None,
                                   "interesAbierto": f["interesAbierto"], "volumen": f["volumen"]})
                # control de cordura: el contrato más corto no puede estar a más de 25% del spot
                if nuevas and abs(nuevas[0]["precio"] / spot - 1) > 0.25:
                    raise RuntimeError(f"precio fuera de rango ({nuevas[0]})")
                historico.extend(nuevas)
                estado["a3"] = "ok"
                print(f"A3: {len(nuevas)} contratos cargados para {hoy_iso}.")
        except Exception as e:
            estado["a3"] = "error"
            log(f"A3: {e}")

    # BYMA
    try:
        h = {s: byma_historia(s, hoy) for s in ("AL30", "AL30C", "AL30D")}
        fechas = sorted(set(h["AL30"]) & set(h["AL30C"]) & set(h["AL30D"]))
        serie = [(f, (h["AL30"][f], h["AL30C"][f], h["AL30D"][f])) for f in fechas]
        nuevo = [{"fecha": f, "al30": p, "al30c": c, "al30d": d} for f, (p, c, d) in cierre_mensual(serie, hoy_iso)]
        if nuevo:
            ccl = nuevo
        estado["byma"] = "ok"
    except Exception as e:
        log(f"BYMA (histórico): {e}. Pruebo con el panel del día.")
        try:
            hoy_px = byma_hoy(hoy_iso)
            if len(hoy_px) == 3:
                fila = {"fecha": hoy_iso, **{k: hoy_px[k] for k in ("al30", "al30c", "al30d")}}
                if ccl and ccl[-1]["fecha"][:7] == hoy_iso[:7]:
                    ccl[-1] = fila
                else:
                    ccl.append(fila)
                estado["byma"] = "ok"
            else:
                estado["byma"] = "error"
                log(f"BYMA (panel): faltan especies, llegó {hoy_px}")
        except Exception as e2:
            estado["byma"] = "error"
            log(f"BYMA (panel): {e2}")

    # control de cordura CCL / MEP contra la fila anterior
    if len(ccl) >= 2:
        a, b = ccl[-2], ccl[-1]
        for par in ("al30c", "al30d"):
            r0, r1 = a["al30"] / a[par], b["al30"] / b[par]
            if abs(r1 / r0 - 1) > 0.3:
                log(f"BYMA: {par} salta demasiado ({r0:.0f} → {r1:.0f}); se descarta el último dato.")
                ccl = leer("ccl", [])
                estado["byma"] = "error"
                break

    guardar("historico", historico)
    guardar("a3500", a3500)
    guardar("ccl", ccl)
    guardar("status", {
        "actualizado": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ultimaRueda": max((r["fecha"] for r in historico), default=None),
        "fuentes": estado,
        "mensajes": mensajes,
    })
    print("Estado:", estado)


if __name__ == "__main__":
    main()
