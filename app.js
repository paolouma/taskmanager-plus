/* Task Manager Plus - frontend */
const $ = id => document.getElementById(id);
const GROUPS = ['应用', '后台进程', 'Windows 进程'];
let stats = null, paused = false, sortKey = 'cpu', sortDir = -1, selectedPid = null,
    query = '', showHeat = true, collapsed = new Set(), activeTab = 'processes',
    pendingKill = null, killTimer = null, speedTimer = null;

const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const num = n => (Number(n) || 0).toLocaleString('en-US', {maximumFractionDigits:1});

function fmtRate(bps){
  const m = (bps || 0) * 8 / 1e6;
  return m >= 1 ? {v:m.toFixed(2), u:'Mbps'} : {v:(m*1000).toFixed(1), u:'Kbps'};
}
function fmtBytes(n){
  n = n || 0;
  if (n >= 1<<30) return (n/(1<<30)).toFixed(2)+' GB';
  if (n >= 1<<20) return (n/(1<<20)).toFixed(1)+' MB';
  return (n/1024).toFixed(0)+' KB';
}
function fmtMem(b){ return num((b||0)/(1<<20)) + ' MB'; }
function fmtDisk(r){ const v=(r||0)/1e6; return v<0.05 ? '0 MB/秒' : v.toFixed(1)+' MB/秒'; }
function fmtCpu(v){ return v < 0.05 ? '0%' : v.toFixed(1)+'%'; }
function toast(msg){
  const t=$('toast'); t.textContent=msg; t.classList.add('show');
  clearTimeout(t._t); t._t=setTimeout(()=>t.classList.remove('show'),2600);
}
async function api(path, opts){
  try { const r = await fetch(path, opts); return await r.json(); }
  catch(e){ return null; }
}

/* ---------------- canvas helpers ---------------- */
function setupCanvas(c){
  const dpr = window.devicePixelRatio || 1;
  const w = c.clientWidth || 260, h = c.clientHeight || 46;
  if (c.width !== Math.round(w*dpr) || c.height !== Math.round(h*dpr)){
    c.width = Math.round(w*dpr); c.height = Math.round(h*dpr);
  }
  const ctx = c.getContext('2d');
  ctx.setTransform(dpr,0,0,dpr,0,0); ctx.clearRect(0,0,w,h);
  return {ctx,w,h};
}
function drawSeries(c, series, color, maxVal, fill){
  const {ctx,w,h} = setupCanvas(c);
  const arr = (series && series.length) ? series : [0,0];
  const max = maxVal || Math.max(...arr, 1) * 1.15;
  const pad = 3, n = 60;
  const pts = arr.slice(-n).map((v,i,a) => [w-pad-(a.length-1-i)*(w-2*pad)/(n-1), h-pad - Math.min(v/max,1)*(h-2*pad)]);
  if (pts.length === 1) pts.push([w-pad, pts[0][1]]);
  ctx.strokeStyle = '#edf1f5'; ctx.lineWidth = 1;
  for (let k=1;k<4;k++){ ctx.beginPath(); ctx.moveTo(0,h*k/4); ctx.lineTo(w,h*k/4); ctx.stroke(); }
  if (fill){
    const g = ctx.createLinearGradient(0,0,0,h);
    g.addColorStop(0, color+'38'); g.addColorStop(1, color+'05');
    ctx.beginPath(); ctx.moveTo(pts[0][0],h-pad);
    pts.forEach(p=>ctx.lineTo(p[0],p[1]));
    ctx.lineTo(pts[pts.length-1][0],h-pad); ctx.closePath(); ctx.fillStyle=g; ctx.fill();
  }
  ctx.beginPath(); pts.forEach((p,i)=> i?ctx.lineTo(p[0],p[1]):ctx.moveTo(p[0],p[1]));
  ctx.strokeStyle = color; ctx.lineWidth = 1.6; ctx.lineJoin='round'; ctx.stroke();
}
function drawSpark(){
  if (!stats) return;
  const c = $('spark'); const {ctx,w,h} = setupCanvas(c);
  const d = stats.hist_down.map(v=>v*8), u = stats.hist_up.map(v=>v*8);
  const max = Math.max(...d, ...u, 1) * 1.2;
  const n = 60, pad = 2;
  const line = (arr,color,fill)=>{
    const pts = arr.slice(-n).map((v,i,a)=>[w-pad-(a.length-1-i)*(w-2*pad)/(n-1), h-pad-Math.min(v/max,1)*(h-2*pad)]);
    if (pts.length < 2) return;
    if (fill){ const g=ctx.createLinearGradient(0,0,0,h); g.addColorStop(0,color+'40'); g.addColorStop(1,color+'04');
      ctx.beginPath(); ctx.moveTo(pts[0][0],h-pad); pts.forEach(p=>ctx.lineTo(p[0],p[1]));
      ctx.lineTo(pts[pts.length-1][0],h-pad); ctx.closePath(); ctx.fillStyle=g; ctx.fill(); }
    ctx.beginPath(); pts.forEach((p,i)=>i?ctx.lineTo(p[0],p[1]):ctx.moveTo(p[0],p[1]));
    ctx.strokeStyle=color; ctx.lineWidth=1.7; ctx.stroke();
  };
  ctx.strokeStyle='#eef2f6'; ctx.lineWidth=1;
  [1,2,3].forEach(k=>{ctx.beginPath();ctx.moveTo(0,h*k/4);ctx.lineTo(w,h*k/4);ctx.stroke();});
  line(d,'#0b6fd8',true); line(u,'#e07b16',false);
}

