"use strict";
const $ = (sel) => document.querySelector(sel);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const link = (url) => (/^https?:\/\//.test(url || "") ? esc(url) : "#");

let S = null;            // latest state from the server
let view = "painel";
let shown = "";          // last HTML drawn, so an unchanged screen is never touched
let gone = false;        // uninstalled: nothing left to talk to
let detail = null;       // {id, updated} of the open video

const STATUS = {
  queued: ["Na fila", "soft"], working: ["Em produção", "wait"], waiting: ["Esperando você", "wait"],
  approved: ["Aprovado", "ok"], uploading: ["Enviando ao YouTube", "wait"], published: ["No YouTube", "ok"],
  rejected: ["Descartado", "soft"], failed: ["Parou com erro", "bad"], cancelled: ["Cancelado", "soft"],
};
const STEPS = [["apuracao", "Apurar fatos"], ["roteiro", "Escrever roteiro"], ["revisao_roteiro", "Revisar roteiro"],
  ["qualidade_roteiro", "Liberar roteiro"], ["voz", "Gravar voz"], ["imagens", "Escolher imagens"], ["conferir_imagens", "Conferir imagens"],
  ["montagem", "Montar vídeo"], ["revisao_video", "Revisar vídeo"], ["qualidade", "Controle de qualidade"]];
const JOBS = {
  pesquisa: "Procura os temas que estão em alta no nicho.",
  roteiro: "Apura os fatos e escreve o roteiro como gente fala.",
  revisao: "Confere os fatos e o português do roteiro.",
  video: "Grava a voz, busca as imagens e monta o vídeo.",
  edicao: "Aprova cada imagem antes da montagem e revisa o vídeo pronto.",
  qualidade: "Barra o que não está bom e devolve para a equipe responsável consertar.",
  codigo: "Procura bugs no programa, nos registros e no computador.",
};
const SEVERITY = { grave: ["Grave", "bad"], medio: ["Médio", "wait"], leve: ["Leve", "soft"] };
const kindName = (k) => (k === "long" ? "Vídeo longo" : "Short");
const clock = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
const grade = (n) => String(n).replace(".", ",");
const upper = (t) => t.charAt(0).toUpperCase() + t.slice(1);
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

function when(ts) {
  const min = Math.floor((Date.now() / 1000 - ts) / 60);
  if (min < 1) return "agora há pouco";
  if (min < 60) return `há ${min} min`;
  if (min < 1440) return `há ${Math.floor(min / 60)} h`;
  return `há ${plural(Math.floor(min / 1440), "dia", "dias")}`;
}

function toast(text) {
  $("#toast").textContent = text;
  $("#toast").classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => $("#toast").classList.remove("show"), 4500);
}

async function post(path, data, message) {
  try {
    const res = await fetch(`/api/${path}`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-App": "canal-dark" },
      body: JSON.stringify(data || {}),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || "Algo deu errado. Tente de novo.");
    if (message) toast(message);
    await refresh();
    return true;
  } catch (e) {
    toast(e.message === "Failed to fetch" ? "O app foi fechado. Abra de novo pelo ABRIR_APP." : e.message);
    return false;
  }
}

/* ---------- screens ---------- */
function notices() {
  let html = "";
  if (S.outdated) html += `<div class="notice"><p>O programa foi atualizado. Reinicie para usar a versão nova. Um vídeo em produção continua de onde parou.</p>
    <button class="main" data-restart>Reiniciar</button></div>`;
  if (S.config_error) html += `<div class="notice"><p>${esc(S.config_error)}</p></div>`;
  if (!S.keys.gemini) html += `<div class="notice"><p>As equipes precisam da chave gratuita do Gemini para trabalhar.</p>
    <button class="main" data-go="ajustes">Colocar a chave</button></div>`;
  return html;
}

function steps(v) {
  const at = STEPS.findIndex(([id]) => id === v.step);
  return `<ol class="steps">${STEPS.map(([, name], i) =>
    `<li class="${i < at ? "done" : i === at ? "now" : ""}">${i < at ? "✓ " : ""}${name}</li>`).join("")}</ol>`;
}

