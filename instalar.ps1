# Instalador de um clique do Faceless Video Engine (Windows).
# Use o INSTALAR.bat, ou rode:  powershell -ExecutionPolicy Bypass -File instalar.ps1
# Pode ser executado de novo quantas vezes quiser: pula o que já estiver pronto.

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
Set-Location $root
$utf8 = New-Object System.Text.UTF8Encoding($false)

function Step($msg) { Write-Host ""; Write-Host "==> $msg" -ForegroundColor Cyan }

function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path", "User")
}

function Has($cmd) {
    $c = Get-Command $cmd -ErrorAction SilentlyContinue
    # o atalho "python" da Microsoft Store abre a loja em vez de rodar o Python
    return ($c -and $c.Source -notlike "*WindowsApps*")
}

function Winget-Install($id, $name) {
    if (-not (Has "winget")) {
        throw "O winget não foi encontrado. Instale '$name' manualmente e rode o instalador de novo."
    }
    Write-Host "Instalando $name..."
    winget install --id $id -e --silent --accept-source-agreements --accept-package-agreements | Out-Host
    Refresh-Path
}

# Define $script:pyExe e $script:pyArgs; devolve $true se achou um Python de verdade.
function Find-Python {
    if (Has "py") {
        try {
            & py -3 --version *> $null
            if ($LASTEXITCODE -eq 0) { $script:pyExe = "py"; $script:pyArgs = @("-3"); return $true }
        } catch {}
    }
    if (Has "python") { $script:pyExe = "python"; $script:pyArgs = @(); return $true }
    return $false
}

Step "1/6 Python"
if (-not (Find-Python)) { Winget-Install "Python.Python.3.12" "Python 3.12" }
if (-not (Find-Python)) { throw "Python instalado, mas não encontrado. Feche esta janela e rode o instalador de novo." }
& $pyExe @pyArgs --version

Step "2/6 ffmpeg"
if (-not (Has "ffmpeg")) { Winget-Install "Gyan.FFmpeg" "ffmpeg" }
if (-not (Has "ffmpeg")) { throw "ffmpeg instalado, mas não encontrado. Feche esta janela e rode o instalador de novo." }
Write-Host "ffmpeg ok"

Step "3/6 Bibliotecas Python"
& $pyExe @pyArgs -m pip install --upgrade pip --quiet
& $pyExe @pyArgs -m pip install -r requirements.txt --quiet
if ($LASTEXITCODE -ne 0) { throw "Falha ao instalar as bibliotecas Python." }

Step "4/6 Renderizador Remotion (opcional, melhora o visual)"
if (-not (Has "npm")) {
    try { Winget-Install "OpenJS.NodeJS.LTS" "Node.js" } catch { Write-Host "Node.js não instalado; o engine usa o ffmpeg." }
}
if (Has "npm") {
    Push-Location (Join-Path $root "remotion")
    try { & npm.cmd install --no-audit --no-fund | Out-Host } catch { Write-Host $_ }
    if (-not (Test-Path "node_modules\.bin\remotion.cmd")) {
        Write-Host "O Remotion não foi instalado. No app, abra a aba Código e clique em Instalar agora." -ForegroundColor Yellow
    }
    Pop-Location
} else {
    Write-Host "O Node.js não foi instalado (talvez o pedido de permissão tenha sido recusado). No app, abra a aba Código e clique em Instalar agora." -ForegroundColor Yellow
}

Step "5/6 Chave do Gemini (.env)"
$envFile = Join-Path $root ".env"
$envText = if (Test-Path $envFile) { [IO.File]::ReadAllText($envFile) } else { "" }
if ($envText -notmatch "(?m)^GEMINI_API_KEY=\S+") {
    Write-Host "Crie a chave grátis em https://aistudio.google.com/apikey"
    $key = (Read-Host "Cole aqui a chave do Gemini (começa com AIza)").Trim()
    if (-not $key) { throw "Sem a chave do Gemini o engine não consegue escrever os roteiros." }
    $envText = ($envText.TrimEnd() + "`nGEMINI_API_KEY=$key`n").TrimStart()
    [IO.File]::WriteAllText($envFile, $envText, $utf8)
    Write-Host ".env salvo."
} else { Write-Host ".env já tem a chave do Gemini." }

Step "6/6 Configuração do canal (config.json)"
$cfgFile = Join-Path $root "config.json"
if (-not (Test-Path $cfgFile)) {
    $cfg = [IO.File]::ReadAllText((Join-Path $root "config.example.ptbr.json"), $utf8)
    [IO.File]::WriteAllText($cfgFile, $cfg, $utf8)
    Write-Host "config.json criado a partir do canal de história em português."
} else { Write-Host "config.json já existe; mantido como está." }

Write-Host ""
# atalho na área de trabalho para o app visual
try {
    $desktop = [Environment]::GetFolderPath("Desktop")
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut((Join-Path $desktop "Canal Dark.lnk"))
    $link.TargetPath = Join-Path $root "ABRIR_APP.bat"
    $link.WorkingDirectory = $root
    $link.WindowStyle = 7
    $link.IconLocation = (Join-Path $root "web\icon.ico")
    $link.Save()
    Write-Host "Atalho 'Canal Dark' criado na área de trabalho."
} catch { Write-Host "Não consegui criar o atalho. Abra o app pelo ABRIR_APP.bat." }

Write-Host "Instalação concluída." -ForegroundColor Green
$ans = Read-Host "Abrir o app agora? (s/n)"
if ($ans -match "^[sSyY]") {
    & $pyExe @pyArgs app.py --detach
}
