"""Compras / ventas de divisas del BCRA y reservas internacionales, desde la API pública del BCRA.

Escribe data/bcra.json con dos series diarias (millones de US$):
  compras:  variación de reservas por compra de divisas (positivo = el BCRA compró, negativo = vendió)
  reservas: reservas internacionales brutas (cifras provisorias)
El BCRA publica estas series con dos o tres días hábiles de demora respecto del dato que difunde en sus redes.
Para los días que todavía no están en la serie oficial se agrega un dato "preliminar", tomado de los titulares
de los diarios (Google Noticias) que replican lo que el BCRA informa al cierre: solo se usa si dos medios
coinciden en el número (o uno de los medios principales y ningún otro lo contradice). Cuando la serie oficial
llega a esa fecha, el dato oficial reemplaza al preliminar.
Como muchos títulos no traen la cifra del día, también se lee el texto completo de las notas de Economía de
Infobae (su RSS trae el cuerpo de la nota): de ahí salen la compra del día, el acumulado del mes (que permite
completar un día que falte) y el riesgo país de cierre, que ArgentinaDatos publica con uno o dos días de demora.
"""
import json, os, re, sys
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


# ---------- dato preliminar a partir de los titulares de los diarios ----------
RSS = "https://news.google.com/rss/search"
BUSQUEDAS = ["BCRA compró millones reservas when:7d", "Banco Central compró dólares reservas when:7d",
             "BCRA reservas brutas millones when:7d", "BCRA vendió millones when:7d", "Banco Central no compró dólares when:7d"]
PRINCIPALES = ["infobae", "la nación", "la nacion", "ámbito", "ambito", "clarín", "clarin", "tn", "el cronista", "iprofesional",
               "perfil", "bae negocios", "cadena 3", "noticias argentinas", "la voz", "c5n", "dolarhoy", "página 12", "pagina 12"]
EXTRANJERO = re.compile(r"australia|bolivia|venezuela|\bbcv\b|per[úu]\b|paraguay|uruguay|chile|brasil|m[ée]xico|colombia|fed\b|europeo", re.I)
MONEDA = r"(?:US\$|USD|U\$S|u\$s|u\$d|U\$D)\s?"
RE_COMPRA = re.compile(r"(?:BCRA|Banco Central|Central)\b[^.]*?\b(compr[óo]|adquiri[óo]|vendi[óo])\s+(?:otros\s+)?" + MONEDA +
                       r"([\d.,]+)\s*millones(?!\s+(?:en|durante)\s+(?:dos|tres|cuatro|cinco|la semana|el mes|el año|todo el año|lo que va|el acumulado|\d{4}|\w+\s+ruedas|\w+\s+jornadas))", re.I)
RE_CERO = re.compile(r"(?:BCRA|Banco Central|Central)\b[^.]*?\b(no compr[óo] (?:d[óo]lares|divisas|reservas)|sin compras? de (?:d[óo]lares|divisas))", re.I)
RE_RESERVAS = re.compile(r"reservas\b[^.]*?\b(?:llegaron a|subieron a|bajaron a|cayeron a|tocaron|alcanzaron|cerraron en|finalizaron en|treparon a|"
                         r"se ubicaron en|quedaron en|terminaron en)\s+(?:los\s+|un total de\s+)?" + MONEDA + r"(\d{2}\.\d{3})\s*millones", re.I)


MAX_COMPRA_DIA = 1500      # millones de US$: más que eso en un día no es una compra diaria sino un acumulado mal leído
plausible = lambda v: abs(v) <= MAX_COMPRA_DIA


def _num(t):
    t = t.strip(".,")
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", t):
        t = t.replace(".", "")
    return float(t)


def _dia_de(pub):
    """Fecha de la rueda a la que se refiere una nota, según la hora de publicación en Argentina."""
    from email.utils import parsedate_to_datetime
    from datetime import timezone
    ar = parsedate_to_datetime(pub).astimezone(timezone(timedelta(hours=-3)))
    if ar.hour >= 16:
        d = ar.date()
    elif ar.hour < 9:                      # nota de la madrugada: habla de la rueda anterior
        d = ar.date() - timedelta(days=1)
    else:
        return None                        # a media mañana suelen repasar días anteriores: se descarta
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.isoformat()


