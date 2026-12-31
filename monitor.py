#!/usr/bin/env python3
"""Prototipo de monitorización de fuentes hiperlocales (TFG).

Sin dependencias externas: solo biblioteca estándar de Python.

Flujo (el definido por Jorge y su hermano):
  a) listado de fuentes  -> fuentes_prototipo.json
  b) histórico de lo ya extraído -> novedades.db (SQLite)
  1) establecer punto de partida con b)
  2) buscar novedades usando a)  (RSS si la fuente lo ofrece; si no, enlaces
     del listado de noticias)
  3) procesar: deduplicar frente al histórico y categorizar por palabras clave
  4) servir un listado de novedades -> panel.html + informe de ejecución

Uso:  python3 monitor.py
La primera ejecución crea la línea base histórica; las siguientes solo
marcan como nuevas las URLs que no constaban.
"""

import hashlib
import html
import json
import re
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

BASE = Path(__file__).resolve().parent
FUENTES = BASE / "fuentes_prototipo.json"
DB = BASE / "novedades.db"
HISTORICO = BASE / "novedades.json"
PANEL = BASE / "panel.html"
INDEX = BASE / "index.html"
INFORME = BASE / "informe-ultima-ejecucion.md"

UA = "Mozilla/5.0 (compatible; PrototipoTFG-Monitorizacion/0.1; uso academico)"
TIMEOUT = 20

EXCLUIR_TEXTO = {
    "inicio", "contacto", "aviso legal", "política de privacidad",
    "politica de privacidad", "cookies", "accesibilidad", "mapa web",
    "sede electrónica", "sede electronica", "leer más", "leer mas",
    "ver más", "ver mas", "siguiente", "anterior", "buscar",
}
EXCLUIR_RUTA = (
    "/login", "/wp-admin", "/wp-login", "aviso-legal", "privacidad",
    "cookies", "accesibilidad", "mapa-web", "/contacto", "/tag/",
    "/etiqueta/", "/author/", "/autor/",
)
EXT_EXCLUIDAS = (".jpg", ".jpeg", ".png", ".gif", ".svg", ".css", ".js",
                 ".ico", ".mp4", ".zip")

CATEGORIAS = [
    ("Sucesos", ["policía", "policia", "incendio", "accidente",
     "emergencia", "detenido", "detenida", "rescate", "alerta", "bomberos",
     "protección civil", "proteccion civil", "suceso", "herido", "herida",
     "borrasca", "peinpal", "cecopin", "corte de carretera", "cierra al tráfico",
     # catalán/valenciano
     "bombers", "incendi", "emergència", "detingut", "detinguda", "rescat",
     "ferit", "ferida", "protecció civil", "seguretat ciutadana",
     "seguridad ciudadana", "112", "temporal", "inundaci", "desallotj",
     "desalojo", "atropell", "colisión", "col·lisió", "vuelco", "caída de"]),
    ("Deportes", ["deporte", "fútbol", "futbol", "baloncesto", "balonmano",
     "voleibol", "lucha canaria", "partido", "liga", "campeonato", "gol",
     "victoria", "derrota", "atleta", "carrera", "crónica j", "triunfo"]),
    ("Ocio", ["cultura", "fiesta", "carnaval", "concierto", "teatro",
     "exposición", "exposicion", "festival", "agenda", "museo",
     "biblioteca", "romería", "romeria", "navidad", "reyes magos",
     "cine", "música", "musica", "espectáculo", "espectaculo"]),
    # Todo lo demás (ayuntamiento, cabildo, obras, empleo, servicios
    # públicos, universidad, transporte...) cae en Política por defecto.
]