function painel() {
  const working = S.videos.find((v) => v.status === "working");
  const queued = S.videos.filter((v) => v.status === "queued").length;
  const waiting = S.videos.filter((v) => v.status === "waiting");
  const auto = S.settings.autopilot;
  let plan;
  if (working) plan = `Produzindo “${esc(working.title)}”${working.progress ? `: ${esc(working.progress.toLowerCase())}` : ""}.`;
  else if (auto && waiting.length >= S.settings.max_waiting) plan = "Pausado até você decidir sobre os vídeos que estão esperando.";
  else if (auto) plan = `No piloto automático: ${plural(S.settings.shorts_per_day, "Short", "Shorts")} por dia e ${plural(S.settings.longs_per_week, "vídeo longo", "vídeos longos")} por semana.`;
  else plan = "Nada em produção. Escolha um tema, ou ligue o piloto automático.";

  const team = (id) => {
    const busy = S.busy[id];
    const rest = S.last[id] ? `Última vez ${when(S.last[id])}.` : "";
    const button = { pesquisa: "Buscar agora", codigo: "Verificar agora" }[id];
    return `<section class="team ${busy ? "on" : ""}"><b>${S.teams[id]}</b><span class="state">${busy ? "Trabalhando" : "Livre"}</span>
      <span class="now">${busy ? esc(upper(busy)) + "." : JOBS[id] + " " + rest}</span>
      ${button ? `<button data-ask="${id}" ${busy ? "disabled" : ""}>${button}</button>` : ""}</section>`;
  };
  return `${notices()}<div class="head"><h1>Painel</h1></div>
    <section class="boss ${working ? "on" : ""}"><h3>Gestor</h3><p>${plan}${queued ? ` ${queued} na fila.` : ""}</p>${working ? steps(working) : ""}</section>
    <div class="org">${Object.keys(JOBS).map(team).join("")}</div>
    ${waiting.length ? `<h2>Esperando sua decisão</h2><div class="cards">${waiting.map(card).join("")}</div>` : ""}
    <h2>O que aconteceu</h2>${S.events.length ? `<ol class="feed">${S.events.slice(0, 25).map((e) =>
      `<li><time>${new Date(e.ts * 1000).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" })}</time>
       <b>${esc(S.teams[e.team] || e.team)}</b><span class="${["ok", "erro", "aviso"].includes(e.level) ? e.level : ""}">${esc(e.message)}</span></li>`).join("")}</ol>`
      : `<p class="soft">As equipes ainda não começaram.</p>`}`;
}

function temas() {
  const sources = Object.entries(S.sources);
  return `${notices()}<div class="head"><div><h1>Temas</h1><p class="soft">O que a Pesquisa achou, do mais promissor para o menos.</p></div>
    <button data-ask="pesquisa" ${S.busy.pesquisa ? "disabled" : ""}>${S.busy.pesquisa ? "Pesquisando…" : "Buscar agora"}</button></div>
    <form class="ask" id="own-topic"><input name="title" aria-label="Seu tema" placeholder="Ou escreva um tema seu, como: a Guerra do Contestado" required minlength="5">
      <select name="kind" aria-label="Formato"><option value="short">Short</option><option value="long">Vídeo longo</option></select><button>Criar vídeo</button></form>
    ${S.topics.length ? `<ul class="list">${S.topics.map((t) => `<li class="item"><span class="score" title="Nota do tema, de 0 a 10">${grade(t.score.toFixed(1))}</span>
      <div><h3>${esc(t.title)}</h3><p>${esc(t.data.angle)}</p>${t.data.why_now ? `<p class="soft small">Por que agora: ${esc(t.data.why_now)}</p>` : ""}
      ${(t.data.evidence || []).length ? `<div class="links">${t.data.evidence.map((e) =>
        `<a href="${link(e.url)}" target="_blank" rel="noopener">${esc(e.source)}: ${esc(e.text)}</a>`).join("")}</div>` : ""}</div>
      <div class="row"><button class="${t.format === "short" ? "main" : ""}" data-topic="${t.id}" data-kind="short">Short</button>
      <button class="${t.format === "long" ? "main" : ""}" data-topic="${t.id}" data-kind="long">Vídeo longo</button>
      <button class="quiet" data-topic="${t.id}" data-kind="discard">Descartar</button></div></li>`).join("")}</ul>`
      : `<p class="soft">Nenhum tema ainda. Clique em “Buscar agora” para a Pesquisa procurar.</p>`}
    ${sources.length ? `<h2>Fontes consultadas</h2><ul class="list small">${sources.map(([name, state]) =>
      `<li><b>${esc(name)}</b>: <span class="${state === "ok" ? "ok" : "soft"}">${state === "ok" ? "respondeu" : esc(state)}</span></li>`).join("")}</ul>` : ""}`;
}

