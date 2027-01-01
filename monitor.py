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
import http.cookiejar
import os
import html
import json
import re
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta, date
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
# Pasada horaria (2027-01-01): en serie tardaba ~40 min y una fuente
# colgada tumbaba la pasada entera. Fuentes en paralelo con hilos
# moderados y plazo duro por fuente; la inserción y el informe siguen
# en el orden de la configuración (determinista).
HILOS = 14
LIMITE_FUENTE = 90  # segundos por fuente, como máximo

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

# Clasificador por lexicones (ES/CA). Se normalizan acentos y se usan
# límites de palabra: «velas» (soplar las velas), «velará» o «Marea» no
# deben caer en Deportes. Prioridad: Sucesos fuerte > Deportes >
# Sucesos genérico > Ocio > categoría de la fuente. Así, un incendio en
# un polideportivo es Sucesos y unas jornadas multideportivas de Navidad
# son Deportes, no Ocio.
LEXICON_SUCESOS_FUERTE = [
    r"incendio", r"incendi", r"accidente", r"accident", r"detenido",
    r"detenida", r"detingut", r"detinguda", r"rescate", r"rescat",
    r"bomberos", r"bombers", r"herido", r"herida", r"ferit", r"ferida",
    r"fallecid\w*", r"atropell\w*", r"colision", r"colisio",
    r"vuelco", r"desalojo", r"desallotj\w*", r"evacuad\w*",
    r"inundaci\w*", r"borrasca", r"emergencia", r"emergencies",
    r"alerta", r"prealerta", r"112", r"policia", r"guardia civil",
    r"proteccion civil", r"proteccio civil", r"suceso", r"succes",
    r"robo", r"robatori", r"hurto", r"furt", r"estafa", r"agresion",
    r"agressio", r"violencia", r"violencia de genero", r"desaparecid\w*",
    r"derrumbe", r"esfondrament", r"explosion", r"explosio",
    r"encallad\w*", r"naufragio", r"peinpal", r"cecopin", r"delito",
    r"delitos", r"delicte", r"delictes", r"robos", r"incendios",
    r"incendis", r"accidentes", r"accidents",
    r"seguridad ciudadana", r"seguretat ciutadana", r"vandalic\w*",
    r"dispositivo preventivo", r"acte vandalic",
]
LEXICON_DEPORTES = [
    r"deporte", r"deportes", r"deportiv\w*", r"esport", r"esports",
    r"esportiv\w*", r"multideport\w*", r"multiesport\w*",
    r"san silvestre", r"sant silvestre", r"corredor\w*", r"ciclismo",
    r"ciclisme", r"ciclista", r"triatlon", r"triatlo", r"duatlon",
    r"regata", r"padel", r"cross", r"campo a traves", r"camp a traves",
    r"cursa", r"carrera", r"basquet", r"baloncesto", r"futbol",
    r"balonmano", r"handbol", r"voleibol", r"volei", r"lucha canaria",
    r"bola canaria", r"natacion", r"natacio", r"travesia a nado",
    r"tenis", r"judo", r"karate", r"taekwondo", r"boxeo", r"boxa",
    r"piraguismo", r"surf", r"vela ligera", r"remo", r"gimnasia",
    r"gimnastica", r"patinaje", r"escalada", r"trail", r"maraton",
    r"marato", r"atletismo", r"atletisme", r"atleta", r"torneo",
    r"torneig", r"trofeo", r"trofeu", r"campeonato", r"campionat",
    r"competicion", r"competicio", r"liga", r"lliga", r"partido",
    r"partit", r"gol", r"golf", r"victoria", r"derrota", r"triunfo",
    r"polideportivo", r"poliesportiu", r"escuelas deportivas",
    r"escoles esportives", r"jornada deportiva", r"jornadas deportivas",
    r"cronica j\w*", r"mountain bike", r"btt", r"petanca",
    r"swimvestre", r"pista de hielo", r"partidos", r"carreras",
    r"curses", r"torneos", r"campeonatos", r"ligas", r"lligues",
    r"campeon del mundo", r"campio del mon", r"moto2", r"motogp",
    r"dakar", r"motociclismo",
]
LEXICON_SUCESOS_GENERICO = [
    r"seguridad", r"seguretat", r"criminalidad", r"criminalitat",
    r"afecciones", r"afeccions", r"trafico", r"transit",
    r"corte de trafico", r"cortes de trafico", r"corte de carretera",
    r"cortes de carretera", r"cierra al trafico", r"inclemencias",
    r"helada", r"gelada", r"nevada", r"vientos", r"vents",
    r"temporal", r"oleaje", r"calima", r"aviso meteorologico",
    r"avisos meteorologicos", r"salvamento", r"operativo",
    r"vigilancia en playas", r"caida de",
]
LEXICON_OCIO = [
    r"cultura", r"cultural", r"fiesta", r"fiestas", r"festa", r"festes",
    r"carnaval", r"concierto", r"concert", r"teatro", r"teatre",
    r"exposicion", r"exposicio", r"festival", r"agenda", r"museo",
    r"museu", r"biblioteca", r"romeria", r"navidad", r"nadal",
    r"reyes magos", r"reis mags", r"cine", r"cinema", r"musica",
    r"espectaculo", r"espectacle", r"mercat", r"mercado navideno",
    r"campus", r"ocio", r"oci", r"tardevieja", r"cabalgata",
    r"cavalcada", r"taller", r"talleres", r"tallers", r"ludoteca",
    r"feria", r"fira", r"cuentacuentos", r"contacontes", r"musical",
    r"actividades culturales", r"programa de actividades",
    r"excursion", r"juegos", r"jocs", r"belen", r"betlem",
    r"diversion", r"diversio", r"conciertos", r"concerts",
    r"nochevieja", r"fin de ano", r"campamento real", r"novela",
    r"poesia", r"microrrelato", r"cuentos", r"contes", r"laser tag",
    r"puertas abiertas", r"portes obertes", r"encuentro de divinos",
    r"cienciafest", r"venta.{0,15}entradas", r"guachicampanadas",
]
def _compilar(lexicon):
    return re.compile(r"\b(?:" + "|".join(lexicon) + r")\b")
RE_SUCESOS_FUERTE = _compilar(LEXICON_SUCESOS_FUERTE)
RE_DEPORTES = _compilar(LEXICON_DEPORTES)
RE_SUCESOS_GENERICO = _compilar(LEXICON_SUCESOS_GENERICO)
RE_OCIO = _compilar(LEXICON_OCIO)

def normalizar_texto(texto):
    """Minúsculas sin acentos, para clasificar y filtrar sin trampas."""
    t = unicodedata.normalize("NFKD", str(texto or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))

# Las 23 localidades de Jorge, para la auditoría semanal (115 combinaciones)
LOCALIDADES_TODAS = [
    "La Laguna", "Arona", "Telde", "Puerto del Rosario", "Arrecife",
    "La Palma", "El Hierro", "La Gomera",
    "Castellón", "Benicàssim", "Burriana", "Vila-real", "Oropesa del Mar",
    "Vinaròs", "Peñíscola",
    "Torrejón de Ardoz", "El Escorial", "Pinto", "Valdemoro", "Aranjuez",
    "Galapagar", "Carabanchel", "Boadilla del Monte",
]
GENEROS = ["Sucesos", "Deportes", "Política", "Ocio", "Actualidad"]


_CACHE_DESCARGAS = {}
_CACHE_LOCK = threading.Lock()
_EN_CURSO = {}          # url -> Event de la descarga en curso
_SEMAFOROS_DOMINIO = {}
_LOCAL = threading.local()   # plazo (monotonic) de la fuente actual


class _PlazoAgotado(TimeoutError):
    """La fuente agotó su LIMITE_FUENTE; no se cachea el fallo porque
    otra localidad con plazo fresco podría descargarla bien."""


def _restante():
    plazo = getattr(_LOCAL, "plazo", None)
    return None if plazo is None else plazo - time.monotonic()


def _comprobar_plazo():
    restante = _restante()
    if restante is not None and restante <= 0:
        raise _PlazoAgotado("timeout de fuente "
                            f"({LIMITE_FUENTE} s) agotado")
    return restante


def _semaforo_dominio(netloc):
    with _CACHE_LOCK:
        sem = _SEMAFOROS_DOMINIO.get(netloc)
        if sem is None:
            # Máx. 2 peticiones simultáneas por servidor: paralelizar
            # no debe ametrallar el mismo ayuntamiento.
            sem = _SEMAFOROS_DOMINIO[netloc] = threading.Semaphore(2)
        return sem


