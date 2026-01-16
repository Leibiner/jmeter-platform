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

```bash
cd /opt/jmeter-platform
python3 -m venv venv
source venv/bin/activate
pip install fastapi uvicorn python-multipart httpx
```

### 3. 前端资源本地化 (Assets)

由于内网限制，必须确保 `/opt/jmeter-platform/dist/assets` 线下存放以下文件：

*   `vue.global.prod.js`
*   `index.full.min.js` (Element Plus)
*   `index.min.css` (Element Plus)
*   `axios.min.js`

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

1.  **MIME 类型强制修复**：通过 `mimetypes.add_type` 解决内网环境下 `.js` 被识别为 `text/html` 导致的加载失败。
2.  **三级目录隔离**：在 `start` 接口中使用 `results/project/script/taskid` 构造路径，解决结果混乱问题。
3.  **智能快照机制**：使用 `shutil.copy` 备份 JMX，使用 `os.symlink` 引用 CSV。
4.  **异步非阻塞**：使用 `subprocess.Popen` 启动 JMeter 进程，将进程对象保存到 `state.proc`，并使用 `asyncio.to_thread` 封装 `proc.wait()`，确保压测收尾时前端 API 不崩溃。
5.  **实时指标查询**：
    ```sql
    SELECT last(count), last(avg) FROM "jmeter" WHERE "application" = 'TASK_ID' AND "transaction" = 'all'
    ```
6.  **进程状态管理**：在 `status` 接口中检查 `state.proc.poll()` 状态，确保压测状态的正确管理。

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

## 八、 维护说明

1.  **重启服务**：`ps -ef | grep python | xargs kill -9 && python main.py`。
2.  **清理磁盘**：由于采用了软链接，数据文件不冗余。主要占用来自 `.jtl`。建议每月清理一次 `results/` 下的历史目录。
3.  **数据库检查**：若磁贴不跳，执行 `docker logs jmeter-influxdb` 检查写入权限。

***