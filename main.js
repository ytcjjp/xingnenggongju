'use strict';
const $=id=>document.getElementById(id), all=s=>Array.from(document.querySelectorAll(s));
const paths={
  activity:'M2 12h5l3-8 4 16 3-8h5', book:'M4 5a2 2 0 012-2h13v18H6a2 2 0 01-2-2zm0 14a2 2 0 012-2h13M8 8h7m-7 4h4',
  help:'M22 12a10 10 0 11-20 0 10 10 0 0120 0M9 9a3 3 0 115 2c-1 1-2 1-2 3m0 3v.2',
  folder:'M2 6q0-2 2-2h6l2 3h8q2 0 2 2v9q0 2-2 2H4q-2 0-2-2ZM2 10h20',
  sliders:'M3 6h5m4 0h9M3 18h9m4 0h5M10 4a2 2 0 110 4 2 2 0 010-4M14 16a2 2 0 110 4 2 2 0 010-4',
  android:'M3 15a9 9 0 0118 0H3zM8 7L6 4m10 3 2-3M8 11h.2m7.6 0h.2M4 19h16',
  apple:'M16 3q-3 0-4 3 3 0 4-3ZM12 9Q6 5 4 11c-1 4 3 11 5 10q3-2 6 0 3 1 5-5-5-3 0-7-3-3-8 0z',
  refresh:'M20 10a8 8 0 10-1 7M20 4v6h-6', play:'M6 4v16l14-8z',demo:'M4 4h16v13H4zM8 21h8m-4-4v4m-2-14 5 3.5-5 3.5z',
  pause:'M8 5v14m8-14v14', flag:'M5 21V4q4-2 8 0t7 0v10q-3 2-7 0t-8 0',
  camera:'M2 9q0-2 2-2h3l2-3h6l2 3h3q2 0 2 2v9q0 2-2 2H4q-2 0-2-2zM16 13a4 4 0 11-8 0 4 4 0 018 0',
  square:'M5 5h14v14H5z',arrow:'M5 12h14m-6-6 6 6-6 6',
  cpu:'M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3',
  ram:'M2 6h20v11H2zM6 10v3m4-3v3m4-3v3m4-3v3M6 17v2m4-2v2m4-2v2m4-2v2',
  bars:'M4 19v-6m5 6V6m6 13V9m5 10V3'
};
function icon(key){return '<svg width="17" height="17" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="'+paths[key]+'"/></svg>'}
all('[data-i]').forEach(i=>i.innerHTML=icon(i.dataset.i));
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const num=(x,n=1)=>Number.isFinite(x)?Number(x.toFixed(n)).toLocaleString('en-US',{maximumFractionDigits:n}):'—';
const clock=x=>[Math.floor(x/3600),Math.floor(x/60)%60,Math.floor(x)%60].map(n=>String(n).padStart(2,'0')).join(':');
let config, metrics, platform='Android', apps=[], state={state:'idle'}, busy=false, capturing=false, polling=false, timer, records=[], picks=[], hover=null, pollVersion=0;
const cards=['fps','cpu','memory_mb','jank'];
const active=()=>['recording','paused','saving'].includes(state.state);
function toast(msg,ms=4200){$('toast').textContent=msg;$('toast').hidden=false;clearTimeout(timer);timer=setTimeout(()=>$('toast').hidden=true,ms)}
async function api(key,data={}){
  const response=await window.pywebview.api.request(key,data);
  if(!response.ok)throw Error(response.error);
  return response.value
}
async function attempt(fn){try{return await fn()}catch(e){toast(e.message,7500)}}
function modal(title,desc,mark=false){
  $('modalTitle').textContent=title;$('modalDesc').textContent=desc;$('markText').hidden=!mark;$('markText').value='';
  const box=$('modal');box.returnValue='cancel';box.showModal();if(mark)$('markText').focus();
  return new Promise(resolve=>{
    const finish=ok=>{box.close();resolve(ok)};
    box.querySelector('form').onsubmit=e=>{e.preventDefault();finish(true)};
    $('cancel').onclick=()=>finish(false);
    box.oncancel=e=>{e.preventDefault();finish(false)}
  })
}