def descargar(url):
    # Caché por ejecución: las fuentes nacionales se duplican por
    # localidad (Guardia Civil, Policía, Interior…) y sin esto la
    # misma nota se descargaría una vez por duplicado. Con caché se
    # baja una vez y se reparte entre localidades. Thread-safe: la
    # primera hebra descarga y las demás esperan su resultado (también
    # el fallo: reintentar la misma URL caída 23 veces era gran parte
    # de los 40 minutos; los reintentos ya van dentro).
    while True:
        with _CACHE_LOCK:
            if url in _CACHE_DESCARGAS:
                resultado = _CACHE_DESCARGAS[url]
                if isinstance(resultado, Exception):
                    raise resultado
                return resultado
            evento = _EN_CURSO.get(url)
            if evento is None:
                evento = _EN_CURSO[url] = threading.Event()
                break
        # Otra hebra la está bajando: esperar sin gastar plazo propio
        # más allá del límite de la fuente.
        restante = _comprobar_plazo()
        if not evento.wait(timeout=restante):
            raise _PlazoAgotado("timeout de fuente "
                                f"({LIMITE_FUENTE} s) esperando caché")
    try:
        resultado = _descargar_sin_cache(url)
    except _PlazoAgotado:
        with _CACHE_LOCK:
            _EN_CURSO.pop(url, None)
            evento.set()
        raise
    except Exception as e:
        with _CACHE_LOCK:
            _CACHE_DESCARGAS[url] = e
            _EN_CURSO.pop(url, None)
            evento.set()
        raise
    with _CACHE_LOCK:
        _CACHE_DESCARGAS[url] = resultado
        _EN_CURSO.pop(url, None)
        evento.set()
    return resultado


def _descargar_sin_cache(url):
    # Deadline total además del timeout de socket: hay webs que gotean
    # bytes sin cerrar y colgarían la ejecución horaria entera.
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    netloc = urllib.parse.urlsplit(url).netloc
    es_policia = netloc.endswith("policia.es")
    abrir = (sesion_policia().open if es_policia
             else urllib.request.urlopen)
    # Reintentos ante cortes transitorios y WAF por ráfagas (403/429/
    # 5xx intermitentes de Benicàssim/Oropesa/Vila-real): sin esto una
    # pasada horaria pierde fuentes al azar. No es bypass: mismo UA y
    # misma URL; el bloqueo persistente sigue fallando. 503 con
    # Retry-After largo (Moralzarzal) no se reintenta en caliente.
    # La sesión de Policía no es segura entre hebras: se serializa.
    cerrojo = _LOCK_POLICIA if es_policia else _semaforo_dominio(netloc)
    with cerrojo:
        for intento in range(3):
            try:
                return _descargar_una_vez(req, abrir, url)
            except _PlazoAgotado:
                raise
            except urllib.error.HTTPError as e:
                espera = e.headers.get("Retry-After") if e.headers else None
                if e.code not in (403, 429, 500, 502, 503) or intento == 2 \
                        or (espera and espera.isdigit()
                            and int(espera) > 60):
                    raise
                _dormir(3 * (intento + 1))
            except (TimeoutError, ConnectionError, OSError,
                    urllib.error.URLError):
                if intento == 2:
                    raise
                _dormir(3 * (intento + 1))


def _dormir(segundos):
    restante = _comprobar_plazo()
    if restante is not None:
        if restante <= segundos:
            raise _PlazoAgotado("timeout de fuente "
                                f"({LIMITE_FUENTE} s) en reintentos")
        segundos = min(segundos, restante)
    time.sleep(segundos)


def _descargar_una_vez(req, abrir, url):
    restante = _comprobar_plazo()
    limite = time.monotonic() + 30
    if restante is not None:
        limite = min(limite, time.monotonic() + restante)
    timeout_socket = TIMEOUT if restante is None else max(
        1, min(TIMEOUT, restante))
    with abrir(req, timeout=timeout_socket) as r:
        trozos, total = [], 0
        while total < 2_000_000:
            if time.monotonic() > limite:
                if _restante() is not None and _restante() <= 0:
                    raise _PlazoAgotado("timeout de fuente "
                                        f"({LIMITE_FUENTE} s): {url}")
                raise TimeoutError(f"descarga demasiado lenta: {url}")
            trozo = r.read(65536)
            if not trozo:
                break
            trozos.append(trozo)
            total += len(trozo)
        datos = b"".join(trozos)
        tipo = r.headers.get_content_type()
        charset = r.headers.get_content_charset()
        if not charset:
            # Sin charset en cabecera: olerlo de la declaración XML o
            # del meta (RSS de Vila-real iso-8859-1 sin declarar).
            m = re.search(rb'encoding=["\']([\w-]+)["\']', datos[:200]) \
                or re.search(rb'charset=["\']?([\w-]+)', datos[:2000])
            charset = m.group(1).decode("ascii", "ignore") if m else "utf-8"
        url_final = r.geturl()
    return (datos.decode(charset, errors="replace"), tipo, url_final)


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
             if not k.startswith("utm_")
             and k not in ("fbclid", "gclid", "mid")]
    ruta = p.path.rstrip("/") or "/"
    if ruta.startswith("/index.php/"):
        ruta = ruta[len("/index.php"):]
    host = p.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    return urllib.parse.urlunsplit(
        ("https", host, ruta, urllib.parse.urlencode(query), ""))


PRIORIDAD_GENERO = {"Sucesos": 4, "Deportes": 3, "Ocio": 2,
                    "Política": 1, "Actualidad": 0}


