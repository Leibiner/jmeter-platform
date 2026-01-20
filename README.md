这份文档旨在让任何技术人员能够从零开始，在 Linux 堡垒机环境下完整复现并操作该系统。

## 一、 平台定位

本平台是基于 **FastAPI + Vue3 + InfluxDB + Grafana** 构建的轻量级压测管理中台。解决了内网环境下压测脚本散乱、结果无法溯源、指标观测不准以及发压端资源抢占等痛点。

***

## 二、 核心架构设计

### 1. 逻辑架构图

平台采用“管控分离”的设计理念，后端负责逻辑调度，JMeter 负责压力产生。

```mermaid
graph TD
    subgraph "展现层 (Browser)"
        A[Apple Pro Style UI]
    end

    subgraph "控制层 (FastAPI Backend)"
        B[任务状态机/独占锁]
        C[目录沙箱管理器]
        D[InfluxDB 数据适配器]
    end

    subgraph "执行层 (Engine Host)"
        E[JMeter 5.x Non-GUI]
        F[stdout/jmeter.log]
        G[res.jtl & HTML Report]
    end

    subgraph "数据层 (Storage)"
        H[(InfluxDB 1.8)]
        I[Grafana Dashboard]
    end

    A -->|API调用| B
    B -->|物理隔离执行| E
    E -->|Backend Listener| H
    H -->|实时指标| D
    D -->|聚合数据| A
    H -->|数据源| I
    I -->|Iframe 嵌入| A
```

### 2. 交互时序图

展示从点击“开始压测”到获取结果的精准时序。

```mermaid
sequenceDiagram
    participant U as 用户浏览器
    participant B as FastAPI 后端
    participant J as JMeter 进程
    participant D as InfluxDB 数据库

    U->>B: POST /api/start (项目, 脚本)
    B->>B: 生成 TaskID, 创建 results 隔离目录
    B->>B: 拷贝 JMX 快照, 软链 CSV 数据
    B->>J: 异步启动 (注入 -Jtask_id)
    B-->>U: 返回任务 ID, 界面切为运行态

    loop 监控循环 (每 2s)
        U->>B: GET /api/status
        B->>D: SELECT 聚合指标 (Where application=TaskID)
        D-->>B: 返回实时 TPS / RT
        B-->>U: 返回磁贴数据 + 动态执行时长
    end

    J-->>B: 进程自然结束
    B->>B: 释放独占锁, 标记最后指标
    U->>B: 获取历史列表
    B-->>U: 返回带项目路径的 HTML 报告链接
```

***

## 三、 环境部署指南 (Installation)

### 1. 基础设施部署 (Docker)

在堡垒机根目录下创建 `docker-compose.yml`：

```yaml
version: '3'
services:
  influxdb:
    image: influxdb:1.8
    container_name: jmeter-influxdb
    restart: always
    ports:
      - "8086:8086"
    volumes:
      - ./influxdb_data:/var/lib/influxdb

  grafana:
    image: grafana/grafana:latest
    container_name: jmeter-grafana
    restart: always
    ports:
      - "3000:3000"
    environment:
      - GF_SECURITY_ALLOW_EMBEDDING=true
      - GF_AUTH_ANONYMOUS_ENABLED=true
      - GF_AUTH_ANONYMOUS_ORG_ROLE=Viewer
    volumes:
      - ./grafana_data:/var/lib/grafana
    depends_on:
      - influxdb
```

**执行安装命令：**

```bash
# 1. 启动容器
docker-compose up -d

# 2. 创建数据库
docker exec -it jmeter-influxdb influx -execute "CREATE DATABASE jmeter"
```

### 2. 后端环境准备 (Python)

创建 `requirements.txt`：

```txt
fastapi>=0.104.0
uvicorn>=0.24.0
python-multipart>=0.0.6
httpx>=0.25.0
lxml>=4.9.0
```

执行安装命令：

```bash
cd /opt/jmeter-platform
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### 2.1 启动后端服务

```bash
# 开发模式启动
python main.py

