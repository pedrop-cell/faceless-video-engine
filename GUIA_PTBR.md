# Guia de instalação em português (Windows)

Este guia instala o engine no seu computador para um canal de história e curiosidades em
português. Tudo usa planos gratuitos. Os vídeos sobem como **privados** para você revisar
no YouTube Studio antes de publicar.

## Jeito rápido: instalador de um clique

1. Baixe o projeto: no GitHub, clique em **Code > Download ZIP** e extraia, ou rode
   `git clone https://github.com/pedrop-cell/faceless-video-engine`.
2. Dê dois cliques em **`INSTALAR.bat`** dentro da pasta.

Ele instala Python, ffmpeg e Node.js se faltarem, instala as bibliotecas, pede a chave do
Gemini, cria o `config.json` do canal e, se você quiser, já gera um Short de teste. Pode rodar
de novo a qualquer momento: ele pula o que já estiver pronto. Depois, siga só o passo 5
(conectar ao YouTube) abaixo.

O resto deste guia é o passo a passo manual, caso prefira fazer cada etapa.

> No Windows, use `python` (ou `py`) nos comandos abaixo. O `python3` pode abrir a Microsoft
> Store em vez de rodar o Python.

## 1. Programas necessários

1. **Python 3.11 ou mais novo**: https://www.python.org/downloads/ (marque "Add python.exe to PATH" na instalação).
2. **ffmpeg**: no PowerShell, rode `winget install Gyan.FFmpeg`.
3. **Node.js 18 ou mais novo** (opcional, melhora a renderização): `winget install OpenJS.NodeJS.LTS`.
4. **Git**: `winget install Git.Git`.

Feche e abra o PowerShell depois de instalar, para o PATH atualizar.

## 2. Baixar o projeto

```powershell
git clone https://github.com/pedrop-cell/faceless-video-engine
cd faceless-video-engine
python -m pip install -r requirements.txt
cd remotion; npm install; cd ..
```

## 3. Chaves gratuitas

Crie um arquivo `.env` na pasta do projeto com:

```
GEMINI_API_KEY=sua_chave
PEXELS_API_KEY=sua_chave
```

- Gemini: https://aistudio.google.com/apikey (escreve os roteiros).
- Pexels: https://www.pexels.com/api/ (vídeos de banco de imagens).

## 4. Configurar o canal

```powershell
copy config.example.ptbr.json config.json
```

O arquivo já vem com nicho, narrador, voz `pt-BR-AntonioNeural`, playlists e upload privado.
Ajuste o que quiser.

## 5. Conectar ao YouTube (uma vez)

Siga o passo 4 do README (Google Cloud, YouTube Data API v3, OAuth "Desktop app",
`client_secret.json`) e rode:

```powershell
python authorize.py
```

Entre com a conta do canal que vai receber os vídeos.

## 6. Primeiro teste, sem subir nada

```powershell
python run_daily.py --no-upload
python run_weekly.py --no-upload
```

Os vídeos ficam na pasta `output/`. Assista antes de seguir.

## 7. Uso normal

`python run_weekly.py` gera o vídeo longo e sobe como privado. `python run_daily.py` faz o
mesmo com um Short. Revise no YouTube Studio e publique manualmente. O agendamento automático
(`setup_schedule.ps1`) fica para depois que os pilotos estiverem aprovados.
