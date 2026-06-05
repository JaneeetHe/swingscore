# SwingScore — 基于视觉的人体运动状态估计与闭环控制系统

**版本：** v2.0  
**项目性质：** 个人技术项目，面向 Robotics / Control / 自动驾驶方向求职与博士申请  
**预计周期：** 6～8 周  
**技术重心：** 状态估计（卡尔曼滤波）· 轨迹对齐（DTW）· 闭环控制（MPC）· 视觉感知（MediaPipe）

---

## 一、项目概述

### 是什么

一套完整的**感知—估计—规划—控制**流水线，以网球正手挥拍动作为研究载体。

用户上传一段挥拍视频，系统完成以下处理：

```
视频输入（感知）
    ↓
关节点提取 + 卡尔曼滤波（状态估计）
    ↓
DTW 轨迹对齐 + 误差建模（偏差分析）
    ↓
MPC 矫正目标生成（控制规划）
    ↓
三层结构化反馈输出
```

整个架构与自动驾驶的**感知—定位—规划—控制**流水线直接对应，是一个在真实数据上跑通的端到端控制系统原型。

### 为什么选网球作为载体

- 挥拍动作具有明确的运动学结构（引拍→击球→随挥三阶段），适合建立参考轨迹模型
- 关节点轨迹噪声显著，是验证卡尔曼滤波效果的理想场景
- 多次重复动作天然提供一致性评估数据
- 个人网球爱好，持续迭代的动力更强

### 与自动驾驶的技术映射

| 本项目模块 | 自动驾驶对应能力 |
|---|---|
| MediaPipe 关节点提取 | 感知（LiDAR/Camera 目标检测） |
| 卡尔曼滤波平滑轨迹 | 状态估计（传感器融合与噪声抑制） |
| DTW 轨迹对齐 | 定位（当前状态与参考地图对齐） |
| 误差曲线计算 | 横向/纵向跟踪误差建模 |
| MPC 矫正目标生成 | 轨迹规划与横向控制 |

---

## 二、技术设计

### 2.1 状态估计：卡尔曼滤波

MediaPipe 输出的原始关节点坐标存在逐帧抖动，直接用于角度计算会引入显著噪声。本项目对每个关节点的 (x, y) 坐标独立运行卡尔曼滤波器。

**状态模型：**

```
状态向量：[x, ẋ]ᵀ（位置 + 速度）
状态转移：x_{k+1} = x_k + ẋ_k · Δt
观测模型：z_k = x_k + ν，ν ~ N(0, R)
```

**实现结构：**

```python
# backend/kalman_filter.py
import numpy as np

class JointKalmanFilter:
    """对单个关节点的二维坐标进行卡尔曼滤波"""
    
    def __init__(self, process_noise=1e-3, measurement_noise=1e-1):
        self.dt = 1.0  # 帧间时间步长（按实际帧率调整）
        
        # 状态转移矩阵 F
        self.F = np.array([[1, self.dt],
                           [0, 1]])
        # 观测矩阵 H
        self.H = np.array([[1, 0]])
        # 过程噪声协方差 Q
        self.Q = np.eye(2) * process_noise
        # 观测噪声协方差 R
        self.R = np.array([[measurement_noise]])
        # 初始状态和协方差
        self.x = np.zeros((2, 1))
        self.P = np.eye(2)
    
    def update(self, measurement):
        # 预测
        x_pred = self.F @ self.x
        P_pred = self.F @ self.P @ self.F.T + self.Q
        # 更新
        z = np.array([[measurement]])
        K = P_pred @ self.H.T @ np.linalg.inv(self.H @ P_pred @ self.H.T + self.R)
        self.x = x_pred + K @ (z - self.H @ x_pred)
        self.P = (np.eye(2) - K @ self.H) @ P_pred
        return self.x[0, 0]  # 返回滤波后的位置估计
```

**验证方式：** 对比滤波前后的关节点轨迹曲线，量化噪声抑制效果（RMSE 对比）。

---

### 2.2 轨迹对齐：DTW

