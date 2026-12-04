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
DESDE = "2025-12-01"          # futuros (A3)
DESDE_SERIES = "2024-12-01"   # A3500 y AL30: un año más, para la ventana móvil de 12 meses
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
    (DATA / f"{nombre}.json").write_text(json.dumps(datos, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")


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
    params = {"desde": DESDE_SERIES, "hasta": hoy_iso, "limit": 3000}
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


def a3_ajustes(desde_iso, hasta_iso):
    """Precios de ajuste de los futuros DLR entre dos fechas: {fecha: {contrato: {...}}}."""
    url = "https://apicem.matbarofex.com.ar/api/v2/closing-prices"
    por_fecha, pagina, tam = {}, 1, 1000
    while True:
        params = {
            "product": "DLR", "segment": "Monedas", "type": "FUT", "excludeEmptyVol": "false",
            "from": desde_iso, "to": hasta_iso, "page": pagina, "pageSize": tam, "sortDir": "ASC", "market": "ROFX",
        }
        js = pedir("GET", url, params=params).json()
        regs = js.get("data", js) if isinstance(js, dict) else js
        if isinstance(regs, dict):
            regs = regs.get("items") or regs.get("content") or []
        regs = regs or []
        leidos = 0
        for reg in regs:
            sim = str(_campo(reg, "symbol", "ticker", "instrument", "simbolo") or "").strip()
            m = re.fullmatch(r"DLR(\d{2})(\d{4})", sim)  # A3 los informa como DLR122025 (mes y año)
            if m and 1 <= int(m.group(1)) <= 12:
                sim = f"DLR/{MESES[int(m.group(1)) - 1]}{m.group(2)[2:]}"
            elif not re.fullmatch(r"DLR/([A-Z]{3})(\d{2})", sim):
                continue
            fecha = str(_campo(reg, "dateTime", "date", "tradeDate", "fecha") or "")[:10]
            precio = _campo(reg, "settlement", "settlementPrice", "ajuste", "precioAjuste", "closingPrice")
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", fecha) or precio is None:
                continue
            leidos += 1
            por_fecha.setdefault(fecha, {})[sim] = {
                "contrato": sim,
                "precio": float(precio),
                "volumen": int(float(_campo(reg, "volume", "tradeVolume", "volumen") or 0)),
                "interesAbierto": int(float(_campo(reg, "openInterest", "interesAbierto", "oi") or 0)),
            }
        if regs and not leidos and pagina == 1:
            log(f"A3: llegaron {len(regs)} registros pero ninguno se pudo leer. Ejemplo: {json.dumps(regs[0])[:400]}")
        if len(regs) < tam or pagina >= 20:
            break
        pagina += 1
    return por_fecha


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


# ---------------------------------------------------------------- A3 Market Data: volumen del mercado de cambios

MAE_API = "https://api.marketdata.mae.com.ar/api/mercado/titulo/historicoforex"
MAE_HDR = {"Origin": "https://marketdata.mae.com.ar", "Referer": "https://marketdata.mae.com.ar/forex/historico"}


def a3_volumen_forex(desde, hasta):
    """Volumen diario (USD) del segmento mayorista de UST$T y USMEP, todos los plazos: {fecha: {transferencia, mep}}."""
    out = {}
    d = dt.date.fromisoformat(desde)
    fin = dt.date.fromisoformat(hasta)
    while d <= fin:
        h = min(fin, d + dt.timedelta(days=119))  # la API acepta hasta 180 días por consulta
        q = json.dumps({"fechaDesde": d.isoformat(), "fechaHasta": h.isoformat(), "codigoSegmento": "NoValue"})
        js = pedir("GET", MAE_API, params={"oTitulo": q}, headers=MAE_HDR).json()
        if not isinstance(js, list):
            raise RuntimeError(f"respuesta inesperada: {str(js)[:200]}")
        for dia in js:
            fecha = str(dia.get("fecha", ""))[:10]
            det = dia.get("details") or []
            suma = lambda t: sum(float(x.get("volumen") or 0) for x in det
                                 if x.get("ticker") == t and x.get("segmento") == "Mayorista")
            if fecha:
                out[fecha] = {"fecha": fecha, "transferencia": round(suma("UST$T")), "mep": round(suma("USMEP"))}
        d = h + dt.timedelta(days=1)
    return out


# ---------------------------------------------------------------- A3: foto de cada rueda del mercado de cambios

A3_GRAFICO = "https://api.marketdata.mae.com.ar/api/mercado/datosgrafico"
A3_FERIADOS = "https://api.marketdata.mae.com.ar/api/mercado/feriados"
MESES_LARGOS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
MAX_FOTOS_POR_CORRIDA = 300  # tope por corrida (la primera vez completa todo el pasado; tarda unos 10 a 15 minutos)


def a3_operaciones(fecha):
    """Cada operación del día (hora, precio, monto en millones de USD) de UST$T y USMEP, CI y 24 hs, segmento mayorista."""
    series = {}
    for tk in ("UST$T", "USMEP"):
        for pl in ("000", "001"):
            o = {"plazo": pl, "segmento": "M", "moneda": "T", "tipoFecha": "D", "fecha": fecha, "fechaHasta": fecha,
                 "tipoNegociacion": "FOR", "codTitulo": tk, "tipoEmision": tk}
            j = pedir("GET", A3_GRAFICO, params={"oTitulo": json.dumps(o, separators=(",", ":"))},
                      headers={**MAE_HDR, "Referer": "https://marketdata.mae.com.ar/forex"}).json()
            vols = j.get("volumenes") or []
            # A3 informa la hora local de Buenos Aires como si fuera UTC
            series[f"{tk}-{pl}"] = [
                [dt.datetime.fromtimestamp(x["time"], dt.timezone.utc).strftime("%H:%M:%S"), x["value"],
                 round((vols[i].get("value") or 0) / 1e6, 2) if i < len(vols) else None]
                for i, x in enumerate(j.get("precios") or []) if x.get("value") is not None]
    return series


def a3500_proyectada(fecha):
    """A3500 estimada como la Com. A 8359: VWAP de UST$T (operaciones de USD 500.000 o más) en el plazo de mayor volumen."""
    series = a3_operaciones(fecha)
    mejor = None
    for k in ("UST$T-000", "UST$T-001"):
        ops = [p for p in series.get(k, []) if (p[2] or 0) >= 0.5]
        vol = sum(p[2] for p in ops)
        if vol and (mejor is None or vol > mejor[0]):
            mejor = (vol, sum(p[1] * p[2] for p in ops) / vol)
    return mejor[1] if mejor else None


def a3_feriados(hoy):
    out = []
    try:
        for x in pedir("GET", A3_FERIADOS, headers={**MAE_HDR, "Referer": "https://marketdata.mae.com.ar/forex"}).json():
            dia, _, mes = str(x.get("date_text", "")).partition(" de ")
            if mes.strip().lower() in MESES_LARGOS and dia.strip().isdigit():
                d = dt.date(hoy.year, MESES_LARGOS.index(mes.strip().lower()) + 1, int(dia))
                if d < hoy - dt.timedelta(days=31):
                    d = d.replace(year=hoy.year + 1)
                out.append({"fecha": d.isoformat(), "nombre": x.get("tooltip_title_holiday", "Feriado")})
    except Exception as e:  # noqa: BLE001
        log(f"A3 feriados: {e}")
    return out


def foto_rueda(fecha, series, previa, a3500_dia, feriados):
    """Arma para una rueda pasada lo mismo que publica el seguimiento en vivo (vivo_a3.json)."""
    filas = []
    for k, pts in series.items():
        tk, pl = k.split("-")
        ant = (previa or {}).get(k) or []
        ult = pts[-1][1] if pts else None
        prev = ant[-1][1] if ant else None
        filas.append({
            "ticker": tk, "plazo": pl, "segmento": "Mayorista", "ultimo": ult,
            "variacion": round((ult / prev - 1) * 100, 4) if ult and prev else None,
            "minimo": min(x[1] for x in pts) if pts else None, "maximo": max(x[1] for x in pts) if pts else None,
            "volumen": round(sum(x[2] or 0 for x in pts) * 1e6) if pts else None,
        })
    return {"actualizado": None, "fecha": fecha, "filas": filas, "feriados": feriados, "series": series, "a3500": a3500_dia}


def fotos_ruedas(ruedas, serie_bcra, hoy):
    """Guarda data/vivo/AAAA-MM-DD.json con el último operado, las operaciones del día y la A3500 de cada rueda,
    para poder ver días pasados. Rehace siempre las 3 últimas (por si el BCRA publicó tarde)."""
    carpeta = DATA / "vivo"
    carpeta.mkdir(exist_ok=True)
    bcra = dict(serie_bcra)
    fechas_bcra = sorted(bcra)
    ruedas = sorted(r for r in ruedas if r >= DESDE)
    hechas, previa = 0, None
    feriados_a3 = None
    for i, f in enumerate(ruedas):
        archivo = carpeta / f"{f}.json"
        if archivo.exists() and f not in ruedas[-3:]:
            previa = None
            continue
        if hechas >= MAX_FOTOS_POR_CORRIDA:
            break
        if previa is None and i > 0:
            pa = carpeta / f"{ruedas[i - 1]}.json"
            previa = json.loads(pa.read_text(encoding="utf-8"))["series"] if pa.exists() else a3_operaciones(ruedas[i - 1])
        series = a3_operaciones(f)
        ant_bcra = [x for x in fechas_bcra if x < f]
        a3500_dia = {}
        if ant_bcra:
            a3500_dia["anterior"] = {"fecha": ant_bcra[-1], "valor": bcra[ant_bcra[-1]]}
        if f in bcra:
            a3500_dia["hoy"] = bcra[f]
        # Feriados entre esta rueda y la siguiente (para la fecha de liquidación de 24 hs)
        if i + 1 < len(ruedas):
            d, sig, feriados = dt.date.fromisoformat(f) + dt.timedelta(days=1), dt.date.fromisoformat(ruedas[i + 1]), []
            while d < sig:
                if d.weekday() < 5:
                    feriados.append({"fecha": d.isoformat(), "nombre": "Feriado"})
                d += dt.timedelta(days=1)
        else:
            if feriados_a3 is None:
                feriados_a3 = a3_feriados(hoy)
            feriados = feriados_a3
        archivo.write_text(json.dumps(foto_rueda(f, series, previa, a3500_dia, feriados), ensure_ascii=False,
                                      separators=(",", ":")) + "\n", encoding="utf-8")
        previa = series
        hechas += 1
    return hechas


# ---------------------------------------------------------------- BYMA

BYMA = "https://open.bymadata.com.ar/vanoms-be-core/rest/api/bymadata/free"


def byma_historia(simbolo, hoy):
    desde = int(dt.datetime(2024, 12, 1, tzinfo=TZ).timestamp())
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
        guardar("a3500_diario", [{"fecha": f, "a3500": round(v, 4)} for f, v in serie_bcra if f >= DESDE_SERIES])
        estado["bcra"] = "ok"
        print(f"BCRA: último A3500 {serie_bcra[-1]}")
    except Exception as e:
        estado["bcra"] = "error"
        log(f"BCRA: {e}")

    # A3: completa todas las ruedas que falten desde diciembre 2025
    try:
        # Las ruedas guardadas con una A3500 provisoria se rehacen cuando el BCRA publica la oficial.
        provisorias = {r["fecha"] for r in historico if r.get("spotProvisorio")}
        oficiales = {f for f, _ in serie_bcra}
        rehacer = {f for f in provisorias if f in oficiales}
        if rehacer:
            historico = [r for r in historico if r["fecha"] not in rehacer]
        cargadas = {r["fecha"] for r in historico}
        desde = DESDE if not cargadas or min(cargadas) > "2025-12-05" else \
            (dt.date.fromisoformat(max(cargadas)) - dt.timedelta(days=10)).isoformat()
        ajustes = a3_ajustes(desde, hoy_iso)
        spot_de = dict(serie_bcra)
        fechas_bcra = [f for f, _ in serie_bcra]
        conocidos = {r["contrato"]: r["vencimiento"] for r in historico}
        agregadas, sin_spot = [], []
        for fecha in sorted(ajustes):
            if fecha in cargadas or fecha < "2025-12-01":
                continue
            spot = spot_de.get(fecha)
            provisorio = False
            if spot is None:
                # El BCRA a veces tarda más de un día en cargar la A3500 en su API. Mientras tanto se usa la
                # proyectada (Com. A 8359: VWAP de UST$T de USD 500.000 o más en el plazo de mayor volumen),
                # y la rueda se rehace sola cuando aparece la oficial.
                try:
                    spot = a3500_proyectada(fecha)
                except Exception as e:  # noqa: BLE001
                    log(f"A3 {fecha}: no se pudo proyectar la A3500 ({e}).")
                    spot = None
                if spot is None:
                    sin_spot.append(fecha)
                    continue
                provisorio = True
            previas = [f for f in fechas_bcra if f < fecha]
            spot_ant = spot_de[previas[-1]] if previas else None
            nuevas = []
            for c, f in ajustes[fecha].items():
                venc = vencimiento(c, conocidos)
                if venc < fecha:
                    continue
                nuevas.append({"fecha": fecha, "contrato": c, "vencimiento": venc, "precio": f["precio"],
                               "spot": round(spot, 4), "spotAnterior": round(spot_ant, 4) if spot_ant else None,
                               "interesAbierto": f["interesAbierto"], "volumen": f["volumen"],
                               **({"spotProvisorio": True} if provisorio else {})})
            nuevas.sort(key=lambda r: r["vencimiento"])
            if nuevas and abs(nuevas[0]["precio"] / spot - 1) > 0.25:
                log(f"A3 {fecha}: precio fuera de rango ({nuevas[0]}), se saltea.")
                continue
            historico.extend(nuevas)
            agregadas.append(fecha)
        historico.sort(key=lambda r: (r["fecha"], r["vencimiento"]))
        if hoy_iso in ajustes or hoy_iso in cargadas:
            estado["a3"] = "ok" if hoy_iso not in sin_spot else "sin_spot"
        else:
            estado["a3"] = "sin_datos"
            log("A3: todavía no publicó los precios de ajuste de hoy (o hoy no hubo rueda).")
        provisorias_hoy = sorted({r["fecha"] for r in historico if r.get("spotProvisorio")})
        if provisorias_hoy:
            log(f"A3: el BCRA todavía no publicó la A3500 de {', '.join(provisorias_hoy)}; se usa la proyectada hasta que salga.")
        if sin_spot:
            log(f"A3: sin A3500 del BCRA para {', '.join(sin_spot)}; se reintenta en la próxima corrida.")
        print(f"A3: {len(agregadas)} ruedas agregadas ({agregadas[:1]}…{agregadas[-1:]}).")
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
            guardar("ccl_diario", [{"fecha": f, "al30": p, "al30c": c, "al30d": d}
                                   for f, (p, c, d) in serie if f >= DESDE_SERIES])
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

    # Volumen del mercado de cambios (A3 Market Data)
    try:
        volumen = leer("volumen_a3", [])
        por_fecha = {r["fecha"]: r for r in volumen}
        # Desde 2025 para el gráfico de la A3500 (la primera vez completa todo lo que falte hacia atrás).
        if not por_fecha or min(por_fecha) > "2025-01-10":
            desde = "2025-01-01"
        else:
            desde = (dt.date.fromisoformat(max(por_fecha)) - dt.timedelta(days=10)).isoformat()
        nuevos = a3_volumen_forex(desde, hoy_iso)
        por_fecha.update(nuevos)
        guardar("volumen_a3", [por_fecha[f] for f in sorted(por_fecha)])
        estado["volumen"] = "ok"
        print(f"Volumen A3: {len(nuevos)} ruedas leídas, última {max(nuevos) if nuevos else '-'}")
    except Exception as e:
        estado["volumen"] = "error"
        log(f"Volumen A3: {e}")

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

    # Foto de cada rueda del mercado de cambios (para ver días pasados en la página)
    try:
        ruedas = [r["fecha"] for r in leer("volumen_a3", []) if (r.get("transferencia") or 0) > 0]
        n = fotos_ruedas(ruedas, serie_bcra, hoy)
        estado["fotos"] = "ok"
        print(f"Fotos de ruedas A3: {n} guardadas")
    except Exception as e:
        estado["fotos"] = "error"
        log(f"Fotos de ruedas A3: {e}")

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
