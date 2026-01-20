# -*- coding: utf-8 -*-
import os, subprocess, time, shutil, asyncio, httpx, socket, mimetypes
from typing import List, Optional, Dict
from fastapi import FastAPI, UploadFile, File, HTTPException, BackgroundTasks, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from lxml import etree

# 1. 环境自适应修复
mimetypes.init()
mimetypes.add_type('application/javascript', '.js')
mimetypes.add_type('text/css', '.css')
mimetypes.add_type('application/xml', '.jmx')

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

# --- 物理路径规约 ---
BASE_DIR = "/opt/jmeter-platform"
REPO_DIR = os.path.join(BASE_DIR, "repository")
RESULTS_DIR = os.path.join(BASE_DIR, "results")
STATIC_DIR = os.path.join(BASE_DIR, "dist")
INFLUX_URL = "http://localhost:8086/query"

for d in [REPO_DIR, RESULTS_DIR, STATIC_DIR]: os.makedirs(d, exist_ok=True)


def get_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        return s.getsockname()[0]
    except:
        return "127.0.0.1"
    finally:
        s.close()


HOST_IP = get_ip()


class GlobalState:
    def __init__(self):
        self.active_id, self.proc, self.sandbox, self.start_ts, self.end_ts = None, None, None, 0, 0
        self.last_final_metrics = None


state = GlobalState()


class JMXProcessor:
    @staticmethod
    def _set_prop(node, name, value):
        """精准属性覆盖"""
        for old in node.xpath(f'.//stringProp[@name="{name}"]'):
            if old.getparent() is not None: old.getparent().remove(old)
        etree.SubElement(node, "stringProp", name=name).text = str(value)

    @staticmethod
    def read_all(path: str) -> List[Dict]:
        tree = etree.parse(path, etree.XMLParser(remove_blank_text=True))
        groups = []
        nodes = tree.xpath("//ThreadGroup | //com.blazemeter.jmeter.threads.concurrency.ConcurrencyThreadGroup")
        for idx, n in enumerate(nodes):
            is_con = "ConcurrencyThreadGroup" in n.tag
            groups.append({
                "id": idx, "name": n.get("testname", "Group"),
                "type": "concurrency" if is_con else "standard",
                "enabled": n.get("enabled", "true") == "true",
                "target": n.findtext('.//stringProp[@name="TargetConcurrency"]',
                                     n.findtext('.//stringProp[@name="TargetLevel"]', "1")),
                "threads": n.findtext('.//stringProp[@name="ThreadGroup.num_threads"]', "1"),
                "rampup": n.findtext('.//stringProp[@name="RampUp"]',
                                     n.findtext('.//stringProp[@name="ThreadGroup.ramp_time"]', "1")),
                "steps": n.findtext('.//stringProp[@name="Steps"]', "1"),
                "hold": n.findtext('.//stringProp[@name="Hold"]', "60"),
                "duration": n.findtext('.//stringProp[@name="ThreadGroup.duration"]', "60")
            })
        return groups

    @staticmethod
    def write_one(path: str, idx: int, c: Dict):
        tree = etree.parse(path, etree.XMLParser(remove_blank_text=True))
        node = tree.xpath("//ThreadGroup | //com.blazemeter.jmeter.threads.concurrency.ConcurrencyThreadGroup")[idx]
        for el in node.xpath('./stringProp | ./boolProp | ./elementProp[@name="ThreadGroup.main_controller"]'):
            if el.getparent() is not None: el.getparent().remove(el)

        node.set("enabled", "true" if c.get("enabled") else "false")
        if c['type'] == 'standard':
            node.tag, gn, tn = "ThreadGroup", "ThreadGroupGui", "ThreadGroup"
            JMXProcessor._set_prop(node, "ThreadGroup.num_threads", c.get('threads', 1))
            JMXProcessor._set_prop(node, "ThreadGroup.ramp_time", c.get('rampup', 1))
            JMXProcessor._set_prop(node, "ThreadGroup.duration", c.get('duration', 60))
            etree.SubElement(node, "boolProp", name="ThreadGroup.scheduler").text = "true"
            mc = etree.SubElement(node, "elementProp", name="ThreadGroup.main_controller", elementType="LoopController",
                                  guiclass="LoopControlPanel", testclass="LoopController")
            etree.SubElement(mc, "boolProp", name="LoopController.continue_forever").text = "false"
            etree.SubElement(mc, "stringProp", name="LoopController.loops").text = "-1"
        else:
            node.tag, gn, tn = "com.blazemeter.jmeter.threads.concurrency.ConcurrencyThreadGroup", "com.blazemeter.jmeter.threads.concurrency.ConcurrencyThreadGroupGui", "com.blazemeter.jmeter.threads.concurrency.ConcurrencyThreadGroup"
            # 解决 Target 不生效：强制双写 TargetConcurrency 和 TargetLevel
            JMXProcessor._set_prop(node, "TargetConcurrency", c.get('target', 1))
            JMXProcessor._set_prop(node, "TargetLevel", c.get('target', 1))
            JMXProcessor._set_prop(node, "RampUp", c.get('rampup', 1))
            JMXProcessor._set_prop(node, "Steps", c.get('steps', 1))
            JMXProcessor._set_prop(node, "Hold", c.get('hold', 60))
            JMXProcessor._set_prop(node, "Unit", "S")

        node.attrib.update({"guiclass": gn, "testclass": tn})
        tree.write(path, encoding="utf-8", xml_declaration=True, pretty_print=True)