def _titulares():
    """Devuelve [(pubDate, medio, titulo)]. Con BCRA_RSS_DIR se leen archivos locales (para pruebas)."""
    textos = []
    carpeta = os.environ.get("BCRA_RSS_DIR")
    if carpeta:
        textos = [open(os.path.join(carpeta, f), encoding="utf-8").read() for f in sorted(os.listdir(carpeta)) if f.endswith(".xml")]
    else:
        for q in BUSQUEDAS:
            try:
                r = requests.get(RSS, params={"q": q, "hl": "es-419", "gl": "AR", "ceid": "AR:es-419"}, timeout=30,
                                 headers={"User-Agent": "Mozilla/5.0"})
                if r.ok:
                    textos.append(r.text)
            except Exception as e:
                print("BCRA prensa: no se pudo leer", q, e)
    import html
    vistos, out = set(), []
    for t in textos:
        for it in t.split("<item>")[1:]:
            g = lambda tag: (re.search(r"<%s[^>]*>([\s\S]*?)</%s>" % (tag, tag), it) or [None, ""])[1]
            tit, pub, src = html.unescape(g("title")), g("pubDate"), html.unescape(g("source"))
            if not tit or not pub or tit in vistos:
                continue
            vistos.add(tit)
            if src and tit.endswith(" - " + src):
                tit = tit[: -len(src) - 3]
            out.append((pub, src.strip(), tit))
    return out


def _elegir(votos):
    """votos: {valor: set(medios)} -> valor aceptado o None."""
    if not votos:
        return None
    orden = sorted(votos.items(), key=lambda kv: -len(kv[1]))
    val, medios = orden[0]
    otros = sum(len(m) for v, m in orden[1:])
    if len(medios) >= 2 and len(medios) > otros:
        return val, sorted(medios)
    if len(medios) == 1 and not otros and any(p == next(iter(medios)).lower() or next(iter(medios)).lower().startswith(p + " ")
                                              for p in PRINCIPALES):
        return val, sorted(medios)
    return None


# ---------- texto completo de las notas (RSS de Infobae Economía) ----------
NOTAS_RSS = ["https://www.infobae.com/arc/outboundfeeds/rss/category/economia/"]
RE_COMPRA_TXT = re.compile(r"(?:BCRA|Banco Central|autoridad monetaria|entidad)\b[^.]{0,90}?\b(compr[óo]|adquiri[óo]|absorbi[óo]|vendi[óo])\s+(?:otros\s+)?" + MONEDA +
                           r"([\d.,]+)\s*millones(?!\s+(?:en|durante)\s+(?:dos|tres|cuatro|cinco|la semana|el mes|el año|todo el año|lo que va|el acumulado|\d{4}|\w+\s+ruedas|\w+\s+jornadas))", re.I)
RE_ACUM_MES = re.compile(r"en lo que va del? (?:mes|diciembre|enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre)[^.]{0,40}?acumula\s+"
                         r"(?:compras\s+(?:netas\s+)?(?:por|de)\s+)?(?:" + MONEDA + r")?([\d.,]+)\s*millones", re.I)
# "el riesgo país de JP Morgan descontó 19 unidades, a 785 puntos básicos" / "cedió a 805 puntos" / "cerró en 812 puntos"
RE_RIESGO = re.compile(r"riesgo pa[ií]s\b[^.]{0,90}?\b(?:a|en|hasta)\s+(?:los\s+|las\s+)?(\d{3,4})\s+(?:puntos|unidades)", re.I)
# "las reservas ... cerraron la rueda en 52.128 millones" / "aumentaron en USD 248 millones, a USD 51.822 millones"
RE_RESERVAS_TXT = re.compile(r"reservas\b[^.]{0,90}?\b(?:a|en|hasta)\s+(?:los\s+)?(?:" + MONEDA + r")?(\d{2}\.\d{3})\s*millones", re.I)