function card(v) {
  const [label, tone] = STATUS[v.status];
  return `<button class="card" data-video="${v.id}"><span class="shot" style="padding:0;${v.has_thumb ? `background-image:url(/media/${v.id}/thumb.jpg?${v.updated | 0})` : ""}">${v.has_thumb ? "" : "Sem imagem ainda"}</span>
    <span><b>${esc(v.title)}</b><span class="small ${tone}">${label}${v.status === "working" && v.progress ? `: ${esc(v.progress.toLowerCase())}` : ""}</span>
    <span class="small soft">${kindName(v.kind)}${v.duration ? `, ${clock(v.duration)}` : ""}${v.score != null ? `, nota ${grade(v.score)}` : ""}</span></span></button>`;
}

function videos() {
  const groups = [["Esperando sua decisão", ["waiting"]], ["Em andamento", ["working", "queued", "uploading"]],
    ["Precisam de atenção", ["failed"]], ["Aprovados, prontos para enviar", ["approved"]], ["No YouTube", ["published"]],
    ["Descartados e cancelados", ["rejected", "cancelled"]]];
  const html = groups.map(([name, list]) => {
    const found = S.videos.filter((v) => list.includes(v.status));
    return found.length ? `<h2>${name}</h2><div class="cards">${found.map(card).join("")}</div>` : "";
  }).join("");
  return `${notices()}<div class="head"><div><h1>Vídeos</h1><p class="soft">Nada vai para o YouTube sem a sua aprovação.</p></div></div>
    ${html || `<p class="soft">Nenhum vídeo ainda. Escolha um tema na aba Temas para começar.</p>`}`;
}

const isSuspicion = (i) => i.source.startsWith("leitura:");

function issueList(issues) {
  return `<ul class="list">${issues.map((i) => `<li class="item"><span class="small ${isSuspicion(i) ? "soft" : SEVERITY[i.severity][1]}" style="width:44px">${isSuspicion(i) ? "Dúvida" : SEVERITY[i.severity][0]}</span>
      <div><h3>${esc(i.title)}</h3>${i.suggestion ? `<p class="script">${esc(i.suggestion)}</p>` : ""}
      <details data-key="i${i.id}"><summary class="small">Detalhes técnicos</summary><p class="small soft">${esc(i.source)}${i.file ? `, ${esc(i.file)}` : ""}, visto ${when(i.last_seen)}</p><pre>${esc(i.detail)}</pre></details></div>
      <div class="row">${i.key === "versão:update" ? `<button class="main" data-ask="atualizar" ${S.busy.preparo ? "disabled" : ""}>Atualizar agora</button>` : ""}${i.file ? `<button data-fix="${i.id}">Tentar corrigir</button>` : ""}${i.key === "computador:remotion" ? `<button class="main" data-ask="remotion" ${S.busy.codigo ? "disabled" : ""}>Instalar agora</button>` : ""}<button data-copy="${i.id}">Copiar para o Claude</button><button class="quiet" data-ignore="${i.id}">Ignorar</button></div></li>`).join("")}</ul>`;
}

