# Guia de instalação em português (Windows)

Este guia instala o engine no seu computador para um canal de história e curiosidades em
português. Tudo usa planos gratuitos. Os vídeos sobem como **privados** para você revisar
no YouTube Studio antes de publicar.

## Jeito rápido: instalador de um clique

1. Baixe o projeto: no GitHub, clique em **Code > Download ZIP** e extraia, ou rode
   `git clone https://github.com/pedrop-cell/faceless-video-engine`.
2. Dê dois cliques em **`INSTALAR.bat`** dentro da pasta.

Prefira o `git clone`: só assim o botão **Atualizar agora** do app funciona depois. Numa instalação
limpa, abra o PowerShell e rode, uma linha de cada vez:

```powershell
winget install Git.Git
```

Feche e abra o PowerShell, e continue:

```powershell
cd $HOME
git clone https://github.com/pedrop-cell/faceless-video-engine
cd faceless-video-engine
.\INSTALAR.bat
```

Ele instala Python e ffmpeg se faltarem, baixa o Node.js e o Remotion (as animações) para dentro da
pasta do app, instala as bibliotecas, pede a chave do
Gemini, cria o `config.json` do canal e, se você quiser, já abre o app. Pode rodar
de novo a qualquer momento: ele pula o que já estiver pronto. Depois, siga só o passo 5
(conectar ao YouTube) abaixo.

## O app Canal Dark

Abra pelo atalho **Canal Dark** na área de trabalho, ou com dois cliques em **`ABRIR_APP.bat`**.
Ele roda só no seu computador. Um Gestor recebe os pedidos e passa cada etapa para uma equipe:

| Equipe | O que faz |
|---|---|
| **Pesquisa** | A cada 6 horas junta o que está em alta (YouTube, Google Trends, Google Notícias, Wikipedia, datas próximas), sugere temas com nota e link, e aposenta os que passaram de 10 dias. |
| **Roteiro** | Antes de cada vídeo, decide as partes da história, lê o artigo da Wikipédia de cada uma e escreve o texto a partir das fontes. Ajusta o texto até o vídeo ter a duração de Ajustes. |
| **Revisão de texto** | Confere fatos, português e naturalidade do roteiro, que volta para correção até 3 vezes. |
| **Vídeo** | Grava a voz, busca uma imagem real para cada frase e monta o vídeo. |
| **Edição** | Olha cada imagem ao lado da fala antes da montagem e recusa as genéricas ou erradas, até 3 vezes. Depois assiste ao vídeo pronto atrás de tela preta, silêncio e defeito de imagem ou legenda, e manda trocar só o que está ruim. |
| **Qualidade** | Tem duas barreiras: antes da gravação e antes de o vídeo chegar a você. Confere o vídeo inteiro (promessa do título, começo, idioma, imagens reais) e o trabalho de cada equipe. Não conserta nada: devolve para a equipe responsável, até 2 vezes, e confere de novo. O que se repete vira aviso para os próximos roteiros. |
| **Código** | A cada 12 horas testa o programa, lê os registros de erro e um arquivo de código. Erros que aconteceram de verdade ela corrige sozinha, depois de testar numa cópia, e você pode desfazer na aba Código. |

Como usar:

1. Em **Temas**, escolha um tema sugerido ou escreva o seu.
2. Acompanhe no **Painel**. Pode fechar a janela: o vídeo em produção continua até terminar.
3. Em **Vídeos**, assista, leia o relatório das equipes e aprove, peça mudanças ou descarte.
   Nada vai para o YouTube sem a sua aprovação.
4. Quando confiar no resultado, ligue o **Piloto automático**. Ele produz no ritmo definido em
   Ajustes, para quando há 4 vídeos esperando você, e continua rodando com a janela fechada.
   Para encerrar tudo, desligue o piloto e feche a janela.

Os melhores modelos grátis do Gemini têm um limite pequeno por dia. O app usa esses modelos para
escrever e deixa o resto com os mais leves. Se o limite acabar antes do roteiro, o vídeo espera na
fila e continua sozinho quando o limite volta, de madrugada, se o app estiver aberto.

Para apagar tudo do computador, use **Ajustes > Desinstalar**, ou dois cliques em
**`DESINSTALAR.bat`** se o app não abrir. Ele mostra o que vai ser apagado e pede confirmação. Os
vídeos que já estão no YouTube continuam lá.

O app cria sozinho cinco trilhas originais, livres de direitos autorais, quando a pasta
`assets/music` está vazia. Para usar as suas, coloque os .mp3 em `assets/music/suspense` e
`assets/music/chill` e apague as que se chamam `original_`. O volume fica em Ajustes.

Para a Pesquisa ver os vídeos que mais crescem no nicho, crie uma chave gratuita da YouTube Data
API no Google Cloud (Credenciais > Criar credenciais > Chave de API) e cole em Ajustes.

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
PIXABAY_API_KEY=sua_chave
PEXELS_API_KEY=sua_chave
```

- Gemini: https://aistudio.google.com/apikey (escreve os roteiros).
- Pixabay: https://pixabay.com/api/docs/ (fotos atuais; crie a conta e a chave aparece na página).
  Também dá para colar em **Ajustes** no app.
- Pexels: https://www.pexels.com/api/ (vídeos de banco de imagens; opcional).

As imagens vêm, sem chave, da Wikipédia e do Wikimedia Commons. O app descobre qual é o assunto exato
de cada frase (a peça, a pessoa, o lugar) e pega as fotos do artigo e da coleção daquele assunto. Se
forem poucas, procura também no Openverse, Metropolitan Museum, Art Institute of Chicago, Cleveland
Museum, Wellcome Collection e Biblioteca do Congresso dos EUA. O Pixabay só entra em cenas de coisas
comuns, sem nome próprio. Quando a licença pede crédito, o autor entra na descrição do vídeo.

A Wikipédia atende 10 pedidos por minuto de quem não se identifica e bem mais de quem deixa um contato.
Para acelerar, escreva um e-mail em **Ajustes > E-mail de contato para a Wikipédia**. É opcional, e ele
é enviado só para a Wikipédia.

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

Entre com a conta do canal que vai receber os vídeos. No app, isso fica em **Ajustes > Canal no
YouTube**: escolha o `client_secret.json` e clique em Conectar. Enquanto o projeto no Google Cloud
estiver em modo de teste, essa conexão vence a cada 7 dias e o app avisa quando for preciso refazer.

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