def clave_titulo(titulo):
    """Titular normalizado para detectar el mismo hecho entrando por
    dos fuentes con URLs distintas (general y filtrada, www/sin www,
    index.php, mid=...)."""
    t = unicodedata.normalize("NFKD", (titulo or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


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
    # Con patrón de URL definido, la tarjeta puede traer titular +
    # extracto + fecha (p. ej. Futsal Pinto): la longitud no descarta.
    if patron and re.search(patron, url):
        # También enlaces-imagen sin texto (p. ej. RFEVB): el titular
        # se reconstruye del slug en procesar_fuente. Pero no páginas
        # de etiquetas ni slugs cortos de menú.
        if any(x in ruta for x in ("/etiquetas/", "/tags/", "/tag/")):
            return False
        slug = ruta.rstrip("/").rsplit("/", 1)[-1]
        return len(t) >= 10 or len(slug) >= 15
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
    """Items (url, titulo, fecha_pub, descripcion). La descripción se
    conserva porque hay filtros que solo casan en ella (p. ej. el
    Incidente 112, donde la localidad va en el cuerpo, no en el titular)."""
    texto, _, _ = descargar(url_feed)
    raiz = ET.fromstring(texto.lstrip("\ufeff \t\r\n")
                         .encode("utf-8", errors="ignore"))
    items = []
    for item in raiz.iter("item"):
        titulo = (item.findtext("title") or "").strip()
        enlace = (item.findtext("link") or "").strip()
        fecha = (item.findtext("pubDate") or "").strip()
        descripcion = re.sub(r"<[^>]+>", " ",
                             item.findtext("description") or "")
        if titulo and enlace:
            items.append((enlace, re.sub(r"\s+", " ", titulo), fecha,
                          re.sub(r"\s+", " ", descripcion).strip()))
    # Atom
    if not items:
        ns = {"a": "http://www.w3.org/2005/Atom"}
        for entry in raiz.findall(".//a:entry", ns):
            titulo = (entry.findtext("a:title", namespaces=ns) or "").strip()
            link = entry.find("a:link", ns)
            enlace = link.get("href", "") if link is not None else ""
            fecha = (entry.findtext("a:updated", namespaces=ns) or "").strip()
            descripcion = re.sub(
                r"<[^>]+>", " ",
                entry.findtext("a:summary", namespaces=ns) or "")
            if titulo and enlace:
                items.append((enlace, titulo, fecha,
                              re.sub(r"\s+", " ", descripcion).strip()))
    return items


def leer_api_wp(url_api):
    """API REST pública de WordPress: lista JSON con date/link/title.
    Para ayuntamientos cuyo RSS/listado no responde pero la API sí."""
    texto, _, _ = descargar(url_api)
    datos = json.loads(texto)
    items = []
    if isinstance(datos, list):
        for entrada in datos:
            if not isinstance(entrada, dict):
                continue
            titulo = entrada.get("title") or {}
            if isinstance(titulo, dict):
                titulo = titulo.get("rendered") or ""
            titulo = html.unescape(re.sub(r"<[^>]+>", " ", str(titulo)))
            enlace = entrada.get("link") or ""
            fecha = (entrada.get("date") or "")[:10]
            extracto = entrada.get("excerpt") or {}
            if isinstance(extracto, dict):
                extracto = extracto.get("rendered") or ""
            descripcion = html.unescape(
                re.sub(r"<[^>]+>", " ", str(extracto)))
            if titulo.strip() and enlace:
                items.append((enlace, re.sub(r"\s+", " ", titulo).strip(),
                              fecha,
                              re.sub(r"\s+", " ", descripcion).strip()))
    return items



_SESION_POLICIA = None
_CACHE_POLICIA = None
_LOCK_POLICIA = threading.RLock()


def sesion_policia():
    """policia.es exige aceptar cookies (POST /cookies_set.php con
    token CSRF de la propia página) antes de servir contenido; sin
    eso redirige todo a cookies.php. Se hace una vez por ejecución
    con el mismo flujo que el botón «Aceptar» de la web."""
    global _SESION_POLICIA
    if _SESION_POLICIA is not None:
        return _SESION_POLICIA
    with _LOCK_POLICIA:
        if _SESION_POLICIA is not None:
            return _SESION_POLICIA
        return _crear_sesion_policia()


def _crear_sesion_policia():
    global _SESION_POLICIA
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(cj))
    # Su WAF corta la conexión con UA genéricos; con UA de navegador
    # el flujo de cookies responde normal.
    opener.addheaders = [("User-Agent", "Mozilla/5.0 (Windows NT 10.0; "
                          "Win64; x64) AppleWebKit/537.36 Chrome/120 "
                          "Safari/537.36"),
                         ("Accept-Language", "es-ES")]
    # Su WAF corta algunas conexiones sin responder; reintentar.
    pagina = ""
    for intento in range(4):
        try:
            with opener.open("https://www.policia.es/_es/cookies.php",
                             timeout=_timeout_policia()) as r:
                pagina = r.read().decode("utf-8", "ignore")
            break
        except Exception:
            if intento == 3:
                raise
            _dormir(2)
    m = re.search(r'name="csrf-token" content="([^"]+)"', pagina)
    if m:
        datos = urllib.parse.urlencode(
            {"csrf_token": m.group(1), "consent": "accepted"}).encode()
        req = urllib.request.Request(
            "https://www.policia.es/cookies_set.php", data=datos,
            headers={"X-CSRF-Token": m.group(1)})
        opener.open(req, timeout=_timeout_policia()).read()
    _SESION_POLICIA = opener
    return opener


def _timeout_policia():
    restante = _comprobar_plazo()
    return TIMEOUT if restante is None else max(1, min(TIMEOUT, restante))


def leer_policia():
    """Notas de prensa de Policía Nacional: la sala de prensa carga
    por AJAX (POST /js/ajax_cargar_noticias.php, 3 notas por página
    con titular, entradilla y fecha dd/mm/aa). Se pagina hasta salir
    de la ventana de 7 días (máx. 15 páginas = 45 notas)."""
    global _CACHE_POLICIA
    if _CACHE_POLICIA is not None:
        return _CACHE_POLICIA
    # Una sola hebra pagina la sala de prensa; las demás localidades
    # esperan y reutilizan la caché (sesión no segura entre hebras).
    with _LOCK_POLICIA:
        if _CACHE_POLICIA is not None:
            return _CACHE_POLICIA
        return _leer_policia_sin_cache()


def _leer_policia_sin_cache():
    global _CACHE_POLICIA
    opener = sesion_policia()
    items, desde, hasta = [], "", ""
    limite = date.today() - timedelta(days=7)
    for _ in range(15):
        datos = urllib.parse.urlencode({
            "cargar_mas": "si", "desde": desde, "hasta": hasta,
            "anyo": 0, "mes": 0, "lang": "es"}).encode()
        req = urllib.request.Request(
            "https://www.policia.es/js/ajax_cargar_noticias.php",
            data=datos)
        respuesta = {}
        for intento in range(4):
            try:
                with opener.open(req, timeout=_timeout_policia()) as r:
                    respuesta = json.loads(
                        r.read().decode("utf-8", "ignore"))
                break
            except Exception:
                if intento == 3:
                    raise
                _dormir(2)
        contenido = respuesta.get("contenido") or ""
        tarjetas = re.findall(
            r'href="\./comunicacion_prensa_detalle\.php\?ID=(\d+)"'
            r'>([^<]+)</a>(.*?)</li>', contenido, re.S)
        if not tarjetas:
            break
        for id_nota, titulo, resto in tarjetas:
            mf = re.search(r"(\d{2})/(\d{2})/(\d{2})", resto)
            if not mf:
                continue
            fecha = date(2000 + int(mf.group(3)), int(mf.group(2)),
                         int(mf.group(1)))
            descripcion = html.unescape(re.sub(
                r"<[^>]+>", " ", resto))
            descripcion = re.sub(r"\s+", " ", descripcion).strip()
            items.append((
                "https://www.policia.es/_es/"
                f"comunicacion_prensa_detalle.php?ID={id_nota}",
                html.unescape(titulo).strip(),
                fecha.isoformat(), descripcion))
        desde, hasta = respuesta.get("desde", ""), respuesta.get("hasta", "")
        if items and items[-1][2] < limite.isoformat():
            break
    _CACHE_POLICIA = items
    return items


def leer_api_aem(url_api):
    """QueryBuilder público de AEM (sala de prensa de Renfe): el
    listado HTML es una carcasa JS sin enlaces. La URL lleva {ano};
    se piden el año en curso y el anterior (la descarga va cacheada,
    así que duplicar por localidad no repite la petición)."""
    items = []
    for ano in (date.today().year, date.today().year - 1):
        texto, _, _ = descargar(url_api.replace("{ano}", str(ano)))
        datos = json.loads(texto)
        for hit in datos.get("hits", []):
            ruta = hit.get("path", "")
            partes = ruta.strip("/").split("/")
            # .../noticias/AAAA/MM/slug: fuera carpetas de año/mes
            if len(partes) < 3 or not re.fullmatch(r"20\d{2}", partes[-3]) \
                    or not re.fullmatch(r"\d{1,2}", partes[-2]):
                continue
            titulo = html.unescape(str(hit.get("title") or "")).strip()
            if not titulo or titulo == partes[-1]:
                titulo = partes[-1].replace("-", " ").capitalize()
            url = "https://grupo.renfe.com" + ruta.replace(
                "/content/grupo-renfe", "", 1)
            # El hit trae created/lastModified (≈ publicación): sin
            # esto la nota entraba sin fecha y se descartaba.
            fecha = str(hit.get("created")
                        or hit.get("lastModified") or "")[:10]
            items.append((url, titulo, fecha, ""))
    items.sort(key=lambda i: i[2], reverse=True)
    return items[:60]


def leer_api_drupal(url_api):
    """JSON:API público de Drupal (ayto-torrejon.es): data[].attributes
    con title/created/path.alias/body. La fecha es la de creación del
    nodo, que en Torrejón coincide con la de publicación."""
    texto, _, _ = descargar(url_api)
    datos = json.loads(texto)
    base = urllib.parse.urlsplit(url_api)
    origen = f"{base.scheme}://{base.netloc}"
    items = []
    for nodo in datos.get("data", []):
        a = nodo.get("attributes") or {}
        titulo = html.unescape(str(a.get("title") or "")).strip()
        alias = (a.get("path") or {}).get("alias") or ""
        if not titulo or not alias:
            continue
        cuerpo = a.get("body") or {}
        descripcion = html.unescape(re.sub(
            r"<[^>]+>", " ",
            cuerpo.get("summary") or cuerpo.get("value") or ""))
        items.append((origen + alias, titulo,
                      (a.get("created") or "")[:10],
                      re.sub(r"\s+", " ", descripcion).strip()))
    return items


MESES_NOMBRE = ["enero", "febrero", "marzo", "abril", "mayo", "junio",
                "julio", "agosto", "septiembre", "octubre", "noviembre",
                "diciembre"]


def leer_feed_mensual(plantilla):
    """Atom mensual de AEM (Delegaciones del Gobierno): la URL lleva
    {ano}/{mes_nombre}. Mes en curso y anterior (la ventana de 7 días
    cruza de mes); un mes sin notas aún devuelve 500 y se tolera. El
    listado HTML solo expone 10 notas y sin fecha: se perdían notas
    locales y la fecha extraída era falsa (megamenú)."""
    hoy = date.today()
    items, vistos = [], set()
    for delta in (0, 1):
        mes, ano = hoy.month - delta, hoy.year
        if mes < 1:
            mes, ano = mes + 12, ano - 1
        url = plantilla.format(ano=ano, mes_nombre=MESES_NOMBRE[mes - 1])
        try:
            lote = leer_rss(url)
        except Exception:
            continue
        for item in lote:
            if item[0] not in vistos:
                vistos.add(item[0])
                items.append(item)
    items.sort(key=lambda i: fecha_como_date(i[2]) or date.min,
               reverse=True)
    return items


def pasa_filtro(item, filtro):
    """filtro_titulo mira titular, URL y descripción, sin acentos."""
    if not filtro:
        return True
    texto = normalizar_texto(item[1] + " " + item[0] + " " +
                             (item[3] if len(item) > 3 else ""))
    return any(normalizar_texto(f) in texto for f in filtro)


# Sucesos en sentido amplio (decisión de Jorge, 2026-12-31): hechos +
# seguridad + emergencias + afecciones (tráfico, avisos), también de
# comarca/pueblos cercanos con el origen visible en la fuente.
# Jerarquía interna: hechos > emergencias > afecciones. El género
# publicado sigue siendo Sucesos; la subcategoría solo ordena el
# criterio del clasificador (fuerte antes que genérico).
LEXICON_SUCESOS_HECHOS = [
    r"detenido", r"detenida", r"detingut", r"detinguda", r"robo",
    r"robos", r"robatori", r"hurto", r"furt", r"estafa", r"agresion",
    r"agressio", r"violencia", r"delito", r"delitos", r"delicte",
    r"delictes", r"accidente", r"accidentes", r"accident",
    r"accidents", r"atropell\w*", r"colision", r"colisio", r"vuelco",
    r"herido", r"herida", r"ferit", r"ferida", r"fallecid\w*",
    r"desaparecid\w*", r"encallad\w*", r"naufragio",
]
RE_SUCESOS_HECHOS = _compilar(LEXICON_SUCESOS_HECHOS)

def subcategoria_sucesos(titulo):
    """'hechos', 'emergencias', 'afecciones' o '' según la jerarquía."""
    t = normalizar_texto(titulo)
    if RE_SUCESOS_HECHOS.search(t):
        return "hechos"
    if RE_SUCESOS_FUERTE.search(t):
        return "emergencias"
    if RE_SUCESOS_GENERICO.search(t):
        return "afecciones"
    return ""

# Alertas de la propia PrimizIA (Jorge, 2027-01-01): solo Sucesos
# FUERTES, hecho consumado o emergencia seria. Nada de planes,
# balances, campañas ni tráfico menor.
LEXICON_ALERTA = [
    r"incendio", r"incendi", r"detenido", r"detenida", r"detingut",
    r"detinguda", r"accidente grave", r"accident greu", r"fallecid\w*",
    r"mort\w*", r"herido", r"herida", r"ferit", r"ferida",
    r"rescate", r"rescat", r"evacuad\w*", r"evacuacion", r"evacuacio",
    r"desalojo", r"desallotj\w*", r"robo", r"robatori", r"atraco",
    r"atracament", r"agresion", r"agressio", r"homicidio", r"homicidi",
    r"asesinat\w*", r"desaparecid\w*", r"desaparegut", r"desapareguda",
    r"alerta roja", r"alerta naranja", r"alerta maxima",
    r"inundaci\w*", r"derrumbe", r"esfondrament", r"explosion",
    r"explosio", r"atropell\w*", r"naufragio", r"encallad\w*",
]
RE_ALERTA = _compilar(LEXICON_ALERTA)
RE_ALERTA_EXCLUIR = _compilar([
    r"plan", r"balance", r"balanc", r"campana", r"campanya",
    r"prevencion", r"prevencio", r"simulacro", r"simulacre",
    r"dispositivo especial", r"operativo especial", r"jornada",
    r"conferencia", r"charla", r"curso", r"formacion", r"formacio",
    r"aniversario", r"homenaje", r"homenatge", r"minuto de silencio",
])


def es_suceso_fuerte(titulo):
    t = normalizar_texto(titulo)
    return bool(RE_ALERTA.search(t)) and not RE_ALERTA_EXCLUIR.search(t)


def alertar_suceso_fuerte(localidad, titulo, url, fuente, fecha):
    """Crea un issue en el repo (la notificación llega a Jorge por
    GitHub). Sin GITHUB_TOKEN/GITHUB_REPOSITORY no hace nada.
    Devuelve (creado: bool, detalle: str)."""
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not token or not repo:
        return False, "sin GITHUB_TOKEN/GITHUB_REPOSITORY"
    datos = json.dumps({
        "title": f"⚡ PrimizIA · Sucesos en {localidad}: {titulo}"[:250],
        "body": (f"**{titulo}**\n\n"
                 f"- Localidad: {localidad}\n"
                 f"- Fuente: {fuente}\n"
                 f"- Fecha de publicación: {fecha}\n"
                 f"- Enlace: {url}\n\n"
                 "Detectado por PrimizIA en su revisión horaria."),
    }).encode("utf-8")
    peticion = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/issues", data=datos,
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json",
                 "User-Agent": UA}, method="POST")
    try:
        with urllib.request.urlopen(peticion, timeout=20) as r:
            return True, f"issue creado ({r.status})"
    except Exception as e:  # la alerta nunca debe tumbar la pasada
        return False, f"error creando issue: {e}"


