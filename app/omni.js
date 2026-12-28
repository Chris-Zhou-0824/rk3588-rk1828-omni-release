'use strict';
const $ = id => document.getElementById(id);
const key = location.hash.slice(1) || sessionStorage.getItem('omni-session') || '';
if (location.hash) {
  sessionStorage.setItem('omni-session',key);
  history.replaceState(null,'',location.pathname);
}
const model=$('model'), toggle=$('toggle'), log=$('log'), canvas=$('video');
const ctx=canvas.getContext('2d',{alpha:false});
let previous='', info=null, sending=false, generation=0, frameAt=0, error='', failures=0, revision=0;
const activity={video:'测试图发送中',idle:'准备中',listen:'正在聆听',hearing:'正在收音',process:'正在理解',generate:'正在生成回答',
  speaking:'正在播报',delegate:'委托已拦截',connecting:'连接画面中'};
const phases={idle:'等待启动',loading:'加载模型中',stopping:'正在停止',busy:'设备被占用'};
const active=()=>info && ['loading','running','stopping'].includes(info.phase);
const running=()=>info && info.phase==='running';
const replay=()=>Boolean(info && info.replay);
const native=()=>model.value!=='standard';
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const pad=x=>String(x).padStart(2,'0');
const timer=t=>[Math.floor(t/60),t%60].map(pad).join(':');