function patchList() {
  const states = { applied: "", undone: "Desfeita", replaced: "Substituída pela versão nova" };
  return `<ul class="list">${S.patches.map((p) => `<li class="item"><span class="small ${p.status === "applied" ? "ok" : "soft"}" style="width:44px">${p.status === "applied" ? "Feita" : "Fora"}</span>
      <div><h3>${esc(p.title)}</h3><p>${esc(p.why)}</p><p class="small soft">${esc(p.file)}, ${when(p.at)}. ${states[p.status] || (/^(app|team)/.test(p.file) ? "Vale depois de reiniciar o app." : "Vale a partir do próximo vídeo.")}</p>
      <details data-key="p${p.id}"><summary class="small">Ver o que mudou</summary><pre>${esc(p.diff)}</pre></details></div>
      <div class="row">${p.status === "applied" ? `<button data-undo="${p.id}">Desfazer</button>` : ""}</div></li>`).join("")}</ul>`;
}

function codigo() {
  const confirmed = S.issues.filter((i) => !isSuspicion(i)), suspicions = S.issues.filter(isSuspicion);
  return `${notices()}<div class="head"><div><h1>Código</h1><p class="soft">Bugs e pendências que a equipe achou. Erros que aconteceram de verdade ela mesma corrige, depois de testar numa cópia. O resto espera por você.</p></div>
    <button data-ask="codigo" ${S.busy.codigo ? "disabled" : ""}>${S.busy.codigo ? "Verificando…" : "Verificar agora"}</button></div>
    ${confirmed.length ? issueList(confirmed)
      : `<p>${S.last.codigo ? `Tudo certo na última verificação, ${when(S.last.codigo)}.` : "A primeira verificação ainda não terminou."}</p>`}
    ${(S.patches || []).length ? `<h2>Correções feitas no programa</h2>${patchList()}` : ""}
    ${suspicions.length ? `<details data-key="suspicions"><summary>Suspeitas da leitura por IA (${suspicions.length})</summary>
      <p class="soft small" style="margin:6px 0 12px">A IA leu o código e imaginou estes casos. Nenhum aconteceu no seu computador, e boa parte costuma ser alarme falso. Não precisa fazer nada.</p>${issueList(suspicions)}</details>` : ""}`;
}