/* ---------------- main render ---------------- */
function render(){
  if (!stats) return;
  const d = fmtRate(stats.net_down), u = fmtRate(stats.net_up);
  $('totalDown').textContent = d.v; $('unitDown').textContent = d.u;
  $('totalUp').textContent = u.v;   $('unitUp').textContent = u.u;
  $('peakDown').textContent = (stats.peak_down*8/1e6).toFixed(2)+' Mbps';
  $('sessionTraffic').textContent = fmtBytes(stats.session_recv + stats.session_sent);
  const bw = stats.last_bandwidth;
  const util = bw ? (stats.net_down*8/1e6 / bw * 100) : null;
  $('utilization').textContent = util == null ? '需先测速' : Math.min(util,999).toFixed(1)+' %';
  $('utilization').title = bw ? `基准：最近一次测得下行 ${bw} Mbps` : '点击「测试网速」后自动计算';
  drawSpark();

  $('sumCpu').textContent = Math.round(stats.cpu_percent)+'%';
  $('sumMem').textContent = Math.round(stats.mem_percent)+'%';
  $('sumDisk').textContent = ((stats.disk_read+stats.disk_write)/1e6).toFixed(1)+' MB/秒';
  $('sumNet').textContent = util == null ? '—' : Math.min(util,999).toFixed(1)+'%';
  $('sumGpu').textContent = '—';
  $('sbInfo').textContent = `进程 ${stats.proc_count} · CPU ${Math.round(stats.cpu_percent)}% · 内存 ${Math.round(stats.mem_percent)}% · 逻辑处理器 ${stats.cpu_cores}`;
  $('sbNet').textContent = `↓ ${d.v} ${d.u}　↑ ${u.v} ${u.u}`;
  $('procHint').textContent = `共 ${stats.proc_count} 个进程 · 每秒刷新 · 进程级网络/GPU 无系统计数，显示「—」（总网速见上方增强栏）`;
  if ($('clock')) $('clock').textContent = new Date().toLocaleTimeString('zh-CN',{hour12:false});

  renderTable();
  if (activeTab === 'perf') renderPerf();
}

function heatStyle(v, max){
  if (!showHeat || !v || !max) return '';
  const a = 0.10 + 0.48 * Math.pow(Math.min(v/max,1), 0.65);
  return ` style="background-color:rgba(var(--heat),${a.toFixed(2)})"`;
}

