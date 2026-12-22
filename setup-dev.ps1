[CmdletBinding()]
param([switch] $NurPruefen)

$ErrorActionPreference = 'Stop'
$project = $PSScriptRoot
$root = Join-Path $project 'resources'
$cache = Join-Path $project '.downloads'
$python = Join-Path $project '.venv\Scripts\python.exe'
$checkPython = 'import struct,sys,tkinter; assert sys.version_info[:2] == (3,12) and struct.calcsize("P")==8'

$assetList = @{
    'tesseract.exe' = @{
        sha = 'BEE9E3434BD94FD65387D9BE28CD467A41F61B1275383B55B0F59A1331270AE4'
        urls = @('https://github.com/tesseract-ocr/tesseract/releases/download/5.5.3/tesseract-ocr-w64-setup-5.5.3.20260724.exe')
    }
    'deu.traineddata' = @{
        sha = '8407331D6AA0229DC927685C01A7938FC5A641D1A9524F74838CDAC599F0D06E'
        urls = @('https://raw.githubusercontent.com/tesseract-ocr/tessdata_best/4.1.0/deu.traineddata')
    }
    'eng.traineddata' = @{
        sha = '8280AED0782FE27257A68EA10FE7EF324CA0F8D85BD2FD145D1C2B560BCB66BA'
        urls = @('https://raw.githubusercontent.com/tesseract-ocr/tessdata_best/4.1.0/eng.traineddata')
    }
    'de_core_news_sm.zip' = @{
        sha = 'FEC69FEC52B1780F2D269D5AF7582A5E28028738BD3190532459AEB473BFA3E7'
        urls = @('https://github.com/explosion/spacy-models/releases/download/de_core_news_sm-3.8.0/de_core_news_sm-3.8.0-py3-none-any.whl')
    }
    'en_core_web_sm.zip' = @{
        sha = '1932429DB727D4BFF3DEED6B34CFC05DF17794F4A52EEB26CF8928F7C1A0FB85'
        urls = @('https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl')
    }
    'det.onnx' = @{
        sha = '4D97C44A20D30A81AAD087D6A396B08F786C4635742AFC391F6621F5C6AE78AE'
        urls = @('https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/det/ch_PP-OCRv5_det_mobile.onnx')
    }
    'rec.onnx' = @{
        sha = 'B20BD37C168A570F583AFBC8CD7925603890EFBCDC000A59E22C269D160B5F5A'
        urls = @('https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/rec/latin_PP-OCRv5_rec_mobile.onnx')
    }
    'lessmsi.zip' = @{
        sha = '5B4E187E74B184AD3A63CCF06C3D17DAE2B8C4B6C298A996DBD51A9F6DB29D21'
        urls = @('https://github.com/activescott/lessmsi/releases/download/v2.12.9/lessmsi-v2.12.9.zip')
    }
    'LibreOffice.msi' = @{
        sha = '0E6918C273EABBDBBD800EE0DACBBF130A14C13C2E4CEC861B06DD59E015BF94'
        urls = @(
            'https://download.documentfoundation.org/libreoffice/stable/26.8.3/win/x86_64/LibreOffice_26.8.3_Win_x86-64.msi',
            'https://downloadarchive.documentfoundation.org/libreoffice/old/26.8.3.1/win/x86_64/LibreOffice_26.8.3.1_Win_x86-64.msi'
        )
    }
}

function Matches-Hash {
    param([string] $Path, [string] $Name)
    return (Test-Path -LiteralPath $Path -PathType Leaf) -and
        ((Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -eq $assetList[$Name].sha)
}

function Get-Asset {
    param([string] $Name)
    $target = Join-Path $cache $Name
    if (Matches-Hash $target $Name) { return $target }
    $temporary = Join-Path $cache ("download-" + [Guid]::NewGuid().ToString('N'))
    try {
        foreach ($url in $assetList[$Name].urls) {
            Write-Host "Lade $Name"
            & curl.exe --fail --silent --show-error --location --retry 2 --connect-timeout 20 --output $temporary $url
            if ($LASTEXITCODE -eq 0 -and (Matches-Hash $temporary $Name)) {
                Move-Item -LiteralPath $temporary -Destination $target -Force
                return $target
            }
        }
        throw "Für $Name war kein Download mit der hinterlegten SHA-256-Prüfsumme verfügbar."
    } finally {
        if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary }
    }
}

function Test-Resources {
    param([string] $Directory)
    $required = @(
        'tesseract\tesseract.exe', 'tesseract\libtesseract-5.dll',
        'models\de_core_news_sm\de_core_news_sm-3.8.0\config.cfg',
        'models\en_core_web_sm\en_core_web_sm-3.8.0\config.cfg'
    )
    foreach ($relative in $required) {
        if (!(Test-Path -LiteralPath (Join-Path $Directory $relative) -PathType Leaf)) { return $false }
    }
    $office = Get-ChildItem -LiteralPath (Join-Path $Directory 'office') -Recurse -File -Filter 'soffice.com' -ErrorAction SilentlyContinue | Select-Object -First 1
    return ($null -ne $office) -and
        (Test-Path -LiteralPath (Join-Path $office.Directory.FullName 'vcruntime140.dll') -PathType Leaf) -and
        (Matches-Hash (Join-Path $Directory 'tesseract\tessdata\deu.traineddata') 'deu.traineddata') -and
        (Matches-Hash (Join-Path $Directory 'tesseract\tessdata\eng.traineddata') 'eng.traineddata') -and
        (Matches-Hash (Join-Path $Directory 'models\rapidocr\det.onnx') 'det.onnx') -and
        (Matches-Hash (Join-Path $Directory 'models\rapidocr\rec.onnx') 'rec.onnx')
}