def descargar(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        datos = r.read(2_000_000)
        tipo = r.headers.get_content_type()
        charset = r.headers.get_content_charset() or "utf-8"
    return datos.decode(charset, errors="replace"), tipo, r.geturl()


class ExtractorEnlaces(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.enlaces = []          # (href, texto)
        self.feeds = []            # URLs RSS descubiertas
        self._href = None
        self._texto = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and a.get("href"):
            self._href = a["href"]
            self._texto = [a.get("title", "")]
        elif tag == "link" and "rss" in (a.get("type") or "") and a.get("href"):
            self.feeds.append(a["href"])

    def handle_data(self, data):
        if self._href is not None:
            self._texto.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            texto = re.sub(r"\s+", " ", " ".join(self._texto)).strip()
            self.enlaces.append((self._href, texto))
            self._href = None
            self._texto = []


def dominio_base(netloc):
    partes = netloc.lower().split(".")
    return ".".join(partes[-2:]) if len(partes) >= 2 else netloc.lower()


def normalizar_url(url):
    p = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(p.query)
             if not k.startswith("utm_") and k not in ("fbclid", "gclid")]
    ruta = p.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit(
        (p.scheme.lower(), p.netloc.lower(), ruta,
         urllib.parse.urlencode(query), ""))


def parece_noticia(url, texto, url_fuente, patron=None):
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https"):
        return False
    if dominio_base(p.netloc) != dominio_base(
            urllib.parse.urlsplit(url_fuente).netloc):
        return False
    if normalizar_url(url) == normalizar_url(url_fuente):
        return False
    ruta = p.path.lower()
    if any(x in ruta for x in EXCLUIR_RUTA):
        return False
    if ruta.endswith(EXT_EXCLUIDAS):
        return False
    t = texto.strip()
    if len(t) < 22 or len(t) > 240 or len(t.split()) < 4:
        return False
    if t.lower() in EXCLUIR_TEXTO or t.lower().startswith(
            ("ir a ", "redirect", "ir a la página")):
        return False
    if any(x in ruta for x in ("/servicios/", "/area/", "/areas/")) and \
            "noticias" not in ruta:
        return False
    # Si la fuente define patrón de URL de noticia, ese patrón manda:
    # hay portales (JSP, Liferay) cuyos artículos no tienen slug.
    if patron and re.search(patron, url):
        return True
    # Una noticia suele tener slug largo (titular en la URL), fecha en la
    # ruta o un id numérico en una ruta de noticias. Los menús, no.
    slug = ruta.rstrip("/").rsplit("/", 1)[-1]
    if re.search(r"/20\d{2}/", ruta) and len(slug) >= 12:
        return True
    if "noticia" in ruta and (len(slug) >= 25 or
                              re.search(r"[?&]id=\d+", url)):
        return True
    if len(slug) >= 32 and len(t) >= 35:
        return True
    return False


def leer_rss(url_feed):
    texto, _, _ = descargar(url_feed)
    raiz = ET.fromstring(texto.encode("utf-8", errors="ignore"))
    items = []
    for item in raiz.iter("item"):
        titulo = (item.findtext("title") or "").strip()
        enlace = (item.findtext("link") or "").strip()
        fecha = (item.findtext("pubDate") or "").strip()
        if titulo and enlace:
            items.append((enlace, re.sub(r"\s+", " ", titulo), fecha))
    # Atom
    if not items:
        ns = {"a": "http://www.w3.org/2005/Atom"}
        for entry in raiz.findall(".//a:entry", ns):
            titulo = (entry.findtext("a:title", namespaces=ns) or "").strip()
            link = entry.find("a:link", ns)
            enlace = link.get("href", "") if link is not None else ""
            fecha = (entry.findtext("a:updated", namespaces=ns) or "").strip()
            if titulo and enlace:
                items.append((enlace, titulo, fecha))
    return items


def categorizar(titulo, categoria_fuente):
    t = titulo.lower()
    for categoria, palabras in CATEGORIAS:
        if any(p in t for p in palabras):
            return categoria
    return categoria_fuente


def procesar_fuente(fuente):
    """Devuelve (items, metodo, error). items: (url, titulo, fecha_pub)."""
    # 0) Feed ya conocido y fijado en la configuración: método estable
    if fuente.get("feed_url"):
        try:
            items = leer_rss(fuente["feed_url"])
            filtro = fuente.get("filtro_titulo")
            if filtro:
                items = [i for i in items if any(
                    f in (i[1] + " " + i[0]).lower() for f in filtro)]
            if items:
                return items[:40], f"RSS ({fuente['feed_url']})", ""
        except Exception as e:
            return [], "error", f"{type(e).__name__}: {e}"
    try:
        texto, _, url_final = descargar(fuente["url"])
    except Exception as e:  # red, HTTP, timeout...
        return [], "error", f"{type(e).__name__}: {e}"
    parser = ExtractorEnlaces()
    try:
        parser.feed(texto)
    except Exception:
        pass
    # 1) RSS descubierto en la propia página (salvo que el feed sea el
    # general del sitio y la fuente sea una sección, p. ej. Policía Local)
    if fuente.get("usar_rss", True):
        for feed in parser.feeds[:2]:
            try:
                items = leer_rss(urllib.parse.urljoin(url_final, feed))
                filtro = fuente.get("filtro_titulo")
                if filtro:
                    items = [i for i in items if any(
                        f in (i[1] + " " + i[0]).lower() for f in filtro)]
                if items:
                    return items[:40], f"RSS ({feed})", ""
            except Exception:
                continue
    # 2) Enlaces del listado de noticias
    vistos, items = set(), []
    patron = fuente.get("patron_url")
    for href, texto_enlace in parser.enlaces:
        url = urllib.parse.urljoin(url_final, href)
        if patron and not re.search(patron, url):
            continue
        if not parece_noticia(url, texto_enlace, fuente["url"], patron):
            continue
        clave = normalizar_url(url)
        if clave in vistos:
            continue
        vistos.add(clave)
        items.append((url, texto_enlace, ""))
    filtro = fuente.get("filtro_titulo")
    if filtro:
        items = [i for i in items if any(
            f in (i[1] + " " + i[0]).lower() for f in filtro)]
    return items[:40], "enlaces del listado", ""


def importar_historico(con):
    # Fusiona siempre el histórico JSON: es la copia que viaja en el
    # repositorio y puede traer novedades que la BD local no conoce.
    if HISTORICO.exists():
        for fila in json.loads(HISTORICO.read_text(encoding="utf-8")):
            con.execute("INSERT OR IGNORE INTO novedades VALUES (?,?,?,?,?,?,?,?,?)",
                        fila)
        con.commit()


def exportar_historico(con):
    filas = con.execute("SELECT * FROM novedades ORDER BY primera_vez_vista").fetchall()
    HISTORICO.write_text(json.dumps(filas, ensure_ascii=False), encoding="utf-8")


MESES = {"enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5,
         "junio": 6, "julio": 7, "agosto": 8, "septiembre": 9,
         "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
         "gener": 1, "febrer": 2, "març": 3, "abril": 4, "maig": 5,
         "juny": 6, "juliol": 7, "agost": 8, "setembre": 9,
         "octubre": 10, "novembre": 11, "desembre": 12}


def extraer_fecha_articulo(url):
    """Busca la fecha de publicación dentro de la página del artículo:
    metadatos (article:published_time, datePublished), <time datetime>
    o fecha escrita en español/valenciano. Devuelve ISO o ''."""
    try:
        texto, _, _ = descargar(url)
    except Exception:
        return ""
    for patron in (
            r'property=["\']article:published_time["\'][^>]*content=["\']([^"\']+)',
            r'content=["\']([^"\']+)["\'][^>]*property=["\']article:published_time',
            r'"datePublished"\s*:\s*"([^"]+)"',
            r'name=["\'](?:date|pubdate|DC\.date)["\'][^>]*content=["\']([^"\']+)',
            r'<time[^>]*datetime=["\']([^"\']+)'):
        m = re.search(patron, texto, re.I)
        if m:
            valor = m.group(1).strip()
            if re.match(r"\d{4}-\d{2}-\d{2}", valor):
                return valor[:10]
    limpio = re.sub(r"<[^>]+>", " ", texto)
    limpio = re.sub(r"\s+", " ", limpio)
    m = re.search(r"\b(\d{1,2})\s+de\s+(" + "|".join(MESES) +
                  r")\s+de\s+(20\d{2})\b", limpio, re.I)
    if m:
        return "%04d-%02d-%02d" % (int(m.group(3)),
                                   MESES[m.group(2).lower()],
                                   int(m.group(1)))
    m = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](20\d{2})\b", limpio)
    if m and 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(1)) <= 31:
        return "%04d-%02d-%02d" % (int(m.group(3)), int(m.group(2)),
                                   int(m.group(1)))
    # Fecha en la propia URL: /2026/12/31/ o /2026-12-31-
    m = re.search(r"/(20\d{2})/(\d{1,2})/(\d{1,2})/", url)
    if m:
        return "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)),
                                   int(m.group(3)))
    # WordPress: la API REST sabe la fecha por el slug del artículo
    partes = urllib.parse.urlsplit(url)
    slug = partes.path.rstrip("/").rsplit("/", 1)[-1]
    if len(slug) >= 15 and "-" in slug:
        api = (f"{partes.scheme}://{partes.netloc}/wp-json/wp/v2/posts"
               f"?slug={urllib.parse.quote(slug)}&_fields=date")
        try:
            datos, _, _ = descargar(api)
            m = re.search(r'"date"\s*:\s*"(\d{4}-\d{2}-\d{2})', datos)
            if m:
                return m.group(1)
        except Exception:
            pass
    return ""


