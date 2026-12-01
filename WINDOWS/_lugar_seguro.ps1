# Lo usa _lugar_seguro.bat. Solo texto ASCII: PowerShell 5 lee mal los acentos de un .ps1 sin BOM.
# Codigo de salida: 0 = la carpeta ya esta en la carpeta segura; 1 = copiada a -Destino; 2 = error.
param(
    [Parameter(Mandatory = $true)][string]$App,
    [Parameter(Mandatory = $true)][string]$Seguro,
    [Parameter(Mandatory = $true)][string]$Destino
)
$ErrorActionPreference = 'Stop'

function Quitar-Marca([string]$Carpeta) {
    # Marca "descargado de internet" (Mark of the Web): sin ella los .bat no muestran el aviso de SmartScreen.
    Get-ChildItem -LiteralPath $Carpeta -Recurse -File -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -notlike '*\.venv\*' } |
        Unblock-File -ErrorAction SilentlyContinue
}

try {
    $app = (Resolve-Path -LiteralPath $App).ProviderPath.TrimEnd('\')
    $seguro = $Seguro.TrimEnd('\') + '\'
    if (($app + '\').StartsWith($seguro, [StringComparison]::OrdinalIgnoreCase)) {
        Quitar-Marca $app
        exit 0
    }
    Write-Host 'El bot trabaja desde una carpeta segura (no desde Descargas, Escritorio, Documentos ni OneDrive).'
    Write-Host "Lo copio a: $Destino"
    New-Item -ItemType Directory -Force -Path $Destino | Out-Null
    robocopy $app $Destino /E /XD .venv __pycache__ .git .pytest_cache /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy no pudo copiar la carpeta (codigo $LASTEXITCODE)" }
    Quitar-Marca $Destino
    exit 1
} catch {
    Write-Host ''
    Write-Host 'No se pudo preparar la carpeta del bot:'
    Write-Host $_
    exit 2
}
