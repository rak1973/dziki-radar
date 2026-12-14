[CmdletBinding()]
param([ValidatePattern('^3\.(11|12|13|14)$')][string]$PythonVersion = '3.14')

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Set-PrivateAcl {
    param([string]$Path, [switch]$Directory)
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Folder lub plik prywatny jest przekierowany. Instalacja zostala przerwana.'
    }
    # Read only the DACL. Audit rules need SeSecurityPrivilege.
    $acl = $item.GetAccessControl([Security.AccessControl.AccessControlSections]::Access)
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($rule in @($acl.Access)) {
        $acl.RemoveAccessRuleSpecific($rule)
    }
    $inherit = [Security.AccessControl.InheritanceFlags]::None
    if ($Directory) {
        $inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
    }
    foreach ($sid in @([Security.Principal.WindowsIdentity]::GetCurrent().User,
                       [Security.Principal.SecurityIdentifier]::new('S-1-5-18'))) {
        $rule = [Security.AccessControl.FileSystemAccessRule]::new(
            $sid, 'FullControl', $inherit, 'None', 'Allow'
        )
        $acl.AddAccessRule($rule)
    }
    try {
        $item.SetAccessControl($acl)
    } catch {
        throw ("Nie udalo sie ustawic uprawnien dostepu dla {0}: {1}" -f $item.Name, $_.Exception.Message)
    }
}

try {
    $local = [Environment]::GetFolderPath('LocalApplicationData')
    if (-not [IO.Path]::IsPathRooted($local) -or $local.StartsWith('\\')) {
        throw 'Nie znaleziono lokalnego katalogu profilu Windows.'
    }
    $root = Join-Path $local 'DzikiRadar'
    foreach ($sync in @($env:OneDrive, $env:OneDriveConsumer, $env:OneDriveCommercial)) {
        if ($sync -and $root.StartsWith($sync.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
            throw 'Katalog instalacji wskazuje folder synchronizowany przez OneDrive.'
        }
    }

    $application = Join-Path $root 'program'
    $data = Join-Path $root 'dane'
    $environment = Join-Path $root 'python'
    foreach ($directory in @($root, $application, $data, $environment)) {
        New-Item -ItemType Directory -Force -Path $directory | Out-Null
        Set-PrivateAcl $directory -Directory
    }
    foreach ($file in @((Join-Path $data 'sector_rotation.json'), (Join-Path $root 'fmp-key.dpapi'),
                       (Join-Path $data 'update.lock'))) {
        if (Test-Path -LiteralPath $file) { Set-PrivateAcl $file }
    }

    $files = @('radar_local.py', 'nyse_calendar.py', 'generate_sector_rotation.py', 'fmp_client.py',
               'sector_rotation.py', 'index.html', 'sector-rotation.html', 'sector-rotation.css',
               'sector-rotation.js', 'rotation-model.js', 'radar_data.json', 'analizy.json',
               'odkrywca.html', 'odkrywca.css', 'odkrywca.js', 'odkrywca_online.py',
               'odkrywca_margin.py', 'odkrywca_screening.py', 'odkrywca_identity.py', 'odkrywca_catalogue.py',
               'paumotu_integration.py', 'paumotu_probe.py', 'paumotu_recovery.py', 'paumotu_resolution.py',
               'paumotu_universe.py', 'paumotu_verify.py', 'dziki_analityk.py', 'dziki_analityk_sources.py',
               'document_context.py', 'finance_calculations.py', 'organic_growth.py',
               'organic_source_ranking.py', 'score_finance.py')
    foreach ($file in $files) {
        if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot $file) -PathType Leaf)) {
            throw "Brak pliku $file. Rozpakuj cala paczke ZIP i uruchom instalator z folderu."
        }
        $target = Join-Path $application $file
        if (Test-Path -LiteralPath $target) {
            $item = Get-Item -LiteralPath $target -Force
            if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw 'Plik programu wskazuje przekierowanie lub folder. Instalacja zostala przerwana.'
            }
        }
    }

    $python = Join-Path $environment 'Scripts\python.exe'
    $pythonw = Join-Path $environment 'Scripts\pythonw.exe'
    if ((-not (Test-Path -LiteralPath $python)) -or (-not (Test-Path -LiteralPath $pythonw))) {
        $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
        if (-not $launcher) { throw 'Brak launchera Python py.exe. Zainstaluj Python z python.org.' }
        & $launcher.Source "-$PythonVersion" --version
        if ($LASTEXITCODE -ne 0) { throw "Nie znaleziono Pythona $PythonVersion." }
        & $launcher.Source "-$PythonVersion" -m venv $environment
        if ($LASTEXITCODE -ne 0) { throw 'Nie udalo sie utworzyc lokalnego srodowiska Pythona.' }
    }
    & $python -B -c "import sys; sys.exit(sys.version_info < (3, 11))"
    if ($LASTEXITCODE -ne 0) { throw 'Lokalne srodowisko wymaga dzialajacego Pythona 3.11 lub nowszego.' }
    & $python -B -c @'
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
try:
    ZoneInfo('America/New_York')
except ZoneInfoNotFoundError:
    raise SystemExit(1) from None
'@
    if ($LASTEXITCODE -ne 0) {
        & $python -B -m pip --isolated install --disable-pip-version-check --index-url https://pypi.org/simple tzdata
        if ($LASTEXITCODE -ne 0) { throw 'Nie udalo sie zainstalowac pakietu tzdata.' }
        & $python -B -c "from zoneinfo import ZoneInfo; ZoneInfo('America/New_York')"
        if ($LASTEXITCODE -ne 0) { throw 'Nie mozna odczytac strefy czasowej Nowego Jorku.' }
    }

    foreach ($file in $files) {
        $target = Join-Path $application $file
        if ($file -in @('radar_data.json', 'analizy.json') -and (Test-Path -LiteralPath $target)) {
            continue
        }
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination $target -Force
    }
    Push-Location -LiteralPath $application
    try {
        & $python -B -c "import odkrywca_online"
        if ($LASTEXITCODE -ne 0) { throw 'Nie mozna uruchomic zainstalowanego modulu Odkrywca.' }
    } finally {
        Pop-Location
    }

    $desktop = [Environment]::GetFolderPath('DesktopDirectory')
    if (-not (Test-Path -LiteralPath $desktop -PathType Container)) {
        throw 'Nie znaleziono pulpitu biezacego uzytkownika.'
    }
    $shell = New-Object -ComObject WScript.Shell
    $script = Join-Path $application 'radar_local.py'
    foreach ($entry in @(
        @{Name = 'Dziki Radar'; Exe = $pythonw; Action = 'view'},
        @{Name = 'Dziki Odkrywca'; Exe = $python; Action = 'discovery'},
        @{Name = 'Aktualizuj Radar'; Exe = $python; Action = 'update'}
    )) {
        $shortcut = $shell.CreateShortcut((Join-Path $desktop ($entry.Name + '.lnk')))
        $shortcut.TargetPath = $entry.Exe
        $shortcut.Arguments = '-B "' + $script + '" ' + $entry.Action
        $shortcut.WorkingDirectory = $application
        $shortcut.Save()
    }
    Write-Host 'Gotowe. Na pulpicie znajdziesz skroty Dziki Radar, Dziki Odkrywca i Aktualizuj Radar.'
} catch {
    Write-Error ('Instalacja przerwana. ' + $_.Exception.Message) -ErrorAction Continue
    exit 1
}
