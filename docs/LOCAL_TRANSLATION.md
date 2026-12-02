# Traducción local ligera en FIESTA Native

Se elige **Helsinki-NLP OPUS-MT / Marian, cuantificado a INT8 y ejecutado con
CTranslate2**, por su tamaño y velocidad en CPU para español → francés e inglés.
Es una elección para esta aplicación; no una afirmación de que supere a todos
los modelos en calidad de traducción. El argot y las frases sin contexto pueden
seguir traduciéndose de forma literal.

## Comparación consultada en Hugging Face

| Modelo | Peso publicado consultado | Licencia indicada por el original | Decisión |
| --- | ---: | --- | --- |
| [OPUS-MT es-fr](https://huggingface.co/Helsinki-NLP/opus-mt-es-fr) | 332 MB FP32; 84,7 MB de pesos INT8 en la conversión elegida | Apache-2.0 | Elegido: par directo, CPU, descarga pequeña |
| [NLLB-200 distilled 600M](https://huggingface.co/facebook/nllb-200-distilled-600M) | 2,46 GB FP32 | CC-BY-NC-4.0 | Cobertura de idiomas excesiva para este uso; mayor tamaño |
| [M2M100 418M](https://huggingface.co/facebook/m2m100_418M) | 1,94 GB FP32 | MIT | También mayor que el modelo bilingüe |
| [OPUS-MT es-fr ONNX de Xenova](https://huggingface.co/Xenova/opus-mt-es-fr) | ≈123 MB para encoder + decoder fusionado cuantificados | Apache-2.0 | CTranslate2 ofrece aquí un paquete menor y generación ya implementada |

Los tamaños FP32 de NLLB y M2M100 no son una comparación entre versiones
cuantificadas equivalentes. No se ejecutó un benchmark de calidad entre estos
modelos. Se consultaron sus fichas y tamaños de archivos el 29/11/2026.

## Distribución y ejecución

- [Conversión INT8 es-fr](https://huggingface.co/mijuanlo/opus-mt-es-fr-ct2-int8),
  revisión `84ebdb353ed7ba0000b1413114fbf935a4c4c6a2`: 88.284.204 bytes con
  vocabulario, tokenizadores, configuración y ficha.
- [Conversión INT8 es-en](https://huggingface.co/mijuanlo/opus-mt-es-en-ct2-int8),
  revisión `c6d7b66328eddcfd6f636f68526d328a07e1a6ca`: 82.475.761 bytes.
- Se descarga únicamente la combinación solicitada a `translation-models/`
  dentro de la carpeta de datos del usuario. Los pesos no se incluyen en Git ni
  en el instalador. Cada archivo tiene revisión, tamaño y SHA-256 fijados en
  [el manifiesto](../desktop/translation_models.json); una descarga incompleta
  no se instala. No se ejecuta código del repositorio del modelo.
- CTranslate2 y SentencePiece, sin PyTorch, Transformers ni CUDA. CPU INT8,
  dos hilos, lotes de hasta ocho frases y beam de dos candidatos. Un solo modelo
  cargado, liberado al cambiar de modelo o tras 30 segundos sin trabajo.
- Toda la canción entra en la preparación al recibir las letras, aunque la
  ventana traducida esté cerrada. Un salto prioriza el nuevo pasaje; un cambio
  de canción reemplaza el trabajo pendiente. Esto no descarga aún las letras
  de la próxima canción de Spotify.
- SQLite conserva hasta 10.000 traducciones correctas. La clave incluye motor,
  revisión, idiomas y frase. Los resultados de MyMemory anteriores no sustituyen
  a los del modelo local. Una canción ya almacenada no carga el modelo.
- Para ES→FR/EN, un fallo local muestra un error y reintenta sin enviar las letras
  a un servicio externo. Las otras combinaciones conservan MyMemory y su cuota.

## Comprobación local

Windows, Python 3.11, CTranslate2 4.9.1, dos hilos CPU, modelo es-fr:
ocho frases sintéticas cortas, repetidas en ocho lotes, tardaron **0,863 s para
64 frases** con el modelo cargado. El primer lote, incluyendo la descarga en
esta conexión, tardó 6,631 s. Pico de memoria del proceso de prueba: **177,4 MiB**;
no representa el consumo total de FIESTA ni garantiza el mismo resultado en otro PC.

Ejemplos inspeccionados: «Baila conmigo esta noche.» → «Danse avec moi ce soir.»;
«La fiesta acaba de empezar.» → «La fête vient de commencer.».

Pruebas automatizadas: preparación de toda la canción, deduplicación, lotes,
persistencia, separación de idiomas/modelos, cambio de canción, errores sin
contaminar el caché, descarga verificada y cancelación.

## Procedencia y licencias

Los originales de Helsinki-NLP indican Apache-2.0. Las fichas de las conversiones
de mijuanlo indican MIT y describen erróneamente el original como MIT; FIESTA
conserva la atribución y condiciones Apache-2.0 del original además de identificar
la conversión. Véase [THIRD_PARTY_NOTICES](../THIRD_PARTY_NOTICES.md).
