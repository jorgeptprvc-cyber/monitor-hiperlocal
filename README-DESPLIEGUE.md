# Despliegue público (GitHub Pages + Actions)

- `index.html`: panel público. GitHub Pages lo sirve en
  `https://<usuario>.github.io/<repositorio>/`.
- `.github/workflows/monitor.yml`: ejecuta `monitor.py` cada 3 horas,
  actualiza el histórico (`novedades.db`) y republica el panel si hay cambios.
- Los cambios de código/fuentes se hacen editando `monitor.py` o
  `fuentes_prototipo.json` y subiéndolos al repositorio; la URL no cambia.

Activación: repositorio público → Settings → Pages → Deploy from a branch →
`main` / `(root)`. En Settings → Actions → General, permitir workflows.
