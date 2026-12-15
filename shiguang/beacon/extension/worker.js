const host = 'cn.shiguang.beacon';
const active = new Set(['start','unlock','connect','online','reconnect','limited','stopping']);
async function show(data) {
  const on = data.state === 'online';
  const label = on ? '' : data.state === 'off' ? '' : active.has(data.state) ? '…' : '!';
  const prefix = on ? 'on' : 'off';
  const path = Object.fromEntries([16,32,48,128].map(size => [size,prefix+size+'.png']));
  await Promise.all([
    chrome.action.setIcon({path}),
    chrome.action.setBadgeText({text:label}),
    chrome.action.setBadgeBackgroundColor({color:label==='!'?'#AA4B37':'#996322'}),
    chrome.action.setTitle({title:'拾光 · '+(on ? '隧道已连接' : label==='!' ? '请查看提示' :
      data.state==='off' ? '点击启动' : '正在确认状态')})
  ]);
  if (active.has(data.state)) {
    if (!await chrome.alarms.get('status')) await chrome.alarms.create('status',{periodInMinutes:1});
  } else await chrome.alarms.clear('status');
}
let chain = Promise.resolve();
function request(op) {
  chain = chain.catch(()=>{}).then(async()=>{
    let data;
    try {
      data = await chrome.runtime.sendNativeMessage(host,{op});
      if (!data || typeof data.state!=='string') throw new Error();
    } catch { data={state:'host'}; }
    await show(data).catch(()=>{});
    return data;
  });
  return chain;
}
chrome.runtime.onMessage.addListener((op,sender,reply)=>{
  if(sender.id!==chrome.runtime.id || sender.url!==chrome.runtime.getURL('panel.html') ||
      !['start','stop','status'].includes(op)) return false;
  request(op).then(reply);
  return true;
});
chrome.alarms.onAlarm.addListener(a=>{if(a.name==='status') request('status');});
chrome.runtime.onStartup.addListener(()=>request('status'));
chrome.runtime.onInstalled.addListener(()=>request('status'));