def main():
    fuentes = json.loads(FUENTES.read_text(encoding="utf-8"))
    ahora = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    con = sqlite3.connect(DB)
    con.execute("""CREATE TABLE IF NOT EXISTS novedades(
        url TEXT PRIMARY KEY, titulo TEXT, fuente TEXT, localidad TEXT,
        isla TEXT, categoria TEXT, fecha_publicacion TEXT,
        primera_vez_vista TEXT, estado TEXT DEFAULT 'nuevo')""")
    con.execute("""CREATE TABLE IF NOT EXISTS ejecuciones(
        fecha TEXT, fuente TEXT, metodo TEXT, encontradas INTEGER,
        nuevas INTEGER, error TEXT)""")
    importar_historico(con)
    conocidas = {r[0] for r in con.execute("SELECT url FROM novedades")}
    primera_vez = not conocidas

    lineas = [f"# Informe de ejecución — {ahora}", "",
              ("Primera ejecución: se crea la línea base histórica."
               if primera_vez else
               "Ejecución de seguimiento: solo cuentan las URLs no vistas."),
              ""]
    total_nuevas = 0
    for fuente in fuentes:
        items, metodo, error = procesar_fuente(fuente)
        nuevas = 0
        for url, titulo, fecha_pub in items:
            clave = normalizar_url(url)
            if clave in conocidas:
                continue
            conocidas.add(clave)
            nuevas += 1
            if not fecha_pub:
                fecha_pub = extraer_fecha_articulo(url)
            if not fecha_pub and not primera_vez:
                # Fuente ya consultada antes: si la URL no constaba en
                # la revisión anterior, se publicó entre esa revisión y
                # esta. La fecha de descubrimiento la ubica sin inventar.
                fecha_pub = ahora[:10]
            con.execute(
                "INSERT OR IGNORE INTO novedades VALUES (?,?,?,?,?,?,?,?,?)",
                (clave, titulo, fuente["nombre"], fuente["localidad"],
                 fuente["isla"],
                 fuente["categoria"] if fuente.get("categoria_fija")
                 else categorizar(titulo, fuente["categoria"]),
                 fecha_pub, ahora, "nuevo"))
        total_nuevas += nuevas
        con.execute("INSERT INTO ejecuciones VALUES (?,?,?,?,?,?)",
                    (ahora, fuente["nombre"], metodo, len(items), nuevas,
                     error))
        estado = f"ERROR {error}" if error else metodo
        lineas.append(f"- **{fuente['nombre']}** ({fuente['localidad']}, "
                      f"{fuente['isla']}): {len(items)} encontradas, "
                      f"{nuevas} nuevas — {estado}")
        print(lineas[-1].replace("**", ""))
    con.commit()

    lineas += ["", f"**Total novedades nuevas en esta ejecución: "
                   f"{total_nuevas}**",
               f"Histórico total en base de datos: {len(conocidas)} URLs."]
    INFORME.write_text("\n".join(lineas) + "\n", encoding="utf-8")
    generar_panel(con, ahora)
    exportar_historico(con)
    con.close()
    print(f"\nTotal nuevas: {total_nuevas} | Histórico: {len(conocidas)}")
    print(f"Panel: {PANEL}\nInforme: {INFORME}")
    return 0


