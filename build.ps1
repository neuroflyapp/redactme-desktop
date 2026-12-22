[CmdletBinding()]
param(
    [switch] $NurAnwendung,
    [switch] $Zip,
    [string] $Vorbereitet,
    [ValidatePattern('^(standard|[0-9a-fA-F]{32})$')]
    [string] $Zwischenspeicher = 'standard'
)

$ErrorActionPreference = 'Stop'
$project = $PSScriptRoot
$python = Join-Path $project '.venv\Scripts\python.exe'
$assets = Join-Path $project 'resources'
$build = Join-Path $project ('.build\' + $Zwischenspeicher)
$output = Join-Path $build ('app-' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
$release = Join-Path $project 'dist'
New-Item -ItemType Directory -Path $build -Force | Out-Null
$buildLock = [IO.File]::Open((Join-Path $build 'build.lock'), 'OpenOrCreate', 'ReadWrite', 'None')

function Copy-RuntimeDirectory {
    param([string] $From, [string] $To, [string[]] $Except = @())
    $copy = @($From, $To, '/E', '/MT:8', '/R:1', '/W:1', '/NFL', '/NDL', '/NJH', '/NJS', '/NP')
    if ($Except.Count) {
        $copy += @('/XD') + $Except
    }
    & robocopy.exe @copy
    if ($LASTEXITCODE -ge 8) { throw "Vorbereitung der Offline-Komponenten: $LASTEXITCODE" }
}

Push-Location -LiteralPath $project
try {
    if ($Vorbereitet) {
        if ($NurAnwendung -or $Zip) { throw '-Vorbereitet dient der Installation eines vorhandenen Builds.' }
        $application = (Resolve-Path -LiteralPath $Vorbereitet).Path
        $stamp = Get-Content -LiteralPath (Join-Path $application '.redactme-install.json') -Raw -Encoding utf8 |
            ConvertFrom-Json
        $version = & $python -c 'from redactme import __version__; print(__version__)'
        if ($LASTEXITCODE -ne 0 -or $stamp.version -ne $version) {
            throw 'Der vorbereitete Build stimmt nicht mit der aktuellen Programmversion überein.'
        }
        & (Join-Path $project 'install.ps1') -Anwendung $application -Version $version
        return
    }
    $options = @(
        '--windowed', '--onedir', '--noupx', '--name', 'RedactMe',
        '--copy-metadata', 'spacy', '--copy-metadata', 'thinc', '--collect-all', 'rapidocr',
        '--collect-data', 'tkinterdnd2',
        '--workpath', (Join-Path $build 'work'), '--specpath', $build, '--distpath', $output,
        (Join-Path $project 'Start.pyw')
    )
    & $python -m PyInstaller @options
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller: $LASTEXITCODE" }
    $application = Join-Path $output 'RedactMe'
    if ($NurAnwendung) {
        Write-Output $application
        return
    }
    $tesseract = Join-Path $assets 'tesseract\tesseract.exe'
    $office = Get-ChildItem -LiteralPath (Join-Path $assets 'office') -Recurse -Filter 'soffice.com' |
        Select-Object -First 1
    if ((-not (Test-Path -LiteralPath $tesseract)) -or (-not $office)) {
        throw 'OCR- oder Word-Komponente fehlt im Ordner resources.'
    }
    $runtime = Join-Path $application 'resources'
    Copy-RuntimeDirectory (Join-Path $assets 'tesseract') (Join-Path $runtime 'tesseract')
    Copy-RuntimeDirectory (Join-Path $assets 'models') (Join-Path $runtime 'models')
    $officeRoot = $office.Directory.Parent.FullName
    $extras = @((Join-Path $officeRoot 'help'))
    $extras += Get-ChildItem -LiteralPath (Join-Path $officeRoot 'share\extensions') -Directory -Filter 'dict-*' |
        Where-Object { $_.Name -notin @('dict-de', 'dict-en') } | Select-Object -ExpandProperty FullName
    Copy-RuntimeDirectory $officeRoot (Join-Path $runtime 'office\LibreOffice') $extras
    'README.md','LICENSE','GRUNDKONZEPT.md','RECHERCHE.md','DRITTANBIETER.md' | ForEach-Object {
        Copy-Item -LiteralPath (Join-Path $project $_) -Destination $application
    }
    $version = & $python -c 'from redactme import __version__; print(__version__)'
    if ($LASTEXITCODE -ne 0) { throw 'Programmversion konnte nicht gelesen werden.' }
    if ($Zip) {
        $archive = Join-Path $build "RedactMe-$version-Windows-x64.zip"
        $archiver = Join-Path $env:ProgramFiles '7-Zip\7z.exe'
        Push-Location -LiteralPath $output
        try {
            & $archiver a -tzip -mx=3 -bd $archive 'RedactMe'
            if ($LASTEXITCODE -ne 0) { throw "7-Zip: $LASTEXITCODE" }
        } finally {
            Pop-Location
        }
    }
    $installed = & (Join-Path $project 'install.ps1') -Anwendung $application -Version $version
    if ($Zip) {
        New-Item -ItemType Directory -Path $release -Force | Out-Null
        Move-Item -LiteralPath $archive -Destination (Join-Path $release (Split-Path $archive -Leaf)) -Force
    }
    if (!(Get-ChildItem -LiteralPath $output -Force | Select-Object -First 1)) {
        Remove-Item -LiteralPath $output
    }
    Write-Output $installed
} finally {
    Pop-Location
    $buildLock.Dispose()
}