# Política en sentido estricto (Jorge, 2026-12-31): gobierno, partidos,
# plenos, presupuestos, ordenanzas, elecciones, cargos y decisiones
# institucionales. Lo institucional-social (educación, sanidad, empleo,
# vivienda, servicios, obras, transporte, comercio) NO es Política:
# cae en el quinto género, Actualidad, cajón por defecto.
LEXICON_POLITICA = [
    r"pleno", r"plenos", r"ple municipal", r"presupuesto", r"presupuestos",
    r"pressupost", r"pressupostos", r"ordenanza", r"ordenanzas",
    r"ordenanca", r"ordenances", r"elecciones", r"eleccions",
    r"electoral", r"mocion", r"mocio", r"junta de gobierno",
    r"junta de govern", r"gobierno municipal", r"govern municipal",
    r"decreto", r"decret", r"bando municipal", r"ban municipal",
    r"nombramiento", r"nomenament", r"dimision", r"dimissio",
    r"cese de", r"toma de posesion", r"investidura", r"concejales",
    r"regidors", r"oposicion municipal", r"grupo municipal",
    r"grup municipal", r"partido popular", r"partit popular",
    r"partido socialista", r"partit socialista", r"vox", r"sumar",
    r"podemos", r"compromis", r"coalicion canaria", r"nueva canarias",
    r"impuestos municipales", r"tasas municipales", r"ibi",
    r"plusvalia", r"ordenanzas fiscales", r"sesion plenaria",
    r"sessio plenaria", r"aprobacion definitiva", r"aprovacio definitiva",
    r"consejo de gobierno", r"consell de govern", r"parlamento",
    r"parlament", r"congreso de los diputados", r"senado",
    r"delegado del gobierno", r"delegada del gobierno", r"psoe",
    r"enmienda", r"enmiendas", r"ley del suelo", r"tasa de basura",
    r"remanente", r"ejecucion presupuestaria", r"ataque militar",
    r"subdelegado del gobierno", r"subdelegada del gobierno",
]
RE_POLITICA = _compilar(LEXICON_POLITICA)

def categorizar(titulo, categoria_fuente):
    """Géneros estrictos (Jorge, 2026-12-31): Sucesos, Deportes,
    Política y Ocio solo si el título casa con claridad; el resto es
    Actualidad. La categoría de la fuente solo rescata si es de un
    género temático (club→Deportes, agenda→Ocio); una fuente
    «Política» genérica (ayuntamiento) ya no tiñe todo de Política."""
    t = normalizar_texto(titulo)
    # Reglas previas de la auditoría 2027-01-01: el contexto manda
    # sobre la palabra suelta (ayudas de emergencia no es un suceso,
    # subvenciones deportivas no es deporte, presupuestos es
    # Política aunque los apruebe el patronato de Deportes).
    if re.search(r"(aprueba|aprobacion|pleno|patronato).{0,40}presupuest|"
                 r"presupuesto general|ejecucion presupuestaria|"
                 r"subraya los avances|herencia de \w+ es una", t):
        return "Política"
    if re.search(r"catastro|reserva presupuestaria", t):
        return "Actualidad"
    if re.search(r"ayudas de emergencia|prestaciones para familias|"
                 r"donacion de sangre|visita navidena|hospitalizad|"
                 r"decoracion navidena|renueva sus juguetes|"
                 r"viviendas publicas|discapacidad|lista de espera|"
                 r"servicios y direcciones|prevenir inundaciones|"
                 r"reordenacion del trafico|subvenciones deportivas|"
                 r"instalaciones renovadas|licitacion.*cesped|"
                 r"tejido empresarial|regala sonrisas|mejor regalo|"
                 r"cierre de la biblioteca|seguridad, promocion", t):
        return "Actualidad"
    if re.search(r"regreso del equipo|entrenamiento a puertas abiertas", t):
        return "Deportes"
    if re.search(r"espectaculo de patinaje|patinaje artistico", t):
        return "Ocio"
    if RE_SUCESOS_FUERTE.search(t):
        return "Sucesos"
    if RE_DEPORTES.search(t):
        return "Deportes"
    if RE_SUCESOS_GENERICO.search(t):
        return "Sucesos"
    if RE_POLITICA.search(t):
        return "Política"
    if RE_OCIO.search(t):
        return "Ocio"
    if categoria_fuente in ("Deportes", "Sucesos", "Ocio"):
        return categoria_fuente
    return "Actualidad"