def formatear_fecha(valor):
    """Fecha en formato día-mes-año (30-12-2026)."""
    if not valor:
        return ""
    texto = str(valor).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d", "%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z"):
        try:
            return datetime.strptime(texto, fmt).strftime("%d-%m-%Y")
        except ValueError:
            continue
    try:
        return parsedate_to_datetime(texto).strftime("%d-%m-%Y")
    except (TypeError, ValueError):
        return texto[:10]


def generar_panel(con, ahora):
    filas = con.execute(
        "SELECT localidad, isla, categoria, titulo, url, fuente, "
        "primera_vez_vista, estado, fecha_publicacion FROM novedades"
        ).fetchall()
    def momento(valor):
        if not valor:
            return None
        texto = str(valor).strip()
        for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S",
                    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d",
                    "%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z"):
            try:
                d = datetime.strptime(texto, fmt)
                return d.replace(tzinfo=None)
            except ValueError:
                continue
        try:
            return parsedate_to_datetime(texto).replace(tzinfo=None)
        except (TypeError, ValueError):
            return None
    def novedad(fila):
        return momento(fila[8]) or momento(fila[6]) or datetime.min
    filas.sort(key=novedad, reverse=True)
    def territorio(isla):
        return isla if isla in ("Castellón", "Madrid") else "Canarias"
    localidades = sorted({f[0] for f in filas})
    fijas = {
        "Canarias": ["La Laguna", "Arona", "Telde", "Puerto del Rosario",
                     "Arrecife", "La Palma", "El Hierro", "La Gomera"],
        "Castellón": ["Castellón", "Benicàssim", "Burriana", "Vila-real",
                      "Oropesa del Mar", "Vinaròs", "Peñíscola"],
        "Madrid": ["Torrejón de Ardoz", "El Escorial", "Pinto", "Valdemoro",
                   "Aranjuez", "Galapagar", "Carabanchel",
                   "Boadilla del Monte"],
    }
    localidades_por_territorio = {
        t: sorted(set(fijas[t])
                  | {f[0] for f in filas if territorio(f[1]) == t})
        for t in ("Canarias", "Castellón", "Madrid")}
    islas = sorted({f[1] for f in filas})
    categorias = sorted({f[2] for f in filas})
    colores = {
        "Política": "#3b82f6", "Sucesos": "#e11d48",
        "Deportes": "#16a34a", "Ocio": "#9333ea",
    }
    def opciones(valores):
        return "".join(f'<option value="{html.escape(v)}">{html.escape(v)}</option>'
                       for v in valores)
    tarjetas = []
    for localidad, isla, categoria, titulo, url, fuente, vista, estado, pub in filas:
        color = colores.get(categoria, "#475569")
        # El filtro «Desde» manda sobre la fecha de publicación: en «Hoy»
        # solo entra lo publicado hoy. Sin fecha de publicación, la
        # tarjeta solo se ve con «Todo».
        momento_pub = momento(pub)
        fecha_filtro = momento_pub.strftime("%Y-%m-%d") if momento_pub else ""
        fecha = formatear_fecha(pub) if momento_pub else formatear_fecha(vista)
        etiqueta_fecha = "Publicada" if momento_pub else "Vista por primera vez"
        tarjetas.append(
            f'<article class="tarjeta" data-fecha="{fecha_filtro}" '
            f'data-localidad="{html.escape(localidad)}" '
            f'data-isla="{html.escape(isla)}" '
            f'data-territorio="{html.escape(territorio(isla))}" '
            f'data-categoria="{html.escape(categoria)}" '
            f'data-url="{html.escape(url)}" '
            f'data-buscar="{html.escape((localidad+" "+isla+" "+categoria+" "+titulo+" "+fuente).lower())}">'
            f'<div class="fila"><span class="chip" style="background:{color}">'
            f'{html.escape(categoria)}</span>'
            f'<span class="lugar">{html.escape(localidad)} · {html.escape(isla)}</span></div>'
            f'<h2><a href="{html.escape(url)}" target="_blank" rel="noopener">'
            f'{html.escape(titulo)}</a></h2>'
            f'<p class="fuente">{html.escape(fuente)}</p>'
            f'<p class="fecha">{etiqueta_fecha}: {html.escape(fecha)}</p>'
            f'<button type="button" class="estado-btn">Marcar visto</button>'
            f'</article>')
    PANEL.write_text(f"""<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PrimizIA — monitor de fuentes hiperlocales</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Source+Serif+4:opsz,wght@8..60,700;8..60,900&family=Archivo:wght@400;600;800&display=swap" rel="stylesheet">
<style>
:root{{--fondo:#0b1e3a;--tarjeta:#12294d;--texto:#f5f7fa;--suave:#a9bedd;
--borde:#1d3a66;--acento:#ffd60a}}
*{{box-sizing:border-box}}
body{{font-family:Archivo,system-ui,sans-serif;background:var(--fondo);
color:var(--texto);margin:0;line-height:1.45}}
header{{background:#081630;color:#f5f7fa;border-bottom:3px solid #ffd60a;
padding:1.6rem 1rem 1.2rem}}
header .interior,main{{max-width:1020px;margin:0 auto}}
header h1{{margin:0 0 .3rem;font-family:'Source Serif 4',serif;font-weight:900;font-size:2.4rem;line-height:1;display:flex;align-items:center;gap:.6rem}}
header h1 .ia{{color:#ffd60a}}
header p{{margin:0;opacity:.92}}
.filtros{{position:sticky;top:0;z-index:5;background:var(--fondo);
padding:.8rem 1rem;border-bottom:1px solid var(--borde)}}
.filtros .interior{{max-width:1020px;margin:0 auto;display:grid;
grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:.6rem}}
label{{font-size:.78rem;font-weight:600;text-transform:uppercase;
letter-spacing:.04em;color:var(--suave);display:block;margin-bottom:.25rem}}
select,input{{width:100%;padding:.6rem;border:1px solid var(--borde);
border-radius:9px;background:var(--tarjeta);color:var(--texto);font-size:.98rem}}
main{{padding:1rem}}
#contador{{color:var(--suave);margin:.2rem 0 1rem}}
.rejilla{{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));
gap:.9rem}}
.tarjeta{{background:var(--tarjeta);border:1px solid var(--borde);
border-radius:14px;padding:1rem;box-shadow:0 2px 8px rgba(0,0,0,.35)}}
.fila{{display:flex;justify-content:space-between;align-items:center;gap:.6rem;
flex-wrap:wrap}}
.chip{{color:#fff;font-size:.72rem;font-weight:700;padding:.22rem .55rem;
border-radius:999px;text-transform:uppercase;letter-spacing:.03em}}
.lugar{{font-size:.85rem;font-weight:600;color:var(--acento)}}
h2{{font-family:'Source Serif 4',serif;font-weight:700;font-size:1.12rem;line-height:1.35;margin:.65rem 0 .45rem}}
h2 a{{color:var(--texto);text-decoration:none}} h2 a:hover{{color:var(--acento);
text-decoration:underline}}
.fuente{{margin:0;font-size:.9rem;color:var(--suave)}}
.fecha{{margin:.35rem 0 0;font-size:.8rem;color:var(--suave)}}
#vacio{{display:none;text-align:center;color:var(--suave);padding:2.5rem 1rem}}
.tarjeta.vista{{opacity:.55}}
.estado-btn{{margin-top:.7rem;padding:.45rem .8rem;border:1px solid var(--borde);
border-radius:999px;background:var(--tarjeta);color:var(--acento);
font-size:.85rem;font-weight:600;cursor:pointer}}
.estado-btn:hover{{border-color:var(--acento)}}
#marcar-visibles{{width:100%;padding:.6rem;border:1px solid var(--borde);
border-radius:9px;background:var(--tarjeta);color:#2dd4bf;
font-size:.98rem;font-weight:600;cursor:pointer}}
</style></head><body>
<header><div class="interior">
<h1><svg width="34" height="34" viewBox="0 0 40 40" aria-hidden="true"><path d="M22 3L8 23h9l-3 14 16-21h-10z" fill="#ffd60a"/></svg><span>Primiz<span class="ia">IA</span></span></h1>
<p>{len(filas)} novedades</p>
<p>Actualizado {formatear_fecha(ahora)}</p>
</div></header>
<section class="filtros"><div class="interior">
<div><label for="f-territorio">Territorio</label>
<select id="f-territorio"><option value="">Todos</option>
<option value="Canarias">Canarias</option>
<option value="Castellón">Castellón</option>
<option value="Madrid">Madrid</option></select></div>
<div><label for="f-localidad">Localidad</label>
<select id="f-localidad"><option value="">Todas</option>{opciones(localidades)}</select></div>
<div><label for="f-categoria">Género</label>
<select id="f-categoria"><option value="">Todos</option>{opciones(categorias)}</select></div>
<div><label for="f-fecha">Desde</label>
<select id="f-fecha"></select></div>
<div><label for="f-estado">Estado</label>
<select id="f-estado"><option value="">Todos</option>
<option value="no-visto">No vistos</option>
<option value="visto">Vistos</option></select></div>
<div><label>&nbsp;</label>
<button type="button" id="marcar-visibles">Marcar visibles como vistos</button></div>
</div></section>
<main>
<p id="contador"></p>
<div class="rejilla">{''.join(tarjetas)}</div>
<p id="vacio">No hay novedades con esos filtros.</p>
</main>
<script>
// Estado visto/no visto: se guarda en este navegador (localStorage),
// por URL de cada novedad. No viaja al repositorio ni se comparte.
const CLAVE_VISTOS='monitor-hiperlocal-vistos-v1';
let vistos;
try{{ vistos=new Set(JSON.parse(localStorage.getItem(CLAVE_VISTOS)||'[]')); }}
catch(e){{ vistos=new Set(); }}
const fFecha=document.getElementById('f-fecha');
(function(){{
  const hoy=new Date(); hoy.setHours(0,0,0,0);
  const iso=d=>d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')
    +'-'+String(d.getDate()).padStart(2,'0');
  for(let i=0;i<=7;i++){{
    const d=new Date(hoy); d.setDate(hoy.getDate()-i);
    const o=document.createElement('option');
    o.value=iso(d);
    o.textContent=(i===0?'Hoy':i===1?'Ayer':'Hace '+i+' días');
    fFecha.appendChild(o);
  }}
  const todo=document.createElement('option');
  todo.value=''; todo.textContent='Todo';
  fFecha.appendChild(todo);
  fFecha.value=fFecha.options[0].value;  // por defecto, hoy
}})();
const ter=document.getElementById('f-territorio'),
loc=document.getElementById('f-localidad'),
cat=document.getElementById('f-categoria'),
estado=document.getElementById('f-estado'),
contador=document.getElementById('contador'),
vacio=document.getElementById('vacio'),
tarjetas=[...document.querySelectorAll('.tarjeta')];
function guardarVistos(){{
  try{{ localStorage.setItem(CLAVE_VISTOS,JSON.stringify([...vistos])); }}catch(e){{}}
}}
function pintar(t){{
  const visto=vistos.has(t.dataset.url);
  t.classList.toggle('vista',visto);
  t.querySelector('.estado-btn').textContent=
    visto?'Visto · marcar no visto':'Marcar visto';
}}
function filtrar(){{
  let visibles=0;
  tarjetas.forEach(t=>{{
    const visto=vistos.has(t.dataset.url);
    const ok=(!fFecha.value||(t.dataset.fecha&&t.dataset.fecha>=fFecha.value))
      &&(!ter.value||t.dataset.territorio===ter.value)
      &&(!loc.value||t.dataset.localidad===loc.value)
      &&(!cat.value||t.dataset.categoria===cat.value)
      &&(!estado.value||(estado.value==='visto')===visto);
    t.style.display=ok?'':'none'; if(ok)visibles++;
  }});
  const noVistos=tarjetas.filter(t=>!vistos.has(t.dataset.url)).length;
  const visiblesTarjetas=tarjetas.filter(t=>t.style.display!=='none');
  document.getElementById('marcar-visibles').textContent=
    visiblesTarjetas.length
    &&visiblesTarjetas.every(t=>vistos.has(t.dataset.url))
    ?'Marcar visibles como no vistos':'Marcar visibles como vistos';
  contador.textContent=visibles+' de '+tarjetas.length+' novedades · '
    +noVistos+' sin ver';
  vacio.style.display=visibles?'none':'block';
}}
const LOCALIDADES={json.dumps(localidades_por_territorio, ensure_ascii=False)};
function rehacerLocalidades(){{
  const elegida=loc.value;
  const lista=ter.value?LOCALIDADES[ter.value]
    :[...new Set(Object.values(LOCALIDADES).flat())].sort();
  loc.innerHTML='<option value="">Todas</option>'
    +lista.map(l=>'<option value="'+l+'">'+l+'</option>').join('');
  loc.value=lista.includes(elegida)?elegida:'';
}}
ter.addEventListener('change',()=>{{ rehacerLocalidades(); filtrar(); }});
tarjetas.forEach(t=>{{
  pintar(t);
  t.querySelector('.estado-btn').addEventListener('click',()=>{{
    if(vistos.has(t.dataset.url)) vistos.delete(t.dataset.url);
    else vistos.add(t.dataset.url);
    guardarVistos(); pintar(t); filtrar();
  }});
  t.querySelector('h2 a').addEventListener('click',()=>{{
    vistos.add(t.dataset.url); guardarVistos(); pintar(t); filtrar();
  }});
}});
document.getElementById('marcar-visibles').addEventListener('click',()=>{{
  const visiblesTarjetas=tarjetas.filter(t=>t.style.display!=='none');
  const todasVistas=visiblesTarjetas.length
    &&visiblesTarjetas.every(t=>vistos.has(t.dataset.url));
  visiblesTarjetas.forEach(t=>{{
    if(todasVistas) vistos.delete(t.dataset.url);
    else vistos.add(t.dataset.url);
    pintar(t);
  }});
  guardarVistos(); filtrar();
}});
[loc,cat,estado,fFecha].forEach(e=>e.addEventListener('change',filtrar));
filtrar();
</script></body></html>
""", encoding="utf-8")
    INDEX.write_text(PANEL.read_text(encoding="utf-8"), encoding="utf-8")


if __name__ == "__main__":
    if "--solo-panel" in sys.argv:
        _con = sqlite3.connect(DB)
        generar_panel(_con, datetime.now(timezone.utc).astimezone()
                      .isoformat(timespec="seconds"))
        print(f"Panel regenerado: {PANEL}")
    else:
        sys.exit(main())
