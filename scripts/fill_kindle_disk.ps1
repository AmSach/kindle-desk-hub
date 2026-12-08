param(
    [Parameter(Mandatory=$true)]
    [string]$KindleDriveRoot,
    [int]$LeaveFreeMB = 75
)

$normalizedRoot = $KindleDriveRoot.TrimEnd('\')
if (-not (Test-Path "$normalizedRoot\documents")) {
    Write-Error "Target '$normalizedRoot' does not look like a Kindle drive (missing documents folder)."
    exit 1
}

$driveLetter = $normalizedRoot.Substring(0, 1)
$volume = Get-Volume -DriveLetter $driveLetter
$freeBytes = [int64]$volume.SizeRemaining
$targetFreeBytes = [int64]$LeaveFreeMB * 1MB
$bytesToFill = $freeBytes - $targetFreeBytes

if ($bytesToFill -le 0) {
    Write-Host "Kindle drive already has $([math]::Round($freeBytes / 1MB, 1)) MB free (<= $LeaveFreeMB MB). No filler needed." -ForegroundColor Green
    exit 0
}

$fillDir = Join-Path $normalizedRoot "fill_disk"
New-Item -ItemType Directory -Force -Path $fillDir | Out-Null
$chunkSize = 100MB
$chunkIndex = 0
$buffer = New-Object byte[] 1MB

while ($bytesToFill -gt 0) {
    $currentSize = [math]::Min($chunkSize, $bytesToFill)
    $filePath = Join-Path $fillDir ("filler_{0:D3}.bin" -f $chunkIndex)
    $stream = [System.IO.File]::OpenWrite($filePath)
    $written = 0
    while ($written -lt $currentSize) {
        $toWrite = [math]::Min($buffer.Length, ($currentSize - $written))
        $stream.Write($buffer, 0, $toWrite)
        $written += $toWrite
    }
    $stream.Close()
    $bytesToFill -= $currentSize
    $chunkIndex += 1
}

Write-Host "Filled Kindle drive leaving roughly $LeaveFreeMB MB free inside $fillDir." -ForegroundColor Green
Write-Host "After WinterBreak finishes, delete $fillDir to reclaim all space." -ForegroundColor Yellow