class _SinBoilerplate(HTMLParser):
    """Texto visible sin menús, pie ni bloques de relacionadas: el
    megamenú de las delegaciones nombra todas las islas/provincias y
    Renfe enlaza la nota de El Escorial desde cualquier otra."""
    SALTAR = ("script", "style", "nav", "header", "footer", "aside",
              "form")
    CLASES = ("menu", "nav", "footer", "header", "sidebar", "related",
              "relacionad", "breadcrumb", "megamenu")

    VACIAS = ("area", "base", "br", "col", "embed", "hr", "img",
              "input", "link", "meta", "source", "track", "wbr")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.partes = []
        self._pila = []

    def handle_starttag(self, tag, attrs):
        if tag in self.VACIAS:
            return
        a = dict(attrs)
        clase = (a.get("class", "") + " " + a.get("id", "")).lower()
        if self._pila:
            self._pila.append(tag)
        elif tag in self.SALTAR or "card" in tag or \
                any(c in clase for c in self.CLASES):
            self._pila.append(tag)

    def handle_endtag(self, tag):
        if self._pila and tag in self._pila:
            while self._pila:
                if self._pila.pop() == tag:
                    break

    def handle_data(self, data):
        if not self._pila:
            self.partes.append(data)


def texto_sin_boilerplate(html_texto):
    parser = _SinBoilerplate()
    try:
        parser.feed(html_texto)
    except Exception:
        return re.sub(r"<[^>]+>", " ", html_texto)
    return " ".join(parser.partes)


def aplicar_filtros(items, fuente):
    """Recall primero (Jorge, 2026-12-31): una nota entra si casa el
    filtro de título/descripción O el de cuerpo. El cuerpo se abre
    solo para las que no casan por título (máx. 40) y la descarga va
    cacheada por ejecución, así que duplicar la fuente por localidad
    no multiplica descargas: cada nota se baja una vez."""
    filtro = fuente.get("filtro_titulo")
    filtro_cuerpo = fuente.get("filtro_cuerpo")
    if not filtro_cuerpo:
        return [i for i in items if pasa_filtro(i, filtro)][:40]
    confirmados, pendientes = [], []
    for item in items:
        if filtro and pasa_filtro(item, filtro):
            confirmados.append(item)
        else:
            pendientes.append(item)
    claves = [normalizar_texto(t) for t in filtro_cuerpo]
    for url, titulo, fecha_pub, descripcion in pendientes[:40]:
        _comprobar_plazo()
        try:
            cuerpo, _, _ = descargar(url)
        except _PlazoAgotado:
            raise
        except Exception:
            continue
        # Fuera menús/pie: el megamenú de las delegaciones nombra
        # todas las islas/provincias y casaría con cualquier filtro.
        limpio = re.sub(
            r"<(script|style|nav|header|footer|aside|form)\b.*?</\1>",
            " ", cuerpo, flags=re.I | re.S)
        limpio = texto_sin_boilerplate(limpio)
        texto_cuerpo = normalizar_texto(re.sub(r"<[^>]+>", " ", limpio))
        if any(re.search(r"\b" + re.escape(c) + r"\b", texto_cuerpo)
               for c in claves):
            if not fecha_pub:
                fecha_pub = extraer_fecha_articulo(url)
            confirmados.append((url, titulo, fecha_pub, descripcion))
    return confirmados[:40]


def procesar_fuente(fuente):
    """Devuelve (items, metodo, error). items: (url, titulo, fecha_pub,
    descripcion). Si el feed o la API fijados fallan o dan cero, se cae
    al listado en vez de devolver error seco: hay fuentes intermitentes
    que un día cortan y al siguiente responden por otra puerta."""
    filtro = fuente.get("filtro_titulo")
    avisos = []
    # 0a-ter) Sala de prensa AJAX de Policía Nacional
    if fuente.get("policia"):
        try:
            items = leer_policia()
            if items:
                return (aplicar_filtros(items, fuente),
                        "Sala de prensa Policía Nacional (AJAX)", "")
            avisos.append("Policía sin items")
        except Exception as e:
            avisos.append(f"Policía {type(e).__name__}: {e}")
    # 0a-bis) API AEM fijada (Renfe)
    if fuente.get("aem_url"):
        try:
            items = leer_api_aem(fuente["aem_url"])
            if items:
                return (aplicar_filtros(items, fuente),
                        "API AEM (QueryBuilder)", "")
            avisos.append("API AEM sin items")
        except Exception as e:
            avisos.append(f"API AEM {type(e).__name__}: {e}")
    # 0a-quater) JSON:API Drupal fijado (Torrejón)
    if fuente.get("drupal_url"):
        try:
            items = leer_api_drupal(fuente["drupal_url"])
            if items:
                return (aplicar_filtros(items, fuente),
                        f"API Drupal ({fuente['drupal_url']})", "")
            avisos.append("API Drupal sin items")
        except Exception as e:
            avisos.append(f"API Drupal {type(e).__name__}: {e}")
    # 0a-quinquies) Atom mensual AEM (Delegaciones del Gobierno)
    if fuente.get("feed_mensual_url"):
        try:
            items = leer_feed_mensual(fuente["feed_mensual_url"])
            if items:
                return (aplicar_filtros(items, fuente),
                        "Atom mensual (Delegación)", "")
            avisos.append("Atom mensual sin items")
        except Exception as e:
            avisos.append(f"Atom mensual {type(e).__name__}: {e}")
    # 0a) API WordPress fijada en la configuración
    if fuente.get("api_url"):
        try:
            items = leer_api_wp(fuente["api_url"])
            if items:
                return (aplicar_filtros(items, fuente),
                        f"API WordPress ({fuente['api_url']})", "")
            avisos.append("API sin items")
        except Exception as e:
            avisos.append(f"API {type(e).__name__}: {e}")
    # 0b) Feed ya conocido y fijado en la configuración: método estable
    if fuente.get("feed_url"):
        try:
            items = leer_rss(fuente["feed_url"])
            if items:
                return (aplicar_filtros(items, fuente),
                        f"RSS ({fuente['feed_url']})", "")
            avisos.append("feed fijado sin items")
        except Exception as e:
            avisos.append(f"feed fijado {type(e).__name__}: {e}")
    try:
        texto, _, url_final = descargar(fuente["url"])
    except Exception as e:  # red, HTTP, timeout...
        detalle = "; ".join(avisos + [f"listado {type(e).__name__}: {e}"])
        return [], "error", detalle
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
                if items:
                    return (aplicar_filtros(items, fuente),
                            f"RSS ({feed})", "")
            except Exception:
                continue
    # 1b) Paginación del listado (Guardia Civil: 10 notas/página; con
    # page=1 una ráfaga empuja notas fuera entre pasadas horarias).
    # La descarga va cacheada: duplicar por localidad no multiplica.
    for pagina in range(2, int(fuente.get("paginas", 1)) + 1):
        url_pagina = re.sub(r"page=\d+", f"page={pagina}", fuente["url"])
        if url_pagina == fuente["url"]:
            break
        try:
            texto_p, _, _ = descargar(url_pagina)
        except Exception:
            break
        parser_p = ExtractorEnlaces()
        try:
            parser_p.feed(texto_p)
        except Exception:
            continue
        parser.enlaces.extend(parser_p.enlaces)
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
            # Misma URL como enlace-imagen y con titular real
            # (Diputación): quedarse con el titular de verdad.
            if len(texto_enlace.strip()) >= 10:
                for j, (u2, t2, f2, d2) in enumerate(items):
                    if normalizar_url(u2) == clave and len(t2) < 40:
                        items[j] = (u2, texto_enlace.strip(), f2, d2)
            continue
        vistos.add(clave)
        titulo, fecha_tarjeta = texto_enlace, ""
        if len(titulo) < 10:
            # Enlace-imagen sin texto: titular desde el slug de la URL.
            slug = urllib.parse.urlsplit(url).path.rstrip("/").rsplit(
                "/", 1)[-1]
            titulo = slug.replace("-", " ").strip()
            titulo = titulo[:1].upper() + titulo[1:]
        if fuente.get("fecha_en_tarjeta"):
            # La fecha de publicación va en la propia tarjeta del
            # listado (DD/MM/AAAA) y no en el artículo: se toma de ahí,
            # sin inventarla, y se limpia del titular.
            fechas = re.findall(r"(\d{1,2})[/.](\d{1,2})[/.](20\d{2})",
                                titulo)
            if fechas:
                d, m, a = fechas[-1]
                if 1 <= int(d) <= 31 and 1 <= int(m) <= 12:
                    fecha_tarjeta = "%04d-%02d-%02d" % (int(a), int(m),
                                                        int(d))
            if not fecha_tarjeta:
                # También «20 dic 2026» / «20 de diciembre de 2026» en
                # la tarjeta (p. ej. CDC Moscardó).
                meses = {"ene": 1, "feb": 2, "mar": 3, "abr": 4,
                         "may": 5, "jun": 6, "jul": 7, "ago": 8,
                         "sep": 9, "sept": 9, "oct": 10, "nov": 11,
                         "dic": 12, "enero": 1, "febrero": 2,
                         "marzo": 3, "abril": 4, "mayo": 5,
                         "junio": 6, "julio": 7, "agosto": 8,
                         "septiembre": 9, "setiembre": 9,
                         "octubre": 10, "noviembre": 11,
                         "diciembre": 12}
                mtxt = re.search(
                    r"\b(\d{1,2})\s+(?:de\s+)?(ene|feb|mar|abr|may|jun|"
                    r"jul|ago|sept?|oct|nov|dic|enero|febrero|marzo|"
                    r"abril|mayo|junio|julio|agosto|septiembre|"
                    r"setiembre|octubre|noviembre|diciembre)\.?\s+"
                    r"(?:de\s+)?(20\d{2})\b", titulo, flags=re.I)
                if mtxt and 1 <= int(mtxt.group(1)) <= 31:
                    fecha_tarjeta = "%04d-%02d-%02d" % (
                        int(mtxt.group(3)),
                        meses[mtxt.group(2).lower()],
                        int(mtxt.group(1)))
            titulo = re.sub(r"\s*\d{1,2}[/.]\d{1,2}[/.]20\d{2}\s*"
                            r"(leer m[aá]s)?\s*$", "", titulo,
                            flags=re.I).strip()
            # Tarjetas que repiten el titular antes del extracto:
            # quedarse con la primera aparición.
            inicio = titulo[:40]
            repetido = titulo.find(inicio, 20) if len(inicio) == 40 else -1
            if repetido > 0:
                titulo = titulo[:repetido].strip(" -|·")
            if len(titulo) > 180:
                titulo = titulo[:180].rsplit(" ", 1)[0].strip() + "…"
        titulo = re.sub(r"^(Ir a la noticia|Acceder a la noticia|"
                        r"Acceder a)\s*:?\s+", "", titulo,
                        flags=re.I).strip()
        titulo = re.sub(r"\s*Ver m[aá]s\s*$", "", titulo,
                        flags=re.I).strip()
        items.append((url, titulo, fecha_tarjeta, ""))
    items = aplicar_filtros(items, fuente)
    metodo = "enlaces del listado"
    if avisos:
        metodo += " (tras fallar " + "; ".join(avisos) + ")"
    return items[:40], metodo, ""


