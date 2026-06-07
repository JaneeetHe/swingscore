import cv2
import numpy as np
import mediapipe as mp
from mediapipe.tasks import python
from mediapipe.tasks.python import vision

model_path = 'pose_landmarker.task'

base_options = python.BaseOptions(model_asset_path=model_path)
options = vision.PoseLandmarkerOptions(
    base_options=base_options,
    output_segmentation_masks=False
)
detector = vision.PoseLandmarker.create_from_options(options)

# 骨骼连线定义
CONNECTIONS = [
    (11,12),(11,13),(13,15),(12,14),(14,16),  # 上肢
    (11,23),(12,24),(23,24),                   # 躯干
    (23,25),(25,27),(24,26),(26,28),           # 下肢
    (0,1),(1,2),(2,3),(3,7),(0,4),(4,5),(5,6),(6,8),  # 脸
    (9,10),                                    # 嘴
]

cap = cv2.VideoCapture('test.mp4')
fps = cap.get(cv2.CAP_PROP_FPS)
w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

out = cv2.VideoWriter('output.mp4', cv2.VideoWriter_fourcc(*'mp4v'), fps, (w, h))

print("正在生成带关节点的视频...")
frame_count = 0

while cap.isOpened():
    ret, frame = cap.read()
    if not ret:
        break
    frame_count += 1

    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
    result = detector.detect(mp_image)

    if result.pose_landmarks:
        lm = result.pose_landmarks[0]

        # 画连线
        for a, b in CONNECTIONS:
            x1, y1 = int(lm[a].x * w), int(lm[a].y * h)
            x2, y2 = int(lm[b].x * w), int(lm[b].y * h)
            cv2.line(frame, (x1, y1), (x2, y2), (0, 255, 0), 2)

        # 画关节点
        for i, landmark in enumerate(lm):
            x, y = int(landmark.x * w), int(landmark.y * h)
            cv2.circle(frame, (x, y), 5, (0, 0, 255), -1)

    out.write(frame)
    if frame_count % 30 == 0:
        print(f"  已处理 {frame_count} 帧...")

cap.release()
out.release()
print(f"\n✓ 完成，输出文件：output.mp4（共 {frame_count} 帧）")