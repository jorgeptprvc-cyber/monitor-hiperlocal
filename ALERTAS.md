# Alertas de PrimizIA — fragmento de workflow para pegar

PrimizIA avisa ella misma: cuando en una pasada horaria entra un
Suceso fuerte nuevo (incendio, detenido, herido, rescate, robo,
alerta seria…), `monitor.py` crea un *issue* en este repositorio y
GitHub te manda la notificación. Máximo 5 por ejecución. Sin token,
no hace nada y lo anota en el informe.

Muse no puede editar el workflow por permisos, así que este cambio lo
pegas tú en `.github/workflows/monitor.yml`. Son dos toques:

## 1. Permisos: añade `issues: write`

Donde ahora dice:

```yaml
permissions:
  contents: write
```

déjalo así:

```yaml
permissions:
  contents: write
  issues: write
```

## 2. Token: pásalo al paso que ejecuta el monitor

Donde ahora dice:

```yaml
      - name: Revisar fuentes y regenerar panel
        run: python3 monitor.py
```

déjalo así:

```yaml
      - name: Revisar fuentes y regenerar panel
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
        run: python3 monitor.py
```

`GITHUB_REPOSITORY` ya lo pone GitHub Actions solo, no hay que
añadirlo. No hace falta crear ningún secreto: `GITHUB_TOKEN` es el
token automático de cada ejecución.

## Cómo llega el aviso

- Cada suceso fuerte nuevo abre un issue titulado
  «⚡ PrimizIA · Sucesos en {localidad}: {titular}», con enlace,
  fuente y fecha.
- GitHub te notifica por la app y por correo según tus ajustes de
  notificaciones del repositorio (Watch → All activity, o
  Participating si solo quieres los issues que te mencionen… en este
  caso los crea el bot, así que conviene **All activity** o revisar
  la pestaña Issues).
- Cierra el issue cuando lo hayas visto; PrimizIA no repite el aviso
  porque la novedad ya consta en su histórico de 7 días.
