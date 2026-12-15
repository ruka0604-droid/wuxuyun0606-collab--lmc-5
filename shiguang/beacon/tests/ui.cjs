const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');
const code=name=>fs.readFileSync('extension/'+name+'.js','utf8');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
 let listener,alarm,clicked=[],badge='',state='start';
 const chrome={action:{setIcon:async()=>{},setBadgeText:async x=>badge=x.text,
 setBadgeBackgroundColor:async()=>{},setTitle:async()=>{}},
 alarms:{onAlarm:{addListener:f=>alarm=f},get:async()=>null,create:async()=>{},clear:async()=>{}},
 runtime:{id:'test',getURL:x=>x,onStartup:{addListener:()=>{}},onInstalled:{addListener:()=>{}},
 onMessage:{addListener:f=>listener=f},sendNativeMessage:async(h,m)=>{
 assert.equal(h,'cn.shiguang.beacon');clicked.push(m.op);return {state,local:state==='online'};}}};
 vm.runInNewContext(code('worker'),{chrome});
 const sender={id:'test',url:'panel.html'};
 assert.equal(listener('start',{...sender,id:'bad'},()=>{}),false);
 assert.equal(listener('write',sender,()=>{}),false);
 assert.equal(listener('start',{...sender,url:'other'},()=>{}),false);
 chrome.runtime.sendMessage=op=>new Promise(resolve=>listener(op,sender,resolve));
 async function panel(popup){
  const fields={};
  chrome.runtime.getContexts=async()=>popup?[{documentUrl:'panel.html'}]:[];
  vm.runInNewContext(code('panel'),{chrome,document:{getElementById:id=>fields[id]??={}},location:{href:'panel.html'},setTimeout:()=>1,clearTimeout:()=>{}});
  await tick();return fields;
 }
 const ui=await panel(true);
 assert.deepEqual(clicked,['start']);assert.equal(ui.title.textContent,'正在启动');
 state='online';await ui.refresh.onclick();assert.equal(ui.sky.className,'online');
 assert.equal(ui.toggle.textContent,'停止拾光');
 state='stopping';await ui.toggle.onclick();assert.equal(clicked.at(-1),'stop');
 state='off';await ui.refresh.onclick();assert.equal(ui.toggle.textContent,'启动拾光');
 await panel(false);assert.equal(clicked.at(-1),'status');
 alarm({name:'status'});await tick();assert.equal(clicked.at(-1),'status');
 for(state of ['auth','proxy','busy','config','failed','missing','fixture','limited','manager']){
 await ui.refresh.onclick();assert.equal(badge,state==='limited'?'…':'!');
 }
 chrome.runtime.sendNativeMessage=async()=>{throw Error('unavailable')};
 await ui.refresh.onclick();assert.equal(ui.title.textContent,'未连接控制程序');
 console.log('PASS popup lifecycle, requests, sender, alarm, errors and status badge');
})().catch(e=>{console.error(e);process.exitCode=1});
