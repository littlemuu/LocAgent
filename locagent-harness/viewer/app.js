"use strict";
const {sessions, replay} = JSON.parse(document.querySelector("#data").textContent);
const app = document.querySelector("#app"), unknown="【待确认】";
const paths = {list:"M4 5h16v14H4z M8 9h1m3 0h5m-9 5h1m3 0h5",compare:"M3 6h7v12H3z M14 6h7v12h-7z",layers:"m3 8 9-5 9 5-9 5z M3 12l9 5 9-5 M3 16l9 5 9-5",pulse:"M2 13h5l3-7 4 13 3-8h5",memory:"M6 6h12v12H6z M9 2v4m6-4v4m-6 12v4m6-4v4M2 9h4m-4 6h4m12-6h4m-4 6h4",coin:"M20 12a8 8 0 1 1-16 0 8 8 0 0 1 16 0 M9 8l3 4 3-4m-3 4v5m-3-4h6",search:"M16 10a6 6 0 1 1-12 0 6 6 0 0 1 12 0m-2 5 6 6",folder:"M3 7V5h6l2 2h10v12H3z"};
const icon = key => '<svg aria-hidden="true" class="icon" viewBox="0 0 24 24"><path d="'+paths[key]+'"/></svg>';
const esc = v => String(v??unknown).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt = n => Number.isFinite(n)?n.toLocaleString("en-US"):unknown;
const money = n => Number.isFinite(n)?"¥"+(n/1e9).toFixed(4):unknown;
const tag = s => '<span class="tag '+(["none","truncate","summarize","diagnostic","memory"].includes(s)?s:"")+'">'+esc(s)+'</span>';
const pill = s => '<span class="pill '+(s==="完成"?"":s==="超预算停机"?"warn":"bad")+'">'+esc(s)+'</span>';
const pretty = v => typeof v==="string"?v:JSON.stringify(v,null,2);
const pre = v => '<pre>'+esc(v==null?unknown:pretty(v))+'</pre>';
const fold = (title,content) => '<details><summary>'+esc(title)+'</summary>'+content+'</details>';
const heading = (title,sub,right="") => '<div class="heading"><div><h1>'+esc(title)+'</h1><p>'+esc(sub)+'</p></div>'+right+'</div>';
const kpi = (key,name,val,note) => '<div class="kpi"><label>'+icon(key)+esc(name)+'</label><b class="value">'+esc(val)+'</b><small>'+esc(note)+'</small></div>';
const panel = (title,body,right="") => '<article class="panel"><div class="panel-head"><h2>'+esc(title)+'</h2>'+right+'</div>'+body+'</article>';
const empty = s => '<div class="empty">'+esc(s)+'</div>';
const opt = (v,txt,selected) => '<option value="'+esc(v)+'" '+(selected?"selected":"")+'>'+esc(txt)+'</option>';
const url = (...args) => '#'+args.map(encodeURIComponent).join('/');
const pageSize=8, filters={q:"",arm:"",status:"",page:0};
document.querySelector("#navList").innerHTML=icon("list")+"会话列表";
document.querySelector("#navCompare").innerHTML=icon("compare")+"策略对比";
function nav(compare,title) {
  document.querySelector("#navList").classList.toggle("active",!compare);
  document.querySelector("#navCompare").classList.toggle("active",compare);
  document.querySelector("#crumb").innerHTML=icon("folder")+'<span>LocAgent</span><span>/</span><b>'+esc(title)+'</b>';
  document.title=title+" · Context Atlas";
}
function list() {
  nav(false,"会话列表");
  const writ=sessions.filter(s=>s.rounds.some(r=>r.memory?.length));
  const tr=sessions.reduce((n,s)=>n+s.rounds.filter(r=>r.changes.length).length,0);
  const settled=sessions.filter(s=>s.cost!=null);
  app.innerHTML=heading("会话列表","浏览已保存的会话日志，查看预算使用、压缩事件与工作记忆。")+
    '<div class="kpis">'+kpi("layers","已载入会话",fmt(sessions.length),"按独立会话统计")+
    kpi("pulse","触发压缩轮数",fmt(tr),"同一轮仅计一次")+
    kpi("memory","含工作记忆的会话",fmt(writ.length),"有可见记忆条目的会话")+
    kpi("coin","已知结算金额",settled.length?money(settled.reduce((n,s)=>n+s.cost,0)):unknown,settled.length+" 场有结算记录")+'</div>'+
    '<article class="panel tablepanel"><div class="panel-head"><h2>会话记录</h2><div class="controls"><label class="field">'+icon("search")+'<input id="query" aria-label="搜索会话 ID" placeholder="搜索会话 ID" value="'+esc(filters.q)+'"></label>'+
    '<select id="armFilter" aria-label="筛选策略">'+opt("","全部策略",!filters.arm)+["none","truncate","summarize","diagnostic","memory"].map(a=>opt(a,a,filters.arm===a)).join("")+'</select>'+
    '<select id="statusFilter" aria-label="筛选状态">'+opt("","全部状态",!filters.status)+["完成","超预算停机","中断"].map(a=>opt(a,a,filters.status===a)).join("")+'</select></div></div>'+
    '<div class="scroll"><table><thead><tr><th>会话 ID</th><th>策略</th><th class="num">预算</th><th class="num">轮数</th><th class="num">总 token</th><th class="num">结算金额</th><th>状态</th></tr></thead><tbody id="rows"></tbody></table></div><div class="pager" id="pages"></div></article>';
  function update() {
    const data=sessions.map((s,i)=>({s,i})).filter(({s})=>(!filters.arm||s.strategy===filters.arm)&&(!filters.status||s.status===filters.status)&&s.id.toLowerCase().includes(filters.q.toLowerCase()));
    const start=filters.page*pageSize;
    document.querySelector("#rows").innerHTML=data.slice(start,start+pageSize).map(({s,i})=>'<tr><td><a class="rowlink" title="'+esc(s.id)+'" href="'+url("session",s.id,1)+'">'+esc(s.id)+'</a><small>'+esc(s.source)+(s.example?" · 示例":"")+'</small></td><td>'+tag(s.strategy)+'</td><td class="num">'+fmt(s.budget)+'</td><td class="num">'+fmt(s.rounds.length)+'</td><td class="num">'+fmt(s.tokens)+'</td><td class="num">'+money(s.cost)+'</td><td>'+pill(s.status)+'</td></tr>').join("")||'<tr><td class="noresults" colspan="7">没有匹配的会话</td></tr>';
    document.querySelector("#pages").innerHTML='<span>'+ (data.length?(start+1)+"–"+Math.min(start+pageSize,data.length):"0")+' / '+data.length+' 条记录</span><div class="buttons"><button id="prevPage" '+(!start?"disabled":"")+'>上一页</button><button id="nextPage" '+(start+pageSize>=data.length?"disabled":"")+'>下一页</button></div>';
    document.querySelector("#prevPage").onclick=()=>{filters.page--;update()};
    document.querySelector("#nextPage").onclick=()=>{filters.page++;update()};
  }
  for(const [id,key] of [["query","q"],["armFilter","arm"],["statusFilter","status"]]){
    document.getElementById(id).addEventListener("input",e=>{filters[key]=e.target.value;filters.page=0;update()});
  }
  update();
}
function buttons(i,n) {
  return '<div class="buttons"><button data-step="'+(i-1)+'" '+(i<=0?"disabled":"")+'>← 上一轮</button><span class="counter">'+(i+1)+' / '+n+'</span><button data-step="'+(i+1)+'" '+(i>=n-1?"disabled":"")+'>下一轮 →</button></div>';
}
function strip(rounds,index) {
  return '<div class="stepbar" aria-label="跳转轮次">'+rounds.map((r,i)=>'<button title="第 '+r.step+' 轮'+(r.mark?' · 触发压缩':'')+'" class="'+(i===index?"on ":"")+(r.mark?"mark":"")+'" data-step="'+i+'">'+r.step+'</button>').join("")+'</div>';
}
function chart(rounds,index,budget) {
  const w=960,h=155,l=52,r=20,t=12,b=23;
  const mx=Math.max(1,budget||0,...rounds.flatMap(o=>[o.before||0,o.input||0]))*1.10;
  const x=i=>l+(w-l-r)*(rounds.length===1?.5:i/Math.max(1,rounds.length-1));
  const y=v=>h-b-(h-b-t)*v/mx;
  function line(key,color,dash="") {
    let active=false,d="";
    rounds.forEach((o,i)=>{if(o[key]==null){active=false;return}d+=(active?" L":" M")+x(i)+" "+y(o[key]);active=true});
    return '<path d="'+d+'" fill="none" stroke="'+color+'" stroke-width="2.6" '+dash+'/>';
  }
  let svg='<svg role="img" aria-label="逐轮输入 token 与预算线" class="chart" viewBox="0 0 '+w+' '+h+'" preserveAspectRatio="none">';
  for(const v of [0,Math.round(mx/2),Math.round(mx)]) svg+='<path d="M'+l+' '+y(v)+'H'+(w-r)+'" stroke="#dfe7eb" stroke-dasharray="3 5"/><text x="0" y="'+(y(v)+4)+'">'+fmt(v)+'</text>';
  svg+='<rect x="'+(x(index)-8)+'" y="'+t+'" width="16" height="'+(h-t-b)+'" rx="5" fill="#dff2e9"/>';
  if(budget) svg+='<path d="M'+l+' '+y(budget)+'H'+(w-r)+'" stroke="#c88043" stroke-dasharray="6 4"/><text x="'+(w-r)+'" text-anchor="end" y="'+(y(budget)-4)+'">预算 '+fmt(budget)+'</text>';
  svg+=line("before","#96a6b5",'stroke-dasharray="5 4"')+line("input","#087b72");
  rounds.forEach((o,i)=>{if(o.input!=null)svg+='<circle cx="'+x(i)+'" cy="'+y(o.input)+'" r="'+(i===index?5:3.2)+'" fill="'+(o.mark?"#cd793a":"#087b72")+'"><title>第 '+o.step+' 轮 · '+fmt(o.input)+'</title></circle>';
    if(rounds.length<=20||i%5===0||i===index)svg+='<text x="'+x(i)+'" text-anchor="middle" y="'+(h-3)+'">'+o.step+'</text>';});
  return svg+'</svg>';
}
const legend='<div class="legend"><span><i class="raw"></i>压缩前</span><span><i></i>处理后</span><span><i class="limit"></i>预算 / 压缩标记</span></div>';
function memPanel(r) {
  if(r.memory==null)return panel("工作记忆",empty(unknown+" 本轮日志缺少可解析的记忆快照。")+(r.memory_text?fold("快照原文",pre(r.memory_text)):""));
  const diff=r.diff;
  const row=(m,cls,sign)=>'<div class="memrow '+cls+'"><b>'+sign+' '+esc(m.kind)+'</b> '+esc(m.value)+'</div>';
  let body=r.memory.map(m=>row(m,diff?.added.includes(m)?"plus":"", "")).join("");
  if(diff)body=diff.added.map(m=>row(m,"plus","+ 新增")).join("")+
    diff.modified.map(m=>row(m.old,"minus","− 修改前")+row(m.new,"change","~ 修改后")).join("")+
    diff.removed.map(m=>row(m,"minus","− 删除")).join("")+
    r.memory.filter(m=>!diff.added.some(x=>pretty(x)===pretty(m))&&!diff.modified.some(x=>pretty(x.new)===pretty(m))).map(m=>row(m,"","保留")).join("");
  else body=empty(unknown+" 上一轮快照缺失，无法比较。")+body;
  if(!r.memory.length&&!body)body=empty("本轮上下文没有 working_memory 条目。");
  if(r.memory_text)body+=fold("查看 working_memory 全文",pre(r.memory_text));
  return panel("工作记忆",body,'<span class="counter">'+r.memory.length+' 项</span>');
}
function compressionText(messages) {
  if (!Array.isArray(messages)) return pretty(messages);
  return messages.map(message=>{
    const content = message.content;
    if (typeof content !== "string") return pretty(message);
    try {
      const parsed = JSON.parse(content);
      if (typeof parsed?.text === "string") return parsed.text;
    } catch {} // Truncated tool fragments can be plain text.
    return content;
  }).join("\n\n");
}
function compressionPanel(r){
  if(!r.changes.length)return panel("压缩记录",empty("本轮没有记录压缩事件。"));
  let body='<div class="change-list">'+r.changes.map(c=>'<div class="tools"><strong>'+esc((c.roles||[]).join(" / ")||unknown)+'</strong> <span class="counter">'+(c.original_chars!=null?fmt(c.original_chars)+" → "+fmt(c.sent_chars)+" 字符":fmt(c.before)+" → "+fmt(c.after)+" token")+'</span>'+
    (c.original!=null?fold("查看原文与替换内容",'<div class="before-after"><div><b>压缩前原文</b>'+pre(compressionText(c.original))+'</div><div><b>替换后内容</b>'+pre(compressionText(c.replacement))+'</div></div>'+fold('查看完整事件消息 JSON',pre(c.original)+pre(c.replacement))):"")+'</div>').join("")+'</div>';
  if(r.legacy.length)body+=fold("查看归档原文与最终请求差异（整轮）",r.legacy.map(c=>pre(c.original)+pre(c.replacement)).join(""));
  else if(r.changes.some(c=>c.original==null))body+=empty(unknown+" 旧日志没有保存该事件的完整原文。");
  return panel("压缩记录",body,'<span class="counter">'+r.changes.length+' 次</span>');
}
function sessionView(i,idx) {
  const s=sessions[i]; if(!s){list();return}
  nav(false,"会话详情");
  const n=s.rounds.length, index=Math.max(0,Math.min(n-1,idx||0)),r=s.rounds[index];
  const points=s.rounds.map(t=>({...t,mark:t.changes.length>0,before:t.before??t.input}));
  app.innerHTML=heading(s.id,s.source+(s.example?" · 示例":"")+"　/　"+(s.terminal||(s.rounds.some(t=>t.interruption)?"已记录进程中断":"日志未见终态，进程状态【待确认】")),'<a href="#list" class="back">← 会话列表</a>')+
    '<div class="meta" style="margin:-8px 0 18px">'+tag(s.strategy)+pill(s.status)+'<span class="soft">预算 '+fmt(s.budget)+' token · '+n+' 轮 · 结算 '+money(s.cost)+'</span></div>';
  if(!r){app.innerHTML+=empty("尚无已记录的轮次。");return}
  app.innerHTML+=panel("上下文预算",chart(points,index,s.budget)+strip(points,index),legend)+
    '<div class="roundtitle"><h2>第 '+r.step+' 轮</h2>'+buttons(index,n)+(r.interruption?'<span class="pill warn">'+esc(r.interruption)+' 中断</span>':'')+(r.resumed?'<span class="tag memory">已恢复</span>':'')+(r.attempts>1?'<span class="soft">第 '+r.attempts+' 次尝试</span>':'')+'</div>'+
    '<div class="note" style="margin-bottom:15px">发送前计数 <b class="mono">'+fmt(r.input)+'</b> token　·　'+(r.sent?'已记录请求 · 回执输入 '+fmt(r.actual):'未记录发送请求')+'　·　'+esc(r.tokenizer??unknown)+'</div>'+
    (r.reused_receipt?'<div class="note recovery">已复用已结算回执 <b class="mono">'+esc(r.reused_receipt)+'</b> · 恢复的工作记忆 SHA-256 <b class="mono">'+esc(r.restored_memory_sha256)+'</b></div>':'')+
    '<div class="grid"><div>'+memPanel(r)+'</div><div>'+compressionPanel(r)+panel("工具调用",r.tools.length?r.tools.map(c=>'<div class="tools"><b class="mono">'+esc(c.name)+'</b><div class="tool-snippet">'+esc(c.result??unknown)+'</div>'+fold("参数与结果摘要",pre(c.args)+pre(c.result))+'</div>').join(""):empty("本轮没有记录工具调用。"))+'</div></div>';
  bindSteps(j=>url("session",s.id,j+1));
}
function bindSteps(path){document.querySelectorAll("[data-step]").forEach(btn=>btn.onclick=()=>location.hash=path(Number(btn.dataset.step)));}
const kinds=[[2,"报错 / Traceback 行","error_line"],[0,"金标文件路径","gold_path"],[1,"补丁文件名","patch_filename"]];
function compare(ci,limit,idx) {
  nav(true,"策略对比");
  const c=replay[ci]??replay[0];if(!c){app.innerHTML=heading("策略对比","离线回放")+empty(unknown+" 未找到逐轨迹回放结果。");return}
  ci=replay.indexOf(c);
  const budgets=[...new Set(c.variants.map(v=>v.budget))];if(!budgets.includes(limit))limit=budgets.includes(8192)?8192:budgets[0];
  const n=c.count,index=Math.max(0,Math.min(n-1,idx||0)),turn=c.rounds[index];
  const choices='<div class="comparebar"><label>轨迹 <select id="case">'+replay.map((x,j)=>opt(j,x.id,j===ci)).join("")+'</select></label><label>输入预算 <select id="budget">'+budgets.map(b=>opt(b,fmt(b),b===limit)).join("")+'</select></label></div>';
  app.innerHTML=heading("策略对比","同一历史请求逐轮回放，对照 truncate 与 memory 保留的证据。")+panel("离线轨迹",choices, '<span class="counter">holdout50 · R1</span>');
  const points=Array.from({length:n},(_,j)=>({step:j+1,mark:Object.values(c.rounds[j]?.budgets[limit]||{}).some(a=>a.compressed)}));
  app.innerHTML+=panel("第 "+(index+1)+" 轮"+(turn?"　·　原始输入 "+fmt(turn.before)+" token":""),strip(points,index),buttons(index,n));
  function card(arm){
    const v=c.variants.find(x=>x.budget===limit&&x.strategy===arm);
    const value=turn?.budgets[limit]?.[arm];
    let inner='<div class="section-head"><h2>'+esc(arm)+'</h2>'+tag(value?(value.compressed?"已压缩":"未压缩"):unknown)+'</div><div class="soft">处理后输入 <b class="mono">'+fmt(value?.after)+'</b> token</div><hr>';
    for(const [k,title,key] of kinds){
      const seen=turn?.seen[k]??[], kept=value?.kept[k]??[];
      inner+='<div class="section-head"><b>'+title+'</b><span class="counter">'+(value?kept.length+" / "+seen.length:unknown)+'</span></div>';
      if(value){
        inner+=kept.length?kept.map(id=>'<div class="evidence plus">'+esc(c.anchors[id])+'</div>').join(""):empty(seen.length?"本轮未保留":"原始输入无此项");
        const lost=seen.filter(id=>!kept.includes(id));
        if(lost.length)inner+=fold("查看丢失项（"+lost.length+"）",lost.map(id=>'<div class="evidence minus">'+esc(c.anchors[id])+'</div>').join(""));
      }else inner+=empty(unknown+" 缺少逐轮锚点；整条轨迹保留 "+fmt(v?.[key+"_kept"])+" / "+fmt(v?.[key+"_seen"])+"。");
    }
    return '<article class="arm-card '+arm+'">'+inner+'</article>';
  }
  app.innerHTML+='<div class="arms">'+card("truncate")+card("memory")+'</div><p class="soft">分母为原始请求中可见的去重项，分子为处理后仍可见的项。金标路径和最终补丁文件名仅在离线评分阶段读取。</p>';
  document.querySelector("#case").onchange=e=>location.hash=url("compare",replay[Number(e.target.value)].id,limit,1);
  document.querySelector("#budget").onchange=e=>location.hash=url("compare",c.id,e.target.value,1);
  bindSteps(j=>url("compare",c.id,limit,j+1));
}
function render(){
  const [route,id,budget,round]=location.hash.slice(1).split("/");
  let ident;try{ident=decodeURIComponent(id??"")}catch{ident=""}
  if(route==="session")sessionView(sessions.findIndex(s=>s.id===ident),Number(budget)-1);
  else if(route==="compare")compare(Math.max(0,replay.findIndex(c=>c.id===ident)),Number(budget)||8192,Number(round)-1);
  else list();
}
window.addEventListener("hashchange",render);render();
