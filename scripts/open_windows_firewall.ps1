param(
    [int]$Port = 8787
)

$ErrorActionPreference = "Stop"

$ruleName = "Kindle Desk Hub Wireless Display ($Port)"
$existing = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "Firewall rule '$ruleName' already exists." -ForegroundColor Green
    exit 0
}

New-NetFirewallRule `
    -DisplayName $ruleName `
    -Direction Inbound `
    -Protocol TCP `
    -LocalPort $Port `
    -Action Allow `
    -Profile Private,Domain,Public | Out-Null

Write-Host "Opened inbound TCP port $Port for Kindle Desk Hub." -ForegroundColor Green
