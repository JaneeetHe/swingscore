# SwingScore — 网球挥拍动作分析 App 项目企划

**版本：** v1.0  
**目标读者：** 独立开发者，有基础 Python 和前端知识即可  
**预计周期：** 4～6 周  
**项目性质：** 个人全栈项目，从零搭建，完整跑通一个 Web App

---

## 一、项目概述

### 是什么

一个 Web 应用。用户上传一段自己挥拍的视频，系统用 AI 分析动作姿态，输出技术评分和改进建议。

### 解决什么问题

业余网球爱好者没有便捷的方式了解自己的动作水平。请教练贵，比赛看不出来，自己录视频也不知道怎么分析。这个 App 让任何人都能在家用手机拍一段视频，5分钟内得到一份结构化的动作报告。

### 不做什么（边界）

- 不分析战术、落点、球速
- 不做实时分析（上传视频，不是摄像头直播）
- 不做球员匹配（这是未来版本的事）
- v1 只分析**正手挥拍**一种动作

---

## 二、产品设计

### 用户流程

```
选择动作类型 → 上传视频 → 等待分析 → 查看报告
```

**第一步：选择动作类型**  
目前只有"正手挥拍"一个选项，UI 上预留反手和发球的入口（显示"即将上线"）。

**第二步：上传视频**  
拖拽或点击上传，格式 MP4，时长 10～60 秒，文件大小不超过 100MB。  
页面明确展示拍摄建议：侧面全身拍摄、光线充足、单人画面、至少挥拍 5 次。

**第三步：等待分析**  
显示进度条和当前处理状态（"正在提取关节点…""正在计算评分…"）。  
预计等待时间 15～45 秒。

**第四步：查看报告**  
报告包含：
- 综合评分（0～100）+ 水平标签（初级 / 中级 / 进阶）
- 五项指标雷达图
- 各项参数数值
- 文字建议（最多 3 条，说明哪里扣分、怎么改）

### 视频要求说明

| 要求 | 规格 | 原因 |
|------|------|------|
| 拍摄角度 | 侧面全身 | 正面/背面关节点遮挡严重 |
| 时长 | 10～60 秒 | 太短样本不足，太长处理慢 |
| 文件大小 | ≤ 100MB | 手机录 30 秒约 50～80MB |
| 挥拍次数 | 建议 5 次以上 | 多次取平均，结果更可信 |
| 拍摄内容 | 空挥拍即可，不需要真实击球 | 降低门槛，在家就能完成 |

---

## 三、评分系统设计

### 核心原则

评分基于**动作完整性和一致性**，而非与某个固定标准姿势的比较。  
原因：职业球员的挥拍方式各不相同，用绝对角度判断对错不合理。  
评分反映的是：引拍、击球、随挥三个阶段是否都完整发生，以及多次挥拍是否稳定一致。

### 五项评分指标

**1. 引拍幅度（25分）**  
关节点：右腕(16)相对于右髋(24)的横向位移  
计算：击球前腕关节向后移动的最大距离  
满分：腕关节明显超过髋关节（充分引拍）  
扣分：腕关节与髋关节齐平  
大幅扣分：几乎没有引拍动作

**2. 击球时肘角（25分）**  
关节点：右肩(12)→右肘(14)→右腕(16)  
计算：三点夹角  
满分：击球时肘角比引拍时增大超过 50°（充分伸展）  
扣分：增大 30°～50°  
大幅扣分：增大不足 30°（手臂未充分打开）

**3. 膝盖弯曲度（20分）**  
关节点：右髋(24)→右膝(26)→右踝(28)  
计算：三点夹角  
满分：击球时膝角在 120°～145° 之间（重心下沉）  
扣分：145°～165°（轻微弯曲）  
大幅扣分：大于 165°（基本站直，重心高）

**4. 随挥完成度（20分）**  
关节点：右腕(16)相对于右肩(12)的纵向位置  
计算：挥拍结束时腕关节是否高于肩关节  
满分：腕关节明显高于肩关节  
扣分：腕关节与肩关节齐平  
大幅扣分：腕关节低于肩关节（随挥中断）

**5. 动作稳定性（10分）**  
计算：多次挥拍的肘角峰值标准差  
满分：标准差 < 5°  
扣分：5°～15°  
大幅扣分：> 15°（动作不稳定）

### 综合评分计算

```
综合分 = 引拍幅度得分 × 0.25
        + 击球肘角得分 × 0.25
        + 膝盖弯曲得分 × 0.20
        + 随挥完成得分 × 0.20
        + 动作稳定得分 × 0.10
```

### 水平标签

