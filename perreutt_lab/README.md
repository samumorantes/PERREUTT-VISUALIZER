# PERRE’UTT LAB

La mesa de peticiones de las soirées latinas de la UTT.

El público escanea un QR desde su móvil y pide salsa, bachata o reguetón. Tú ves
la cola en el portátil, marcas lo que ya suena y FIESTA Native se encarga de la
pantalla. Sin app, sin cuentas, sin Internet: el móvil abre una página en la
misma Wi-Fi.

## La noche del evento

```sh
python -m perreutt_lab.lab
```

La terminal imprime dos direcciones:

- **Público** — la que se comparte (y el QR que aparece en la mesa).
- **Anfitrión** — la misma con `?pin=NNNN`. Sin ese PIN nadie puede marcar ni
  vaciar la cola. El PIN cambia en cada arranque; `--pin 4821` lo fija.

Deja la ventana de la mesa abierta en el portátil y pon el móvil en la misma
red. Si Windows pregunta por el firewall, permite **solo redes privadas**.
`--port 8099` cambia el puerto y `--data ruta.json` la cola guardada.

Para probarlo sin exponerlo a la red: `python -m perreutt_lab.lab --local` y abre
<http://127.0.0.1:8099/>; en ese modo la mesa avisa de que el QR no sale del
equipo.

## Reglas pensadas para una fiesta

- Una petición cada dos segundos por móvil: un doble toque no duplica nada.
- Una canción pedida no se repite; quien la vuelve a pedir ve que ya está.
- Máximo 80 pendientes. Cuando se llena, la mesa pide esperar.
- «Ya suena» la marca como sonada; se queda visible para poder devolverla si te
  equivocas. «Vaciar» solo borra las pendientes, nunca las sonadas.
- Nombre opcional (24 caracteres) y canción de 96: nada más se pide.

## Datos

Todo vive en `data/lab-queue.json` (ignorado por git): id, nombre, canción, hora
y estado. Sobrevive a un reinicio del servidor. No hay base de datos, ni
analítica, ni llamadas a terceros. El QR usa `qrcode` si está instalado; si no,
la mesa muestra la dirección para escribirla a mano.

## Límites

HTTP sin cifrar sobre la red local: sirve para la sala, no lo publiques en
Internet. No habla con Spotify ni con FIESTA Native: es la mesa, no el
visualizador. La cola es de una sola sesión; si quieres empezar de cero, borra
el JSON con el servidor parado.

## Pruebas

```sh
python -m unittest tests.test_lab -v
```