function renderTable(){
  if (!stats) return;
  const wrap = $('tablewrap'), keep = wrap.scrollTop;
  const q = query.trim().toLowerCase();
  let list = stats.processes.filter(p =>
    !q || p.name.toLowerCase().includes(q) || String(p.pid).includes(q) || (p.raw||'').toLowerCase().includes(q));
  const val = p => ({cpu:p.cpu, mem:p.mem, disk:p.disk, net:p.net||0, gpu:p.gpu||0,
                     name:p.name.toLowerCase(), status:(p.status||'').toLowerCase()})[sortKey] ?? 0;
  list.sort((a,b) => typeof val(a)==='string' ? val(a).localeCompare(val(b))*sortDir : (val(a)-val(b))*sortDir);
  const maxima = {};
  ['cpu','mem','disk'].forEach(k=> maxima[k] = Math.max(...list.map(p=>p[k]||0), 0.0001));

  let html = '', total = 0;
  for (const g of GROUPS){
    const rows = list.filter(p=>p.group===g);
    if (!rows.length) continue;
    const closed = collapsed.has(g);
    html += `<tr class="group" data-group="${g}"><td colspan="8"><span class="garrow">${closed?'▸':'▾'}</span>${g} <span class="grp-count">(${rows.length})</span></td></tr>`;
    if (closed) continue;
    for (const p of rows){
      total++;
      const sel = p.pid===selectedPid ? ' selected' : '';
      const title = p.title ? `<span class="ptitle">${esc(p.title)}</span>` : '';
      html += `<tr class="proc${sel}" data-pid="${p.pid}" title="PID ${p.pid} · ${esc(p.raw)}">
        <td class="l indent"><span class="picon" style="background:${esc(p.color)}">${esc(p.icon)}</span><span class="pname">${esc(p.name)}</span>${title}</td>
        <td class="l">${p.status==='running'?'':esc(p.status)}</td>
        <td class="r"${heatStyle(p.cpu,maxima.cpu)}>${fmtCpu(p.cpu)}</td>
        <td class="r"${heatStyle(p.mem,maxima.mem)}>${fmtMem(p.mem)}</td>
        <td class="r"${heatStyle(p.disk,maxima.disk)}>${fmtDisk(p.disk)}</td>
        <td class="r" title="Windows 不提供进程级网络速率计数，本列不伪造数据">—</td>
        <td class="r" title="无可用 GPU 计数，本列不伪造数据">—</td>
        <td class="l"></td></tr>`;
    }
  }
  $('tbody').innerHTML = html;
  wrap.scrollTop = keep;
  $('emptyHint').style.display = total ? 'none' : 'block';
  document.querySelectorAll('.sortarrow').forEach(el=>el.textContent='');
  const arrow = document.querySelector(`.sortarrow[data-sort="${sortKey}"]`) ||
                document.querySelector(`th[data-sort="${sortKey}"] .sortarrow`);
  if (arrow) arrow.textContent = sortDir===-1?'▼':'▲';
}

const PERF_CARDS = [
  {k:'cpu', name:'CPU', color:'#0b6fd8', hist:'hist_cpu', unit:'%', max:100},
  {k:'mem', name:'内存', color:'#8b5cf6', hist:'hist_mem', unit:'%', max:100},
  {k:'disk', name:'磁盘', color:'#0f9d76', hist:'hist_disk', unit:'MB/s', max:null},
  {k:'net', name:'以太网 / 总网速', color:'#e07b16', hist:'hist_down', unit:'Mbps', max:null},
];
function renderPerf(){
  const g = $('perfGrid');
  if (!g.dataset.init){
    g.innerHTML = PERF_CARDS.map(c=>`<div class="perf-card">
      <div class="pc-head"><span>${c.name}</span><b id="pc-${c.k}">—</b></div>
      <div class="pc-sub" id="pcs-${c.k}"></div><canvas id="pcv-${c.k}"></canvas></div>`).join('');
    g.dataset.init = '1';
  }
  const netM = stats.net_down*8/1e6;
  PERF_CARDS.forEach(c=>{
    let v, sub;
    if (c.k==='cpu'){ v=stats.cpu_percent.toFixed(0)+'%'; sub=`${stats.cpu_cores} 个逻辑处理器 · 利用率`; }
    else if (c.k==='mem'){ v=stats.mem_percent.toFixed(0)+'%'; sub=`${fmtBytes(stats.mem_used)} / ${fmtBytes(stats.mem_total)}`; }
    else if (c.k==='disk'){ v=((stats.disk_read+stats.disk_write)/1e6).toFixed(1)+' MB/s'; sub=`读 ${(stats.disk_read/1e6).toFixed(1)} · 写 ${(stats.disk_write/1e6).toFixed(1)} MB/s`; }
    else { v=netM.toFixed(2)+' Mbps'; sub=`↓ ${netM.toFixed(2)} · ↑ ${(stats.net_up*8/1e6).toFixed(2)} Mbps`; }
    $('pc-'+c.k).textContent = v; $('pcs-'+c.k).textContent = sub;
    const arr = c.k==='net' ? stats.hist_down.map(x=>x*8) : stats[c.hist];
    drawSeries($('pcv-'+c.k), arr, c.color, c.max, true);
  });
  const maxNic = Math.max(...stats.nics.map(n=>n.down+n.up), 1);
  $('nicBody').innerHTML = stats.nics.length ? stats.nics.map(n=>`<tr>
      <td title="${esc(n.name)}">${esc(n.name)}</td>
      <td>${(n.down*8/1e6).toFixed(2)} Mbps</td>
      <td>${(n.up*8/1e6).toFixed(2)} Mbps</td>
      <td><span class="mini-bar" style="width:${Math.max(2,Math.round((n.down+n.up)/maxNic*110))}px"></span></td></tr>`).join('')
    : '<tr><td colspan="4">未检测到活动网卡</td></tr>';
}

