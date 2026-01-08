# -*- coding: utf-8 -*-
import os, subprocess, time, shutil, asyncio, httpx, socket, mimetypes
from typing import List, Optional
from fastapi import FastAPI, UploadFile, File, HTTPException, BackgroundTasks, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

# 核心修复：强制声明 MIME 类型
mimetypes.init()
mimetypes.add_type('application/javascript', '.js')
mimetypes.add_type('text/css', '.css')
mimetypes.add_type('application/xml', '.jmx')

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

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
    except: return "127.0.0.1"
    finally: s.close()

HOST_IP = get_ip()

class EngineState:
    def __init__(self):
        self.active_id = None
        self.proc = None
        self.sandbox = None
        self.start_ts = 0
        self.last_final_metrics = None

state = EngineState()

async def fetch_db_metrics(task_id: str):
    query = f"SELECT last(count) as cnt, last(avg) as rt FROM \"jmeter\" WHERE \"application\" = '{task_id}' AND \"transaction\" = 'all'"
    m = {"tps": "0.0", "rt": "0", "err": "0.00", "duration": "00:00:00"}
    if state.start_ts > 0:
        diff = int(time.time() - state.start_ts)
        m["duration"] = time.strftime('%H:%M:%S', time.gmtime(diff))
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(INFLUX_URL, params={'db': 'jmeter', 'q': query}, timeout=1.0)
            data = resp.json()
            if 'series' in data['results'][0]:
                v = dict(zip(data['results'][0]['series'][0]['columns'], data['results'][0]['series'][0]['values'][0]))
                m["tps"] = round(v.get("cnt", 0)/5, 1)
                m["rt"] = int(v.get("rt", 0))
    except: pass
    return m

async def task_wrapper(task_id, sandbox):
    cmd = ["jmeter", "-n", "-t", "test.jmx", "-l", "res.jtl", "-j", "jmeter.log", f"-Jtask_id={task_id}", "-e", "-o", "report"]
    state.proc = subprocess.Popen(cmd, cwd=sandbox, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    await asyncio.to_thread(state.proc.wait)
    state.last_final_metrics = await fetch_db_metrics(task_id)
    state.active_id = None

@app.get("/api/projects")
async def list_projects():
    folders = sorted(os.listdir(REPO_DIR), key=lambda x: os.path.getmtime(os.path.join(REPO_DIR, x)), reverse=True)
    return [{"name": f, "scripts": sorted([s for s in os.listdir(os.path.join(REPO_DIR, f)) if s.endswith(".jmx")])} for f in folders if os.path.isdir(os.path.join(REPO_DIR, f))]

@app.post("/api/start")
async def start(project: str, script: str, bg: BackgroundTasks):
    if state.active_id: raise HTTPException(429, "Engine Busy")
    tid = f"TASK_{time.strftime('%Y%m%d_%H%M%S')}"
    slug = script.replace(".jmx","")
    # 路径：results/项目名/脚本名/TaskID
    sb = os.path.join(RESULTS_DIR, project, slug, tid)
    os.makedirs(sb, exist_ok=True)
    repo = os.path.join(REPO_DIR, project)
    for f in os.listdir(repo):
        src = os.path.join(repo, f)
        if f == script: shutil.copy(src, os.path.join(sb, "test.jmx"))
        else: os.symlink(src, os.path.join(sb, f))
    state.active_id, state.sandbox, state.start_ts, state.last_final_metrics = tid, sb, time.time(), None
    bg.add_task(task_wrapper, tid, sb)
    return {"id": tid}

@app.get("/api/status")
async def get_status():
    m = await fetch_db_metrics(state.active_id) if state.active_id else state.last_final_metrics
    return {"is_running": state.active_id is not None, "id": state.active_id, "metrics": m, "ip": HOST_IP, "is_finished": state.active_id is None and state.last_final_metrics is not None}

@app.get("/api/history")
async def get_hist(project: str, script: str, page: int = 1):
    slug = script.replace(".jmx","")
    p = os.path.join(RESULTS_DIR, project, slug)
    if not os.path.exists(p): return {"total": 0, "list": []}
    dirs = sorted([d for d in os.listdir(p) if os.path.isdir(os.path.join(p, d))], reverse=True)
    res = []
    for tid in dirs[(page-1)*10 : page*10]:
        tp = os.path.join(p, tid)
        # 此处生成的 URL 带有 project 路径，保证前端跳转区分度
        res.append({
            "id": tid,
            "time": time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(os.path.getmtime(tp))),
            "url": f"/reports/{project}/{slug}/{tid}/report/index.html",
            "jmx_url": f"/reports/{project}/{slug}/{tid}/test.jmx",
            "ok": os.path.exists(os.path.join(tp, "report/index.html"))
        })
    return {"total": len(dirs), "list": res}

@app.post("/api/upload")
async def upload(name: str = Query(...), files: List[UploadFile] = File(...)):
    target = os.path.join(REPO_DIR, name)
    os.makedirs(target, exist_ok=True)
    for f in files:
        with open(os.path.join(target, f.filename), "wb") as b: b.write(await f.read())
    os.utime(target, None)
    return {"status": "ok"}

@app.post("/api/stop")
async def stop():
    if state.proc: state.proc.terminate()
    state.active_id = None
    return {"status": "ok"}

@app.get("/api/logs")
async def get_logs():
    if not state.sandbox: return {"log": ""}
    p = os.path.join(state.sandbox, "jmeter.log")
    if not os.path.exists(p): return {"log": "环境初始化中..."}
    with open(p, "r", encoding="utf-8", errors="ignore") as f: return {"log": "".join(f.readlines()[-120:])}

app.mount("/reports", StaticFiles(directory=RESULTS_DIR), name="reports")
app.mount("/assets", StaticFiles(directory=os.path.join(STATIC_DIR, "assets")), name="assets")
@app.get("/")
async def index(): return FileResponse(os.path.join(STATIC_DIR, "index.html"))

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)