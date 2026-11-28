# Curva Rofex — reporte diario

Página con la curva de dólar futuro de A3 (Matba Rofex), el A3500 del BCRA y el CCL / MEP con AL30.

- `index.html`: la página. Lee los datos de la carpeta `data/`.
- `scripts/actualizar.py`: baja los datos de A3, BCRA y BYMA.
- `.github/workflows/actualizar.yml`: corre el script de lunes a viernes a las 17:15, 19:15 y 22:15 (hora de Buenos Aires) y guarda los datos nuevos.

Para correrlo a mano: pestaña **Actions** → **Actualizar datos** → **Run workflow**.