/* ---------------- speed test panel ---------------- */
function openSpeed(){
  $('overlay').style.display='flex';
  if (!speedTimer){
    pollSpeed();
    speedTimer = setInterval(pollSpeed, 500);
  }
}
function closeSpeed(){ $('overlay').style.display='none'; if (speedTimer){clearInterval(speedTimer); speedTimer=null;} }
async function pollSpeed(){
  const s = await api('/api/speedtest/status'); if (!s) return;
  $('mPing').textContent = s.ping ?? '—';
  $('mJitter').textContent = s.jitter ?? '—';
  $('mDown').textContent = s.down ?? '—';
  $('mUp').textContent = s.up ?? '—';
  $('swBar').style.width = (s.progress||0)+'%';
  $('swPct').textContent = Math.round(s.progress||0)+'%';
  const phases = {idle:'就绪', ping:'① 正在测量延迟与抖动', down:'② 正在测试下行带宽', up:'③ 正在测试上行带宽',
                  done:'✓ 测速完成', error:'× 测速失败'};
  $('swPhase').textContent = s.running ? (phases[s.phase]||'测速中') :
    (s.phase==='done' ? '✓ 测速完成' : s.error ? '× '+s.error : phases.idle);
  $('swStart').disabled = s.running;
  $('swStart').textContent = s.running ? '测速中…' : (s.phase==='done' ? '重新测速' : '开始测速');
  $('swStop').disabled = !s.running;
  $('swLog').innerHTML = (s.log||[]).map(l=>esc(l)).join('<br>');
  $('swLog').scrollTop = $('swLog').scrollHeight;
  $('histBody').innerHTML = (s.history||[]).map(h=>`<tr><td>${esc(h.time)}</td><td>${h.ping??'—'} ms</td>
      <td>${h.down??'—'} Mbps</td><td>${h.up==null?'—':h.up+' Mbps'}</td></tr>`).join('')
      || '<tr><td colspan="4" style="color:#888">暂无记录</td></tr>';
  if (s.down){
    const mb = s.down/8;
    const level = s.down>=300?'带宽优秀（千兆级接入）':s.down>=100?'带宽充裕，4K 视频与多设备并发无压力':
                  s.down>=50?'带宽良好，1080P/网课/视频会议流畅':s.down>=20?'带宽一般，日常浏览与在线办公够用':'带宽较慢，大文件下载或高清视频可能卡顿';
    $('swVerdict').innerHTML = `<b>${level}</b> · 等效下载速度约 <b>${mb.toFixed(2)} MB/s</b>`+
      (s.ping!=null?` · 延迟 ${s.ping} ms（${s.ping<30?'优秀':s.ping<80?'良好':'偏高'}）`:'')+
      (s.jitter!=null?` · 抖动 ${s.jitter} ms`:'');
  } else if (s.error){
    $('swVerdict').textContent = '测速未完成：'+s.error+'。请检查网络后重试。';
  }
}