不同球员、不同次挥拍的速度节奏不同，无法直接逐帧比较。使用**动态时间规整（DTW）** 将用户轨迹对齐到参考轨迹，计算最优对齐路径下的偏差。

**参考轨迹来源：** 从标准教学视频中提取的关节点序列，或人工标注的理想动作数据。

```python
# backend/trajectory_aligner.py
from dtaidistance import dtw_ndim
import numpy as np

def align_trajectories(user_traj, reference_traj):
    """
    user_traj: (T1, D) 用户关节角度时间序列
    reference_traj: (T2, D) 参考关节角度时间序列
    返回：对齐路径、各时间步的偏差向量
    """
    distance, paths = dtw_ndim.warping_paths(
        user_traj.astype(np.double),
        reference_traj.astype(np.double)
    )
    best_path = dtw_ndim.best_path(paths)
    
    deviations = []
    for i, j in best_path:
        deviations.append(user_traj[i] - reference_traj[j])
    
    return np.array(deviations), best_path, distance
```

**输出：** 每个对齐时间步的偏差向量，用于后续 MPC 的误差输入。

---

### 2.3 闭环控制：MPC

基于 DTW 计算的当前动作偏差，使用**模型预测控制（MPC）** 在预测时域内计算最优矫正目标序列。

**问题建模：**

```
最小化：Σ [||e_k||²_Q + ||Δu_k||²_R]
约束：e_{k+1} = A·e_k + B·u_k
     |u_k| ≤ u_max（矫正幅度约束）
     |Δu_k| ≤ Δu_max（矫正速率约束）

其中：
  e_k  = 当前关节角度偏差向量
  u_k  = 矫正控制量（目标角度调整量）
  Q, R = 状态代价和控制代价权重矩阵
```

```python
# backend/mpc_controller.py
import numpy as np
from scipy.optimize import minimize

class SwingMPC:
    """
    基于 MPC 生成挥拍动作矫正目标序列
    与自动驾驶横向控制器结构一致
    """
    
    def __init__(self, horizon=10, dt=1/30):
        self.N  = horizon   # 预测时域
        self.dt = dt        # 时间步长（按帧率设置）
        self.Q  = np.diag([2.0, 1.5, 1.0])  # 状态代价：引拍/肘角/膝角
        self.R  = np.eye(3) * 0.1            # 控制代价
    
    def solve(self, current_error, A, B):
        """
        current_error: 当前帧关节角度偏差
        A, B: 线性化后的系统矩阵
        返回：最优控制序列的第一个动作（滚动时域）
        """
        n, m = A.shape[0], B.shape[1]
        
        def cost(u_flat):
            u_seq = u_flat.reshape(self.N, m)
            e = current_error.copy()
            total = 0
            for k in range(self.N):
                total += e @ self.Q @ e + u_seq[k] @ self.R @ u_seq[k]
                e = A @ e + B @ u_seq[k]
            return total
        
        u0 = np.zeros(self.N * m)
        result = minimize(cost, u0, method='SLSQP',
                          bounds=[(-15, 15)] * (self.N * m))
        
        optimal_u = result.x.reshape(self.N, m)
        return optimal_u[0]  # 滚动时域：只执行第一步
```

---

### 2.4 三层结构化反馈输出

分析完成后，系统输出三个层次的结果：

**第一层：状态层**（当前帧发生了什么）
- 滤波前后关节点轨迹对比图（体现卡尔曼滤波效果）
- 各关节角度的逐帧曲线
- MediaPipe 置信度低的帧标记

**第二层：误差层**（偏差在哪里）
- 用户轨迹 vs 参考轨迹的 DTW 对齐可视化
- 各关节在各阶段的偏差曲线（随时间变化）
- 最大偏差位置高亮（对应挥拍阶段标注）

**第三层：控制层**（下一步怎么做）
- MPC 输出的矫正目标值（具体角度数值）
- 矫正优先级排序（偏差最大的先改）
- 预测轨迹：如果按目标练习，下次动作的预期改善曲线

**报告示例：**