if (!$NurPruefen) {
    if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
        $starter = Get-Command python.exe -ErrorAction SilentlyContinue | Select-Object -First 1
        $starterArgs = @()
        if ($starter -and $starter.Source -notlike '*\WindowsApps\*') {
            & $starter.Source -c $checkPython 2>$null
            if ($LASTEXITCODE -ne 0) { $starter = $null }
        } else {
            $starter = $null
        }
        if (!$starter) {
            $starter = Get-Command py.exe -ErrorAction SilentlyContinue | Select-Object -First 1
            $starterArgs = @('-3.12')
        }
        if (!$starter) { throw 'Python 3.12 x64 mit Tk muss aufrufbar sein.' }
        & $starter.Source @starterArgs -m venv (Join-Path $project '.venv')
        if ($LASTEXITCODE -ne 0) { throw 'Die virtuelle Python-Umgebung konnte nicht eingerichtet werden.' }
    }
    & $python -c $checkPython
    if ($LASTEXITCODE -ne 0) { throw 'Die Entwicklungsumgebung benötigt Python 3.12 x64 mit Tk.' }
    & $python -m pip install --only-binary=:all: -r (Join-Path $project 'requirements-lock.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Python-Abhängigkeiten konnten nicht eingerichtet werden.' }

    if (!(Test-Resources $root)) {
        if (Test-Path -LiteralPath $root) {
            throw 'Der Ordner resources ist unvollständig. Für einen Neuaufbau einen frischen Checkout verwenden.'
        }
        $zip = Join-Path $env:ProgramFiles '7-Zip\7z.exe'
        if (!(Test-Path -LiteralPath $zip -PathType Leaf)) { throw '7-Zip x64 wird für das Entpacken benötigt.' }
        $job = Join-Path $cache ("ressourcen-" + [Guid]::NewGuid().ToString('N'))
        $stage = Join-Path $job 'resources'
        $ocr = Join-Path $stage 'tesseract'
        $models = Join-Path $stage 'models'
        $rapid = Join-Path $models 'rapidocr'
        $office = Join-Path $stage 'office'
        $unpacker = Join-Path $job 'lessmsi'
        New-Item -ItemType Directory -Path $ocr,$rapid,$office -Force | Out-Null
        & $zip x (Get-Asset 'tesseract.exe') "-o$ocr" -y '*.dll' 'tesseract.exe' 'tessdata/*' 'LICENSE*' 'COPYING*' 'AUTHORS*'
        if ($LASTEXITCODE -ne 0) { throw 'Tesseract konnte nicht entpackt werden.' }
        foreach ($language in 'deu','eng') {
            $name = "$language.traineddata"
            Copy-Item -LiteralPath (Get-Asset $name) -Destination (Join-Path $ocr "tessdata\$name") -Force
        }
        foreach ($model in 'de_core_news_sm','en_core_web_sm') {
            & $zip x (Get-Asset "$model.zip") "-o$models" -y "$model/*"
            if ($LASTEXITCODE -ne 0) { throw "Sprachmodell $model konnte nicht entpackt werden." }
        }
        foreach ($file in 'det.onnx','rec.onnx') {
            Copy-Item -LiteralPath (Get-Asset $file) -Destination (Join-Path $rapid $file)
        }
        Expand-Archive -LiteralPath (Get-Asset 'lessmsi.zip') -DestinationPath $unpacker
        $lessmsi = Get-ChildItem -LiteralPath $unpacker -Recurse -File -Filter 'lessmsi.exe' | Select-Object -First 1
        if (!$lessmsi) { throw 'Das MSI-Entpackwerkzeug ist unvollständig.' }
        & $lessmsi.FullName x (Get-Asset 'LibreOffice.msi') ($office + '\') | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'LibreOffice konnte nicht entpackt werden.' }
        Copy-Item -Path (Join-Path $office 'SourceDir\System64\*.dll') -Destination (Join-Path $office 'SourceDir\LibreOffice\program')
        if (!(Test-Resources $stage)) { throw 'Die entpackten Offline-Komponenten sind unvollständig.' }
        $verified = (Resolve-Path -LiteralPath $stage).Path
        if (!$verified.StartsWith($project + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
            throw 'Das Ressourcenverzeichnis liegt ausserhalb des Projekts.'
        }
        Move-Item -LiteralPath $verified -Destination $root
    }
}

if (!(Test-Path -LiteralPath $python -PathType Leaf) -or !(Test-Resources $root)) {
    throw 'Entwicklungsumgebung oder Offline-Komponenten fehlen.'
}
& $python -m pip check
if ($LASTEXITCODE -ne 0) { throw 'Python-Abhängigkeiten sind inkonsistent.' }
Write-Output 'Entwicklungsumgebung und Offline-Komponenten sind vorhanden.'