/* ---------------- events ---------------- */
$('btnSpeed').onclick = openSpeed;
if ($('menuSpeed')) $('menuSpeed').onclick = openSpeed;
$('swClose').onclick = closeSpeed;
$('overlay').onclick = e => { if (e.target === $('overlay') && !$('swStart').disabled) closeSpeed(); };
$('swStart').onclick = async () => { const r = await api('/api/speedtest/start',{method:'POST'}); if(r&&r.ok) pollSpeed(); };
$('swStop').onclick = async () => { await api('/api/speedtest/cancel',{method:'POST'}); toast('已请求停止测速'); };
$('btnOpenTm').onclick = async () => { const r = await api('/api/open-taskmgr',{method:'POST'}); toast(r&&r.ok?'已启动系统任务管理器':'启动失败，可手动按 Ctrl+Shift+Esc'); };
$('btnPause').onclick = () => {
  paused = !paused;
  $('btnPause').textContent = paused ? '▶ 继续' : '⏸ 暂停';
  toast(paused ? '已暂停刷新' : '已恢复刷新');
  if (!paused) tick();
};
$('heatChk').onchange = e => { showHeat = e.target.checked; renderTable(); };
$('search').oninput = e => { query = e.target.value; renderTable(); };
document.querySelectorAll('th[data-sort]').forEach(th => th.onclick = () => {
  const k = th.dataset.sort;
  if (sortKey === k) sortDir = -sortDir;
  else { sortKey = k; sortDir = ['name','status'].includes(k) ? 1 : -1; }
  renderTable();
});
$('tbody').onclick = e => {
  const grp = e.target.closest('tr.group');
  if (grp){ const g=grp.dataset.group; collapsed.has(g)?collapsed.delete(g):collapsed.add(g); renderTable(); return; }
  const row = e.target.closest('tr.proc');
  if (row){ selectedPid = Number(row.dataset.pid); pendingKill=null; renderTable(); }
};
document.querySelectorAll('.tab').forEach(t => t.onclick = () => {
  document.querySelectorAll('.tab').forEach(x=>x.classList.remove('active'));
  t.classList.add('active');
  activeTab = t.dataset.tab;
  document.querySelectorAll('.page').forEach(p=>p.classList.remove('active'));
  if (activeTab==='processes') $('page-processes').classList.add('active');
  else if (activeTab==='perf'){ $('page-perf').classList.add('active'); renderPerf(); }
  else { $('page-other').classList.add('active'); $('phTitle').textContent = t.textContent; }
});
$('btnKill').onclick = async () => {
  if (selectedPid == null) return toast('请先选中一个进程');
  const p = stats.processes.find(x=>x.pid===selectedPid);
  const name = p ? p.name : selectedPid;
  if (pendingKill !== selectedPid){
    pendingKill = selectedPid;
    toast(`再次点击「结束任务」确认结束：${name} (PID ${selectedPid})`);
    clearTimeout(killTimer); killTimer = setTimeout(()=>pendingKill=null, 5000);
    return;
  }
  const r = await api('/api/kill',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({pid:selectedPid})});
  toast(r ? r.msg : '请求失败'); pendingKill=null;
  setTimeout(tick, 400);
};
$('btnLess').onclick = () => toast('本增强版已默认展开详细信息视图');
document.querySelectorAll('.tb-btn').forEach(b => b.onclick = () => {
  const w = document.querySelector('.window');
  if (b.dataset.win==='min') w.classList.toggle('minimized');
  if (b.dataset.win==='max'){ w.classList.toggle('max'); document.querySelector('.desktop').classList.toggle('desktop-max'); }
  if (b.dataset.win==='close'){ w.classList.add('closed'); toast('窗口已关闭；如需停止服务请关闭启动它的命令行窗口'); }
});
document.addEventListener('keydown', e => {
  if (e.key==='Escape') closeSpeed();
  if (e.key==='F5'){ e.preventDefault(); tick(); }
});

async function tick(){
  if (paused) return;
  const s = await api('/api/stats');
  if (s){ stats = s; render(); }
}
tick();
setInterval(tick, 1000);
if (location.hash === '#speedtest') openSpeed();   // 快捷入口：直达测速小工具
