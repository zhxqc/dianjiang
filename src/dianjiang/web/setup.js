"use strict";
let setupInfo, selectedMode, purpose, scanData, scanning=false;
const choices=new Set(), clientChoices=new Map(), checked=new Map();
const button=(id,label,main=false,disabled=false)=>`<button id="${id}" class="${main?"primary":""}" ${disabled?"disabled":""}>${label}</button>`;
const option=(key,label,selection)=>`<option value="${esc(key)}" ${key===selection?"selected":""}>${esc(label)}</option>`;
function access(op){
  const {cli,credentials}=setupInfo;
  if(selectedMode==="app_credentials") return {ok:credentials,label:credentials?"已检测到应用凭证":"应用凭证待配置",
    help:credentials?"": "在本机 .env 填写 FEISHU_APP_ID 和 FEISHU_APP_SECRET 后重新检测。"};
  if(!cli.installed) return {ok:false,label:"未发现飞书 CLI",help:"安装官方 lark-cli 并重启，或切换应用凭证。<pre>npm install -g @larksuite/cli\nlark-cli config init --new</pre>"};
  const missing=cli.missing[op],ok=cli.verified&&!missing.length;
  return {ok,label:ok?"飞书已登录 · 权限齐全":cli.verified?"需要补充授权":"请登录飞书",
    help:ok?"":`<p>${esc(cli.error || "本次需要的权限")}</p><small>${esc(missing.join("　"))}</small><pre>${esc(cli.commands[op])}</pre>
    <div class="actions">${button("authorize","发起浏览器授权",true)}${button("copyAuth","复制认证命令")}<span id="loginLink"></span></div>`};
}
function boardPanel(){
  const info=setupInfo,bound=info.bound && selectedMode===info.mode;
  const a=access(purpose);
  const link=bound&&state.board_url?`<a target="_blank" rel="noreferrer" href="${esc(state.board_url)}">打开看板 ↗</a>`:"";
  return `<article class="panel pad boardPanel">
   <div class="item"><div class="row"><span class="number">${bound?"✓":"1"}</span><h2>飞书看板</h2>${pill(a.label,a.ok?"ok dot":"warn dot")}</div>${link}</div>
   <div class="item boardLine"><div><strong>${bound?(info.chinese?"已绑定中文任务表":"正在使用旧版英文表"):"中文任务表"}</strong>
    <p>${bound&&!info.chinese?"新建后自动切换，保留原表和记录。":"日常只看 8 列，另有 7 列用于调度与交接。"}</p></div>
    ${button("createBoard",info.bound?"新建中文精简表":"一键创建中文任务表",!bound,!a.ok&&purpose==="create")}</div>
    ${a.help?`<div class="authBox">${a.help}</div>`:""}
    <details class="more"><summary>绑定已有表 · 连接设置</summary>
     <div class="actions"><select id="backend" aria-label="连接方式">${option("lark_cli","本机飞书 CLI",selectedMode)}${option("app_credentials","应用凭证",selectedMode)}</select>
     ${esc(info.cli.version)} ${bound?button("repairHere",info.chinese?"补齐字段与视图":"补齐缺列和第七个状态"):""}
     ${bound?button("retryOptions","同步下拉选项"):""}</div>
     <div class="actions"><input type="url" aria-label="飞书数据表链接" id="boardLink" placeholder="粘贴飞书数据表链接">
     <select id="layout" aria-label="字段布局">${option("auto","自动识别","auto")}${option("chinese","中文 15 列")}${option("legacy","英文 18 列")}</select>
     ${button("bindBoard","绑定并补齐")}</div>
     <p>日常 · ${esc(info.visible.join("、"))}</p><p>系统 · ${esc(info.internal.join("、"))}</p>
    </details></article>`;
}
function idePanel(){
  const clients=setupInfo.ides.filter(i=>i.found);
  let details="",cards="";
  for(const name of new Set(clients.map(i=>i.name))){
    const group=clients.filter(i=>i.name===name);
    const target=group.find(i=>i.id===clientChoices.get(name)) || group.find(i=>i.recommended) || group[0];
    const ready=target.connected&&target.synced&&setupInfo.agents.includes(target.agent);
    clientChoices.set(name,target.id);
    cards+=`<div class="client ${target.error?"broken":""}"><label><input type="checkbox" data-client="${esc(name)}" ${!target.error && (checked.get(name)??true)?"checked":""} ${target.error?"disabled":""}><strong>${esc(target.display)}</strong></label>
      ${group.length>1?
      `<select aria-label="${esc(target.display)} 配置路径" data-location="${esc(name)}">${group.map(i=>option(i.id,(i.recommended?"推荐 · ":"")+(i.path.split(/[\\/]/).at(-2)==="config"?"全局配置":i.path.split(/[\\/]/).at(-2)),target.id)).join("")}</select>`:
      ready?pill("已接入（无变更）","ok"):target.error?pill("配置冲突","warn"):`<small>${target.exists?"合并配置":"自动新建配置"}</small>`}</div>`;
    details+=`<div class="fileInfo"><strong>${esc(target.display)}</strong><p>${esc(target.path)}</p>${(target.skill_paths||[]).map(p=>`<p>${esc(p)}</p>`).join("")}
      <pre>${esc(target.error||target.diff||"MCP 地址已一致")}\n${target.synced?"技能已同步":"+ 同步点将台技能"}</pre></div>`;
  }
  return `<div class="clientGrid">${cards||"<p>未找到支持的 IDE，请安装后重新检测。</p>"}</div>
    <div class="actions">${button("install","一键接入已选 IDE",true,!cards)}
    ${setupInfo.rollback?button("rollback","一键回滚"):""}<small>自动备份、写入 MCP 并安装技能</small></div>
    <details class="more"><summary>查看将改动详情</summary>${details}${setupInfo.backups.map(p=>`<p>备份 · ${esc(p)}</p>`).join("")}</details>`;
}
function projectPanel(){
  return `<div class="actions scanControls"><input id="scanRoot" aria-label="扫描目录" value="${esc(scanData?.root||setupInfo.root)}">
    <select id="depth" aria-label="扫描深度">${[1,2,3].map(d=>option(d,d+" 层",scanData?.depth||3)).join("")}</select>
    ${button("scan","扫描本地 Git 项目",false,scanning)}</div><div id="results"></div>`;
}
function renderResults(){
  if(!$("results"))return;
  if(scanning||!scanData){$("results").textContent=scanning?"正在查找本地项目…":"选择目录后扫描";return;}
  const known=new Set(setupInfo.projects.map(p=>p.path));
  const rows=scanData.projects.map((p,i)=>{
    const added=known.has(p.path);
    if(added)choices.delete(p.path);
    return `<label class="repo"><input type="checkbox" data-project-index="${i}" ${added||p.error?"disabled":""} ${added||choices.has(p.path)?"checked":""}>
      <span><strong>${esc(p.name)}</strong> ${p.web?pill("Web"):""}<small>${esc(p.path)}</small></span>
      <small>${esc(p.branch||"无分支")}</small><small title="${esc(p.error||p.last_commit)}">${added?"已导入":p.error?"不可用":esc(p.last_commit.slice(0,10))}</small></label>`;
  });
  $("results").innerHTML=`<div class="item scanSummary"><small>找到 ${rows.length} 个仓库 · ${scanData.elapsed_ms} 毫秒</small>
    <input id="repoFilter" type="search" placeholder="搜索项目或路径" aria-label="搜索项目或路径"></div>
    <div class="repoList">${rows.join("")||"<p>这里没有 Git 项目，试试其他目录或扫描深度。</p>"}</div>
    <div class="actions">${tab==="guide"?'<button class="primary" id="joinProjects" hidden>接入 IDE 并导入项目</button>':""}${button("importProjects","一键导入选中项目",true,!choices.size)}<span id="selectedCount"></span></div>`;
  countSelected();
}
function countSelected(){
  $("selectedCount").textContent="已选 "+choices.size+" 个 · 已导入 "+setupInfo.projects.length+" 个";
  $("importProjects").disabled=!choices.size;
  if($("joinProjects")){
    const combined=choices.size>0 && [...$("wizard").querySelectorAll("[data-client]:checked")].some(el=>{
      const item=setupInfo.ides.find(i=>i.id===clientChoices.get(el.dataset.client));
      return item && (!item.connected||!item.synced||!setupInfo.agents.includes(item.agent));
    });
    $("joinProjects").hidden=!combined;
    $("importProjects").classList.toggle("primary",!combined);
  }
}
async function scanProjects(){
  if(scanning)return;
  const root=$("scanRoot").value,depth=Number($("depth").value);
  scanning=true;renderResults();
  try{scanData={...await api("setup/scan",{root,depth}),depth};choices.clear();}
  finally{scanning=false;renderResults();}
}
function renderGuide(){
  $("wizard").innerHTML=boardPanel()+`<article class="panel pad"><div class="row"><span class="number">2</span><h2>接入本机工具与项目</h2></div>
    <div class="localSetup">${idePanel()}<div class="subhead projectHead"><h3>本地 Git 项目</h3></div>${projectPanel()}</div></article>`;
  $("wizard").setAttribute("aria-busy","false");renderResults();updateConnection();
}
async function loadGuide(){
  try{
    $("guideError").hidden=true;setupInfo=await api("setup");selectedMode=selectedMode||setupInfo.mode;
    purpose=setupInfo.bound&&selectedMode===setupInfo.mode?"daily":"create";
    if(tab!=="guide")return;
    renderGuide();if(!scanData)await scanProjects();
  }catch(err){guideError(err.message);}
}
function guideError(message){
  $("guideError").textContent=message;$("guideError").hidden=false;toast(message);
}
document.addEventListener("input",e=>{
  if(e.target.id==="repoFilter")for(const el of $("results").querySelectorAll(".repo"))el.hidden=!el.textContent.toLowerCase().includes(e.target.value.toLowerCase());
});
document.addEventListener("change",e=>{
  const el=e.target;
  if(el.dataset.client){checked.set(el.dataset.client,el.checked);if($("selectedCount"))countSelected();}
  if(el.dataset.location){clientChoices.set(el.dataset.location,el.value);renderGuide();}
  if(el.dataset.projectIndex!==undefined){
    const path=scanData.projects[Number(el.dataset.projectIndex)].path;
    if(el.checked)choices.add(path);else choices.delete(path);countSelected();
  }
  if(el.id==="backend"){selectedMode=el.value;purpose=setupInfo.bound&&selectedMode===setupInfo.mode?"daily":"create";renderGuide();$("backend").closest("details").open=true;}
});
async function changed(message,warning="",enter=false){
  configLoaded=false;await refresh();
  if(tab==="guide")await loadGuide();
  if(tab==="setup"&&$("settingsResults").children.length){setupInfo=await api("setup");renderResults();}
  if(warning){guideError(warning);return;}
  if(enter&&state.initialized)await show("overview");
  toast(message);
}
async function wizardAction(b){
  $("guideError").hidden=true;
  try{
    if(b.id==="rescan")return await loadGuide();
    if(b.id==="scanSettings"){
      $("wizard").replaceChildren();
      setupInfo=await api("setup");$("settingsResults").innerHTML=projectPanel();return await scanProjects();
    }
    if(b.id==="scan")return await scanProjects();
    if(b.id==="copyAuth"){await navigator.clipboard.writeText(setupInfo.cli.commands[purpose]);return toast("已复制认证命令");}
    if(b.id==="authorize"){
      const {url}=await api("setup/authorize/"+purpose,{});
      $("loginLink").innerHTML=`<a id="login" target="_blank" rel="noreferrer" href="${esc(url)}">在飞书中确认授权 ↗</a>`;
      $("login").onclick=async()=>{try{await api("setup/authorize/finish",{});await loadGuide();}catch(err){guideError(err.message);}};
      return;
    }
    if(["createBoard","bindBoard","repairHere","repairDoctor"].includes(b.id)){
      const action=b.id==="createBoard"?"create":b.id==="bindBoard"?"bind":"repair";
      if(action==="create"&&setupInfo.bound&&!confirm("新建中文任务表并切换本机绑定？旧表和记录会保留。"))return;
      const url=action==="bind"?$("boardLink").value.trim():"";
      if(action==="bind"&&!url)throw Error("请先粘贴目标数据表链接");
      if(action==="bind"&&setupInfo.bound&&!confirm("确认切换到所填的飞书表，并补齐该表的缺失字段？原表不会删除。"))return;
      purpose=url.includes("/wiki/")?"wiki":action;
      if(tab==="guide"&&!access(purpose).ok){renderGuide();return;}
      const mode=tab==="guide"?selectedMode:state.mode;
      const result=await api("setup/board",{action,mode,url,layout:$("layout")?.value||"auto",replace:action==="create"&&setupInfo.bound});
      if(tab==="setup"){$("doctor").click();}
      return await changed("已核对 "+result.verified+" 列",result.warnings.join(" "),action!=="repair");
    }
    let installWarning="";
    if(b.id==="install"||b.id==="joinProjects"){
      const selections={};
      for(const el of $("wizard").querySelectorAll("[data-client]:checked")){
        const id=clientChoices.get(el.dataset.client);selections[id]=setupInfo.ides.find(i=>i.id===id).revision;
      }
      if(!Object.keys(selections).length)throw Error("请至少选择一个 IDE");
      const result=await api("setup/install",{selections});
      if(b.id==="install"){
        const names=result.names.map(n=>setupInfo.ides.find(i=>i.agent===n)?.display||n);
        const updated=names.filter(n=>!result.unchanged.includes(n));
        const summary=[updated.length?"已更新 "+updated.join("、")+"，请重载客户端":"",result.unchanged.length?result.unchanged.join("、")+" 已接入（无变更）":""].filter(Boolean).join("。");
        return await changed(summary,result.warning,true);
      }
      installWarning=result.warning;
    }
    if(b.id==="rollback"){await api("setup/rollback",{});return await changed("已回滚最近一次接入");}
    if(b.id==="retryOptions"){const r=await api("setup/options",{});return await changed("选项已同步",r.warning);}
    if(b.id==="importProjects"||b.id==="joinProjects"){
      const result=await api("setup/import",{projects:[...choices].map(path=>({path}))});
      choices.clear();return await changed("已导入 "+result.added+" 个项目"+(b.id==="joinProjects"?"，请重载已接入的 IDE":""),result.warning||installWarning,tab==="guide");
    }
    if(b.id==="closeTrial"){$("trialReport").hidden=true;return;}
    if(b.id==="quickTrial"){
      const info=await api("setup"),ide=info.ides.find(i=>i.connected&&info.agents.includes(i.agent));
      if(!ide||!info.projects.length||!info.bound){await show("guide");return toast("请先接入看板、工具与项目");}
      const area=$("trialReport");area.hidden=false;area.textContent="正在验证看板、分支和 MCP…";
      try{
        const r=await api("setup/try",{ide:ide.id,project:info.projects[0].name});
        area.innerHTML=`<div class="item"><strong>试跑 · ${esc(r.id)}</strong>${button("closeTrial","关闭")}</div>`+r.steps.map(s=>`<p class="${s.ok?"good":"error"}">${s.ok?"✓":"✗"} ${esc(s.why)}</p>`).join("");
      }catch(err){area.textContent=err.message;}
    }
  }catch(err){
    if(["createBoard","bindBoard","joinProjects"].includes(b.id)){
      await refresh();await loadGuide();
    }
    guideError(err.message);
  }
}