| 分数范围 | 标签 | 描述 |
|----------|------|------|
| 80～100 | 进阶 | 动作规范，有稳定的技术基础 |
| 55～79 | 中级 | 动作基本完整，有明确的改进方向 |
| 0～54 | 初级 | 动作尚不完整，建议从基础开始练习 |

### 重要说明（需在报告页展示给用户）

> 本评分基于动作完整性与一致性，不代表唯一正确的挥拍方式。职业球员技术各异，本系统仅作参考，不替代专业教练指导。

---

## 四、技术架构

### 技术栈选择

| 层级 | 技术 | 理由 |
|------|------|------|
| 前端 | React + Vite | 组件化开发，生态成熟 |
| 后端 | Python + FastAPI | AI 生态最好，异步支持 |
| 姿态识别 | MediaPipe Pose | 谷歌开源，开箱即用，免费 |
| 视频处理 | OpenCV | 标准视频帧处理库 |
| 数据库 | SQLite（开发）/ PostgreSQL（生产） | 轻量起步，易于迁移 |
| 部署 | 前端 Vercel + 后端 Railway | 免费额度够用，一键部署 |

### 系统架构图

```
用户浏览器（React）
    ↕ HTTP / REST API
后端服务（FastAPI）
    ├── 视频上传接口
    ├── 分析任务队列
    └── 结果查询接口
         ↕
    AI 分析模块
    ├── OpenCV（视频解帧）
    └── MediaPipe（姿态识别 + 角度计算）
         ↕
    SQLite 数据库
    └── 存储任务状态和分析结果
```

### 接口设计

| 方法 | 路径 | 功能 |
|------|------|------|
| POST | `/api/upload` | 上传视频，返回 task_id |
| GET | `/api/task/{task_id}` | 查询分析进度和状态 |
| GET | `/api/result/{task_id}` | 获取完整分析结果 |

### 项目目录结构

```
tennis-analyzer/
├── backend/
│   ├── main.py              # FastAPI 应用入口
│   ├── analyzer.py          # 核心分析逻辑
│   ├── scorer.py            # 评分计算
│   ├── models.py            # 数据库模型
│   └── requirements.txt     # Python 依赖
├── frontend/
│   ├── src/
│   │   ├── pages/
│   │   │   ├── Upload.jsx   # 上传页
│   │   │   ├── Progress.jsx # 进度页
│   │   │   └── Report.jsx   # 报告页
│   │   ├── components/      # 复用组件
│   │   └── App.jsx
│   └── package.json
└── README.md
```

---

## 五、开发流程

### 阶段划分

```
阶段 0（第1天）    → 环境准备
阶段 1（第2～5天） → 后端基础
阶段 2（第6～14天）→ AI 分析核心
阶段 3（第15～21天）→ 前端界面
阶段 4（第22～25天）→ 联调测试
阶段 5（第26～30天）→ 部署上线
```

---

### 阶段 0：环境准备（第1天）

**目标：** 把开发环境跑通，验证 MediaPipe 能在本机运行。

**操作步骤：**

1. 检查 Python 版本（需要 3.8+）
```bash
python3 --version
```

2. 创建项目文件夹和虚拟环境
```bash
mkdir tennis-analyzer
cd tennis-analyzer
python3 -m venv venv
source venv/bin/activate  # Mac/Linux
# Windows: venv\Scripts\activate
```

3. 安装核心 AI 依赖
```bash
pip install mediapipe opencv-python
```

4. 写一个验证脚本，确认 MediaPipe 可以分析视频
```python
# test_mediapipe.py
import cv2
import mediapipe as mp

mp_pose = mp.solutions.pose
pose = mp_pose.Pose()

cap = cv2.VideoCapture('test.mp4')  # 准备任意一段视频
ret, frame = cap.read()
if ret:
    results = pose.process(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    if results.pose_landmarks:
        lm = results.pose_landmarks.landmark
        print(f"右腕 x={lm[16].x:.3f}, y={lm[16].y:.3f}")
        print("MediaPipe 运行成功！")
    else:
        print("未检测到人体，请换一段视频")
cap.release()
```

5. 初始化 Git 仓库
```bash
git init
git add .
git commit -m "初始化项目"
```

**完成标志：** 终端打印出关节点坐标数值。

---

### 阶段 1：后端基础（第2～5天）

**目标：** 搭建 FastAPI 服务，实现视频上传接口。

**安装依赖：**
```bash
pip install fastapi uvicorn python-multipart sqlalchemy
```

**核心代码结构：**

