# Firma de FIESTA Native

## Windows

Instala el Windows SDK y usa un certificado de firma de código disponible en
el almacén personal del usuario que compila. Indica su huella SHA-1.

```powershell
./build_installer.ps1 -SignThumbprint '<huella del certificado>'
```

El script firma el ejecutable y el instalador con SHA-256, añade un sello de
tiempo, verifica ambas firmas y calcula el checksum del instalador firmado.
Puedes indicar la ruta a `signtool.exe` con `-SignTool`. En GitHub Actions,
un certificado exportable se importa con los secretos
`FIESTA_WINDOWS_PFX_BASE64` y `FIESTA_WINDOWS_PFX_PASSWORD`. Los certificados
gestionados por hardware o un servicio de firma requieren acceso al proveedor
desde el equipo de compilación.

## macOS

Instala el certificado **Developer ID Application** y registra un perfil de
`notarytool` en el llavero. Define `FIESTA_MAC_SIGN_IDENTITY` con el nombre de la
identidad y `FIESTA_MAC_NOTARY_PROFILE` con el nombre del perfil.

```sh
python scripts/build_native.py
python scripts/package_native.py
```

PyInstaller firma la app con la identidad Developer ID. El empaquetador
verifica la firma, firma el DMG, solicita la notarización y adjunta y verifica
el ticket antes de calcular el checksum.

Para GitHub Actions, añade las variables `FIESTA_MAC_SIGN_IDENTITY` y
`FIESTA_NOTARY_TEAM`, además de los secretos `FIESTA_MAC_P12_BASE64`,
`FIESTA_MAC_P12_PASSWORD`, `FIESTA_NOTARY_APPLE_ID` y
`FIESTA_NOTARY_PASSWORD` (una contraseña específica de app). Los runners
usan un llavero temporal.

Los builds sin credenciales de firma siguen disponibles. En esos casos el EXE
queda sin firma de editor y el DMG conserva la firma ad hoc de la app.