def procesar_fuente_con_plazo(fuente):
    """procesar_fuente con plazo duro: si se agota, ERROR timeout en
    el informe y la pasada sigue con el resto de fuentes."""
    _LOCAL.plazo = time.monotonic() + LIMITE_FUENTE
    try:
        return procesar_fuente(fuente)
    except _PlazoAgotado as e:
        return [], "error", f"timeout {e}"
    except Exception as e:  # red de seguridad: una fuente no tumba todo
        return [], "error", f"{type(e).__name__}: {e}"
    finally:
        _LOCAL.plazo = None


def _extraer_fecha_con_plazo(url):
    _LOCAL.plazo = time.monotonic() + 30
    try:
        return extraer_fecha_articulo(url)
    except Exception:
        return ""
    finally:
        _LOCAL.plazo = None


def preparar_bd(con):
    """Tabla novedades con clave (url, localidad): la misma URL puede
    contar para varias localidades (AEMET, Diputación, Guardia Civil)
    sin que la primera se la robe a las demás. Migra la tabla antigua
    (url como única clave) conservando los datos."""
    con.execute("""CREATE TABLE IF NOT EXISTS ejecuciones(
        fecha TEXT, fuente TEXT, metodo TEXT, encontradas INTEGER,
        nuevas INTEGER, error TEXT)""")
    fila = con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' "
        "AND name='novedades'").fetchone()
    if fila and "PRIMARY KEY(url, localidad)" not in fila[0] \
            and "PRIMARY KEY (url, localidad)" not in fila[0]:
        con.execute("""CREATE TABLE novedades_nueva(
            url TEXT, titulo TEXT, fuente TEXT, localidad TEXT,
            isla TEXT, categoria TEXT, fecha_publicacion TEXT,
            primera_vez_vista TEXT, estado TEXT DEFAULT 'nuevo',
            PRIMARY KEY(url, localidad))""")
        con.execute("INSERT OR IGNORE INTO novedades_nueva "
                    "SELECT * FROM novedades")
        con.execute("DROP TABLE novedades")
        con.execute("ALTER TABLE novedades_nueva RENAME TO novedades")
    elif not fila:
        con.execute("""CREATE TABLE novedades(
            url TEXT, titulo TEXT, fuente TEXT, localidad TEXT,
            isla TEXT, categoria TEXT, fecha_publicacion TEXT,
            primera_vez_vista TEXT, estado TEXT DEFAULT 'nuevo',
            PRIMARY KEY(url, localidad))""")
    con.commit()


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


def fecha_como_date(valor):
    """Fecha de publicación como date, o None. Nunca se inventa: si el
    valor no se puede leer, no cuenta para la auditoría semanal."""
    if not valor:
        return None
    texto = str(valor).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%d",
                "%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z"):
        try:
            return datetime.strptime(texto, fmt).date()
        except ValueError:
            continue
    try:
        return parsedate_to_datetime(texto).date()
    except (TypeError, ValueError):
        pass
    m = re.search(r"(\d{1,2})\s+(?:de\s+)?(" + "|".join(MESES) +
                  r")\s*,?\s*(?:de\s+)?(20\d{2})", texto.lower())
    if m:
        return date(int(m.group(3)), MESES[m.group(2)], int(m.group(1)))
    return None