```python
# backend/main.py
from fastapi import FastAPI, UploadFile
from fastapi.middleware.cors import CORSMiddleware
import uuid, os

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["*"], ...)

@app.post("/api/upload")
async def upload_video(file: UploadFile):
    task_id = str(uuid.uuid4())
    # 1. 保存视频文件到本地
    # 2. 在数据库里创建任务记录（状态：pending）
    # 3. 启动后台分析任务
    return {"task_id": task_id}

@app.get("/api/task/{task_id}")
async def get_task_status(task_id: str):
    # 查询数据库，返回任务进度
    return {"status": "processing", "progress": 60}

@app.get("/api/result/{task_id}")
async def get_result(task_id: str):
    # 查询数据库，返回完整分析结果
    return {"score": 72, "level": "中级", ...}
```

**验证方式：** 用 Postman 或 curl 上传一个视频文件，收到 task_id。

```bash
curl -X POST http://localhost:8000/api/upload \
  -F "file=@test.mp4"
```

---

### 阶段 2：AI 分析核心（第6～14天）

**目标：** 实现从视频到评分的完整分析逻辑。

这是整个项目最难的部分，拆成三步：

**Step 1：视频解帧 + 姿态提取（第6～8天）**

```python
# backend/analyzer.py
import cv2
import mediapipe as mp
import numpy as np

def extract_landmarks(video_path):
    """从视频中提取每帧的关节点坐标"""
    mp_pose = mp.solutions.pose
    pose = mp_pose.Pose(min_detection_confidence=0.5)
    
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
                'right_shoulder': [lm[12].x, lm[12].y],
                'right_elbow':    [lm[14].x, lm[14].y],
                'right_wrist':    [lm[16].x, lm[16].y],
                'right_hip':      [lm[24].x, lm[24].y],
                'right_knee':     [lm[26].x, lm[26].y],
                'right_ankle':    [lm[28].x, lm[28].y],
            })
    cap.release()
    return frames_data
```

**Step 2：角度计算（第9～11天）**

```python
def calculate_angle(a, b, c):
    """计算三点夹角，b 为顶点"""
    ab = np.array(a) - np.array(b)
    cb = np.array(c) - np.array(b)
    cos_a = np.dot(ab, cb) / (np.linalg.norm(ab) * np.linalg.norm(cb))
    return np.degrees(np.arccos(np.clip(cos_a, -1, 1)))

def detect_swing_phases(frames_data):
    """从帧序列中识别每次挥拍的引拍、击球、随挥三个阶段"""
    # 通过右腕 x 坐标的极值点，定位每次挥拍
    wrist_x = [f['right_wrist'][0] for f in frames_data]
    # 找极小值点（引拍最远处）和极大值点（随挥最高处）
    # 返回每次挥拍对应的帧索引范围
    ...
```

**Step 3：评分计算（第12～14天）**

```python
# backend/scorer.py
def score_swing(frames_data, swing_phases):
    """对每次挥拍打分，返回平均分和各项指标"""
    scores = []
    for phase in swing_phases:
        backswing_frame = frames_data[phase['backswing_idx']]
        contact_frame   = frames_data[phase['contact_idx']]
        followthrough_frame = frames_data[phase['followthrough_idx']]
        
        # 肘角变化
        elbow_at_backswing = calculate_angle(
            backswing_frame['right_shoulder'],
            backswing_frame['right_elbow'],
            backswing_frame['right_wrist']
        )
        elbow_at_contact = calculate_angle(
            contact_frame['right_shoulder'],
            contact_frame['right_elbow'],
            contact_frame['right_wrist']
        )
        extension = elbow_at_contact - elbow_at_backswing
        
        # 各项评分
        s = {
            'backswing':      score_backswing(backswing_frame),
            'elbow':          score_elbow_extension(extension),
            'knee':           score_knee_bend(contact_frame),
            'followthrough':  score_followthrough(followthrough_frame),
        }
        scores.append(s)
    
    # 多次挥拍取平均
    avg = {k: np.mean([s[k] for s in scores]) for k in scores[0]}
    
    # 稳定性：肘角标准差
    elbow_angles = [s['elbow_raw'] for s in scores]
    avg['consistency'] = score_consistency(np.std(elbow_angles))
    
    # 加权综合分
    avg['total'] = (
        avg['backswing']     * 0.25 +
        avg['elbow']         * 0.25 +
        avg['knee']          * 0.20 +
        avg['followthrough'] * 0.20 +
        avg['consistency']   * 0.10
    )
    
    return avg

def generate_feedback(scores):
    """根据各项分数生成文字建议，最多返回 3 条"""
    feedback = []
    if scores['backswing'] < 70:
        feedback.append("引拍幅度不足，击球前手腕应明显后引超过髋关节位置")
    if scores['elbow'] < 70:
        feedback.append("击球时手臂伸展不充分，挥拍过程中肘关节应进一步打开")
    if scores['knee'] < 70:
        feedback.append("重心偏高，击球时膝盖应弯曲下沉，增加稳定性和发力效果")
    if scores['followthrough'] < 70:
        feedback.append("随挥不完整，击球后手腕应继续向上挥过肩膀高度")
    if scores['consistency'] < 70:
        feedback.append("动作一致性不足，每次挥拍差异较大，建议放慢速度专项练习")
    return feedback[:3]  # 最多返回 3 条
```