# 或使用 uvicorn
uvicorn main:app --host 0.0.0.0 --port 8000 --reload

# 生产模式启动
nohup uvicorn main:app --host 0.0.0.0 --port 8000 --workers 4 > app.log 2>&1 &
```

### 3. 前端资源本地化 (Assets)

由于内网限制，必须确保 `/opt/jmeter-platform/dist/assets` 线下存放以下文件：

*   `vue.global.prod.js` - [下载地址](https://unpkg.com/vue@3.3.4/dist/vue.global.prod.js)
*   `index.full.min.js` (Element Plus) - [下载地址](https://unpkg.com/element-plus/dist/index.full.min.js)
*   `index.min.css` (Element Plus) - [下载地址](https://unpkg.com/element-plus/dist/index.min.css)
*   `axios.min.js` - [下载地址](https://unpkg.com/axios/dist/axios.min.js)

**一键下载脚本**：

```bash
cd /opt/jmeter-platform/dist/assets
wget https://unpkg.com/vue@3.3.4/dist/vue.global.prod.js
wget https://unpkg.com/element-plus/dist/index.full.min.js
wget https://unpkg.com/element-plus/dist/index.min.css
wget https://unpkg.com/axios/dist/axios.min.js
```

创建 `ui-design-tokens.css`：

```css
:root {
    --accent: #007AFF;
    --bg: #F5F5F7;
    --apple-gray: #FBFBFC;
    --border: rgba(0, 0, 0, 0.06);
    --apple-black: #1D1D1F;
    --success: #34C759;
    --warning: #FF9500;
    --danger: #FF3B30;
}
```

***

## 四、 物理目录结构 (Filesystem)

```text
/opt/jmeter-platform/
├── main.py                 # 后端核心：负责 MIME 修复、隔离逻辑、InfluxDB 查询
├── index.html              # Apple 极简白 UI
├── assets/                 # 本地化库文件
│   ├── axios.min.js
│   ├── index.full.min.js   # Element Plus
│   ├── index.min.css       # Element Plus
│   ├── ui-design-tokens.css
│   └── vue.global.prod.js
├── repository/             # 【物理仓库】原始 JMX/CSV 存储位置
│   └── [项目名]/            # 按项目分类
└── results/                # 【逻辑实例】
    └── [项目名]/
        └── [脚本名]/
            └── [TaskID]/   # 隔离沙箱
                ├── test.jmx # 执行那一秒的物理快照
                ├── *.csv    # 软链接，指向 repository
                ├── jmeter.log
                ├── res.jtl
                └── report/  # HTML 报告目录
