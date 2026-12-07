# PERRE’UTT LAB

La mesa de peticiones de las soirées latinas de la UTT.

El público escanea un QR desde su móvil y pide salsa, bachata o reguetón. Tú ves
la cola en el portátil, marcas lo que ya suena y FIESTA Native se encarga de la
pantalla. Sin app, sin cuentas, sin Internet: el móvil abre una página en la
misma Wi-Fi. La búsqueda opcional usa el catálogo de iTunes.

## La noche del evento

En FIESTA Native abre **Ajustes → Evento → Abrir peticiones**. El QR y la
primera petición aparecen en el visualizador. Usa **Abrir mesa del anfitrión**
y **Copiar PIN de la mesa** para gestionarla desde el portátil. Al reproducir
una canción con el mismo título y artista, FIESTA la marca como sonada.

También se puede usar LAB por separado.

```sh
python -m perreutt_lab.lab
```

La terminal imprime dos direcciones:

- **Público** — la que se comparte (y el QR que aparece en la mesa).
- **Anfitrión** — la ruta `/mesa`. Introduce el PIN que aparece por separado en
  la terminal. Cambia en cada arranque. `--pin` permite fijarlo.

Deja la ventana de la mesa abierta en el portátil y pon el móvil en la misma
red. Si Windows pregunta por el firewall, permite **solo redes privadas**.
`--port 8099` cambia el puerto y `--data ruta.json` la cola guardada.

Para probarlo sin exponerlo a la red: `python -m perreutt_lab.lab --local` y abre
<http://127.0.0.1:8099/>; en ese modo la mesa avisa de que el QR no sale del
equipo.

## Reglas pensadas para una fiesta

- Hasta cinco peticiones cada cinco minutos y al menos dos segundos entre
  envíos desde la misma dirección IP.
- Una canción pedida no se repite; quien la vuelve a pedir ve que ya está.
- Máximo 80 pendientes. Cuando se llena, la mesa pide esperar.
- «Ya suena» la marca como sonada; se queda visible para poder devolverla si te
  equivocas. «Vaciar» solo borra las pendientes, nunca las sonadas.
- Los votos suben una petición en la cola. Se cuenta un voto por petición y
  por dirección IP. Los empates conservan el orden de llegada.
- La petición admite título, artista y nombre opcional.

## Datos

La edición integrada usa `lab-queue.json` en la carpeta de datos de FIESTA.
El servidor independiente guarda su cola en `data/lab-queue.json`. Se guardan
las peticiones, su estado y los votos con un identificador derivado de la IP.
Solo las búsquedas que se piden explícitamente consultan iTunes. El QR usa
`qrcode` si está instalado. La mesa también muestra la dirección.

## Límites

El servidor usa HTTP en la red local. El PIN protege las acciones de la mesa.
La cola es de una sola sesión. Para empezar de cero, guarda una copia y borra
el JSON con el servidor parado.

## Pruebas

```sh
python -m unittest tests.test_lab -v
```
