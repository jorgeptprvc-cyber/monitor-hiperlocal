# Monitor de fuentes hiperlocales — prototipo TFG

Herramienta de monitorización para periodistas de medios hiperlocales:
revisa las fuentes rutinarias (ayuntamientos, cabildos, policía local y
emergencias, clubes deportivos, cultura y agenda), detecta qué hay de
nuevo frente a lo ya visto y lo presenta organizado por localidad y
género, para que el tiempo de redacción vaya a búsquedas de más valor.

Prototipo funcional construido y probado contra las fuentes reales el
30-12-2026. Sin dependencias externas: Python 3 con su biblioteca
estándar.

## Qué hace

Sigue el flujo definido para el TFG:

1. **Input a) listado de fuentes:** `fuentes_prototipo.json` — 45 webs
   repartidas entre las ocho coberturas (La Laguna, Arona, Telde, Puerto
   del Rosario, Arrecife, La Palma, El Hierro y La Gomera), con todas
   las combinaciones localidad × género cubiertas.
2. **Input b) histórico de lo ya extraído:** `novedades.db` (SQLite).
   Cada URL vista queda registrada; solo cuentan como novedad las no
   vistas.
3. **Búsqueda:** RSS cuando la fuente lo ofrece (12 fuentes con feed
   fijado) y enlaces del listado de noticias en el resto, con patrón de
   URL propio por fuente para no colar menús ni páginas fijas.
4. **Procesamiento:** deduplicación por URL normalizada frente al
   histórico y categorización en los cuatro géneros de la redacción:
   **Sucesos, Deportes, Política y Ocio** (palabras clave, o género fijo
   en fuentes dedicadas a un solo tema).
5. **Listado:** `panel.html` / `index.html`, con menús para filtrar por
   localidad y género y buscador de texto. Cada ejecución deja además
   `informe-ultima-ejecucion.md` con el detalle fuente a fuente,
   incluidos los errores.

Uso local: `python3 monitor.py`. La primera ejecución crea la línea
base; las siguientes solo marcan URLs no vistas.

## Despliegue

Publicado con GitHub Pages + GitHub Actions
(`.github/workflows/monitor.yml`): el monitor se ejecuta cada 3 horas,
actualiza el histórico y republica el panel solo si hay novedades. La
URL pública no cambia al editar fuentes o código: se edita
`fuentes_prototipo.json` o `monitor.py`, se sube al repositorio y la
siguiente ejecución ya trabaja con el cambio.

## Estado a 30-12-2026

- **45 fuentes** en el prototipo (de un inventario completo de 137
  fuentes candidatas, incluidas redes sociales para una fase 2).
- **315 novedades** en el histórico tras las ejecuciones de prueba del
  30-12-2026, con deduplicación verificada: una segunda ejecución
  inmediata sobre las mismas fuentes devuelve 0 novedades nuevas.
- **Errores registrados, sin reintentos agresivos:** Cabildo de
  Lanzarote devuelve 403 y Ayuntamiento de Arrecife y Cabildo de El
  Hierro (tres secciones) cierran la conexión. Esas combinaciones se
  cubren de momento con fuentes alternativas (p. ej. Gobierno de
  Canarias y Turismo Lanzarote para Arrecife · Política). El registro
  de errores por fuente es parte del diseño: si una fuente deja de
  responder, el informe lo dice en vez de callarlo.
- Algunas fuentes responden pero devuelven 0 enlaces con su patrón
  actual (Auditorio Infanta Leonor, Discover Puerto del Rosario,
  Incidente 112): pendientes de ajustar patrón o sustituir.
- Arona · Ocio y El Hierro · Ocio quedan flojas, con 1 noticia cada
  una en la prueba: candidatas a reforzar en el inventario.

## Equivalencia con la arquitectura Front-Back(n8n)-BD

Este prototipo es el «back» en Python + SQLite con un front estático.
El mismo flujo se puede trasladar a n8n (nodos HTTP/RSS + base de
datos) si el TFG quiere defender esa arquitectura; la lógica de
deduplicación, categorización y registro de errores es la misma.

## Limitaciones y siguientes pasos

- Resumen automático de cada novedad (ahora titular + enlace).
- Estados visto / descartado / en seguimiento editables desde el panel.
- Avisos cuando una ejecución caza novedades de un género concreto.
- Ampliar el prototipo hacia las 137 fuentes del inventario y resolver
  las fuentes con error (feed alternativo o contacto con la
  institución).
- Redes sociales (Instagram, Facebook, X, WhatsApp): fase 2, por APIs
  restringidas y condiciones de uso de cada plataforma.
