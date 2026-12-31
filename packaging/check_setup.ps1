$ErrorActionPreference = 'Stop'
$compiler = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'
if (!(Test-Path $compiler)) {
    choco install innosetup --yes --no-progress
    if ($LASTEXITCODE -ne 0 -or !(Test-Path $compiler)) { throw "Inno Setup 6 required" }
}
$version = python -c "from evoquant import __version__; print(__version__)"
if ($LASTEXITCODE -ne 0 -or !$version) { throw "Missing version" }
$sign = $env:EVO_SIGN_THUMBPRINT -or $env:EVO_SIGN_TIMESTAMP
if ($sign) {
    if (!$env:EVO_SIGN_THUMBPRINT -or !$env:EVO_SIGN_TIMESTAMP) { throw 'Incomplete signing configuration' }
    & "$PSScriptRoot/sign_windows.ps1" -File 'dist/EvoQuant/EvoQuant.exe' -Thumbprint $env:EVO_SIGN_THUMBPRINT -TimestampUrl $env:EVO_SIGN_TIMESTAMP
}
& $compiler "/DBuildVersion=$version" packaging/preview.iss
if ($LASTEXITCODE -ne 0) { throw "Installer compilation failed" }
$setup = "dist/EvoQuant-$version-setup-x64.exe"
if ($sign) {
    & "$PSScriptRoot/sign_windows.ps1" -File $setup -Thumbprint $env:EVO_SIGN_THUMBPRINT -TimestampUrl $env:EVO_SIGN_TIMESTAMP
}
$app = "$env:LOCALAPPDATA\Programs\EvoQuant"
$data = "$env:LOCALAPPDATA\EvoQuant\runs"
$link = Join-Path ([Environment]::GetFolderPath('Programs')) 'EvoQuant.lnk'
if ((Test-Path $app) -or (Test-Path $data) -or (Test-Path $link)) { throw "Requires clean runner" }
function Invoke-CheckedProcess($file, $arguments) {
    $p = Start-Process -FilePath $file -ArgumentList $arguments -PassThru -Wait
    if ($p.ExitCode -ne 0) { throw "$file failed with $($p.ExitCode)" }
}
$quiet = '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART'
New-Item -ItemType Directory -Path $data -Force | Out-Null
Set-Content "$data\keep.txt" 'preserve'
$history = "$data\studio2-managed\desktop-task-history.sqlite"
foreach ($attempt in 1,2) {
    Invoke-CheckedProcess $setup $quiet
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
    if ($shortcut.TargetPath -ne "$app\EvoQuant.exe" -or $shortcut.Arguments -ne "--workspace `"$data`"") { throw "Invalid shortcut" }
    $receipt = "$PWD\receipts\installed-$attempt.txt"
    # Keep the first installation's real ledger intact. Exercise a fresh
    # paper account and learning budget on the second installation.
    $workspace = $data
    if ($attempt -eq 2) {
        if ((Get-FileHash $history -Algorithm SHA256).Hash -ne $historyHash) { throw "History changed on reinstall" }
        $workspace = "$data\second-check"
    }
    Invoke-CheckedProcess $shortcut.TargetPath "--workspace `"$workspace`" --self-test --with-cgk --receipt `"$receipt`""
    if ($attempt -eq 1) { $historyHash = (Get-FileHash $history -Algorithm SHA256).Hash }
    if ((Get-Content $receipt -Raw) -notmatch 'Studio2 native bridge PASS:') { throw "Invalid installed application receipt" }
}
Invoke-CheckedProcess "$app\unins000.exe" $quiet
if ((Test-Path "$app\EvoQuant.exe") -or (Test-Path $link) -or (Get-Content "$data\keep.txt") -ne 'preserve') { throw 'Uninstall failed' }
if ((Get-FileHash $history -Algorithm SHA256).Hash -ne $historyHash) { throw "History changed on uninstall" }
$hash = (Get-FileHash $setup -Algorithm SHA256).Hash.ToLowerInvariant()
"$hash  $(Split-Path $setup -Leaf)" | Set-Content -Encoding ascii dist/SETUP-SHA256.txt
Write-Host "::notice::Verified install, reinstall, uninstall and preserved history. SHA256 $hash"