```
[轨迹对齐可视化]
参考轨迹 ─────────── （灰色）
你的轨迹 ~~~~~~~~~~~  （蓝色）
最大偏差区域 ███████  （红色，击球阶段）

[误差报告]
最大偏差：击球阶段，肘关节，偏差 -27°（伸展不足）
DTW 总距离：142.3（参考值：< 80 为优秀）

[MPC 矫正目标]
• 引拍结束时肘角：目标 95°，当前 82°，矫正量 +13°
• 击球时肘角：目标 145°，当前 118°，矫正量 +27°
• 膝角：目标 135°，当前 162°，矫正量 -27°
优先矫正：击球时肘角（偏差最大）
```

---

## 三、系统架构

### 技术栈

| 层级 | 技术 | 说明 |
|------|------|------|
| 前端 | React + Vite | 轨迹可视化 + 交互报告 |
| 后端 | Python + FastAPI | 异步任务处理 |
| 感知 | MediaPipe Pose | 关节点提取 |
| 视频处理 | OpenCV | 视频解帧 |
| 状态估计 | 自实现卡尔曼滤波 | 轨迹噪声抑制 |
| 轨迹对齐 | dtaidistance（DTW） | 用户动作与参考动作对齐 |
| 控制 | 自实现 MPC（scipy 求解） | 矫正目标生成 |
| 可视化 | Plotly / Recharts | 轨迹图、误差曲线、雷达图 |
| 数据库 | SQLite（开发）/ PostgreSQL（生产） | 任务状态与结果存储 |
| 部署 | 前端 Vercel + 后端 Railway | 免费额度，一键部署 |

### 系统架构图

```
用户浏览器（React）
    ↕ HTTP / REST API
后端服务（FastAPI）
    ├── /api/upload       视频上传
    ├── /api/task/{id}    进度查询
    └── /api/result/{id}  结果获取
         ↓
    感知模块
    ├── OpenCV（视频解帧）
    └── MediaPipe（关节点提取）
         ↓
    状态估计模块
    └── 卡尔曼滤波器（每关节独立运行）
         ↓
    分析模块
    ├── 挥拍阶段识别（引拍/击球/随挥）
    ├── 关节角度计算
    └── DTW 轨迹对齐 + 误差建模
         ↓
    控制模块
    └── MPC 矫正目标生成（滚动时域优化）
         ↓
    SQLite 数据库
    └── 任务状态 + 完整分析结果
```

### 项目目录结构

```
tennis-analyzer/
├── backend/
│   ├── main.py                  # FastAPI 应用入口
│   ├── analyzer.py              # 感知：视频解帧 + 关节点提取
│   ├── kalman_filter.py         # 状态估计：卡尔曼滤波器
│   ├── trajectory_aligner.py   # 轨迹对齐：DTW
│   ├── mpc_controller.py       # 控制：MPC 矫正目标生成
│   ├── scorer.py               # 综合评分计算
│   ├── feedback.py             # 三层反馈结构生成
│   ├── models.py               # 数据库模型
│   ├── reference/              # 参考轨迹数据（JSON 格式）
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── pages/
│   │   │   ├── Upload.jsx      # 上传页
│   │   │   ├── Progress.jsx    # 进度页
│   │   │   └── Report.jsx      # 报告页（含三层反馈）
│   │   ├── components/
│   │   │   ├── TrajectoryChart.jsx   # 轨迹对比图
│   │   │   ├── ErrorCurve.jsx        # 误差曲线
│   │   │   └── CorrectionPanel.jsx   # MPC 矫正目标面板
│   │   └── App.jsx
│   └── package.json
├── notebooks/
│   ├── kalman_validation.ipynb  # 卡尔曼滤波效果验证
│   ├── dtw_alignment.ipynb      # DTW 对齐可视化
│   └── mpc_simulation.ipynb    # MPC 控制器仿真测试
└── README.md
```

---

## 四、接口设计

| 方法 | 路径 | 功能 | 返回 |
|------|------|------|------|
| POST | `/api/upload` | 上传视频 | `{task_id}` |
| GET | `/api/task/{task_id}` | 查询分析进度 | `{status, progress, stage}` |
| GET | `/api/result/{task_id}` | 获取完整分析结果 | 见下方结构 |