async def fetch_metrics(task_id: str):
    """【修复】补全数据抓取函数"""
    q = f"SELECT last(count) as cnt, last(avg) as rt FROM \"jmeter\" WHERE \"application\" = '{task_id}' AND \"transaction\" = 'all'"
    m = {"tps": "0.0", "rt": "0", "err": "0.00", "duration": "00:00:00"}
    if state.start_ts > 0:
        ref = state.end_ts if state.active_id is None else time.time()
        m["duration"] = time.strftime('%H:%M:%S', time.gmtime(int(ref - state.start_ts)))
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(INFLUX_URL, params={'db': 'jmeter', 'q': q}, timeout=0.8)
            data = resp.json()
            if 'series' in data['results'][0]:
                v = dict(zip(data['results'][0]['series'][0]['columns'], data['results'][0]['series'][0]['values'][0]))
                m.update({"tps": round(v.get("cnt", 0)/5, 1), "rt": int(v.get("rt", 0))})
    except: pass
    return m

async def task_wrapper(task_id, sandbox):
    cmd = ["jmeter", "-n", "-t", "test.jmx", "-l", "res.jtl", "-j", "jmeter.log", f"-Jtask_id={task_id}", "-e", "-o", "report"]
    await asyncio.to_thread(run_jmeter_sync, cmd, sandbox)
    state.last_final_metrics = await fetch_metrics(task_id)
    state.active_id, state.end_ts = None, time.time()

# --- 核心接口 ---

@app.get("/api/config")
async def get_config(project: str, script: str):
    return JMXProcessor.read_all(os.path.join(REPO_DIR, project, script))


@app.post("/api/config/save")
async def save_config(project: str, script: str, group_idx: int, config: Dict):
    JMXProcessor.write_one(os.path.join(REPO_DIR, project, script), group_idx, config)
    return {"ok": True}


@app.get("/api/status")
async def get_status():
    if state.active_id and state.proc and state.proc.poll() is not None:
        state.active_id, state.end_ts = None, time.time()
    
    m = await fetch_metrics(state.active_id) if state.active_id else state.last_final_metrics
    return {"is_running": state.active_id is not None, "metrics": m, "ip": HOST_IP, "id": state.active_id}


@app.post("/api/start")
async def start(project: str, script: str, bg: BackgroundTasks):
    if state.active_id: raise HTTPException(429, "Engine Busy")
    tid = f"TASK_{time.strftime('%Y%m%d_%H%M%S')}"
    sb = os.path.join(RESULTS_DIR, project, script.replace(".jmx", ""), tid)
    os.makedirs(sb, exist_ok=True)
    # 物理快照隔离
    shutil.copy(os.path.join(REPO_DIR, project, script), os.path.join(sb, "test.jmx"))
    for f in os.listdir(os.path.join(REPO_DIR, project)):
        if f != script:
            dst = os.path.join(sb, f)
            if os.path.lexists(dst): os.remove(dst)
            os.symlink(os.path.join(REPO_DIR, project, f), dst)
    state.active_id, state.sandbox, state.start_ts, state.end_ts = tid, sb, time.time(), 0
    proc = subprocess.Popen(
        ["jmeter", "-n", "-t", "test.jmx", "-l", "res.jtl", "-j", "jmeter.log", f"-Jtask_id={tid}", "-e", "-o",
         "report"], cwd=sb)
    state.proc = proc
    bg.add_task(asyncio.to_thread, lambda: proc.wait())
    return {"id": tid}