```

***

## 五、 后端核心实现逻辑说明 (`main.py`)

### 1. 核心类与工具函数

**GlobalState 类**：
- 维护全局任务状态（active_id, proc, sandbox, start_ts, end_ts）
- 独占锁机制：同一时间只允许一个压测任务运行
- 保存最后一次压测的最终指标（last_final_metrics）

**JMXProcessor 类**：
- `_set_prop()`: 精准属性覆盖，先删除旧节点再添加新节点
- `read_all()`: 解析 JMX 文件，提取所有线程组配置（支持标准线程组和并发线程组）
- `write_one()`: 根据配置写入单个线程组，支持切换线程组类型

### 2. 关键技术实现

1.  **MIME 类型强制修复**：通过 `mimetypes.add_type` 解决内网环境下 `.js` 被识别为 `text/html` 导致的加载失败。
2.  **三级目录隔离**：在 `start` 接口中使用 `results/project/script/taskid` 构造路径，解决结果混乱问题。
3.  **智能快照机制**：使用 `shutil.copy` 备份 JMX，使用 `os.symlink` 引用 CSV（避免数据文件冗余）。
4.  **异步非阻塞**：使用 `subprocess.Popen` 启动 JMeter 进程，将进程对象保存到 `state.proc`，并使用 `asyncio.to_thread` 封装 `proc.wait()`，确保压测收尾时前端 API 不崩溃。
5.  **实时指标查询**：
    ```sql
    SELECT last(count) as cnt, last(avg) as rt FROM "jmeter" WHERE "application" = 'TASK_ID' AND "transaction" = 'all'
    ```
6.  **进程状态管理**：在 `status` 接口中检查 `state.proc.poll()` 状态，确保压测状态的正确管理。

### 3. API 接口说明

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/projects` | 获取所有项目及脚本列表 |
| GET | `/api/project/files` | 获取指定项目的所有文件（含文件大小、修改时间） |
| POST | `/api/upload` | 上传文件到指定项目（支持 JMX、CSV、TXT、DAT、PROPERTIES） |
| GET | `/api/download` | 下载指定项目的文件 |
| GET | `/api/config` | 获取 JMX 脚本的所有线程组配置 |
| POST | `/api/config/save` | 保存单个线程组配置到 JMX 文件 |
| GET | `/api/status` | 获取当前压测状态及实时指标 |
| POST | `/api/start` | 启动压测任务（生成 TaskID，创建隔离目录） |
| POST | `/api/stop` | 停止当前压测任务 |
| GET | `/api/logs` | 获取当前压测任务的日志（最近 100 行） |
| GET | `/api/history` | 获取指定脚本的历史执行记录（分页） |
| GET | `/reports/{path}` | 静态文件服务：访问 HTML 报告及其他结果文件 |

***

## 六、 前端交互设计规范 (`index.html`)

1.  **引导态 (Empty State)**：用户未选脚本时，中央显示引导图标。
2.  **Finder 高亮**：左侧树状菜单选中后显示 Apple Blue 高亮块，添加了文件夹和文件图标。
3.  **固定看板**：
    *   **Throughput (TPS)**: 每秒吞吐，支持动效。
    *   **Avg Latency**: 平均响应，支持动效。
    *   **Error Rate**: 错误率，支持动效。
    *   **Duration**: 后端基于 `now() - start_ts` 实时计算的时长，支持动效。
4.  **macOS 控制台**：纯白底色，高度固定，自动追踪末尾日志。
5.  **粘性标签栏**：在滚动时始终保持可见，方便切换标签页。
6.  **资源库显示**：调整了关联项目资源库与线程组的间距，添加了下载图标。

***

## 七、 使用 SOP (Standard Operating Procedure)

### 1. 准备脚本

在 JMX 中添加 **Backend Listener**，参数 `influxdbUrl` 为 `http://[IP]:8086/write?db=jmeter`，`application` 为 `${__P(task_id,default)}`。

### 2. 资源同步

1.  打开平台首页。
2.  点击 **“+ 同步资源”**。
3.  输入项目名（如 `Order_Test`），分别上传 JMX 和依赖的 CSV。

### 3. 执行压测

1.  在左侧 Finder 树点击展开项目，选择具体的 `.jmx` 脚本。
2.  主界面载入后，点击顶部 **“开始压测”**。
3.  实时观察上方四个磁贴数字的跳动。

### 4. 结果溯源

1.  压测结束（右上角灯变绿，右下角弹出通知）。
2.  切换到 **“存档记录”** Tab。
3.  点击 **“脚本快照”**（XML图标）查看当时代码，或点击 **“查看 HTML”** 跳转完整报表。

***

## 八、 配置说明

### 1. 环境变量与常量

后端 `main.py` 中的可配置常量：

```python
# 基础路径
BASE_DIR = "/opt/jmeter-platform"        # 项目根目录
REPO_DIR = os.path.join(BASE_DIR, "repository")  # 资源仓库目录
RESULTS_DIR = os.path.join(BASE_DIR, "results")  # 结果目录
STATIC_DIR = os.path.join(BASE_DIR, "dist")      # 前端静态资源目录

# InfluxDB 配置
INFLUX_URL = "http://localhost:8086/query"  # InfluxDB 查询地址

# 服务配置（修改 main.py 底部）
host = "0.0.0.0"      # 监听地址
port = 8000           # 监听端口
```