def auditoria_semanal(con, hoy=None):
    """Huecos localidad×género sin contenido con fecha de publicación
    en los últimos 7 días (115 combinaciones). Regla de Jorge: todas
    las semanas, todo de todos los sitios."""
    hoy = hoy or date.today()
    desde = hoy - timedelta(days=6)
    conteo = {(loc, gen): 0 for loc in LOCALIDADES_TODAS
              for gen in GENEROS}
    for localidad, categoria, fecha_pub in con.execute(
            "SELECT localidad, categoria, fecha_publicacion "
            "FROM novedades"):
        clave = (localidad, categoria)
        if clave not in conteo:
            continue
        dia = fecha_como_date(fecha_pub)
        if dia and desde <= dia <= hoy:
            conteo[clave] += 1
    huecos = [f"{loc}·{gen}" for (loc, gen), n in conteo.items() if n == 0]
    lineas = ["", f"## Auditoría semanal ({desde.isoformat()} a "
                  f"{hoy.isoformat()})", "",
              f"Combinaciones con contenido: "
              f"{len(conteo) - len(huecos)}/{len(conteo)}. "
              f"Huecos: {len(huecos)}."]
    if huecos:
        lineas += ["", "Sin contenido esta semana: " +
                   ", ".join(huecos) + "."]
    return lineas, huecos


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
    # Fecha en el nombre de fichero (Aena: 261222-tfs-...pdf):
    # AAMMDD o AAAAMMDD al principio del último segmento.
    nombre = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
    m = re.fullmatch(r"(20\d{2})-(\d{2})-(\d{2})(?:\.html)?", nombre)
    if m and 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(3)) <= 31:
        # Delegaciones del Gobierno: .../actualidad/2026/12/2026-12-29
        # Sin esto se devolvía una fecha falsa del megamenú.
        return "%s-%s-%s" % m.groups()
    m = re.match(r"(20\d{2})(\d{2})(\d{2})[-_]", nombre) or \
        re.match(r"(\d{2})(\d{2})(\d{2})[-_]", nombre)
    if m:
        a, mes, d = m.groups()
        anio = int(a) if len(a) == 4 else 2000 + int(a)
        if 1 <= int(mes) <= 12 and 1 <= int(d) <= 31:
            return "%04d-%02d-%02d" % (anio, int(mes), int(d))
    try:
        texto, _, _ = descargar(url)
    except Exception:
        return ""
    for patron in (
            r'property=["\']article:published_time["\'][^>]*content=["\']([^"\']+)',
            r'content=["\']([^"\']+)["\'][^>]*property=["\']article:published_time',
            r'"datePublished"\s*:\s*"([^"]+)"',
            r'"publishedAt"\s*:\s*"([^"]+)"',
            r'"published_at"\s*:\s*"([^"]+)"',
            r'name=["\'](?:date|pubdate|DC\.date)["\'][^>]*content=["\']([^"\']+)',
            r'<time[^>]*datetime=["\']([^"\']+)'):
        m = re.search(patron, texto, re.I)
        if m:
            valor = m.group(1).strip()
            if re.match(r"\d{4}-\d{2}-\d{2}", valor):
                return valor[:10]
    m = re.search(r'fecha-publicacion[^>]*>\s*(\d{1,2})/(\d{1,2})/(\d{2,4})',
                  texto)
    if m:
        anio = int(m.group(3))
        anio = anio if anio > 100 else 2000 + anio
        try:
            fecha = date(anio, int(m.group(2)), int(m.group(1)))
        except ValueError:
            fecha = None
        if fecha:
            if fecha > date.today():
                fecha = fecha.replace(year=fecha.year - 1)
            return fecha.isoformat()
    limpio = re.sub(r"<[^>]+>", " ", texto)
    limpio = re.sub(r"\s+", " ", limpio)
    # Candidatas escritas y numéricas: se elige la más reciente no
    # futura. La primera del HTML puede ser del megamenú (delegaciones
    # del Gobierno: la DANA de 2024 antes que la fecha real de 2026).
    candidatas = []
    for m in re.finditer(r"\b(\d{1,2})\s+(?:de\s+)?(" +
                         "|".join(MESES) +
                         r")\s+(?:de\s+)?(20\d{2})\b", limpio, re.I):
        candidatas.append("%04d-%02d-%02d" % (
            int(m.group(3)), MESES[m.group(2).lower()],
            int(m.group(1))))
    for m in re.finditer(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](20\d{2})\b",
                         limpio):
        if 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(1)) <= 31:
            candidatas.append("%04d-%02d-%02d" % (
                int(m.group(3)), int(m.group(2)), int(m.group(1))))
    hoy = date.today().isoformat()
    validas = [c for c in candidatas if c <= hoy]
    # La fecha de hoy en la cabecera (arona.org, adeje.es) no es la de
    # publicación: si hay otra candidata, hoy se descarta.
    if len(set(validas)) > 1 and hoy in validas:
        validas = [c for c in validas if c != hoy]
    if validas:
        from collections import Counter
        conteo = Counter(validas)
        moda = max(conteo.values())
        return max(c for c, n in conteo.items() if n == moda)
    futuras = [c for c in candidatas if c > hoy]
    if futuras:
        return min(futuras)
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
    preparar_bd(con)
    importar_historico(con)
    # Jorge (2027-01-01): no se guarda nada de más de 7 días.
    _limite = (date.today() - timedelta(days=7)).isoformat()
    con.execute("DELETE FROM novedades WHERE fecha_publicacion IS NULL "
                "OR fecha_publicacion = '' "
                "OR substr(fecha_publicacion, 1, 10) < ?", (_limite,))
    con.commit()
    conocidas = {(r[0], r[1]) for r in
                 con.execute("SELECT url, localidad FROM novedades")}
    # Una tarjeta por hecho y localidad: mismo titular = mismo hecho
    # aunque la URL difiera (general vs filtrada).
    titulos = {}
    for _u, _t, _f, _l, _c in con.execute(
            "SELECT url, titulo, fuente, localidad, categoria "
            "FROM novedades"):
        titulos.setdefault((clave_titulo(_t), _l), (_u, _f, _c))
    fijas = {(x["nombre"], x["localidad"])
             for x in fuentes if x.get("categoria_fija")}
    fuentes_conocidas = {(r[0], r[1]) for r in con.execute(
        "SELECT DISTINCT fuente, localidad FROM novedades")}
    primera_vez = not conocidas

    lineas = [f"# Informe de ejecución — {ahora}", "",
              ("Primera ejecución: se crea la línea base histórica."
               if primera_vez else
               "Ejecución de seguimiento: solo cuentan las URLs no vistas."),
              ""]
    total_nuevas = 0
    alertas = []
    # Fuentes en paralelo; inserción e informe después, en el orden
    # de la configuración, para que el resultado sea determinista.
    with ThreadPoolExecutor(max_workers=HILOS) as pool:
        resultados = list(pool.map(procesar_fuente_con_plazo, fuentes))
        # Fechas de artículos nuevos sin fecha, también en paralelo
        # (antes era un cuello de botella en serie tras las fuentes).
        sin_fecha = {url for fuente, (items, _m, _e)
                     in zip(fuentes, resultados)
                     for url, _t, fecha_pub, _d in items
                     if not fecha_pub and (normalizar_url(url),
                                           fuente["localidad"])
                     not in conocidas}
        fechas_extraidas = dict(zip(
            sin_fecha,
            pool.map(_extraer_fecha_con_plazo, sin_fecha)))
    for fuente, (items, metodo, error) in zip(fuentes, resultados):
        nuevas = 0
        for url, titulo, fecha_pub, _descripcion in items:
            clave_url = normalizar_url(url)
            clave = (clave_url, fuente["localidad"])
            if clave in conocidas:
                continue
            conocidas.add(clave)
            nuevas += 1
            if not fecha_pub:
                fecha_pub = fechas_extraidas.get(url, "")
            # Sin fecha real de publicación no se guarda: no se puede
            # acreditar que tenga menos de 7 días, y fechar por
            # descubrimiento resucitaría material viejo purgado.
            _fecha = fecha_como_date(fecha_pub)
            if not _fecha or _fecha.isoformat() < _limite:
                continue
            # Fecha futura = fecha del evento, no de publicación
            # (cabalgata, carnaval): se publicó cuando la vemos por
            # primera vez, así que entra con fecha de hoy (Jorge).
            if _fecha > date.today():
                _fecha = date.today()
            fecha_pub = _fecha.isoformat()
            # categoria_fija ya no ciega (auditoría 2027-01-01: el
            # feed Incidente 112 metía vivienda y hospitales como
            # Sucesos): clasifica el titular y la fuente solo rescata.
            categoria = categorizar(titulo, fuente["categoria"])
            clave_t = (clave_titulo(titulo), fuente["localidad"])
            previo = titulos.get(clave_t)
            if previo:
                # Mismo hecho: gana el género más específico; entre
                # temáticos, el de la fuente filtrada (categoria_fija).
                p_nueva = (PRIORIDAD_GENERO.get(categoria, 0)
                           + (0.5 if fuente.get("categoria_fija") else 0))
                p_previa = (PRIORIDAD_GENERO.get(previo[2], 0)
                            + (0.5 if (previo[1], fuente["localidad"])
                               in fijas else 0))
                if p_nueva > p_previa:
                    con.execute(
                        "UPDATE novedades SET categoria=?, fuente=? "
                        "WHERE url=? AND localidad=?",
                        (categoria, fuente["nombre"], previo[0],
                         fuente["localidad"]))
                    titulos[clave_t] = (previo[0], fuente["nombre"],
                                        categoria)
                continue
            titulos[clave_t] = (clave_url, fuente["nombre"], categoria)
            if categoria == "Sucesos" and len(alertas) < 5 \
                    and es_suceso_fuerte(titulo):
                alertas.append((fuente["localidad"], titulo, clave_url,
                                fuente["nombre"], fecha_pub))
            con.execute(
                "INSERT OR IGNORE INTO novedades VALUES (?,?,?,?,?,?,?,?,?)",
                (clave_url, titulo, fuente["nombre"], fuente["localidad"],
                 fuente["isla"], categoria, fecha_pub, ahora, "nuevo"))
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
               f"Histórico total en base de datos: {len(conocidas)} "
               f"novedades (url+localidad)."]
    if alertas:
        lineas += ["", "## Alertas de Sucesos fuertes", ""]
        for _loc, _tit, _url, _fue, _fec in alertas:
            _ok, _det = alertar_suceso_fuerte(_loc, _tit, _url, _fue,
                                              _fec)
            lineas.append(f"- {_loc}: {_tit} — {_det}")
    lineas_auditoria, _huecos = auditoria_semanal(con)
    lineas += lineas_auditoria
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
    # Jorge (2027-01-01): lo de más de 7 días ha caducado a nivel de
    # actualidad y no aparece en el panel; sin fecha de publicación
    # tampoco. El histórico completo se conserva en novedades.json
    # para deduplicar, pero no se muestra.
    _hoy = datetime.now().date()
    filas = [f for f in filas
             if momento(f[8]) and _hoy - timedelta(days=7)
             <= momento(f[8]).date() <= _hoy]
    _vistos, _unicas = {}, []
    for f in filas:
        k = (clave_titulo(f[3]), f[0])
        if k in _vistos:
            i = _vistos[k]
            if (PRIORIDAD_GENERO.get(f[2], 0)
                    > PRIORIDAD_GENERO.get(_unicas[i][2], 0)):
                _unicas[i] = f
            continue
        _vistos[k] = len(_unicas)
        _unicas.append(f)
    filas = _unicas
    # Agrupación por localidad (nueva primero dentro). Sin
    # cabecera-parte ni contador (Jorge, 2027-01-01); la línea de
    # localidades mudas va al final del listado, no en la cabecera.
    _ahora_dt = momento(ahora) or datetime.now()
    _con_hoy = {f[0] for f in filas if momento(f[8]).date() == _hoy}
    _mudas = [loc for loc in LOCALIDADES_TODAS if loc not in _con_hoy]
    filas.sort(key=lambda f: (f[0], -(momento(f[8]).timestamp())))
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
    categorias = [g for g in GENEROS if g in {f[2] for f in filas}]
    colores = {
        "Política": "#3b82f6", "Sucesos": "#e11d48",
        "Deportes": "#16a34a", "Ocio": "#9333ea",
        "Actualidad": "#d97706",
    }
    def opciones(valores):
        return "".join(f'<option value="{html.escape(v)}">{html.escape(v)}</option>'
                       for v in valores)
    tarjetas = []
    _loc_anterior = None
    for localidad, isla, categoria, titulo, url, fuente, vista, estado, pub in filas:
        if localidad != _loc_anterior:
            _loc_anterior = localidad
            _n_loc = sum(1 for f in filas if f[0] == localidad)
            tarjetas.append(
                f'<h3 class="separador" data-localidad="{html.escape(localidad)}">'
                f'<span class="flecha">▸</span> {html.escape(localidad)} '
                f'<span>{_n_loc}</span></h3>')
        color = colores.get(categoria, "#475569")
        # El filtro «Desde» manda sobre la fecha de publicación: en «Hoy»
        # solo entra lo publicado hoy. Sin fecha de publicación, la
        # tarjeta solo se ve con «Todo».
        momento_pub = momento(pub)
        fecha_filtro = momento_pub.strftime("%Y-%m-%d") if momento_pub else ""
        fecha = formatear_fecha(pub) if momento_pub else formatear_fecha(vista)
        etiqueta_fecha = "Publicada" if momento_pub else "Vista por primera vez"
        _badge = ('<span class="nueva">⚡ nueva última hora</span>'
                  if momento(vista) and _ahora_dt - timedelta(hours=1)
                  <= momento(vista).replace(tzinfo=None) <= _ahora_dt
                  else '')
        tarjetas.append(
            f'<article class="tarjeta" data-fecha="{fecha_filtro}" '
            f'data-localidad="{html.escape(localidad)}" '
            f'data-isla="{html.escape(isla)}" '
            f'data-territorio="{html.escape(territorio(isla))}" '
            f'data-categoria="{html.escape(categoria)}" '
            f'data-url="{html.escape(url + '|' + localidad)}" '
            f'data-buscar="{html.escape((localidad+" "+isla+" "+categoria+" "+titulo+" "+fuente).lower())}">'
            f'<div class="fila"><span class="chip" style="background:{color}">'
            f'{html.escape(categoria)}</span>'
            f'{_badge}'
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
.separador{{cursor:pointer;user-select:none;grid-column:1/-1;margin:.9rem 0 0;font-family:'Source Serif 4',serif;
font-size:1.25rem;color:#ffd60a;border-bottom:1px solid var(--borde);
padding-bottom:.3rem}}
.separador span{{font-family:Archivo,sans-serif;font-size:.8rem;color:var(--suave)}}
.mudas{{margin-top:1rem;font-size:.82rem;color:var(--suave)}}
.nueva{{font-size:.72rem;font-weight:800;color:#0b1e3a;background:#ffd60a;
padding:.18rem .5rem;border-radius:999px}}
#marcar-visibles{{width:100%;padding:.6rem;border:1px solid var(--borde);
border-radius:9px;background:var(--tarjeta);color:#2dd4bf;
font-size:.98rem;font-weight:600;cursor:pointer}}
</style></head><body>
<header><div class="interior">
<h1><svg width="34" height="34" viewBox="0 0 40 40" aria-hidden="true"><path d="M22 3L8 23h9l-3 14 16-21h-10z" fill="#ffd60a"/></svg><span>Primiz<span class="ia">IA</span></span></h1>
<p>{len(filas)} novedades · Actualizado {formatear_fecha(ahora)}</p>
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
<div class="rejilla">{''.join(tarjetas)}</div>
<p id="vacio">No hay novedades con esos filtros.</p>
<p class="mudas">Sin novedades hoy: {html.escape(', '.join(_mudas)) if _mudas else 'ninguna, todas han publicado'}</p>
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
  fFecha.value=fFecha.options[0].value;  // por defecto, hoy
}})();
const ter=document.getElementById('f-territorio'),
loc=document.getElementById('f-localidad'),
cat=document.getElementById('f-categoria'),
estado=document.getElementById('f-estado'),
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
const abiertas=new Set();
document.querySelectorAll('.separador').forEach(s=>{{
  s.addEventListener('click',()=>{{
    const l=s.dataset.localidad;
    if(abiertas.has(l)) abiertas.delete(l); else abiertas.add(l);
    s.querySelector('.flecha').textContent=abiertas.has(l)?'▾':'▸';
    filtrar();
  }});
}});
function filtrar(){{
  let visibles=0;
  tarjetas.forEach(t=>{{
    const visto=vistos.has(t.dataset.url);
    const ok=(!fFecha.value||(t.dataset.fecha&&t.dataset.fecha>=fFecha.value))
      &&(!ter.value||t.dataset.territorio===ter.value)
      &&(!loc.value||t.dataset.localidad===loc.value)
      &&(!cat.value||t.dataset.categoria===cat.value)
      &&(!estado.value||(estado.value==='visto')===visto);
    const desplegada=ok&&abiertas.has(t.dataset.localidad);
    t.style.display=desplegada?'':'none'; if(desplegada)visibles++;
  }});
  const visiblesTarjetas=tarjetas.filter(t=>t.style.display!=='none');
  document.getElementById('marcar-visibles').textContent=
    visiblesTarjetas.length
    &&visiblesTarjetas.every(t=>vistos.has(t.dataset.url))
    ?'Marcar visibles como no vistos':'Marcar visibles como vistos';
  document.querySelectorAll('.separador').forEach(s=>{{
    const n=tarjetas.filter(t=>t.dataset.localidad===s.dataset.localidad
      &&(!fFecha.value||(t.dataset.fecha&&t.dataset.fecha>=fFecha.value))
      &&(!ter.value||t.dataset.territorio===ter.value)
      &&(!loc.value||t.dataset.localidad===loc.value)
      &&(!cat.value||t.dataset.categoria===cat.value)
      &&(!estado.value||(estado.value==='visto')===vistos.has(t.dataset.url))).length;
    s.querySelector('span:last-child').textContent=n;
    s.style.display=tarjetas.some(t=>t.dataset.localidad===s.dataset.localidad
      &&(!fFecha.value||(t.dataset.fecha&&t.dataset.fecha>=fFecha.value))
      &&(!ter.value||t.dataset.territorio===ter.value)
      &&(!loc.value||t.dataset.localidad===loc.value)
      &&(!cat.value||t.dataset.categoria===cat.value))?'':'none';
  }});
  const hayContenido=[...document.querySelectorAll('.separador')]
    .some(s=>s.style.display!=='none');
  vacio.style.display=hayContenido?'none':'block';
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
        # Regenera el panel desde novedades.json, sin red y sin tocar
        # la BD: así refleja también reclasificaciones del histórico.
        _con = sqlite3.connect(":memory:")
        preparar_bd(_con)
        importar_historico(_con)
        generar_panel(_con, datetime.now(timezone.utc).astimezone()
                      .isoformat(timespec="seconds"))
        print(f"Panel regenerado: {PANEL}")
    else:
        sys.exit(main())
