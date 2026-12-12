// 拾光 v0.1  单用户、单写入进程的事件校验原型
function shiguang() {
  const seen = new Map(), heads = new Map(), log = [];
  const fields = ["id","source","key","base","value"];
  function write(input) {
    if (!input || Object.keys(input).sort().join() !== [...fields].sort().join())
      throw Error("fields");
    const e = Object.fromEntries(fields.map(k => [k, input[k]]));
    const valid = x => typeof x === "string" && /^[a-zA-Z0-9_.-]{1,80}$/.test(x);
    if (!valid(e.id) || !valid(e.key) || !(e.base === null || valid(e.base)) ||
        !["chatgpt","operit"].includes(e.source) || typeof e.value !== "string" ||
        !e.value.trim() || e.value.length > 2048) throw Error("invalid");
    if (seen.has(e.id)) {
      if (JSON.stringify(seen.get(e.id)) !== JSON.stringify(e)) throw Error("id-conflict");
      return "retry";
    }
    if ((heads.get(e.key)?.id ?? null) !== e.base) throw Error("stale");
    Object.freeze(e);
    seen.set(e.id, e);
    heads.set(e.key, e);
    log.push(e);
    return "saved";
  }
  return {write, current: key => heads.get(key) ?? null,
          history: key => log.filter(e => e.key === key),
          exportJSON: () => JSON.stringify(log)};
}
function testShiguang() {
  const m = shiguang(), k = "demo.tea", passed = [];
  const a = {id:"c1",source:"chatgpt",key:k,base:null,value:"红茶"};
  const b = {...a,id:"o1",source:"operit",base:"c1",value:"绿茶"};
  const c = {...a,id:"c2",base:"o1"};
  function check(name, ok) {
    if (!ok) throw Error(name);
    passed.push(name);
  }
  function rejects(e, reason) {
    const before = m.exportJSON();
    try { m.write(e); } catch (err) {
      return err.message === reason && before === m.exportJSON();
    }
    return false;
  }
  check("首次写入", m.write(a)==="saved" && m.current(k).value==="红茶");
  check("另一端更新", m.write(b)==="saved" && m.current(k).value==="绿茶");
  check("旧请求重试", m.write(a)==="retry" && m.current(k).id==="o1");
  check("同编号不同内容", rejects({...a,value:"白茶"},"id-conflict"));
  check("拒绝过期更新", rejects({...c,base:"c1"},"stale"));
  check("恢复原偏好", m.write(c)==="saved" && m.current(k).value==="红茶");
  check("历史和来源", m.history(k).map(e=>e.source+e.value).join()===
        "chatgpt红茶,operit绿茶,chatgpt红茶");
  check("空值拦截", rejects({...a,id:"x",base:"c2",value:" "},"invalid"));
  check("不同事实互不影响", m.write({...a,id:"c3",key:"demo.color",value:"靛蓝"})==="saved"
        && m.current(k).id==="c2" && m.history(k).length===3);
  const n = shiguang();
  for (const e of JSON.parse(m.exportJSON())) n.write(e);
  check("序列化回放", n.exportJSON()===m.exportJSON() && n.current(k).id==="c2"
        && n.current("demo.color").value==="靛蓝");
  return passed;
}
console.log(testShiguang());
