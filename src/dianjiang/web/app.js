"use strict";
const $ = id => document.getElementById(id);
const paths = {
  panel:"M3 4h18v16H3zM9 4v16",
  grid: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  tasks: "M3 6l2 2 4-5M12 6h9M3 16l2 2 4-5M12 16h9",
  branch: "M6 3v12m0 0a3 3 0 1 0 .1 0M6 15q12 0 12-7m0-6a3 3 0 1 0 .1 0",
  settings: "M3 6h7m4 0h7M3 18h11m4 0h3M3 12h3m4 0h11M10 4h4v4h-4zM6 10h4v4H6zM14 16h4v4h-4z",
  sync: "M20 10A8 8 0 0 0 6 6L3 9m0-6v6h6m-5 5a8 8 0 0 0 14 4l3-3m0 6v-6h-6",
  pulse:"M2 12h5l3-9 4 18 3-9h5", right:"M5 12h14m-6-6 6 6-6 6",
  open:"M14 4h6v6m0-6L9 15M9 5H4v15h15v-5", play:"M6 4v16l13-8z", pause:"M8 5v14M16 5v14",
  info:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 11v5m0-9v.5",
  desktop:"M3 4h18v13H3zM8 21h8m-4-4v4", terminal:"M3 4h18v16H3zM7 9l3 3-3 3m6 0h4",
  layers:"M2 8l10-5 10 5-10 5zM2 12l10 5 10-5M2 16l10 5 10-5",
  wake:"M13 2 4 14h7l-1 8 10-13h-8z",
};
const icon = key => `<i aria-hidden="true"><svg viewBox="0 0 24 24"><path d="${paths[key]}"/></svg></i>`;
document.querySelectorAll("[data-icon]").forEach(el => el.outerHTML = icon(el.dataset.icon));
const narrow = matchMedia("(max-width:580px)");
function fold(collapsed) {
  document.body.classList.toggle("folded",collapsed);
  $("collapse").setAttribute("aria-expanded",String(!collapsed));
  $("collapse").setAttribute("aria-label",collapsed ? "展开侧边栏" : "收起侧边栏");
}
document.querySelectorAll("nav button").forEach(b => {
  b.title=b.textContent.trim();
  b.setAttribute("aria-label",b.title);
});
fold(narrow.matches);
narrow.addEventListener("change",()=>fold(narrow.matches));
$("collapse").onclick=()=>fold(!document.body.classList.contains("folded"));
document.addEventListener("keydown",e=>{ if (narrow.matches && e.key==="Escape") fold(true); });
const esc = value => String(value ?? "").replace(/[&<>"']/g, c =>
  ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const agentLabel = name => state?.agents[name]?.display || name;
const pill = (text, type = "") => `<span class="pill ${type}">${esc(text)}</span>`;
const empty = text => `<div class="panel empty">${esc(text)}</div>`;
const update = (el, html) => {
  if (el.dataset.render !== html) { el.innerHTML = html; el.dataset.render = html; }
};
let tab = "overview", state, tasks = [], decisions = {}, timeout, configLoaded = false;
let configRevision = "", editing = false, loadingConfig;
async function loadConfig() {
  if (loadingConfig) return loadingConfig;
  if (editing && !confirm("本页有尚未保存的修改，确定放弃并从磁盘重新读取？")) return;
  $("yaml").readOnly = true;
  $("save").disabled = true;
  loadingConfig = api("config").then(data => {
    $("yaml").value = data.yaml_text;
    configRevision = data.revision;
    $("validation").textContent = "";
    configLoaded = true;
    editing = false;
    $("save").disabled = false;
    $("yaml").readOnly = false;
  }).catch(err => {
    $("validation").textContent = err.message;
  }).finally(() => { loadingConfig = null; });
  return loadingConfig;
}
$("yaml").oninput = () => { editing = true; };
function toast(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(timeout);
  timeout = setTimeout(() => $("toast").hidden = true, 4500);
}
async function api(path, data, method = "POST") {
  const response = await fetch("/api/" + path, data === undefined ? {} : {
    method, headers: {"Content-Type":"application/json"}, body: JSON.stringify(data)
  });
  const result = await response.json();
  if (!response.ok) throw Error(typeof result.detail === "string" ? result.detail : "操作失败，请检查输入和服务日志");
  return result;
}
const events = {setup:"接入",trial:"试跑",start:"启动",sync:"同步",scheduler:"调度",wake:"派发",test:"测试",skip:"跳过",
  busy:"忙碌",node:"节点",project:"项目",agent:"工具",dependency:"依赖",cooldown:"冷却",exclusive:"独占锁",
  cycle:"循环依赖",unconfirmed:"认领失效",offline:"同步中断",pending:"待认领",session:"工作树",manual:"人工验收",quota:"配额",blocked:"熔断",error:"异常",config:"配置",
  doctor:"体检",mode:"唤醒模式",claim:"认领",register:"登记",review:"审核",submit:"提交",retry:"重试",
  open:"打开",keep:"保留",cleanup:"清理",conflict:"冲突"};
function logs() {
  const group = {wake:["test","wake"],skip:["skip","busy","node","project","agent","dependency","cooldown","exclusive","session","manual","pending","quota"],error:["error","conflict","blocked","cycle","offline","unconfirmed"]};
  const filter = group[$("logFilter").value];
  const rows = state.logs.filter(l => !filter || filter.includes(l.action)).map(l =>
    `<tr><td>${esc(l.time.slice(11,19))}</td><td>${pill(events[l.action] || l.action, group.error.includes(l.action) ? "bad" : group.skip.includes(l.action) ? "warn" : "")}</td>
    <td>${esc([l.task_id,agentLabel(l.agent)].filter(Boolean).join(" / ") || "系统")}</td><td>${esc(l.why)}</td></tr>`);
  update($("logs"),rows.join("") || '<tr><td colspan="4">暂无符合条件的事件</td></tr>');
}
const wakeModes={dry_run:"模拟 Dry-Run",win_uia:"Windows 窗口唤醒 win_uia",cdp:"CDP 后台唤醒",mac_applescript:"macOS 窗口唤醒"};
function wakeFeedback(name,text,error=false){
  const msg=$( "wake-"+name);
  if(!msg)return;
  msg.textContent=text;msg.hidden=false;msg.className="wakeNote"+(error?" failed":"");
}
function station([name,a],index) {
  const key = esc(name), kind=a.dry_run?"dry_run":a.kind, w=state.wake_settings[name];
  const modes=Object.keys(wakeModes).filter(m=>m===kind || m!== (state.os==="Darwin"?"win_uia":"mac_applescript"));
  const field=(key,title,type="text")=>`<label>${title}<input type="${type}" name="${key}" value="${esc(w[key])}" ${type==="number"?'min="1" max="65535"':""}></label>`;
  return `<article class="panel station">
    <div class="item"><div class="row"><div class="symbol">${icon(["layers","terminal","desktop"][index%3])}</div>
      <div><h3>${esc(a.display||name)}</h3><small>${esc(a.capabilities.join(" · ") || "本机工位")}</small></div></div>
      ${pill(a.busy?"忙碌":a.pending?"待认领":"空闲",a.busy||a.pending?"warn dot":"ok dot")}</div>
    <dl><dt>当前会话</dt><dd>${esc(a.active_session_key || "暂无会话")}</dd>
    <dt>今日配额</dt><dd>${a.used} / ${a.daily_quota}</dd>
    <progress aria-label="今日配额使用量" max="${a.daily_quota || 1}" value="${a.used}"></progress></dl>
    <div class="foot" data-agent="${key}">
      <label class="modeSelect ${kind==="dry_run"?"":"real"}"><select data-mode="${key}" aria-label="${key} 唤醒模式">${modes.map(m=>`<option value="${m}" ${m===kind?"selected":""}>${wakeModes[m]}</option>`).join("")}</select></label>
      <button class="testWake" data-test="${key}">${icon("wake")}测试唤醒（仅填入不回车）</button>
      <label class="sendCheck"><input type="checkbox" data-enter="${key}" ${kind==="dry_run"?"disabled":""}>本次测试自动回车</label>
      <div hidden role="status" id="wake-${key}"></div>
      <details class="wakeSettings"><summary>工位设置与 CDP 启动说明</summary>
        <p>切换模式立即保存。测试使用当前聊天，请先清空草稿。</p>
        ${kind==="mac_applescript"?"":`<h4>Windows 窗口</h4>
        <small>${esc(w.process_names.join(" / ")||"按标题匹配")}</small>
        ${field("window","窗口标题正则")}${field("focus_keys","聚焦聊天框快捷键")}${field("new_chat_shortcut","新建会话快捷键")}
        <small>^ 表示 Ctrl，+ 表示 Shift。默认按聊天框名称识别。若存在草稿或无法确认焦点，会停止输入。</small>`}
        ${field("input_label","聊天框名称包含（选填）")}
        <h4>CDP 后台唤醒</h4>
        ${field("port","本机调试端口","number")}${field("cdp_window","页面标题包含")}${field("input_selector","输入框选择器")}${field("new_selector","新聊天按钮选择器")}
        <p>完全退出 ${esc(a.display)}，复制桌面快捷方式，在「目标」的程序路径引号后加空格和以下参数，再从副本启动。</p>
        <pre>--remote-debugging-address=127.0.0.1 --remote-debugging-port=${w.port}</pre>
        <small>仅限本机，需客户端支持调试参数。每个 IDE 用不同端口，可在配置与体检中检查。</small>
        <label class="sendCheck"><input type="checkbox" name="auto_submit" ${w.auto_submit?"checked":""}>日常派发自动回车</label>
        <button data-save-wake="${key}">保存工位设置</button>
      </details>
    </div></article>`;
}
function updateConnection() {
  $("connection").textContent = state.connected?"飞书已连接":state.configured?"看板待同步":
    setupInfo?.cli.verified && (selectedMode || state.mode)==="lark_cli"?"飞书已登录 · 待建表":"待接入飞书";
}
async function refresh() {
  state = await api("status");
  $("live").textContent = "实时更新";
  $("totals").textContent = "待人工验收 "+state.waiting+"　　执行中 "+state.in_progress+"　　待派发 "+state.queued;
  document.querySelector("nav [data-tab=guide]").hidden=state.initialized && tab!=="guide";
  update($("node"),icon("desktop")+esc(state.node_id)+" · "+esc(state.os));
  $("node").title = state.node_id+" · "+state.os;
  $("connection").className = "pill dot "+(state.connected?"ok":"warn");
  updateConnection();
  $("connection").title=$("connection").textContent;
  $("running").textContent = state.running?`自动调度中，每 ${state.poll_seconds} 秒扫描`:"自动调度已暂停";
  update($("toggle"),state.running?icon("pause")+"暂停调度":icon("play")+"启动调度");
  $("count").textContent = Object.keys(state.agents).length;
  update($("agents"),Object.entries(state.agents).map(station).join("") || empty("请前往配置与体检添加工具"));
  $("board").hidden = !state.board_url;
  $("board").href = state.board_url;
  logs();
  if (tab === "tasks") await loadTasks();
}
function filter(id,values,label) {
  const el = $(id), current = el.value;
  update(el, `<option value="">${label}</option>` + [...new Set(values)].map(v => `<option value="${esc(v)}">${esc(id==="status"?state.labels[v]:v)}</option>`).join(""));
  el.value = values.includes(current)?current:"";
}
async function loadTasks() {
  ({tasks, decisions} = await api("tasks?explain=true"));
  filter("project",tasks.map(t=>t.project),"全部项目");
  filter("status",tasks.map(t=>t.status),"全部状态");
  renderTasks();
}
function renderTasks() {
  const rows = tasks.filter(t => ["project","status"].every(k => !$(k).value || $(k).value === t[k]));
  update($("taskList"), rows.map(t => {
    const {why, code, revision} = decisions[t.task_id];
    const manual = code==="manual";
    return `<article class="panel pad"><div class="item"><h3>${esc(t.task_id)}　${esc(t.title)}</h3>${pill(state.labels[t.status], "status-"+t.status)}</div>
      <div class="row tags">${pill(t.project)}${pill("执行 · "+agentLabel(t.assignee))}${pill("审核 · "+(agentLabel(t.reviewer)||"人工"))}
      ${t.exclusive?pill("独占桌面","warn"):""}</div>
      <div class="taskReason ${["cycle","block","unconfirmed","offline"].includes(code)?"needsAttention":""}">${esc(why)}</div>
      <p>${esc(t.description)}</p>${["acceptance_criteria","result_summary","review_feedback"].map((k,i)=>t[k]?`<p>${["验收标准","交付结果","审核意见"][i]}　${esc(t[k])}</p>`:"").join("")}
      ${manual?`<div class="row tags"><button data-approve="${esc(t.task_id)}" data-revision="${esc(revision)}" class="primary">通过验收</button><button data-reject="${esc(t.task_id)}" data-revision="${esc(revision)}">打回</button></div>`:""}</article>`;
  }).join("") || empty(tasks.length?"没有匹配的任务":"暂无任务，请先同步飞书"));
}
async function loadTrees() {
  const {items,errors,ides,groups} = await api("worktrees");
  const previous = new Map([...$("treeList").querySelectorAll("details")].map(d=>[d.dataset.project,d.open]));
  const options = ides.map(i => `<option value="${esc(i.id)}">${esc(i.display)}</option>`).join("");
  const row = t => `<article class="treeRow"><div class="item">
    <h3>${icon("branch")} ${esc(t.branch)} ${t.session_key?pill(t.session_key):""}</h3>
    <div class="row">${pill(t.dirty?"有改动":"干净",t.dirty?"warn":"ok")}
    ${t.dev_port?`<a href="http://localhost:${t.dev_port}" target="_blank" rel="noreferrer">localhost:${t.dev_port} ↗</a>`:""}
    ${t.managed?`<button data-clean="${esc(t.session_key)}" data-project="${esc(t.project)}">清理</button>`:""}</div></div>
    <p>${esc(t.path)}</p>
    <div class="actions" data-project="${esc(t.project)}" data-path="${esc(t.path)}">
      <select aria-label="${esc(t.project)} 打开方式" ${options?"":"disabled"}>${options||"<option>未发现可用 IDE</option>"}</select>
      <button class="primary" data-open="ide" ${options?"":"disabled"}>用 IDE 打开</button>
      <button data-open="folder">${icon("open")}打开文件夹</button>
    </div></article>`;
  $("treeList").innerHTML=groups.map(g=>`<details class="panel treeGroup" data-project="${esc(g.project)}" ${(previous.get(g.project)??g.expanded)?"open":""}>
    <summary><span class="treeMeta"><span class="row"><strong>${esc(g.project)}</strong>${pill(g.count+" 个工作树")}${g.active?pill("任务活跃","ok dot"):""}${g.dirty?pill(g.dirty+" 个有改动","warn dot"):pill("干净","ok")}</span><small>${esc(g.path)}</small></span>${icon("right")}</summary>
    ${items.filter(t=>t.project===g.project).map(row).join("")}</details>`).join("") + errors.map(empty).join("") || empty("请在配置中添加本机项目");
}
const url = location.origin+"/mcp";
const clients = [
  ["DeepSeek Harness · cordis.patch.yml",`- insert:
    - id: mcp-dianjiang
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: dianjiang
        transport: streamable-http
        url: ${url}`],
  ["Grok Build (原 Cursor) · mcp.json",JSON.stringify({mcpServers:{dianjiang:{url}}},null,2)],
  ["Antigravity · mcp_config.json",JSON.stringify({mcpServers:{dianjiang:{serverUrl:url}}},null,2)],
  ["Codex · config.toml",`[mcp_servers.dianjiang]\nurl = "${url}"`]
];
$("clients").innerHTML = clients.map(([name,code],i)=>`<div class="item"><strong>${name}</strong><button data-copy="${i}">复制</button></div><pre>${esc(code)}</pre>`).join("");
async function show(id) {
  tab = id;
  if (narrow.matches) fold(true);
  window.scrollTo(0,0);
  document.querySelectorAll("main section").forEach(s=>s.hidden=s.id!==id);
  document.querySelectorAll("nav button").forEach(b=>{
    b.classList.toggle("selected",b.dataset.tab===id);
    b.setAttribute("aria-current",b.dataset.tab===id?"page":"false");
  });
  if (id==="setup") $("settingsResults").replaceChildren();
  if(id==="guide") $("settingsResults").replaceChildren();
  if (id==="guide") {
    document.querySelector("nav [data-tab=guide]").hidden=false;
    await loadGuide();
  }
  if (id==="setup" && $("advanced").open && !editing) await loadConfig();
  if (id==="tasks") await loadTasks();
  if (id==="trees") await loadTrees();
}
async function action(b) {
  const d = b.dataset;
  if (b.id==="collapse") return;
  if (b.closest("#wizard,#projectSettings") || ["rescan","repairDoctor","quickTrial","closeTrial"].includes(b.id)) return wizardAction(b);
  if (b.id==="openAdvanced") $("advanced").open=true;
  if (b.id==="reenter" || b.id==="resetBoard") {
    const reset=b.id==="resetBoard";
    if (!confirm(reset?"确认解除本机飞书绑定并暂停调度？云端表格和记录、已接入的 IDE 及项目均会保留。":"重新进入两步向导？当前绑定会保留，直到你主动选择新表。")) return;
    if (reset) {
      await api("setup/reset",{confirmed:true});
      tasks=[]; configLoaded=false;
      $("checks").textContent="已解除本机绑定，请选择新表。";
      $("repairDoctor").hidden=true;
      $("trialReport").hidden=true;
      await refresh();
    }
    selectedMode=null;
    return show("guide");
  }
  if (d.open) {
    const row=b.closest("[data-path]");
    const {project,path}=row.dataset;
    const ide=d.open==="ide"?row.querySelector("select").value:null;
    await api("worktrees/open",{project,path,ide});
    return toast(ide?"已请求 IDE 打开工作树":"已请求打开文件夹");
  }
  if (d.tab) return show(d.tab);
  if (d.copy !== undefined) {
    await navigator.clipboard.writeText(clients[d.copy][1]); return toast("已复制 MCP 配置");
  }
  if (b.id==="expandTrees" || b.id==="foldTrees") {
    $("treeList").querySelectorAll("details").forEach(el=>el.open=b.id==="expandTrees");
    return;
  }
  if (b.id==="refreshTrees") return loadTrees();
  if (b.id==="reloadConfig") return loadConfig();
  if (b.id==="save") {
    if (!configRevision) return toast("请先重新读取配置");
    try {
      const yaml_text=$("yaml").value;
      const saved=await api("config",{yaml_text,revision:configRevision},"PUT");
      configRevision=saved.revision;
      editing=$("yaml").value!==yaml_text;
      configLoaded=true;
      $("validation").textContent = saved.warning || "已保存并加载。调度已暂停，请重新体检。";
      $("checks").textContent = "配置已更新，请重新体检。";
    } catch(e) { $("validation").textContent=e.message; throw e; }
  }
  if (b.id==="sync" || b.id==="refreshTasks") toast(`已同步 ${(await api("sync",{})).count} 条任务`);
  if (b.id==="toggle") await api("scheduler",{enabled:!state.running});
  if (b.id==="doctor") {
    const checks=await api("doctor",{});
    $("repairDoctor").hidden=!checks.some(c=>!c.ok && c.detail.startsWith("缺少 "));
    $("checks").innerHTML = checks.map(c=>`<div class="check"><b class="${c.ok?"good":"error"}">${c.ok?"✓":"✗"} ${esc(c.name)}</b><small>${esc(c.detail)}</small></div>`).join("");
  }
  if (d.saveWake) {
    const name=d.saveWake, area=b.closest("[data-agent]");
    const body={kind:area.querySelector("select").value};
    for(const field of area.querySelectorAll("input[name]")){
      body[field.name]=field.type==="checkbox"?field.checked:field.type==="number"?Number(field.value):field.value;
    }
    return saveMode(name,body);
  }
  if (d.test) {
    const enter=b.closest("[data-agent]").querySelector("[data-enter]"),auto_submit=enter.checked;
    if(auto_submit){enter.checked=false; b.innerHTML=icon("wake")+"测试唤醒（仅填入不回车）";}
    if(auto_submit&&!confirm("将向当前聊天发送测试暗号，确认输入框内没有其他草稿？"))return;
    wakeFeedback(d.test,"正在检测唤醒方式…");
    try {
      const result=await api("agents/"+encodeURIComponent(d.test)+"/test",{auto_submit});
      wakeFeedback(d.test,result.message,result.result==="dry_run");
    }catch(err){wakeFeedback(d.test,err.message,true);}
    return;
  }
  if (d.clean && confirm("清理该工作树并保留分支？")) {
    await api("worktrees/cleanup",{project:d.project,session_key:d.clean}); await loadTrees();
  }
  if (d.approve || d.reject) {
    const feedback = prompt(d.approve?"确认通过验收？可填写意见。":"请填写打回原因");
    if (feedback===null) return;
    if (d.reject && !feedback.trim()) return toast("请填写打回原因");
    await api("review",{task_id:d.approve || d.reject,approved:!!d.approve,feedback,revision:d.revision});
  }
  await refresh();
}
document.addEventListener("click",async e=>{
  const b=e.target.closest("button");
  if (!b) return;
  const busy={createBoard:"正在创建看板…",bindBoard:"正在绑定…",install:"正在接入…",joinProjects:"正在接入并导入…",importProjects:"正在导入…",rollback:"正在回滚…",scan:"正在扫描…",retryOptions:"正在同步…"};
  const original=b.textContent;
  if(busy[b.id])b.textContent=busy[b.id];
  b.disabled=true;
  try { await action(b); } catch(err) { toast(err.message); } finally {
    if(busy[b.id])b.textContent=original;
    b.disabled=false;
  }
});
async function saveMode(name,body) {
  const select=$("wake-"+name).closest("[data-agent]").querySelector("select");
  select.disabled=true;
  try{
    await api("agents/"+encodeURIComponent(name)+"/wake",body);
    configLoaded=false;
    await refresh();
    wakeFeedback(name,"已保存 · "+wakeModes[body.kind]+(body.kind==="dry_run"?"":"。测试默认不回车。"));
  }catch(err){
    select.value=state.agents[name].dry_run?"dry_run":state.agents[name].kind;
    wakeFeedback(name,err.message,true);
  }finally{select.disabled=false;}
}
$("agents").onchange=async e=>{
  const el=e.target;
  if(el.dataset.mode){
    if(state.running && el.value!=="dry_run" && !confirm("调度正在运行，切换后任务可能立即操作真实窗口。确认切换？")){
      const a=state.agents[el.dataset.mode];el.value=a.dry_run?"dry_run":a.kind;return;
    }
    return saveMode(el.dataset.mode,{kind:el.value});
  }
  if(el.dataset.enter){
    el.closest("[data-agent]").querySelector("[data-test]").innerHTML=icon("wake")+(el.checked?"测试唤醒（填入并回车）":"测试唤醒（仅填入不回车）");
  }
};
$("project").onchange=$("status").onchange=renderTasks;
$("logFilter").onchange=logs;
async function poll() {
  try { await refresh(); if (!started) { started=true; await show(state.initialized?"overview":"guide"); } } catch { $("live").textContent="连接中断"; $("connection").textContent="本机服务离线"; }
  setTimeout(poll,2500);
}
$("advanced").ontoggle=async()=>{
  if ($("advanced").open && !configLoaded && !editing) await loadConfig();
};
let started=false;
window.addEventListener("DOMContentLoaded",poll);
