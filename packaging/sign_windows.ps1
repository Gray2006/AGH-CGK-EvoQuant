#Requires -Version 7.0
# Sign a new Windows build with a trusted certificate in the user's personal store.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$File,
    [Parameter(Mandatory)][ValidatePattern('^[a-fA-F0-9]{40}$')][string]$Thumbprint,
    [Parameter(Mandatory)][ValidatePattern('^https://[^\s]+$')][string]$TimestampUrl
)
$ErrorActionPreference = 'Stop'
$target = Get-Item -LiteralPath $File
if ($target.Extension -ne '.exe' -or $target.LinkType) { throw 'Expected an executable file' }
if ((Get-AuthenticodeSignature -LiteralPath $target.FullName).Status -ne 'NotSigned') {
    throw 'Refusing to overwrite an existing signature'
}
$cert = Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert | Where-Object Thumbprint -eq $Thumbprint
if (!$cert -or !$cert.HasPrivateKey -or !$cert.Verify()) { throw 'Trusted code signing certificate required' }
$tool = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\signtool.exe" |
    Sort-Object FullName -Descending | Select-Object -First 1
if (!$tool) { throw 'Windows SDK signing tool required' }
$copy = Join-Path $target.DirectoryName ("sign-" + [guid]::NewGuid() + ".exe")
try {
    [IO.File]::Copy($target.FullName, $copy)
    & $tool.FullName sign /sha1 $Thumbprint /fd SHA256 /tr $TimestampUrl /td SHA256 $copy
    if ($LASTEXITCODE -ne 0) { throw 'Signing failed' }
    & $tool.FullName verify /pa /all /tw $copy
    if ($LASTEXITCODE -ne 0) { throw 'Signature verification failed' }
    $signed = Get-AuthenticodeSignature -LiteralPath $copy
    if ($signed.Status -ne 'Valid' -or $signed.SignerCertificate.Thumbprint -ne $Thumbprint -or !$signed.TimeStamperCertificate) {
        throw 'Unexpected publisher or missing timestamp'
    }
    [IO.File]::Move($copy, $target.FullName, $true)
} finally {
    if (Test-Path -LiteralPath $copy) { Remove-Item -LiteralPath $copy }
}