function tab(name){
  all('.view').forEach(e=>e.hidden=e.id!==name);
  all('[data-tab]').forEach(e=>e.classList.toggle('on',e.dataset.tab===name));
  if(name==='history')attempt(loadHistory);
  if(name==='live')draw();
  window.scrollTo(0,0)
}
all('[data-tab]').forEach(b=>b.onclick=()=>tab(b.dataset.tab));
$('goHelp').onclick=()=>tab('help');$('back').onclick=()=>tab('live');
all('[data-link]').forEach(b=>b.onclick=()=>attempt(()=>api('link',{name:b.dataset.link})));
$('folder').onclick=()=>attempt(()=>api('folder'));
function selectOS(os){
  if(busy||active())return;
  platform=os;apps=[];$('app').value='';$('options').hidden=true;
  $('device').replaceChildren(new Option('请先扫描设备',''));
  const ios=os==='iOS';
  $('android').classList.toggle('on',!ios);$('ios').classList.toggle('on',ios);
  $('mount').hidden=true;
  $('message').textContent=ios?'用 USB 连接，解锁并选择信任此电脑。':config.pinned?'仅连接本机指定的 '+config.pinned:'连接数据线，开启并允许 USB 调试。';
  $('app').placeholder=ios?'搜索应用或输入 Bundle ID':'搜索应用或输入包名';
  controls()
}
$('android').onclick=()=>selectOS('Android');$('ios').onclick=()=>selectOS('iOS');
function controls(){
  const running=active(), ready=!!$('device').value, paused=state.state==='paused', on=state.state==='recording';
  $('config').disabled=busy||running;
  $('refreshApps').disabled=$('app').disabled=!ready;
  $('start').disabled=busy||running||!ready||!$('app').value.trim();$('demo').disabled=busy||running;
  $('mark').disabled=$('pause').disabled=$('stop').disabled=!on&&!paused;
  $('shot').disabled=!on||!!state.meta?.demo||capturing;
  $('pause').innerHTML=paused?icon('play')+'继续':icon('pause')+'暂停';
  $('mount').hidden=platform!=='iOS'||!ready;
  $('demo').title='使用模拟数据预览采集和报告，不连接手机';
  $('shot').title=state.meta?.demo?'演示模式不截取手机画面':'将当前手机画面保存到报告'
}
async function deviceJob(fn){
  if(busy||active())return;
  busy=true;controls();
  try{await fn()}catch(e){$('message').textContent=e.message;toast(e.message,6500)}
  finally{busy=false;controls()}
}
const deviceData=()=>({platform,serial:$('device').value});
async function listApps(){
  apps=[];$('app').value='';$('options').hidden=true;
  if(!$('device').value)return;
  $('message').textContent='正在读取应用列表…';
  apps=await api('apps',deviceData());
  const fg=apps.find(a=>a.name.startsWith('前台 · '));
  if(fg)$('app').value=fg.id;
  const port=$('device').selectedOptions[0]?.dataset.port;
  $('message').textContent=(platform==='Android'&&config.pinned?'仅连接 '+config.pinned+' · ':'')+(port?'ADB '+port+' · ':'')+'已读取 '+apps.length+' 个应用。'+(fg?'已选择前台应用，请核对包名。':'请在手机前台打开目标应用。')
}
$('scan').onclick=()=>deviceJob(async()=>{
  $('message').textContent='正在扫描设备…';$('app').value='';apps=[];
  $('device').replaceChildren(new Option('请先扫描设备',''));
  const found=await api('devices',{platform});
  if(!found.length){$('message').textContent='未发现设备，请检查数据线、驱动和手机授权。';return}
  const options=found.map(d=>{
    const option=new Option(d.name+' · '+platform+(d.version?' '+d.version:'')+(platform==='Android'&&config.pinned?'':' · '+d.id.slice(-6)),d.id);
    if(d.adb_port)option.dataset.port=d.adb_port;
    return option
  });
  if(found.length>1)options.unshift(new Option('请选择测试设备',''));
  $('device').replaceChildren(...options);
  $('message').textContent='已发现 '+found.length+' 台设备';
  await listApps()
});
$('device').onchange=$('refreshApps').onclick=()=>deviceJob(listApps);
$('mount').onclick=async()=>{
  if(await modal('准备开发者镜像','可能需要下载与当前 iOS 匹配的开发者镜像，并向 Apple 提交设备个性化签名请求。确认后会在所选设备上挂载镜像，最多等待 5 分钟。')){
    deviceJob(async()=>{$('message').textContent='正在准备镜像，请保持连接…';
    $('message').textContent=await api('mount',{...deviceData(),confirmed:true})})
  }
};
function filterApps(){
  const box=$('options'), keyword=$('app').value.trim().toLowerCase();
  const list=apps.filter(a=>a.id===keyword||a.name.toLowerCase().includes(keyword)||a.id.toLowerCase().includes(keyword)).slice(0,150);
  box.replaceChildren(...list.map(a=>{
    const b=document.createElement('button');b.textContent=a.name.includes(a.id)?a.name:a.name+' · '+a.id;
    b.onmousedown=e=>e.preventDefault();
    b.onclick=()=>{$('app').value=a.id;box.hidden=true;controls()};
    return b
  }));box.hidden=!list.length
}
$('app').onfocus=()=>{$('app').select();filterApps()};
$('app').oninput=()=>{filterApps();controls()};
$('app').onblur=()=>setTimeout(()=>{$('options').hidden=true},160);
$('app').onkeydown=e=>{if(e.key==='Escape')$('options').hidden=true;if(e.key==='Enter')$('options').firstElementChild?.click()};
async function start(demo){
  if(active()||busy)return;
  busy=true;controls();pollVersion++;
  try{
    const s=await api('start',{...deviceData(),app_id:$('app').value.trim(),title:$('name').value,demo,
      limit:+$('limit').value,interval:parseInt($('interval').value),target_fps:parseInt($('target').value)});
    $('metric').value='fps';render(s)
  }finally{busy=false;controls()}
}
$('start').onclick=()=>attempt(()=>start(false));$('demo').onclick=()=>attempt(()=>start(true));
async function command(name,label){
  const version=++pollVersion;
  const s=await api(name,{key:state.key,label});
  if(version===pollVersion)render(s)
}
$('stop').onclick=()=>attempt(()=>command('stop'));
$('pause').onclick=()=>attempt(()=>command(state.state==='paused'?'resume':'pause'));
$('mark').onclick=async()=>{if(await modal('添加场景标记','标记会出现在趋势图和报告中，可用于按场景统计。',true))attempt(()=>command('mark',$('markText').value))};
$('shot').onclick=()=>attempt(async()=>{
  capturing=true;controls();
  try{await command('shot');toast('已将手机截图保存到本次报告')}finally{capturing=false;controls()}
});
$('openLatest').onclick=()=>attempt(()=>api('report',{key:state.key}));
async function poll(){
  if(!active()||polling)return;
  const version=pollVersion;polling=true;
  try{const s=await api('status');if(version===pollVersion)render(s)}
  catch(e){toast(e.message)}finally{polling=false}
}
function initMetrics(){
  for(const [key,[name,unit,color]] of Object.entries(metrics)){
    $('metric').add(new Option(name+' · '+unit,key));
    const btn=document.createElement('button');
    btn.dataset.metric=key;btn.style.setProperty('--c',color);btn.onclick=()=>{$('metric').value=key;draw()};
    if(cards.includes(key)){
      btn.className='card';
      btn.innerHTML='<div class="line">'+name+'<i>'+icon(['activity','cpu','ram','bars'][cards.indexOf(key)])+'</i></div><span class="num"></span><small>'+unit+'</small><div class="muted"></div>';
      $('cards').append(btn)
    }else{
      btn.className='gauge';btn.innerHTML='<span>'+name+'</span><b></b><small>'+unit+'</small>';$('gauges').append(btn)
    }
  }
  for(const k of cards)$('cards').append(document.querySelector('[data-metric="'+k+'"]'))
}
function render(s){
  state=s;
  const latest=s.rows?.at(-1)||{}, events=s.events||[], m=s.meta, done=s.state==='done';
  document.body.dataset.state=s.state;document.body.dataset.count=s.count||0;
  $('state').textContent=(m?.demo?'演示 · ':'')+({idle:'待开始',recording:'采集中',paused:'已暂停',saving:'保存中',done:'已结束',failed:'保存失败'})[s.state];
  $('state').classList.toggle('demo',!!m?.demo);
  $('clock').textContent=clock(s.duration||0);
  $('counter').textContent=(s.count||0)+' 个样本';
  $('notice').hidden=!m;$('openLatest').hidden=!done;
  $('notice').classList.toggle('warn',!!s.error||!!m?.demo);
  $('noticeText').textContent=s.error|| (done?s.reason+'，报告已保存在本机。':s.state==='saving'?'正在结束采集并生成本地报告…':m?.demo?'演示数据 · 未连接手机，结束后可查看示例报告。':m?[m.device,m.app_id,latest.note].filter(Boolean).join(' · '):'');
  $('source').textContent=[latest.source||(!m?'暂无采集数据':'等待数据源'),m&&m.interval+' 秒采样', m?.limit?'定时 '+clock(m.limit):''].filter(Boolean).join(' · ');
  $('source').title=$('source').textContent;
  for(const btn of all('[data-metric]')){
    const k=btn.dataset.metric,jank=k.endsWith('jank');
    btn.querySelector('b,.num').textContent=num(jank?s.sums?.[k]:latest[k],jank?0:1);
    if(btn.classList.contains('card')){
      btn.querySelector('.muted').textContent=k==='jank'?'含严重卡顿 '+num(s.sums?.big_jank,0)+' 次':'平均 '+num(s.mean?.[k])+' '+metrics[k][1]
    }
  }
  $('eventCount').textContent=(events.length>=80?'最近 ':'')+events.length+' 条';
  $('events').innerHTML=events.length?events.slice().reverse().map(e=>'<div class="event"><time>'+clock(e.t)+'</time>'+esc(e.label)+'</div>').join(''):'测试中可添加场景标记，用于分段分析。';
  controls();draw()
}
function draw(){
  if(!metrics||$('live').hidden)return;
  const k=$('metric').value, [name,unit,color]=metrics[k], canvas=$('canvas'), w=canvas.clientWidth,h=canvas.clientHeight,dpr=devicePixelRatio;
  if(!w||!h)return;
  all('[data-metric]').forEach(b=>b.classList.toggle('active',b.dataset.metric===k));
  canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);
  const c=canvas.getContext('2d');c.scale(dpr,dpr);c.font='12px Segoe UI, Microsoft YaHei UI';
  const span=+$('range').value, end=Math.max(span,state.duration||0), from=end-span;
  const rows=(state.rows||[]).filter(r=>r.t>=from), good=rows.filter(r=>Number.isFinite(r[k]));
  const target=k==='fps'&&state.meta?.target_fps;
  let max=Math.max(1,target||0,...good.map(r=>r[k]));
  max=unit==='%'?100:k.endsWith('jank')?Math.max(4,Math.ceil(max/4)*4):Math.ceil(max*1.12/4)*4;
  const left=53,right=w-24,top=13,bottom=h-26;
  const X=t=>left+(t-from)/span*(right-left), Y=v=>bottom-v/max*(bottom-top);
  function line(x1,y1,x2,y2,clr,width=1){c.beginPath();c.strokeStyle=clr;c.lineWidth=width;c.moveTo(x1,y1);c.lineTo(x2,y2);c.stroke()}
  c.textBaseline='middle';c.fillStyle='#778a96';
  for(let i=0;i<=4;i++){
    const v=max*i/4,y=Y(v);c.setLineDash([3,4]);line(left,y,right,y,'#dee7eb');c.setLineDash([]);
    c.textAlign='right';if(good.length)c.fillText(num(v),left-10,y)
  }
  $('tip').hidden=true;$('empty').hidden=good.length>0;
  if(!good.length){
    $('emptyTitle').textContent=!state.meta?'等待开始测试':!state.count&&active()?'正在连接采集服务…':'暂无'+name+'数据';
    $('emptyHint').textContent=!state.meta?'选择设备和目标应用，或体验演示模式':state.meta.platform==='iOS'&&['frame_ms','jank','big_jank'].includes(k)?'iOS 暂不提供逐帧指标':'请检查应用是否在前台，或切换其他指标';
    return
  }
  c.textAlign='center';
  for(let i=0;i<=6;i++){let t=from+i*span/6;c.fillText(clock(t).slice(t>=3600?0:3),X(t),h-9)}
  if(target){
    c.setLineDash([5,5]);line(left,Y(target),right,Y(target),'#80c4af');c.setLineDash([]);
    c.textAlign='right';c.fillStyle='#33826c';c.fillText('目标 '+target,right,Y(target)-10)
  }
  for(const e of state.events.filter(e=>e.t>=from)){
    c.setLineDash([3,4]);line(X(e.t),top,X(e.t),bottom,'#d4994e');c.setLineDash([]);
    c.fillStyle='#d4994e';c.fillRect(X(e.t)-2,top,5,5)
  }
  let prev=null;
  for(const r of rows){
    if(!Number.isFinite(r[k])){prev=null;continue}
    const x=X(r.t), y=Y(r[k]);
    if(prev&&r.t-prev.t<=state.meta.interval*2.5){
      const grad=c.createLinearGradient(0,top,0,bottom);grad.addColorStop(0,color+'34');grad.addColorStop(1,color+'03');
      c.fillStyle=grad;c.beginPath();c.moveTo(X(prev.t),bottom);c.lineTo(X(prev.t),Y(prev[k]));c.lineTo(x,y);c.lineTo(x,bottom);c.fill();
      line(X(prev.t),Y(prev[k]),x,y,color,2.3)
    }
    if(!prev||r===good.at(-1)){c.fillStyle=color;c.beginPath();c.arc(x,y,3.5,0,Math.PI*2);c.fill()}
    prev=r
  }
  if(hover!==null){
    const row=good.reduce((a,b)=>Math.abs(X(a.t)-hover)<Math.abs(X(b.t)-hover)?a:b), x=X(row.t);
    line(x,top,x,bottom,'#73939b');c.fillStyle=color;c.beginPath();c.arc(x,Y(row[k]),4,0,2*Math.PI);c.fill();
    const tip=$('tip');tip.hidden=false;
    const event=state.events.find(e=>Math.abs(e.t-row.t)<state.meta.interval);
    tip.textContent=clock(row.t)+'  ·  '+name+'  '+num(row[k],2)+' '+unit+(event?'\n'+event.label:'');
    tip.style.left=Math.max(0,Math.min(w-tip.offsetWidth,x+10))+'px';tip.style.top='8px'
  }
}
$('metric').onchange=$('range').onchange=draw;
$('canvas').onmousemove=e=>{hover=e.offsetX;draw()};$('canvas').onmouseleave=()=>{hover=null;draw()};
new ResizeObserver(draw).observe($('chart'));
async function loadHistory(){
  records=await api('history');picks=picks.filter(key=>records.some(r=>r.key===key&&r.complete));displayHistory()
}
function displayHistory(){
  const q=$('search').value.trim().toLowerCase();
  const visible=records.filter(r=>[r.title,r.app_id,r.device,r.platform,r.started].join(' ').toLowerCase().includes(q));
  $('records').innerHTML=!visible.length?'<div class="norecords">'+(q?'未找到匹配的测试':'还没有本地报告，结束一次测试后会显示在这里。')+'</div>':
    '<table><thead><tr><th>对比</th><th>测试名称 / 开始时间</th><th>设备 / 应用</th><th>时长</th><th>平均 FPS</th><th>平均 CPU</th><th>操作</th></tr></thead><tbody>'+
    visible.map(r=>'<tr><td><input type="checkbox" aria-label="加入对比" data-pick="'+esc(r.key)+'" '+(picks.includes(r.key)?'checked ':'')+(!r.complete?'disabled':'')+'></td><td><div><strong>'+esc(r.title)+'</strong><div class="small">'+esc(r.started)+'</div>'+(r.reason&&r.reason!=='手动结束'?'<div class="small">'+esc(r.reason)+'</div>':'')+'</div></td><td><div>'+esc(r.platform+' · '+r.device)+'<div class="small">'+esc(r.app_id)+'</div></div></td><td>'+clock(r.duration||0)+'</td><td>'+num(r.stats?.fps)+'</td><td>'+num(r.stats?.cpu)+' %</td><td><button '+(r.complete?'data-open':'data-recover')+'="'+esc(r.key)+'">'+(r.complete?'查看报告':'恢复报告')+'</button><button data-folder="'+esc(r.key)+'" title="打开文件夹">'+icon('folder')+'</button></td></tr>').join('')+'</tbody></table>';
  all('[data-open]').forEach(b=>b.onclick=()=>attempt(()=>api('report',{key:b.dataset.open})));
  all('[data-folder]').forEach(b=>b.onclick=()=>attempt(()=>api('folder',{key:b.dataset.folder})));
  all('[data-recover]').forEach(b=>b.onclick=()=>attempt(async()=>{b.disabled=true;try{await api('recover',{key:b.dataset.recover});await loadHistory();toast('恢复完成')}finally{b.disabled=false}}));
  all('[data-pick]').forEach(b=>b.onchange=()=>{
    if(b.checked&&picks.length===2){b.checked=false;toast('请先取消一份已选报告');return}
    picks=b.checked?[...picks,b.dataset.pick]:picks.filter(k=>k!==b.dataset.pick);compare()
  });compare()
}
function compare(){
  const panel=$('compare');panel.hidden=!picks.length;
  if(picks.length<2){panel.textContent='再选择一份报告，对比两次测试结果。';return}
  const [a,b]=picks.map(key=>records.find(r=>r.key===key));
  const items=[['fps','平均帧率','FPS'],['low_fps_pct','低帧样本占比','%'],['p95_frame_ms','P95 帧间隔','ms'],['jank','卡顿总数','次'],['big_jank','严重卡顿','次'],['cpu','平均应用 CPU','%'],['memory_mb','平均内存','MiB'],['peak_memory_mb','内存峰值','MiB'],['gpu','平均整机 GPU','%'],['temperature','平均电池温度','°C']];
  panel.innerHTML='<h2>测试对比</h2><p class="muted">各平台帧率和内存口径可能不同。请核对时长、目标帧率与应用版本。</p><table><tr><th>指标</th>'+[a,b].map((r,i)=>'<th>'+(i?'B':'A')+' · '+esc(r.title)+'<br>'+esc(r.device)+' / '+clock(r.duration)+' / '+num(r.target_fps)+' FPS</th>').join('')+'<th>差值 B − A</th></tr>'+items.map(([k,n,u])=>{
    const x=a.stats[k],y=b.stats[k],d=Number.isFinite(x)&&Number.isFinite(y)?y-x:null;
    return '<tr><td>'+n+' ('+u+')</td><td>'+num(x,2)+'</td><td>'+num(y,2)+'</td><td>'+(d>0?'+':'')+num(d,2)+'</td></tr>'
  }).join('')+'</table>'
}
$('search').oninput=displayHistory;$('refresh').onclick=()=>attempt(loadHistory);
window.addEventListener('pywebviewready',()=>attempt(async()=>{
  config=await api('info');metrics=config.metrics;initMetrics();
  all('.path').forEach(el=>el.textContent=config.root);
  $('version').textContent='v'+config.version;
  $('adbStatus').textContent=(config.pinned?'已限定 '+config.pinned+' · ':'')+'优先复用本机 5037 / 5038 服务。'+(config.adb?'备用 ADB · '+config.adb:'未找到备用 ADB');
  selectOS('Android');render(await api('status'));setInterval(poll,650);
  document.body.dataset.ready='1';
  if(config.auto_connect)$('scan').click()
}));