### 2. JMeter 系统要求

- **JMeter 版本**: 5.x 或更高版本
- **Backend Listener**: 必须在 JMX 中配置 Backend Listener
  - `influxdbUrl`: `http://[IP]:8086/write?db=jmeter`
  - `application`: `${__P(task_id,default)}`

### 3. 浏览器兼容性

推荐使用现代浏览器：
- Chrome 90+
- Edge 90+
- Safari 14+
- Firefox 88+

***

## 九、 维护说明

1.  **重启服务**：
    ```bash
    ps -ef | grep python | grep main.py | awk '{print $2}' | xargs kill -9
    cd /opt/jmeter-platform && source venv/bin/activate && python main.py
    ```

2.  **清理磁盘**：
    由于采用了软链接，数据文件不冗余。主要占用来自 `.jtl`。建议每月清理一次 `results/` 下的历史目录。
    ```bash
    # 清理 30 天前的结果
    find /opt/jmeter-platform/results -type d -mtime +30 -exec rm -rf {} \;
    ```

3.  **数据库检查**：
    - 若磁贴不跳，执行 `docker logs jmeter-influxdb` 检查写入权限
    - 若 Grafana 无法访问，检查容器是否正常运行：`docker ps | grep grafana`
    - InfluxDB 连接测试：`curl -G http://localhost:8086/query --data-urlencode "q=SHOW DATABASES"`

4.  **日志查看**：
    - 后端日志：`tail -f app.log`
    - JMeter 日志：`tail -f /opt/jmeter-platform/results/[project]/[script]/[taskid]/jmeter.log`

***

## 十、 常见问题 (FAQ)

### Q1: 前端页面无法加载资源？
**A**: 检查 `/opt/jmeter-platform/dist/assets` 目录下是否包含所有必需的前端资源文件，并检查文件权限。

### Q2: 压测启动后没有实时指标？
**A**: 检查以下几点：
1. JMeter 进程是否正常运行：`ps -ef | grep jmeter`
2. InfluxDB 是否可访问：`curl -G http://localhost:8086/query --data-urlencode "q=SHOW DATABASES"`
3. JMX 文件中是否正确配置了 Backend Listener
4. 查看后端日志是否有报错

### Q3: HTML 报告生成失败？
**A**: 检查 JMeter 命令是否正确执行，以及是否有足够的磁盘空间。可以手动查看 `results/[project]/[script]/[taskid]/jmeter.log` 日志。

### Q4: 上传文件失败？
**A**: 检查：
1. 文件大小是否超出限制（FastAPI 默认限制）
2. `/opt/jmeter-platform/repository` 目录是否具有写权限
3. 文件名是否包含特殊字符

### Q5: 多人同时使用会发生什么？
**A**: 当前版本实现了独占锁机制，同一时间只允许一个压测任务运行。若需支持并发压测，需要修改 GlobalState 类为任务队列模式。

***

## 十一、 扩展开发指南

### 1. 添加新的线程组类型
在 `JMXProcessor.read_all()` 方法中添加新的 XPath 表达式，并在 `write_one()` 方法中实现对应的写入逻辑。

### 2. 自定义实时指标
修改 `fetch_metrics()` 函数中的 SQL 查询语句，添加更多 InfluxDB 字段（如 90% 线、99% 线等）。

### 3. 集成 Grafana Dashboard
在 Grafana 中创建自定义面板，通过 iframe 嵌入到前端页面，实现更丰富的可视化。

### 4. 添加用户认证
在 FastAPI 中集成 OAuth2 或 JWT，实现用户登录和权限管理。

***

## 十二、 技术支持与反馈

- **Issues**: 请在 GitHub Issues 中提交问题或建议
- **文档**: 本 README 包含了完整的部署和使用说明
- **技术栈**: FastAPI + Vue3 + InfluxDB + Grafana + JMeter

***

## License

MIT License

***