**结果数据结构：**

```json
{
  "task_id": "uuid",
  "status_estimation": {
    "raw_trajectories": {...},
    "filtered_trajectories": {...},
    "kalman_rmse": 0.012
  },
  "error_analysis": {
    "dtw_distance": 142.3,
    "deviation_curve": [...],
    "max_deviation": {
      "joint": "right_elbow",
      "phase": "contact",
      "value": -27.3
    }
  },
  "control_output": {
    "mpc_targets": {
      "backswing_elbow": {"target": 95, "current": 82, "delta": 13},
      "contact_elbow":   {"target": 145, "current": 118, "delta": 27},
      "contact_knee":    {"target": 135, "current": 162, "delta": -27}
    },
    "priority": ["contact_elbow", "contact_knee", "backswing_elbow"],
    "predicted_improvement": {...}
  },
  "score": {
    "total": 68,
    "level": "中级",
    "breakdown": {...}
  }
}
```

---

## 五、开发流程

### 阶段划分

```
阶段 0（第1天）      → 环境准备
阶段 1（第2～5天）   → 后端基础（FastAPI + 数据库）
阶段 2（第6～10天）  → 感知模块（MediaPipe + OpenCV）
阶段 3（第11～18天） → 核心算法（卡尔曼 + DTW + MPC）★
阶段 4（第19～25天） → 前端界面（三层反馈可视化）
阶段 5（第26～30天） → 联调测试
阶段 6（第31～42天） → 部署上线 + Notebook 整理
```

---

### 阶段 0：环境准备（第1天）

**目标：** 验证核心依赖可以在本机运行。

```bash
# 创建项目和虚拟环境
mkdir tennis-analyzer && cd tennis-analyzer
python3 -m venv venv && source venv/bin/activate

# 安装依赖
pip install mediapipe opencv-python numpy scipy dtaidistance fastapi uvicorn python-multipart sqlalchemy
```

**验证脚本：**

```python
# test_env.py
import cv2, mediapipe as mp, numpy as np
from dtaidistance import dtw_ndim
from scipy.optimize import minimize

# 验证 MediaPipe
mp_pose = mp.solutions.pose
pose = mp_pose.Pose()
cap = cv2.VideoCapture('test.mp4')
ret, frame = cap.read()
if ret:
    results = pose.process(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    if results.pose_landmarks:
        print("✓ MediaPipe 运行成功")
cap.release()

# 验证 DTW
a = np.array([[1.0, 2.0], [2.0, 3.0], [3.0, 4.0]])
b = np.array([[1.0, 2.0], [2.5, 3.5]])
d = dtw_ndim.distance(a, b)
print(f"✓ DTW 运行成功，距离 = {d:.3f}")

# 验证 scipy
result = minimize(lambda x: x[0]**2, [1.0])
print(f"✓ scipy 优化运行成功，最优值 = {result.x[0]:.3f}")
```

**完成标志：** 三行 ✓ 全部打印。

---

### 阶段 1：后端基础（第2～5天）

**目标：** FastAPI 服务跑通，视频上传和任务状态管理正常。

```python
# backend/main.py
from fastapi import FastAPI, UploadFile, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
import uuid, os

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["*"],
                   allow_methods=["*"], allow_headers=["*"])

@app.post("/api/upload")
async def upload_video(file: UploadFile, background_tasks: BackgroundTasks):
    task_id = str(uuid.uuid4())
    video_path = f"uploads/{task_id}.mp4"
    with open(video_path, "wb") as f:
        f.write(await file.read())
    # 创建数据库任务记录（status: pending）
    background_tasks.add_task(run_analysis_pipeline, task_id, video_path)
    return {"task_id": task_id}
```

---

### 阶段 2：感知模块（第6～10天）

**目标：** 从视频稳定提取关节点坐标，输出带置信度的帧数据。

