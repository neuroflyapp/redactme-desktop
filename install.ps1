[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $Anwendung,
    [Parameter(Mandatory)] [ValidatePattern('^\d+\.\d+\.\d+$')] [string] $Version
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression.FileSystem
$project = $PSScriptRoot
$work = (Resolve-Path -LiteralPath (Join-Path $project '.build')).Path
$incoming = (Resolve-Path -LiteralPath $Anwendung).Path
$software = Join-Path $project 'Software'
$manifestName = '.redactme-install.json'

function Assert-Directory {
    param([string] $Path, [string] $Parent)
    $item = Get-Item -LiteralPath $Path -Force
    if (!$item.PSIsContainer -or
        !$item.FullName.StartsWith($Parent + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Unerwarteter Installationspfad: $Path"
    }
    while ($item.FullName -ne $Parent) {
        if ($item.LinkType -in @('Junction', 'SymbolicLink')) {
            throw "Der Installationspfad enthält eine Verzeichnisverknüpfung: $($item.FullName)"
        }
        $item = $item.Parent
    }
}

function Move-DirectoryAtomically {
    param([string] $From, [string] $To)
    Assert-Directory $From $project
    Assert-Directory (Split-Path $To -Parent) $project
    if (Test-Path -LiteralPath $To) { throw "Das Ziel des Verzeichniswechsels existiert bereits: $To" }
    # Eine Verzeichnisumbenennung auf demselben Laufwerk, ohne Kopieren und anschliessendes Löschen.
    foreach ($attempt in 1..4) {
        try {
            [IO.Directory]::Move($From, $To)
            return
        } catch {
            if ($attempt -eq 4 -or !(Test-Path -LiteralPath $From) -or (Test-Path -LiteralPath $To)) { throw }
            Start-Sleep -Milliseconds (200 * $attempt)
        }
    }
}

function Relative-Entries {
    param([string] $Directory)
    foreach ($entry in (Get-ChildItem -LiteralPath $Directory -Recurse -Force)) {
        if ($entry.LinkType -in @('Junction', 'SymbolicLink')) {
            throw "Der Anwendungsordner enthält eine Verzeichnis- oder Dateiverknüpfung: $($entry.FullName)"
        }
        # Ohne GetRelativePath, damit das Skript auch unter Windows PowerShell 5.1 läuft.
        $relative = $entry.FullName.Substring($Directory.TrimEnd('\').Length + 1)
        [pscustomobject]@{ Item = $entry; Relative = $relative }
    }
}

function Managed-Paths {
    param([string] $Directory)
    $paths = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    $stamp = Join-Path $Directory $manifestName
    if (Test-Path -LiteralPath $stamp -PathType Leaf) {
        $saved = Get-Content -LiteralPath $stamp -Raw -Encoding utf8 | ConvertFrom-Json
        foreach ($path in $saved.files) { [void] $paths.Add($path) }
        [void] $paths.Add($manifestName)
        return ,$paths
    }

    # The first installation was unpacked by hand. Identify it using its executable.
    $installedHash = (Get-FileHash -LiteralPath (Join-Path $Directory 'RedactMe.exe')).Hash
    $archives = Get-ChildItem -LiteralPath (Join-Path $project 'dist') -Filter 'RedactMe-*-Windows-x64.zip' -File -ErrorAction SilentlyContinue
    foreach ($archive in $archives) {
        $zip = [IO.Compression.ZipFile]::OpenRead($archive.FullName)
        try {
            $binary = $zip.GetEntry('RedactMe/RedactMe.exe')
            if (!$binary) { continue }
            $stream = $binary.Open()
            try { $archiveHash = (Get-FileHash -InputStream $stream).Hash } finally { $stream.Dispose() }
            if ($archiveHash -ne $installedHash) { continue }
            foreach ($entry in $zip.Entries) {
                if ($entry.FullName.StartsWith('RedactMe/', [StringComparison]::Ordinal)) {
                    $relative = $entry.FullName.Substring(9).TrimEnd('/').Replace('/', '\')
                    if ($relative) { [void] $paths.Add($relative) }
                }
            }
            return ,$paths
        } finally {
            $zip.Dispose()
        }
    }
    throw 'Die manuell installierte Vorversion konnte keinem lokalen Paket zugeordnet werden.'
}

Assert-Directory $work $project
Assert-Directory $incoming $work
if ((Split-Path $incoming -Leaf) -ne 'RedactMe' -or
    !(Test-Path -LiteralPath (Join-Path $incoming 'RedactMe.exe') -PathType Leaf) -or
    !(Test-Path -LiteralPath (Join-Path $incoming 'resources') -PathType Container)) {
    throw 'Der vorbereitete Anwendungsordner ist unvollständig.'
}
New-Item -ItemType Directory -Path $software -Force | Out-Null
Assert-Directory $software $project
$installed = Join-Path $software 'RedactMe'
$nonce = [Guid]::NewGuid().ToString('N')
$backup = Join-Path $work "vorversion-$nonce"
$report = Join-Path $work "installationstest-$nonce.json"
$lock = [IO.File]::Open((Join-Path $work 'installation.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
try {
    $newEntries = @(Relative-Entries $incoming)
    $stamp = @{ version = $Version; files = @($newEntries.Relative | Where-Object { $_ -ne $manifestName }) }
    $preparedStamp = Join-Path $incoming $manifestName
    if (Test-Path -LiteralPath $preparedStamp -PathType Leaf) {
        $prepared = Get-Content -LiteralPath $preparedStamp -Raw -Encoding utf8 | ConvertFrom-Json
        $expected = [Collections.Generic.HashSet[string]]::new([string[]]@($prepared.files), [StringComparer]::OrdinalIgnoreCase)
        if ($prepared.version -ne $Version -or !$expected.SetEquals([string[]]$stamp.files)) {
            throw 'Der vorbereitete Anwendungsordner stimmt nicht mit seinem Installationsverzeichnis überein.'
        }
    }
    $stamp | ConvertTo-Json -Compress | Set-Content -LiteralPath (Join-Path $incoming $manifestName) -Encoding utf8
    $additional = @()
    if (Test-Path -LiteralPath $installed) {
        Assert-Directory $installed $software
        $managed = Managed-Paths $installed
        $additional = @(Relative-Entries $installed | Where-Object { !$managed.Contains($_.Relative) })
    }
    if (Get-Process -Name RedactMe -ErrorAction SilentlyContinue) {
        throw 'RedactMe ist geöffnet. Bitte die Anwendung vor der Aktualisierung regulär schliessen.'
    }
    $movedPrevious = $false
    $placed = $false
    try {
        if (Test-Path -LiteralPath $installed) {
            Move-DirectoryAtomically $installed $backup
            $movedPrevious = $true
        }
        Move-DirectoryAtomically $incoming $installed
        $placed = $true
        $exe = Join-Path $installed 'RedactMe.exe'
        $argsForTest = '--pruefen "' + $report + '"'
        $test = Start-Process -FilePath $exe -ArgumentList $argsForTest -WindowStyle Hidden -PassThru
        if (!$test.WaitForExit(900000)) {
            # Only this synthetic installation test and its own child processes.
            & taskkill.exe /PID $test.Id /T /F | Out-Null
            $test.WaitForExit()
            throw 'Der Installationstest hat das Zeitlimit erreicht.'
        }
        if ($test.ExitCode -ne 0 -or !(Test-Path -LiteralPath $report -PathType Leaf)) {
            if (Test-Path -LiteralPath $report) { Get-Content -LiteralPath $report -Encoding utf8 }
            throw 'Der Installationstest ist fehlgeschlagen.'
        }
        if ($additional.Count) {
            $preserved = Join-Path $software ("Erhalten-" + $nonce.Substring(0, 8))
            foreach ($entry in $additional) {
                $target = Join-Path $preserved $entry.Relative
                if ($entry.Item.PSIsContainer) {
                    New-Item -ItemType Directory -Path $target -Force | Out-Null
                } else {
                    New-Item -ItemType Directory -Path (Split-Path $target -Parent) -Force | Out-Null
                    Copy-Item -LiteralPath (Join-Path $backup $entry.Relative) -Destination $target
                }
            }
            Write-Host "Zusätzliche Dateien wurden aufbewahrt in $preserved"
        }
    } catch {
        $installError = $_
        try {
            if ($placed) { Move-DirectoryAtomically $installed $incoming }
            if ($movedPrevious) { Move-DirectoryAtomically $backup $installed }
        } catch {
            throw "Installation fehlgeschlagen: $($installError.Exception.Message). Wiederherstellung blockiert: $($_.Exception.Message). Sicherung: $backup"
        }
        throw $installError
    }
    if ($movedPrevious) {
        try {
            Assert-Directory $backup $work
            Remove-Item -LiteralPath $backup -Recurse -Force
        } catch {
            Write-Warning "Die Installation ist geprüft. Ein Teil der Vorversion liegt noch unter $backup."
        }
    }
    Get-Content -LiteralPath $report -Encoding utf8 | Write-Host
    Write-Output $installed
} finally {
    $lock.Dispose()
}
