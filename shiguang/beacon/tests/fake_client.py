#!/usr/bin/python3
"""Mock for tests/drill.py only. No external network."""
import subprocess,os,sys,json,http.server,pathlib
def arg(k):return sys.argv[sys.argv.index(k)+1]
assert os.environ["CONTROL_PLANE_API_KEY"] not in str(sys.argv)
print('synthetic log event',flush=True)
if "--log.level=warn" in sys.argv and not any(x in sys.argv for x in ("--log.format=json","--log.format=struct-text")):
    print("configure tunnel-client: log level requires 'struct-text' or 'json' log format",flush=True)
    sys.exit(1)
assert '--log.format=json' in sys.argv and '--log.level=warn' in sys.argv

p=subprocess.Popen(arg("--mcp.command").split(),stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,stderr=subprocess.PIPE)
def call(i,method,params):
    d=dict(jsonrpc="2.0",method=method,params=params)
    if i is not None:d["id"]=i
    p.stdin.write(json.dumps(d)+"\n");p.stdin.flush()
    if i is None:return
    payload=p.stdout.readline()
    assert "FICTITIOUS_PRIVATE" not in payload and os.environ["CONTROL_PLANE_API_KEY"] not in payload
    return json.loads(payload)["result"]
try:
    assert call(1,"initialize",dict(protocolVersion="2025-11-25",clientInfo=dict(name="Test",version="1"),capabilities={}))['serverInfo']['name']=='Shiguang-Test'
    call(None,'notifications/initialized',{})
    assert set(t['name'] for t in call(2,'tools/list',{})['tools'])=={'memory_get','memory_search'}
    for q,i in [('邮筒',1),('铃兰岛',2),('PRIVATE',0)]:
        a=call(3,'tools/call',dict(name='memory_search',arguments=dict(query=q)))
        assert "structuredContent" in a, str(a)[:450]
        assert [r["id"] for r in a['structuredContent']['records']]==([i] if i else [])
    for q,i in [('demo.usb.001',1),('fiction.linglan_island.lighthouse',2),('private',None)]:
        a=call(4,'tools/call',dict(name='memory_get',arguments=dict(fact_key=q)))
        assert (a['structuredContent']['record'] or {}).get('id')==i
    assert call(5,'tools/call',dict(name="memory_write",arguments={}))['isError']
    assert call(6,'tools/call',dict(name="memory_history",arguments={}))['isError']
    p.stdin.close(); p.wait(7)
except BaseException:
    import traceback
    pathlib.Path(os.environ['HOME'],'error.txt').write_text(traceback.format_exc())
    p.terminate()
    raise
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200);self.end_headers(); self.wfile.write(b'{"status":"ok"}')
server=http.server.HTTPServer(('127.0.0.1',0),H)
pathlib.Path(arg("--health.url-file")).write_text("http://127.0.0.1:"+str(server.server_port))
server.serve_forever()