```python
# backend/analyzer.py
def extract_landmarks(video_path: str) -> list[dict]:
    """
    提取每帧关键关节点坐标
    输出格式统一，供卡尔曼滤波器消费
    """
    mp_pose = mp.solutions.pose
    pose = mp_pose.Pose(min_detection_confidence=0.5,
                        min_tracking_confidence=0.5)
    cap = cv2.VideoCapture(video_path)
    frames_data = []

    while cap.isOpened():
        ret, frame = cap.read()
        if not ret:
            break
        results = pose.process(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        if results.pose_landmarks:
            lm = results.pose_landmarks.landmark
            frames_data.append({
                'right_shoulder': [lm[12].x, lm[12].y, lm[12].visibility],
                'right_elbow':    [lm[14].x, lm[14].y, lm[14].visibility],
                'right_wrist':    [lm[16].x, lm[16].y, lm[16].visibility],
                'right_hip':      [lm[24].x, lm[24].y, lm[24].visibility],
                'right_knee':     [lm[26].x, lm[26].y, lm[26].visibility],
                'right_ankle':    [lm[28].x, lm[28].y, lm[28].visibility],
            })
    cap.release()
    return frames_data
```

---

### 阶段 3：核心算法（第11～18天）★ 重点阶段

这是整个项目技术含量最高的部分，分三步推进：

**Step 1（第11～13天）：卡尔曼滤波**

实现 `kalman_filter.py`，对每个关节的 x、y 坐标分别运行滤波器。完成后用 Notebook 画出滤波前后的轨迹曲线，计算 RMSE，量化效果。

**Step 2（第14～16天）：DTW 轨迹对齐**

实现 `trajectory_aligner.py`，将用户关节角度序列与参考轨迹对齐。完成后可视化对齐路径，检查哪些帧被映射到了参考轨迹的哪个位置。

**Step 3（第17～18天）：MPC 控制器**

实现 `mpc_controller.py`，输入当前偏差向量，输出最优矫正目标。先在 Notebook 里用仿真数据验证收敛性，再接入真实偏差数据。

---

### 阶段 4：前端界面（第19～25天）

**目标：** 实现三层反馈的完整可视化。

```bash
npm create vite@latest frontend -- --template react
cd frontend
npm install axios recharts plotly.js react-plotly.js
```

**核心组件：**

`TrajectoryChart.jsx` — 绘制用户轨迹 vs 参考轨迹的对齐图（Plotly 折线图，支持悬停查看具体数值）

`ErrorCurve.jsx` — 绘制各关节偏差随时间变化的曲线，红色高亮最大偏差区域

`CorrectionPanel.jsx` — 展示 MPC 矫正目标，以卡片形式显示每个关节的当前值、目标值、矫正方向

---

### 阶段 5：联调测试（第26～30天）

**检查清单：**

- [ ] 前端上传视频，后端收到并开始分析
- [ ] 进度轮询实时反映各阶段状态（感知/滤波/对齐/控制）
- [ ] 三层反馈数据正确渲染
- [ ] 用 5 段不同质量的视频测试（高质量/逆光/多人等边界情况）
- [ ] 卡尔曼滤波 RMSE 可视化正确
- [ ] DTW 对齐路径可视化正确
- [ ] MPC 输出值在合理范围内（矫正量不超过 ±30°）

**常见问题排查：**

| 问题 | 可能原因 | 解决方法 |
|------|---------|---------|
| 卡尔曼输出抖动更大 | Q/R 参数设置不合理 | 调小 Q 或调大 R，增大滤波强度 |
| DTW 距离异常大 | 参考轨迹和用户轨迹维度不匹配 | 检查角度特征的提取方式是否一致 |
| MPC 不收敛 | 系统矩阵 A/B 线性化误差大 | 缩小预测时域 N，或换 SLSQP 求解器 |
| 前端轨迹图空白 | 数据格式不对 | 打印 result JSON，检查数组维度 |

---

### 阶段 6：部署与整理（第31～42天）

**部署：**

```bash
# 前端（Vercel）
npm run build
# 推到 GitHub，vercel.com 导入项目

# 后端（Railway）
echo "web: uvicorn main:app --host 0.0.0.0 --port $PORT" > Procfile
# 推到 GitHub，railway.app 导入项目
```