def _notas():
    """[(pubDate, medio, texto)] con el cuerpo de cada nota. Con BCRA_NOTAS_DIR se leen archivos locales (pruebas)."""
    import html
    textos = []
    carpeta = os.environ.get("BCRA_NOTAS_DIR")
    if carpeta:
        textos = [open(os.path.join(carpeta, f), encoding="utf-8").read() for f in sorted(os.listdir(carpeta)) if f.endswith(".xml")]
    else:
        for url in NOTAS_RSS:
            try:
                r = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
                if r.ok:
                    textos.append(r.text)
            except Exception as e:
                print("BCRA notas: no se pudo leer", url, e)
    out = []
    for t in textos:
        for it in t.split("<item>")[1:]:
            pub = (re.search(r"<pubDate>([\s\S]*?)</pubDate>", it) or [None, ""])[1]
            cuerpo = re.sub(r"<!\[CDATA\[|\]\]>", " ", it)
            cuerpo = html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(cuerpo)))
            cuerpo = re.sub(r"\s+", " ", cuerpo)
            if pub:
                out.append((pub, "Infobae", cuerpo))
    return out


def _riesgo_oficial():
    try:
        j = requests.get("https://api.argentinadatos.com/v1/finanzas/indices/riesgo-pais/ultimo", timeout=30).json()
        return (j.get("fecha") or "")[:10]
    except Exception as e:
        print("Riesgo país: no se pudo leer ArgentinaDatos", e)
        return ""