# 其它接口：list_projects, logs, history, upload, stop, download...
@app.get("/api/projects")
async def list_projs():
    folders = sorted(os.listdir(REPO_DIR), key=lambda x: os.path.getmtime(os.path.join(REPO_DIR, x)), reverse=True)
    return [{"name": f, "scripts": sorted([s for s in os.listdir(os.path.join(REPO_DIR, f)) if s.endswith(".jmx")])} for f in folders if 
os.path.isdir(os.path.join(REPO_DIR, f))]


@app.get("/api/project/files")
async def get_files(project: str):
    p = os.path.join(REPO_DIR, project)
    if not os.path.exists(p): return []
    return [{"name": f, "size": f"{os.path.getsize(os.path.join(p, f))/1024:.1f}KB", "time": time.strftime('%Y-%m-%d %H:%M',
time.localtime(os.path.getmtime(os.path.join(p, f)))), "type": "JMX" if f.endswith(".jmx") else "DATA"} for f in os.listdir(p) if
os.path.isfile(os.path.join(p, f))]


@app.get("/api/logs")
async def get_logs():
    if not state.sandbox: return {"log": ""}
    p = os.path.join(state.sandbox, "jmeter.log")
    if not os.path.exists(p): return {"log": ""}
    with open(p, "r", encoding="utf-8", errors="ignore") as f:
        return {"log": "".join(f.readlines()[-100:])}


@app.get("/api/history")
async def get_history(project: str, script: str, page: int = 1):
    slug = script.replace(".jmx", "")
    p = os.path.join(RESULTS_DIR, project, slug)
    if not os.path.exists(p): return {"total": 0, "list": []}
    dirs = sorted([d for d in os.listdir(p) if os.path.isdir(os.path.join(p, d))], reverse=True)
    res = []
    for tid in dirs[(page - 1) * 10: page * 10]:
        tp = os.path.join(p, tid)
        files = [{"name": f, "url": f"/reports/{project}/{slug}/{tid}/{f}"} for f in os.listdir(tp) if
                 os.path.isfile(os.path.join(tp, f)) and f not in ["res.jtl"]]
        res.append({"id": tid, "time": time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(os.path.getmtime(tp))),
                    "url": f"/reports/{project}/{slug}/{tid}/report/index.html",
                    "jmx_url": f"/reports/{project}/{slug}/{tid}/test.jmx",
                    "ok": os.path.exists(os.path.join(tp, "report/index.html")), "files": files})
    return {"total": len(dirs), "list": res}


@app.get("/api/download")
async def download(project: str, script: str):
    return FileResponse(os.path.join(REPO_DIR, project, script), filename=script, headers={"Cache-Control": "no-cache"})


@app.post("/api/upload")
async def upload(name: str = Query(...), files: List[UploadFile] = File(None)):
    if not name or not name.strip():
        raise HTTPException(400, "项目名称不能为空")
    target = os.path.join(REPO_DIR, name.strip())
    os.makedirs(target, exist_ok=True)
    if not files:
        raise HTTPException(400, "请至少选择一个文件")
    for f in files:
        with open(os.path.join(target, f.filename), "wb") as b:
            content = await f.read()
            b.write(content)
    os.utime(target, None)
    return {"status": "ok"}


@app.post("/api/stop")
async def stop():
    if state.proc: state.proc.terminate()
    state.active_id = None
    return {"status": "ok"}


app.mount("/reports", StaticFiles(directory=RESULTS_DIR), name="reports")
app.mount("/assets", StaticFiles(directory=os.path.join(STATIC_DIR, "assets")), name="assets")


@app.get("/")
async def index(): return FileResponse(os.path.join(STATIC_DIR, "index.html"))


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)