param([switch]$SkipBuild, [string]$Compiler, [string]$Version = '2.7.0',
      [string]$SignThumbprint = $env:FIESTA_WINDOWS_CERT_SHA1, [string]$SignTool)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw 'Versión no válida: usa X.Y.Z.' }
if (-not $SkipBuild) {
    & (Join-Path $PSScriptRoot 'build_desktop.ps1')
    if ($LASTEXITCODE -ne 0) { throw 'Falló la compilación nativa.' }
}
if (-not $Compiler) {
    $candidates = @((Join-Path $PSScriptRoot 'tools/inno/ISCC.exe'),
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe")
    $Compiler = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    if (-not $Compiler) {
        $command = Get-Command ISCC.exe -ErrorAction SilentlyContinue
        if ($command) { $Compiler = $command.Source }
    }
}
if (-not $Compiler -or -not (Test-Path -LiteralPath $Compiler)) {
    throw 'Instala Inno Setup 6 (jrsoftware.org) o pasa -Compiler con la ruta a ISCC.exe.'
}
$payload = Join-Path $PSScriptRoot 'dist/FIESTA'
if (-not (Test-Path -LiteralPath (Join-Path $payload 'FIESTA.exe'))) { throw 'Falta dist/FIESTA/FIESTA.exe.' }
$privateFiles = Get-ChildItem -LiteralPath $payload -File -Recurse |
    Where-Object { $_.Name -in @('token.json','spicy_key.txt','desktop-settings.json','.env','config.json') }
if ($privateFiles) { throw 'El paquete contiene archivos privados; no se generará el instalador.' }
if ($SignThumbprint) {
    if ($SignThumbprint -notmatch '^[0-9a-fA-F]{40}$') { throw 'Huella SHA-1 del certificado no válida.' }
    if (-not $SignTool) {
        $SignTool = (Get-Command signtool.exe -ErrorAction SilentlyContinue).Source
        if (-not $SignTool) {
            $sdk = Join-Path ${env:ProgramFiles(x86)} 'Windows Kits/10/bin'
            $SignTool = Get-ChildItem -Path $sdk -Directory -ErrorAction SilentlyContinue |
                Sort-Object Name -Descending | ForEach-Object { Join-Path $_.FullName 'x64/signtool.exe' } |
                Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
        }
    }
    if (-not $SignTool) { throw 'Se solicitó firma. Instala el Windows SDK o pasa -SignTool.' }
}
function Sign-FiestaFile([string]$Path) {
    & $SignTool sign /sha1 $SignThumbprint /fd SHA256 /tr 'http://timestamp.digicert.com' /td SHA256 $Path
    if ($LASTEXITCODE -ne 0) { throw 'Falló la firma de FIESTA.' }
    & $SignTool verify /pa $Path
    if ($LASTEXITCODE -ne 0) { throw 'No se pudo verificar la firma de FIESTA.' }
}
if ($SignThumbprint) { Sign-FiestaFile (Join-Path $payload 'FIESTA.exe') }
& $Compiler "/DAppVersion=$Version" (Join-Path $PSScriptRoot 'installer/FIESTA.iss')
if ($LASTEXITCODE -ne 0) { throw 'Falló Inno Setup.' }
$artifact = Join-Path $PSScriptRoot "releases/FIESTA-Native-Setup-$Version.exe"
if ($SignThumbprint) { Sign-FiestaFile $artifact }
# A truncated Inno installer still gets a checksum; check its setup header first.
$stream = [IO.File]::OpenRead($artifact)
try {
    $tail = New-Object byte[] ([Math]::Min($stream.Length, 10MB))
    $stream.Seek(-$tail.Length, [IO.SeekOrigin]::End) | Out-Null
    $read = 0
    while ($read -lt $tail.Length) {
        $chunk = $stream.Read($tail, $read, $tail.Length - $read)
        if ($chunk -le 0) { break }
        $read += $chunk
    }
} finally { $stream.Dispose() }
if ($read -ne $tail.Length -or [Text.Encoding]::ASCII.GetString($tail).IndexOf('Inno Setup Setup Data') -lt 0) {
    throw 'El instalador quedó incompleto: falta la cabecera de Inno Setup. No se publicará.'
}
$digest = (Get-FileHash -LiteralPath $artifact -Algorithm SHA256).Hash.ToLowerInvariant()
[IO.File]::WriteAllText("$artifact.sha256", "$digest  $([IO.Path]::GetFileName($artifact))`n", [Text.Encoding]::ASCII)
Write-Host "Instalador listo: $artifact"