**Notebook 整理（这一步对博士申请很重要）：**

`kalman_validation.ipynb` 需要包含：滤波前后轨迹图、RMSE 对比表、不同 Q/R 参数的效果对比

`dtw_alignment.ipynb` 需要包含：对齐路径热力图、DTW 距离与主观动作质量的相关性分析

`mpc_simulation.ipynb` 需要包含：仿真环境下的收敛曲线、不同预测时域 N 的效果对比

---

## 六、各阶段里程碑

| 阶段 | 时间 | 完成标志 |
|------|------|---------|
| 环境准备 | 第1天 | 三个验证 ✓ 全部通过 |
| 后端基础 | 第5天 | curl 上传视频，收到 task_id |
| 感知模块 | 第10天 | 视频输出带置信度的逐帧关节点数据 |
| 卡尔曼滤波 | 第13天 | Notebook 展示滤波前后轨迹对比，RMSE 下降 |
| DTW 对齐 | 第16天 | Notebook 展示对齐路径可视化 |
| MPC 控制器 | 第18天 | Notebook 展示仿真收敛曲线 |
| 前端界面 | 第25天 | 三层反馈在浏览器中正确渲染 |
| 联调测试 | 第30天 | 浏览器端到端跑通，5 段视频测试通过 |
| 部署上线 | 第35天 | 可通过公网 URL 访问 |
| Notebook 整理 | 第42天 | 三个 Notebook 可作为独立技术文档展示 |

---

## 七、依赖清单

**Python 依赖（backend/requirements.txt）：**

```
fastapi==0.104.0
uvicorn==0.24.0
python-multipart==0.0.6
mediapipe==0.10.7
opencv-python==4.8.1.78
numpy==1.24.0
scipy==1.11.0
dtaidistance==2.3.10
sqlalchemy==2.0.23
```

**前端依赖（frontend/package.json）：**

```json
{
  "dependencies": {
    "react": "^18.2.0",
    "react-dom": "^18.2.0",
    "react-router-dom": "^6.18.0",
    "axios": "^1.5.0",
    "recharts": "^2.9.0",
    "plotly.js": "^2.27.0",
    "react-plotly.js": "^2.6.0"
  }
}
```

---

## 八、简历描述建议

完成项目后，在简历上可以这样描述（不要写"做了一个网球 App"）：

> **Tennis Motion Analysis System** | Python · MediaPipe · Kalman Filter · DTW · MPC
>
> 设计并实现了一套基于计算机视觉的人体运动状态估计与闭环控制系统。使用卡尔曼滤波对 MediaPipe 关节点轨迹进行噪声抑制（RMSE 降低 X%），使用 DTW 实现用户动作与参考轨迹的时序对齐，使用 MPC 在预测时域内生成最优矫正目标序列。系统架构与自动驾驶感知—估计—规划—控制流水线直接对应。

---

## 九、已知局限与未来方向

### 当前版本的局限

- MPC 的系统矩阵 A/B 为手动线性化，未从数据中辨识
- 参考轨迹为人工标注，样本量有限
- 只支持右手球员，左手需镜像处理
- 视频质量要求较高，低光环境识别率下降

### v2 可以加的功能

- 用真实数据辨识系统矩阵（System Identification），替代手动线性化
- 引入强化学习替代 MPC（对应 RL-based 运动控制研究方向）
- 扩展到反手和发球动作
- 多次练习的历史对比与进步曲线

---

## 十、参考资料

- MediaPipe Pose：https://developers.google.com/mediapipe/solutions/vision/pose_landmarker
- dtaidistance（DTW 库）：https://dtaidistance.readthedocs.io
- FastAPI 文档：https://fastapi.tiangolo.com
- Kalman Filter Tutorial（Roger Labbe）：https://github.com/rlabbe/Kalman-and-Bayesian-Filters-in-Python
- MPC 入门（Model Predictive Control, Camacho & Bordons）

---

*本项目以"网球挥拍分析"为应用场景，核心目标是在真实数据上完整实现感知—状态估计—误差建模—控制规划的技术闭环，技术选型与自动驾驶方向直接对应。*