async function request(path,method='GET'){
  const res=await fetch('/api/'+path,{method,headers:{'X-Omni-Key':key},cache:'no-store',
                                       signal:AbortSignal.timeout(method==='POST'?16000:3500)});
  if(!res.ok) throw new Error(String(res.status));
  return res;
}
function notice(text){
  $('note').hidden=!text;
  $('note').textContent=text;
}
const player=$('rtc');
let peer=null, trying=false, retryAt=0, rtcAt=0;
function closeRtc(){
  if(peer) peer.close();
  peer=null; player.srcObject=null; player.hidden=true;
  $('screen').classList.remove('wide');
  rtcAt=0;
}
function fallback(run){
  if(run!==generation) return;
  closeRtc();
  retryAt=Date.now()+15000;
  $('format').textContent=info?.videotest?'连接失败 · 将重试':'JPEG · 448 × 448';
  if(canvas.hidden){$('blank').hidden=false;$('onair').hidden=true;}
}
async function connectRtc(run){
  trying=true;
  try{
    const pc=peer=new RTCPeerConnection({iceServers:[],bundlePolicy:'max-bundle'});
    const tr=pc.addTransceiver('video',{direction:'recvonly'});
    const codecs=RTCRtpReceiver.getCapabilities('video').codecs.filter(c=>
      c.mimeType.toLowerCase()==='video/h264' && /packetization-mode=1/i.test(c.sdpFmtpLine)
      && /profile-level-id=42(e0|c0)1f/i.test(c.sdpFmtpLine));
    if(!codecs.length) throw new Error('H.264');
    tr.setCodecPreferences([codecs[0]]);
    pc.ontrack=e=>{
      if(pc!==peer) return;
      player.srcObject=new MediaStream([e.track]);
      player.play().catch(()=>{});
      const drew=()=>{
        if(pc!==peer) return;
        rtcAt=Date.now(); frameAt=0;
        player.hidden=false; canvas.hidden=true;
        $('screen').classList.add('wide');
        $('blank').hidden=true; $('onair').hidden=false;
        $('format').textContent='WebRTC · H.264 · '+player.videoWidth+' × '+player.videoHeight;
        player.requestVideoFrameCallback(drew);
      };
      player.requestVideoFrameCallback(drew);
    };
    await pc.setLocalDescription(await pc.createOffer());
    const until=Date.now()+1300;
    while(pc.iceGatheringState!=='complete' && Date.now()<until && pc===peer) await sleep(25);
    if(pc!==peer) return;
    const res=await fetch('/api/rtc',{method:'POST',headers:{'X-Omni-Key':key,'Content-Type':'application/sdp'},
      body:pc.localDescription.sdp,cache:'no-store',signal:AbortSignal.timeout(8000)});
    if(!res.ok) throw new Error('negotiation');
    const sdp=await res.text();
    if(pc!==peer) return;
    await pc.setRemoteDescription({type:'answer',sdp});
    const deadline=Date.now()+5500;
    while(pc===peer && !rtcAt && Date.now()<deadline && pc.connectionState!=='failed') await sleep(100);
    if(pc===peer && !rtcAt) fallback(run);
  }catch{fallback(run);}
  finally{trying=false;}
}
function hideFrame(){
  closeRtc(); retryAt=0;
  generation++; frameAt=0;
  canvas.hidden=true;
  ctx.clearRect(0,0,448,448);
  $('blank').hidden=false;
  $('onair').hidden=true;
}
function captions(rows){
  const visible=rows.map(r=>[r.id,native()?'':r.heard,r.answer,r.cut]);
  const next=JSON.stringify(visible);
  if(next===previous) return;
  previous=next;
  const end=log.scrollTop+log.clientHeight>=log.scrollHeight-60;
  const box=$('messages');
  const wanted=new Set();
  const line=(id,who,text,cut)=>{
    if(!text) return;
    const ident=who+id;
    wanted.add(ident);
    let el=$(ident);
    if(!el){
      el=document.createElement('article'); el.id=ident;
      for(const part of ['name','body']){
        const div=document.createElement('div'); div.className=part; el.appendChild(div);
      }
      box.appendChild(el);
    }
    el.className='msg '+who+(cut?' cut':'');
    el.firstChild.textContent=who==='user'?'我':'MiniCPM-o'+(cut?' · 已打断':'');
    if(el.lastChild.textContent!==text) el.lastChild.textContent=text;
  };
  for(const [id,heard,answer,cut] of visible){
    line(id,'user',heard,false);
    line(id,'ai',answer,cut);
  }
  for(const el of Array.from(box.children)) if(!wanted.has(el.id)) el.remove();
  $('empty').hidden=wanted.size>0;
  if(end) log.scrollTop=log.scrollHeight;
}
function paint(){
  if(!info) return;
  const {phase,rows,result}=info;
  const test=info.videotest;
  if(info.internalRope && !model.dataset.c41){
    const label=({quick:'RockTTS 快速起播',native:'原生 TTS 实验版',early:'RockTTS 提前起播'})[info.speech] || 'C41 原生双工';
    model.replaceChildren(new Option('MiniCPM-o 4.5 · '+label,'mini',true,true));
    model.dataset.c41='1';
  }
  if(active() && !test) model.value=info.mode;
  if(!rtcAt && !retryAt) $('format').textContent=replay()?'JPEG · 448 × 448':running()?'WebRTC 连接中':'待连接';
  const busy=phase==='busy';
  const rec=replay();
  $('title').textContent=rec?'静音回放':'音视频对话';
  $('source').textContent=rec?'固定素材':'板端推理';
  $('privacy').textContent=rec?'固定样本 · 不采集现场音视频，不外放':'画面和字幕仅供本次预览，不写入日志';
  $('connection').textContent='设备已连接'; $('dot').className='ok';
  $('time').textContent=timer(info.elapsed||0);
  $('talk').className=running()?'active':'';
  $('activity').textContent=running()?(activity[info.activity]||'正在推理'):(rec&&result==='finished'?'回放完成':phases[phase]||'等待启动');
  $('cameraTitle').textContent=rec?'样本画面':'实时画面';
  $('onair').textContent=rec?'固定样本':'实时';
  $('caption').textContent=native()?'原生双工仅显示 AI 回答，无输入转写':'标准模式显示收句后的转写和回答';
  $('emptyHint').textContent=native()?'这里会逐段显示 AI 的回答':'这里会显示你的提问和 AI 的回答';
  $('empty').querySelector('strong').textContent=running()?'等待字幕':rec?'等待回放':'等待对话';
  $('placeholder').textContent=phase==='loading'?'正在加载模型':running()?(rec?'当前单元无图片':'正在等待画面'):busy?'设备使用中':phase==='stopping'?'正在释放设备':rec?'样本待机':'摄像头待机';
  $('hint').textContent=phase==='loading'?'模型加载通常需要约一分钟':running()?(rec?'音频仍在处理':'仅显示最新的有效画面'):rec?'开始后使用板端固定素材':'开始对话后显示实时画面';
  if(!running() && (!canvas.hidden || frameAt)) hideFrame();
  if(running() || (rec && result==='finished')) captions(running()?rows:info.saved||[]);
  else captions([]);
  $('clear').disabled=sending || !$('messages').childElementCount;
  toggle.disabled=sending || busy || phase==='stopping';
  model.disabled=!!info.internalRope || sending || active() || busy;
  toggle.classList.toggle('stop',active());
  toggle.querySelector('use').setAttribute('href',active()?'#stop':'#play');
  toggle.querySelector('span').textContent=phase==='stopping'?'正在停止':active()?(rec?'停止回放':'停止对话'):(rec?'开始回放':'开始对话');
  if(test){
    $('title').textContent='硬件视频自检';
    $('cameraTitle').textContent='动态测试图';
    $('source').textContent='RGA + MPP';
    $('onair').textContent='测试图';
    $('privacy').textContent='仅使用板端生成的测试图，不开启摄像头和麦克风';
    model.parentElement.hidden=true;
    toggle.querySelector('span').textContent=active()?'停止自检':'开始自检';
    $('placeholder').textContent=running()?'连接测试图中':'视频自检待机';
    $('hint').textContent='4K NV12 → RGA → MPP H.264 → WebRTC';
    $('empty').querySelector('strong').textContent='视频自检';
    $('emptyHint').textContent='请观察色条下的白色方块是否持续移动';
    $('caption').textContent='此模式不启动语音和模型服务';
  }
  notice(error || (busy?'已有其他任务占用设备，本页面不会停止该任务。':result==='failed'?'任务异常退出，请在板端运行 bash start.sh status 和 bash check.sh。':''));
}
function disconnect(msg){
  info=null; hideFrame(); captions([]);
  toggle.disabled=model.disabled=$('clear').disabled=true;
  $('dot').className='err'; $('connection').textContent='未连接';
  $('activity').textContent='等待连接'; $('placeholder').textContent='连接已断开';
  $('hint').textContent='等待控制服务恢复';
  notice(msg);
}
async function update(){
  const ticket=++revision;
  const data=await (await request('state')).json();
  if(ticket!==revision) return;
  // The worker closes its private socket before the supervisor releases run.lock.
  // Preserve only fixed, public fixture rows over this final hand-off.
  if(data.replay && data.phase==='running' && data.activity==='connecting' && running()){
    data.rows=info.rows;
  }
  if(data.replay && data.result==='finished' && info) data.saved=info.saved||info.rows;
  if(data.phase!==info?.phase || data.mode!==info?.mode) hideFrame();
  info=data; failures=0; paint();
}
async function poll(){
  while(true){
    if(!sending){
      try{await update();}
      catch(e){
        if(e.message==='403'){disconnect('会话已失效，请使用启动脚本生成的新链接。');return;}
        if(++failures>=2) disconnect('连接中断，正在重试。失联超过 45 秒时，板端将请求停止本次任务。');
      }
    }
    await sleep(active()?350:1250);
  }
}
async function video(){
  while(true){
    const run=generation;
    if(running() && !document.hidden){
      if(!replay()){
        if(peer && rtcAt && Date.now()-rtcAt>3000) fallback(run);
        if(!peer && !trying && Date.now()>=retryAt) await connectRtc(run);
        if(run!==generation || peer || info?.videotest){await sleep(250);continue;}
      }
      try{
        const res=await request('frame');
        if(res.status===200 && generation===run){
          const frame=await createImageBitmap(await res.blob());
          if(generation===run && running()){
            ctx.drawImage(frame,0,0); canvas.hidden=false;
            $('blank').hidden=true; $('onair').hidden=false; frameAt=Date.now();
          }
          frame.close();
        }else if(replay() && generation===run && !canvas.hidden) hideFrame();
      }catch{}
      if(frameAt && Date.now()-frameAt>1700) hideFrame();
    }
    await sleep(running()?110:400);
  }
}
async function act(path){
  if(sending) return;
  revision++; sending=true;error='';paint();
  try{
    if(path==='clear' && !running()){info.saved=[];captions([]);}
    else await request(path,'POST');
    await update();
  }catch(e){
    error=e.message==='409'?'设备状态已变化，请检查当前任务和设备占用。':'操作未确认，请检查连接和设备状态。';
    notice(error);
  }finally{sending=false;paint();}
}
model.onchange=()=>{if(info){info.saved=[];paint();}};
toggle.onclick=()=>{
  if(!info || sending) return;
  if(active()) return act('stop');
  if(info.videotest) return act('start/pattern');
  if(replay()) return act('start/'+model.value);
  $('permission').textContent='即将开启板端摄像头、麦克风和扬声器。'+(native()?'只显示 AI 回答，不转写输入音频。':'页面会显示用户语音转写与 AI 回答。');
  $('confirm').returnValue='cancel';$('confirm').showModal();
};
$('confirm').onclose=()=>{
  if($('confirm').returnValue==='yes' && info?.phase==='idle' && !replay()) act('start/'+model.value);
};
$('clear').onclick=()=>act('clear');
$('full').onclick=()=>{
  const zoom=$('visual').classList.toggle('zoom');
  $('full').title=zoom?'还原画面':'放大画面';
  $('full').setAttribute('aria-label',$('full').title);
};
document.addEventListener('keydown',e=>{
  if(e.key==='Escape' && $('visual').classList.contains('zoom')) $('full').click();
});
window.addEventListener('pagehide',()=>{hideFrame();captions([]);});
poll();video();