def prensa(doc, viejo):
    ult_c = doc["compras"][-1][0] if doc["compras"] else ""
    ult_r = doc["reservas"][-1][0] if doc["reservas"] else ""
    hoy = date.today().isoformat()
    votos_c, votos_r = {}, {}
    for pub, src, tit in _titulares():
        if EXTRANJERO.search(tit) or not src:
            continue
        dia = _dia_de(pub)
        if not dia or dia > hoy:
            continue
        m = RE_COMPRA.search(tit)
        if m:
            v = _num(m.group(2)) * (-1 if m.group(1).lower().startswith("vend") else 1)
            if plausible(v):
                votos_c.setdefault(dia, {}).setdefault(v, set()).add(src)
        elif RE_CERO.search(tit) and "últimas" not in tit.lower():
            votos_c.setdefault(dia, {}).setdefault(0.0, set()).add(src)
        m = RE_RESERVAS.search(tit)
        if m:
            votos_r.setdefault(dia, {}).setdefault(_num(m.group(1)), set()).add(src)
    # texto completo de las notas: compra del día, acumulado del mes y riesgo país de cierre
    # Cada nota aporta a lo sumo un valor por dato (el primero que nombra); por día gana el valor que más notas repiten.
    # Las notas del fin de semana se descartan: suelen repasar la semana o fechas viejas.
    from collections import Counter
    from email.utils import parsedate_to_datetime
    from datetime import timezone
    votos_rp, acum, cuenta = {}, {}, {}
    for pub, src, txt in _notas():
        dia = _dia_de(pub)
        if not dia or dia > hoy or parsedate_to_datetime(pub).astimezone(timezone(timedelta(hours=-3))).weekday() >= 5:
            continue
        hallado = {}
        for frase in re.split(r"(?<=[.!?])\s+", txt):
            if EXTRANJERO.search(frase) or re.search(r"\b(ayer|la semana pasada|el viernes pasado|en la rueda anterior|jornada previa)\b", frase, re.I):
                continue
            m = RE_COMPRA_TXT.search(frase)
            if m and "c" not in hallado:
                v = _num(m.group(2)) * (-1 if m.group(1).lower().startswith("vend") else 1)
                if plausible(v):
                    hallado["c"] = v
            m = RE_ACUM_MES.search(frase)
            if m and "a" not in hallado and re.search(r"BCRA|Banco Central|autoridad monetaria", txt):
                hallado["a"] = _num(m.group(1))
            m = RE_RESERVAS_TXT.search(frase)
            if m and "r" not in hallado:
                hallado["r"] = _num(m.group(1))
            m = RE_RIESGO.search(frase)
            if m and "p" not in hallado:
                hallado["p"] = float(m.group(1))
        for k, v in hallado.items():
            cuenta.setdefault((k, dia), Counter())[v] += 1
    for (k, dia), c in cuenta.items():
        top = c.most_common(2)
        if len(top) > 1 and top[0][1] == top[1][1]:
            continue                                   # empate entre notas: no se usa
        v = top[0][0]
        if k == "c":
            votos_c.setdefault(dia, {}).setdefault(v, set()).add("Infobae")
        elif k == "r":
            votos_r.setdefault(dia, {}).setdefault(v, set()).add("Infobae")
        elif k == "p":
            votos_rp.setdefault(dia, {}).setdefault(v, set()).add("Infobae")
        else:
            acum.setdefault(dia, set()).add(v)
    prev = (viejo or {}).get("preliminar") or {}
    pre = {}
    for nombre, votos, ult in (("compras", votos_c, ult_c), ("reservas", votos_r, ult_r)):
        filas = {f: [v, m] for f, v, m in prev.get(nombre, []) if f > ult and (nombre != "compras" or plausible(v))}    # se conservan los ya detectados
        for dia, vv in votos.items():
            if dia <= ult:
                continue
            e = _elegir(vv)
            if e:
                filas[dia] = [e[0], e[1]]
        pre[nombre] = [[f, v, m] for f, (v, m) in sorted(filas.items())]
        print(f"BCRA prensa {nombre}: {pre[nombre]}")
    # un día sin dato se completa con el acumulado del mes que informan las notas (si es el único que falta)
    oficial = dict(map(tuple, doc["compras"]))
    for dia, valores in sorted(acum.items()):
        if len(valores) != 1:
            continue
        total, mes = next(iter(valores)), dia[:7]
        conocidos = {f: v for f, v in oficial.items() if f.startswith(mes)}
        conocidos.update({f: v for f, v, _ in pre["compras"] if f.startswith(mes)})
        habiles = [d for d in (date(int(mes[:4]), int(mes[5:]), k) for k in range(1, 32) if _valida(int(mes[:4]), int(mes[5:]), k))
                   if d.weekday() < 5 and d.isoformat() <= dia]
        faltan = [d.isoformat() for d in habiles if d.isoformat() not in conocidos and d.isoformat() > ult_c]
        if len(faltan) == 1:
            v = round(total - sum(conocidos.values()), 2)
            if -2000 < v < 2000:
                pre["compras"] = sorted(pre["compras"] + [[faltan[0], v, ["Infobae (acumulado del mes)"]]])
                print(f"BCRA: {faltan[0]} completado con el acumulado del mes: {v}")
    # riesgo país de cierre, para los días que ArgentinaDatos todavía no publicó
    ult_rp = _riesgo_oficial()
    filas = {f: [v, m] for f, v, m in prev.get("riesgo", []) if f > ult_rp}
    for dia, vv in votos_rp.items():
        if dia <= ult_rp:
            continue
        e = _elegir(vv)
        if e:
            filas[dia] = [e[0], e[1]]
    pre["riesgo"] = [[f, v, m] for f, (v, m) in sorted(filas.items())]
    print(f"Riesgo país preliminar: {pre['riesgo']}")
    return pre


def _valida(y, m, d):
    try:
        date(y, m, d)
        return True
    except ValueError:
        return False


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
    try:
        doc["preliminar"] = prensa(doc, viejo)
    except Exception as e:                      # si falla la lectura de los diarios queda solo el dato oficial
        print("BCRA prensa: error", e)
        doc["preliminar"] = (viejo or {}).get("preliminar") or {}
    if viejo and all(viejo.get(k) == doc.get(k) for k in ("reservas", "compras", "preliminar")):
        print("BCRA: sin cambios")
        return
    from datetime import datetime, timezone
    doc["actualizado"] = datetime.now(timezone(timedelta(hours=-3))).isoformat(timespec="minutes")
    os.makedirs(DATA, exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    main()