---

### 阶段 3：前端界面（第15～21天）

**目标：** 用 React 做三个页面，完成完整的用户交互流程。

**初始化前端项目：**
```bash
npm create vite@latest frontend -- --template react
cd frontend
npm install
npm install axios recharts
```

**三个页面的核心功能：**

**Upload.jsx — 上传页**
- 拖拽上传区域（接受 .mp4 文件）
- 视频大小和时长的前端校验
- 拍摄建议说明
- 上传进度显示

**Progress.jsx — 进度页**
- 每 2 秒轮询一次 `/api/task/{task_id}`
- 进度条动画
- 当状态变为 `completed` 时跳转到报告页

**Report.jsx — 报告页**
- 综合评分大字显示 + 水平标签
- 五维雷达图（使用 recharts 库）
- 各项参数数值列表
- 文字建议卡片

---

### 阶段 4：联调测试（第22～25天）

**目标：** 前后端对接，用真实视频端到端测试。

**检查清单：**
- [ ] 前端能正确上传视频到后端
- [ ] 进度轮询能实时反映后端状态
- [ ] 分析结果能正确渲染到报告页
- [ ] 用 5 段不同视频测试，确认评分逻辑合理
- [ ] 测试边界情况：视频太短、无法识别人体、网络中断

**常见问题排查：**

| 问题 | 可能原因 | 解决方法 |
|------|---------|---------|
| 上传失败 | 文件大小超限 | 检查 FastAPI 的 max upload size 配置 |
| 关节点识别率低 | 视频质量差/角度不对 | 调整 MediaPipe 的 min_detection_confidence |
| 评分全是 0 | 帧数据为空 | 打印 frames_data 长度排查 |
| 前端跨域报错 | CORS 未配置 | 确认 FastAPI 的 CORSMiddleware |

---

### 阶段 5：部署上线（第26～30天）

**目标：** 让任何人都能通过网址访问这个 App。

**前端部署（Vercel，免费）：**
```bash
# 在 frontend 目录
npm run build
# 把 dist 文件夹推到 GitHub，在 vercel.com 导入项目即可
```

**后端部署（Railway，免费额度）：**
```bash
# 在 backend 目录
# 创建 Procfile
echo "web: uvicorn main:app --host 0.0.0.0 --port $PORT" > Procfile

# 推到 GitHub，在 railway.app 导入项目
```

**部署后验证：**
- [ ] 访问 Vercel 给的网址，页面正常加载
- [ ] 上传一段视频，走完完整流程
- [ ] 把链接发给一个朋友，让他独立完成一次分析

---

## 六、各阶段里程碑

| 阶段 | 时间 | 完成标志 |
|------|------|---------|
| 环境准备 | 第1天 | MediaPipe 输出关节点坐标 |
| 后端基础 | 第5天 | curl 上传视频，收到 task_id |
| AI 分析 | 第14天 | 一段视频跑出五项评分数值 |
| 前端界面 | 第21天 | 三个页面可以独立打开、操作 |
| 联调测试 | 第25天 | 在浏览器完整走通一次流程 |
| 部署上线 | 第30天 | 朋友通过网址成功完成一次分析 |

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
    "recharts": "^2.9.0"
  }
}
```

---

## 八、已知局限和未来方向

### 当前版本的局限

- 评分标准为规则打分，非数据训练，阈值需要根据实际测试调整
- 只支持右手球员（左手球员关节点镜像处理，v2 再做）
- 视频质量要求较高，室内低光环境识别率下降
- 不支持多人画面

### v2 可以加的功能

- 反手和发球的分析
- 左手球员支持
- 历史记录和进步曲线
- 球员之间的横向比较
- 移动端原生 App（React Native）

---

## 九、参考资料

- MediaPipe Pose 官方文档：https://developers.google.com/mediapipe/solutions/vision/pose_landmarker
- FastAPI 官方文档：https://fastapi.tiangolo.com
- Recharts 图表库：https://recharts.org
- OpenCV Python 教程：https://docs.opencv.org/4.x/d6/d00/tutorial_py_root.html

---

*本企划基于"先跑通、再优化"的原则设计，所有技术决策优先考虑实现难度和学习价值，而非生产环境的最优解。*