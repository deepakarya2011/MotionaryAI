# Vendor PixiJS, Three.js and GSAP into core/js/vendor/ for offline Qt WebEngine use.
#
# Why this exists: the preview and the Playwright renderer load local files only, and
# the application must work without an internet connection - a CDN <script src> would
# break rendering offline. This script downloads the exact UMD builds once and copies
# them into the repository so they ship with the app.
#
# Usage:  powershell -ExecutionPolicy Bypass -File tools\vendor_scene_libs.ps1
param(
    [string]$TempDir = (Join-Path $env:TEMP "mf_vendor")
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$vendor = Join-Path $root "core\js\vendor"
New-Item -ItemType Directory -Force -Path $vendor | Out-Null

# name = npm package@version ; file = path inside the package
$libs = @(
    @{ name = "pixi";  package = "pixi.js@7.4.3";   file = "dist/pixi.min.js";        out = "pixi.min.js" },
    @{ name = "three"; package = "three@0.160.1";   file = "build/three.min.js";      out = "three.min.js" },
    @{ name = "gsap";  package = "gsap@3.12.5";     file = "dist/gsap.min.js";        out = "gsap.min.js" }
)

Push-Location $TempDir -ErrorAction SilentlyContinue
if (-not (Test-Path $TempDir)) { New-Item -ItemType Directory -Force -Path $TempDir | Out-Null; Push-Location $TempDir }
try {
    foreach ($lib in $libs) {
        $target = Join-Path $vendor $lib.out
        if (Test-Path $target) {
            Write-Host "exists: $($lib.out) ($([math]::Round((Get-Item $target).Length / 1KB)) KB)"
            continue
        }
        Write-Host "fetching $($lib.package) ..."
        & npm pack $lib.package --silent | Out-Null
        $tgz = Get-ChildItem -Filter "*.tgz" | Where-Object { $_.Name -like ($lib.package.Split('@')[0] + "-*") } | Select-Object -First 1
        if (-not $tgz) { throw "npm pack produced no archive for $($lib.package)" }
        $unpack = Join-Path $TempDir "unpack_$($lib.name)"
        New-Item -ItemType Directory -Force -Path $unpack | Out-Null
        & tar -xzf $tgz.FullName -C $unpack
        $source = Join-Path $unpack ("package/" + $lib.file)
        if (-not (Test-Path $source)) { throw "missing $($lib.file) in $($lib.package)" }
        Copy-Item $source $target -Force
        Write-Host "installed $($lib.out) ($([math]::Round((Get-Item $target).Length / 1KB)) KB)"
    }
}
finally {
    Pop-Location -ErrorAction SilentlyContinue
}

# A manifest so the app can show which versions are bundled.
$manifest = @{
    generated = (Get-Date).ToString("s")
    libraries = @{}
}
foreach ($lib in $libs) {
    $path = Join-Path $vendor $lib.out
    if (Test-Path $path) {
        $manifest.libraries[$lib.name] = @{
            package = $lib.package
            file = $lib.out
            bytes = (Get-Item $path).Length
        }
    }
}
$manifest | ConvertTo-Json -Depth 4 | Set-Content (Join-Path $vendor "versions.json") -Encoding UTF8
Write-Host "done -> $vendor"
