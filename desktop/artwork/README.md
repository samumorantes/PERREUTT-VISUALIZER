# Mueble PERRE’UTT

## Diseño actual del propietario

El mueble activo es [tv-frame-perreutt-user.png](tv-frame-perreutt-user.png),
1545 × 1018 px. Conserva los colores y stickers de la imagen entregada por el
propietario en [references/perreutt-user.webp](references/perreutt-user.webp).
Es la versión con placa PERRE’UTT inferior y stickers de estrella, bola disco,
llama, rayo, altavoz y ecualizador. El original se conserva intacto: se convierte
a PNG manteniendo sus píxeles y su transparencia, sin recortar ni redibujar.

Se reproduce con `python desktop/artwork/prepare_user_frame.py` en el entorno
nativo. El QML y el empaquetado de las tres plataformas usan este PNG.

## Propuesta anterior (archivada)

Composición raster a partir del marco existente y los logos originales de la
carpeta `Desktop/PERREUTT` facilitada por el usuario. No es una generación por IA
ni utiliza una API de imágenes.

Dirección: negro grafito, metal frío, reflejos magenta/cian e identidad orbital
de PERRE’UTT. Tres adhesivos: holográfico, magenta sobre negro y tinta negra sobre
vinilo blanco. Las letras y el símbolo proceden de los originales, sin redibujar
ni sustituir la tipografía. El mueble conserva su textura, proporciones y canal
alfa original para mantener intacto el espacio del visualizador.

## Archivos

- `tv-frame-perreutt-v1.png`: propuesta anterior, 1493 × 983 RGBA; ya no se usa.
- `references/perreutt-logo.svg`: copia exacta de `PERREUTT.svg`.
- `references/perreutt-chrome.png`: copia exacta de `Logo chromé irisé PERRE’UTT.png`.
- `build_frame.py`: composición reproducible con NumPy y PySide6 del entorno nativo.

Desde la raíz: `.venv-desktop/Scripts/python.exe desktop/artwork/build_frame.py`.
El marco anterior `tv-frame-clean.png` se conserva. No cambia la edición web ni
se sustituye el instalador 2.5.0 guardado en el historial del repositorio.
