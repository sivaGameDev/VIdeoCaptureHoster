# Builds the release: tests, CaptureStream.exe, a check of that exe, then the zip and its checksum in release\.
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1
param([string]$Python = "")
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot
Set-Location $root
if (-not $Python) { $Python = if (Test-Path ".venv\Scripts\python.exe") { ".venv\Scripts\python.exe" } else { "python" } }
function Assert-Ok($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed (exit $LASTEXITCODE)" } }

$version = & $Python -c "from version import VERSION; print(VERSION)"
Assert-Ok "Reading the version"
Write-Host "CaptureStream $version"
if (Test-Path "oauth_client.json") { Write-Host "Google sign-in: built in" }
else { Write-Warning "No oauth_client.json: this build asks users for their own Google project (docs\google-verification.md)" }
& $Python -m unittest discover -s tests
Assert-Ok "The tests"

# PyInstaller writes its progress to stderr, which Windows PowerShell would take for an error
$ErrorActionPreference = "Continue"
& $Python -m PyInstaller --noconfirm --log-level WARN --distpath build\dist --workpath build\work packaging\CaptureStream.spec
$ErrorActionPreference = "Stop"
Assert-Ok "PyInstaller"

$report = Join-Path $root "build\self-test.txt"
Remove-Item $report -ErrorAction SilentlyContinue
$p = Start-Process "build\dist\CaptureStream.exe" "--self-test `"$report`"" -PassThru
if (-not $p.WaitForExit(120000)) { $p.Kill(); throw "The built exe did not finish its self-test" }
Get-Content $report
if ((Get-Content $report)[-1] -ne "PASSED") { throw "The built exe did not pass its self-test" }
$said = & "build\dist\capturestream-cli.exe" --version
if ($said -ne "capturestream-cli $version") { throw "The command line program does not start: $said" }

$name = "CaptureStream-$version-windows-x64"
$folder = "build\$name"
if (Test-Path $folder) { Remove-Item $folder -Recurse -Force }
New-Item -ItemType Directory -Force $folder, "release" | Out-Null
Copy-Item "build\dist\CaptureStream.exe", "build\dist\capturestream-cli.exe", "LICENSE", "THIRD-PARTY-NOTICES.md" $folder
Copy-Item "packaging\README.txt" $folder
Copy-Item "licenses" $folder -Recurse
# made with Python: Windows PowerShell writes backslashes into zips and Windows line ends into the checksum file
& $Python -c "import hashlib, shutil, sys; n = sys.argv[1]; z = shutil.make_archive('release/' + n, 'zip', 'build', n); h = hashlib.sha256(open(z, 'rb').read()).hexdigest(); open(z + '.sha256', 'w', newline='').write(h + '  ' + n + '.zip' + chr(10))" $name
Assert-Ok "Making the zip"
Get-ChildItem "release\$name*" | Select-Object Name, Length
