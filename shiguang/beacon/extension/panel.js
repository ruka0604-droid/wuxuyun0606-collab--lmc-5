const $ = id => document.getElementById(id);
const messages = {
  off:['灯塔已熄灯','点击启动，或下次点灯塔图标直接启动。'],
  start:['正在启动','正在检查本机服务和测试记录。'],
  unlock:['等待解锁','请在桌面解锁钥匙环，或输入灯塔口令。'],
  connect:['正在连接','本机服务已启动，等待隧道确认。'],
  reconnect:['正在重连','请保持 FlClash 开启，无需重复启动。'],
  online:['灯塔已点亮','控制连接正常。可在对话里请阿衡读取测试记录。'],
  limited:['请求暂时受限','隧道返回 429，请稍候，避免重复启动。'],
  host:['未连接控制程序','请检查本机安装与扩展 ID，再点刷新。'],
  manager:['后台服务不可用','请检查本机控制程序与私人目录权限。'],
  config:['配对未解锁','请核对解锁口令或钥匙环，再点启动。'],
  proxy:['代理尚未就绪','请先启动 FlClash 并核对混合端口。'],
  auth:['隧道认证失败','请检查隧道和运行密钥，必要时重新配对。'],
  busy:['旧服务仍在运行','请先停止原来的两个终端，再启动灯塔。'],
  missing:['缺少本机组件','请检查 V0.2 运行环境、隧道客户端和文件权限。'],
  fixture:['测试记录不符','未开放隧道。请核对原有两条虚构记录。'],
  failed:['启动未完成','请检查本机服务、端口和网络。'],
  stalled:['状态更新超时','请先停止拾光，再尝试启动。'],
  stopping:['正在熄灯','正在停止本次启动的隧道与本机服务。']
};
let state='',timer,working=false;
const running = ['stalled','start','unlock','connect','limited','online','reconnect'];
function field(name,text,good) {
  $(name).textContent=text;
  $(name).className=good?'good':'';
}
function render(d) {
  state=Object.hasOwn(messages,d.state)?d.state:'failed';
  const on=state==='online', live=running.includes(state);
  $('sky').className=on?'online':live?'wait':'';
  [$('title').textContent,$('note').textContent]=messages[state];
  field('local',d.local?'运行中':live?'准备中':['host','manager','busy','stopping'].includes(state)?'未确认':'未运行',d.local);
  field('tunnel',on?'已连接':live?'等待连接':'未确认',on);
  field('seen',d.seen?new Date(d.seen*1000).toLocaleTimeString('zh-CN',{hour12:false}):'暂无记录',!!d.seen);
  $('toggle').textContent=live?'停止拾光':state==='stopping'?'正在停止':state==='off'?'启动拾光':'重新检查并启动';
  $('toggle').disabled=['manager','host','stopping'].includes(state);
  $('refresh').disabled=false;
  if(live||state==='stopping') timer=setTimeout(()=>run('status'),on?5000:2200);
}
async function run(op) {
  if(working)return;
  working=true;clearTimeout(timer);
  $('toggle').disabled=$('refresh').disabled=true;
  try {render(await chrome.runtime.sendMessage(op));}
  catch {render({state:'host'});}
  finally {working=false;}
}
$('toggle').onclick=()=>run(running.includes(state)?'stop':'start');
$('refresh').onclick=()=>run('status');
// Opening a panel URL in a regular tab must never start the service.
chrome.runtime.getContexts({contextTypes:['POPUP']}).then(contexts=>{
  const popup=contexts.some(c=>c.documentUrl===location.href);
  run(popup?'start':'status');
}).catch(()=>run('status'));