function ajustes() {
  const c = S.config, s = S.settings, y = S.youtube;
  const num = (name, label, value, min, max, hint = "") => `<label class="field">${label}<input type="number" name="${name}" value="${esc(value)}" min="${min}" max="${max}" required>${hint ? `<small>${hint}</small>` : ""}</label>`;
  const voices = { "pt-BR-AntonioNeural": "Antônio", "pt-BR-FranciscaNeural": "Francisca" };
  if (/Thalita/.test(c.voice)) c.voice = "pt-BR-FranciscaNeural"; // she reads foreign names in English
  if (c.voice && !voices[c.voice]) voices[c.voice] = c.voice;
  const volumes = { 0: "Sem trilha", 0.06: "Baixo", 0.12: "Médio", 0.2: "Alto" };
  if (!(+c.music_volume in volumes)) volumes[+c.music_volume] = `Atual (${grade(c.music_volume)})`;
  const privacies = { private: "Privado", unlisted: "Não listado", public: "Público" };
  return `<div class="head"><h1>Ajustes</h1></div>
  <form id="keys-form"><fieldset><legend>Chaves gratuitas</legend>
    <label class="field">Gemini<input name="gemini" type="password" autocomplete="off" placeholder="${S.keys.gemini ? "Já configurada. Cole outra para trocar." : "Cole a chave aqui"}">
      <small>Escreve, pesquisa e revisa. Crie em <a href="https://aistudio.google.com/apikey" target="_blank" rel="noopener">aistudio.google.com/apikey</a>.</small></label>
    <label class="field">Pixabay<input name="pixabay" type="password" autocomplete="off" placeholder="${S.keys.pixabay ? "Já configurada. Cole outra para trocar." : "Recomendada"}">
      <small>Soma milhões de fotos atuais aos vídeos. Crie a conta grátis e copie a chave em <a href="https://pixabay.com/api/docs/" target="_blank" rel="noopener">pixabay.com/api/docs</a>.</small></label>
    <label class="field">E-mail de contato para a Wikipédia<input name="wikimedia" type="email" autocomplete="off" placeholder="${S.keys.wikimedia ? "Já informado. Escreva outro para trocar." : "Opcional"}">
      <small>A Wikipédia é a principal fonte de imagens. Ela atende 20 vezes mais rápido quem informa um contato. O e-mail é enviado só à Wikipédia, junto com cada busca. Sem ele tudo funciona, mais devagar.</small></label>
    <label class="field">YouTube Data API<input name="youtube_api" type="password" autocomplete="off" placeholder="${S.keys.youtube_api ? "Já configurada. Cole outra para trocar." : "Opcional"}">
      <small>Deixa a Pesquisa ver os vídeos do nicho que mais crescem. Crie em <a href="https://console.cloud.google.com/apis/credentials" target="_blank" rel="noopener">console.cloud.google.com</a>, com a YouTube Data API v3 ativada.</small></label>
    <div><button class="main">Salvar chaves</button></div></fieldset></form>
  <fieldset><legend>Canal no YouTube</legend>
    <p>${y.connected ? `<span class="ok">Conectado.</span> Vídeos aprovados sobem como: ${esc(privacies[c.privacy] || c.privacy)}.` : y.secret ? "Falta entrar com a conta do canal." : "Sem conexão, os vídeos aprovados ficam na pasta para você enviar à mão."}</p>
    ${y.secret ? "" : `<label class="field">Arquivo client_secret.json<input type="file" id="secret" accept=".json,application/json"><small>O passo 5 do GUIA_PTBR.md mostra como criar.</small></label>`}
    ${y.secret ? `<div><button data-connect ${y.connecting ? "disabled" : ""}>${y.connecting ? "Termine o login no navegador…" : y.connected ? "Conectar de novo" : "Conectar o YouTube"}</button></div>` : ""}</fieldset>
  <form id="settings-form"><fieldset><legend>Ritmo do piloto automático</legend><div class="pair">
      ${num("shorts_per_day", "Shorts por dia", s.shorts_per_day, 0, 3)}${num("longs_per_week", "Vídeos longos por semana", s.longs_per_week, 0, 7)}
      ${num("max_waiting", "Pausar com quantos esperando", s.max_waiting, 1, 20)}${num("research_hours", "Pesquisar a cada (horas)", s.research_hours, 1, 72)}
      ${num("code_hours", "Verificar o código a cada (horas)", s.code_hours, 1, 168)}</div></fieldset>
    ${S.config_error ? "" : `<fieldset><legend>Estilo do canal</legend>
      <label class="field">Nicho<textarea name="niche" required>${esc(c.niche)}</textarea></label>
      <label class="field">Jeito do narrador<textarea name="persona" required>${esc(c.persona)}</textarea></label>
      <div class="pair"><label class="field">Voz<select name="voice">${Object.entries(voices).map(([id, n]) => `<option value="${esc(id)}" ${id === c.voice ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>
      ${num("short_seconds", "Duração do Short (segundos)", c.short_seconds, 20, 170)}
      <label class="field">Volume da trilha<select name="music_volume">${Object.entries(volumes).map(([id, n]) => `<option value="${id}" ${+id === +c.music_volume ? "selected" : ""}>${n}</option>`).join("")}</select></label>
      ${num("long_minutes", "Duração do vídeo longo (minutos)", c.long_minutes, 3, 30, "A partir de 8 minutos o YouTube permite anúncios no meio.")}
      ${num("long_items", "Histórias nos vídeos em lista", c.long_items, 3, 15)}</div>
      <p class="soft small">A equipe grava a voz, mede o tempo e ajusta o roteiro. O vídeo pode variar até 10% do que você pedir.</p></fieldset>`}
    ${S.config_error ? "" : `<fieldset><legend>Envio ao YouTube</legend>
      <label class="field">Quem vê o vídeo quando ele sobe<select name="privacy">${Object.entries(privacies).map(([id, n]) => `<option value="${id}" ${id === c.privacy ? "selected" : ""}>${n}</option>`).join("")}</select>
      <small>Em Privado, só você vê até publicar no YouTube Studio. Em Público, o vídeo vai ao ar assim que você aprovar.</small></label></fieldset>`}
    <div><button class="main">Salvar ajustes</button></div></form>
  <fieldset style="margin-top:32px"><legend>Desinstalar</legend>
    <p>Apaga deste computador o programa, os vídeos, as chaves e a conexão com o YouTube. O que já está no YouTube continua lá.</p>
    <div><button data-uninstall>Desinstalar e apagar tudo</button></div></fieldset>`;
}

const SCREENS = { painel, temas, videos, codigo, ajustes };

function draw(force) {
  if (!S) return;
  document.querySelectorAll("nav [data-view]").forEach((b) =>
    b.dataset.view === view ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current"));
  const waiting = S.videos.filter((v) => v.status === "waiting").length;
  $("#n-temas").textContent = S.topics.length || "";
  $("#n-videos").textContent = waiting || "";
  $("#n-codigo").textContent = S.issues.filter((i) => !isSuspicion(i)).length || "";
  $("#autopilot").checked = S.settings.autopilot;
  document.title = waiting ? `(${waiting}) Canal Dark` : "Canal Dark";
  const main = $("#view");
  const html = SCREENS[view]();
  if (!force) {
    if (html === shown) return;
    // never redraw a form under someone's fingers
    if (main.contains(document.activeElement) && document.activeElement.matches("input, textarea, select")) return;
    if (view === "ajustes" && main.dataset.dirty) return;
    if (view === "temas" && main.querySelector("[name=title]")?.value) return;
  }
  const open = [...main.querySelectorAll("details[open]")].map((d) => d.dataset.key);
  const top = force ? 0 : main.scrollTop;
  main.innerHTML = shown = html;
  delete main.dataset.dirty;
  open.forEach((k) => main.querySelector(`details[data-key="${k}"]`)?.setAttribute("open", ""));
  main.scrollTop = top;
}

function problemList(title, review) {
  if (!review) return "";
  const tone = review.passed ? "ok" : "bad";
  return `<h2>${title}: <span class="${tone}">nota ${grade(review.score)}</span></h2>${review.summary ? `<p>${esc(review.summary)}</p>` : ""}
    ${review.notes.map((n) => `<p class="aviso small">${esc(n)}</p>`).join("")}
    ${review.problems.length ? `<ul class="problems">${review.problems.map((p) => `<li><b class="${SEVERITY[p.severity][1]}">${SEVERITY[p.severity][0]}.</b> ${esc(p.problem)}
      ${p.quote ? `<q>${esc(p.quote)}</q>` : ""}${p.fix ? `<br><span class="soft">Sugestão: ${esc(p.fix)}</span>` : ""}</li>`).join("")}</ul>` : `<p class="soft">Nenhum erro encontrado.</p>`}`;
}

function fixList(fixes) {
  return fixes?.length ? `<h2>Corrigido pela equipe: ${fixes.length}</h2><details data-key="fixes"><summary>Ver o que mudou</summary><ul class="problems">${fixes.map((f) =>
    `<li><b class="ok">${{ roteiro: "Roteiro", qualidade: "Qualidade" }[f.where] || "Vídeo"}.</b> ${esc(f.problem)}</li>`).join("")}</ul></details>` : "";
}

async function openVideo(id) {
  const res = await fetch(`/api/videos/${id}`);
  if (!res.ok) return toast("Esse vídeo não existe mais.");
  const v = await res.json();
  detail = { id, updated: v.updated };
  const [label, tone] = STATUS[v.status];
  const b = (action, text, cls = "") => `<button class="${cls}" data-act="${action}">${text}</button>`;
  const buttons = {
    waiting: b("approve", S.youtube.connected ? "Aprovar e enviar ao YouTube" : "Aprovar", "main") + b("rebuild", "Montar de novo") + b("remake", "Refazer do zero") + b("reject", "Descartar", "quiet"),
    approved: b("publish", "Enviar ao YouTube", "main") + b("reject", "Descartar", "quiet"),
    failed: b("retry", "Continuar de onde parou", "main") + b("remake", "Refazer do zero") + b("reject", "Descartar", "quiet"),
    cancelled: b("retry", "Continuar de onde parou", "main") + b("remake", "Refazer do zero") + b("reject", "Descartar", "quiet"),
    queued: b("cancel", "Cancelar"), working: b("cancel", "Cancelar"),
  }[v.status] || "";
  const canRevise = ["waiting", "approved", "rejected"].includes(v.status) && v.script;
  const box = $("#detail");
  box.innerHTML = `<div class="head"><div><h1>${esc(v.title)}</h1><p><span class="${tone}">${label}</span> <span class="soft">${kindName(v.kind)}${v.duration ? `, ${clock(v.duration)}` : ""}</span></p></div>
      <button class="quiet" data-act="close">Fechar</button></div>
    ${v.error ? `<div class="notice"><p>${esc(v.error)}</p></div>` : ""}
    <div class="detail ${v.kind === "long" || !v.has_file ? "wide" : ""}"><div>${v.has_file ? `<video controls preload="metadata" src="/media/${id}/video.mp4?${v.updated | 0}"></video>` : ""}
      ${v.status === "working" ? steps(v) : ""}<div class="row" style="margin-top:14px">${buttons}${v.has_file ? b("folder", "Abrir pasta") : ""}
      ${v.url ? `<a class="button" href="${link(v.url)}" target="_blank" rel="noopener">Ver no YouTube</a>` : ""}</div></div>
    <div>${canRevise ? `<form id="revise"><label class="field">Pedir mudanças<textarea name="wish" required placeholder="Ex.: o começo está lento, conte a história do ponto de vista do soldado"></textarea></label><div><button>Refazer com esse pedido</button></div></form>` : ""}
      ${fixList(v.fixes)}${problemList("Qualidade", v.quality)}${problemList("Vídeo", v.video_review)}${problemList("Roteiro", v.script_review)}
      ${v.script ? `<details><summary>Roteiro completo</summary><p class="script">${esc(v.script)}</p></details>
      <details><summary>Descrição e tags</summary><p class="script">${esc(v.description)}</p><p class="soft small">${v.tags.map(esc).join(", ")}</p></details>` : ""}
      ${v.links.length ? `<details><summary>Fontes dos fatos</summary><div class="links">${v.links.map((l) => `<a href="${link(l.url)}" target="_blank" rel="noopener">${esc(l.title)}</a>`).join("")}</div></details>` : ""}
      ${!v.script && !v.links.length && v.angle ? `<p>${esc(v.angle)}</p>` : ""}</div></div>`;
  if (!box.open) box.showModal();
}

async function askUninstall() {
  const info = await (await fetch("/api/uninstall")).json();
  detail = null;
  $("#detail").innerHTML = `<div class="head"><h1>Desinstalar e apagar tudo</h1><button class="quiet" data-act="close">Fechar</button></div>
    ${info.problem ? `<div class="notice"><p>${esc(info.problem)}</p></div><p class="soft small">${esc(info.folder)}</p>` : `<form id="uninstall">
    <p>Esta pasta será apagada para sempre, sem passar pela Lixeira:<br><b>${esc(info.folder)}</b></p>
    <p>São ${grade(info.gigabytes)} GB, com ${plural(info.videos, "vídeo", "vídeos")}, os roteiros, as chaves, os ajustes e a conexão com o YouTube. Se quiser guardar algum vídeo, copie antes.</p>
    ${info.others.length ? `<div class="notice"><p>A pasta também tem arquivos que não são do programa, e eles serão apagados junto: <b>${info.others.map(esc).join(", ")}</b></p></div>` : ""}
    <p class="soft">Python, ffmpeg, Node.js e Git continuam instalados, porque outros programas podem usar. Para tirar também a permissão no Google, abra <a href="https://myaccount.google.com/connections" target="_blank" rel="noopener">as conexões da sua conta</a>.</p>
    <label class="field">Digite APAGAR para confirmar<input name="confirm" autocomplete="off" required></label>
    <div><button class="danger">Apagar tudo</button></div></form>`}`;
  $("#detail").showModal();
}

async function refresh() {
  if (gone) return;
  try {
    const before = S?.version;
    S = await (await fetch("/api/state")).json();
    if (before && before !== S.version) return location.reload();  // the app restarted behind this window
  } catch {
    if (S) toast("O app foi fechado. Abra de novo pelo ABRIR_APP.");
    return;
  }
  S.busy.codigo = S.busy.preparo || S.busy.codigo;
  draw();
  const current = detail && S.videos.find((v) => v.id === detail.id);
  // refresh the open video when it changes, unless the person is watching or typing
  if (current && current.updated !== detail.updated && !$("#detail textarea")?.value) {
    const player = $("#detail video");
    if (!player || player.paused) openVideo(detail.id);
  }
}

/* ---------- actions ---------- */
const DONE = { approve: "Aprovado", publish: "Enviando ao YouTube", reject: "Descartado", retry: "De volta à fila", cancel: "Cancelando", remake: "De volta à fila, com pesquisa e roteiro novos", folder: "" };

document.addEventListener("click", async (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  const d = b.dataset;
  if (d.view || d.go) { view = d.view || d.go; draw(true); $("#view").focus(); }
  else if (d.video) openVideo(+d.video);
  else if (d.ask) post(`ask/${d.ask}`, {}, "Pedido entregue à equipe");
  else if (d.topic) post(`topics/${d.topic}/${d.kind}`, {}, d.kind === "discard" ? "Tema descartado" : "Entrou na fila de produção");
  else if ("restart" in d) post("restart", {}, "Reiniciando. A tela volta em alguns segundos");
  else if (d.fix) post(`issues/${d.fix}/fix`, {}, "A equipe vai tentar assim que terminar o vídeo atual");
  else if (d.undo) post(`patches/${d.undo}/undo`, {}, "Correção desfeita");
  else if (d.ignore) post(`issues/${d.ignore}/ignore`, {}, "Não vou mais avisar sobre isso");
  else if (d.copy) {
    const i = S.issues.find((x) => x.id === +d.copy);
    const text = `Corrija este problema no faceless-video-engine:\n\n${i.title}\nArquivo: ${i.file || "não identificado"}\n\n${i.detail}\n\nSugestão da equipe de código: ${i.suggestion}`;
    navigator.clipboard.writeText(text).then(() => toast("Copiado. Cole na conversa com o Claude."), () => toast("Não consegui copiar. Selecione o texto em Detalhes técnicos."));
  } else if ("connect" in d) post("youtube/connect", {}, "Entre com a conta do canal na janela do navegador");
  else if ("uninstall" in d) askUninstall();
  else if (d.act === "close") $("#detail").close();
  else if (d.act) {
    const id = detail.id;
    const ok = d.act === "rebuild" ? await post(`videos/${id}/revise`, {}, "De volta à fila para montar de novo")
      : await post(`videos/${id}/${d.act}`, {}, DONE[d.act]);
    if (ok && ["reject", "rebuild", "remake"].includes(d.act)) $("#detail").close();
    else if (ok && d.act !== "folder") openVideo(id);
  }
});

document.addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target;
  const data = Object.fromEntries(new FormData(form));
  if (form.id === "own-topic" && await post("topics", data, "Entrou na fila de produção")) { form.reset(); draw(true); }
  if (form.id === "keys-form" && await post("keys", data, "Chaves salvas")) draw(true);
  if (form.id === "settings-form" && await post("settings", data, "Ajustes salvos")) draw(true);
  if (form.id === "uninstall") {
    gone = true;
    if (await post("uninstall", data)) document.body.innerHTML = `<main style="grid-column:1/-1"><h1>Apagando o Canal Dark</h1><p>Pode fechar esta janela. Um aviso aparece quando terminar.</p></main>`;
    else gone = false;
  }
  if (form.id === "revise" && await post(`videos/${detail.id}/revise`, data, "A equipe de Roteiro vai refazer com o seu pedido")) $("#detail").close();
});

document.addEventListener("input", (e) => { if ($("#view").contains(e.target)) $("#view").dataset.dirty = "1"; });
document.addEventListener("change", async (e) => {
  if (e.target.id === "autopilot") post("settings", { autopilot: e.target.checked });
  if (e.target.id === "secret" && e.target.files[0]) {
    try {
      if (await post("youtube/secret", JSON.parse(await e.target.files[0].text()), "Arquivo salvo")) draw(true);
    } catch { toast("Esse arquivo não é um JSON válido."); }
  }
});
$("#detail").addEventListener("close", () => { $("#detail").innerHTML = ""; detail = null; });

refresh();
setInterval(refresh, 2000);
