"""
손 제스처 암호 기반 스마트 출입 관리 AIoT 디바이스 (라즈베리파이 5)

기존 facial_recognition.py(Haar cascade + Keras 표정 분류)를 MediaPipe 기반으로 교체한 버전.

  카메라 → [AI 추론] MediaPipe Face Detector (방문자 얼굴 검출)
                     MediaPipe Gesture Recognizer (손 제스처 분류)
         → [판단]   얼굴 2초 유지 → 방문자 도착
                     10초 안에 제스처 3개를 순서대로 → 인증 성공
                     3회 연속 실패 → 경고 + 화면 캡처
         → [IoT]    nCube(Thyme) TAS 소켓(127.0.0.1:3105) → Mobius 컨테이너
                     visitor / gesture / auth  (업로드)
                     bell                      (Minecraft 초인종 → 부저, 다운로드)

실행 예)
    python doorbell_recognition.py                 # nCube 연결해서 실행
    python doorbell_recognition.py --no-tas        # nCube 없이 인식만 테스트
    python doorbell_recognition.py --sequence Victory,Closed_Fist,Thumb_Up
"""

import argparse
import json
import os
import socket
import sys
import threading
import time
import urllib.request
from datetime import datetime

import cv2
import mediapipe as mp
from mediapipe.tasks.python import BaseOptions, vision

# ───────────────────────── 설정 ─────────────────────────
HOST = "127.0.0.1"      # nCube Thyme가 도는 곳 (기존 코드와 동일)
PORT = 3105             # conf.js 의 TAS 포트 (기존 코드와 동일)

MODEL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")
MODELS = {
    "gesture": ("gesture_recognizer.task",
                "https://storage.googleapis.com/mediapipe-models/gesture_recognizer/"
                "gesture_recognizer/float16/latest/gesture_recognizer.task"),
    "face": ("blaze_face_short_range.tflite",
             "https://storage.googleapis.com/mediapipe-models/face_detector/"
             "blaze_face_short_range/float16/latest/blaze_face_short_range.tflite"),
}

FACE_HOLD_SEC = 2.0         # 얼굴이 이만큼 유지되면 방문자 도착
FACE_LOST_SEC = 3.0         # 얼굴이 이만큼 안 보이면 방문 종료
AUTH_WINDOW_SEC = 10.0      # 제스처 암호 입력 제한 시간
GESTURE_MIN_SCORE = 0.7     # 제스처 점수 기준
GESTURE_HOLD_SEC = 0.6      # 같은 제스처를 이만큼 유지해야 "입력"으로 인정 (흔들림 방지)
MAX_FAILS = 3               # 연속 실패 허용 횟수
COOLDOWN_SEC = 5.0          # 인증 성공/경고 후 다시 판단하기까지 대기
SNAPSHOT_DIR = "snapshots"

# Gesture Recognizer 기본 제스처: None, Closed_Fist, Open_Palm, Pointing_Up,
#                                 Thumb_Down, Thumb_Up, Victory, ILoveYou
DEFAULT_SEQUENCE = ["Victory", "Closed_Fist", "Thumb_Up"]


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ───────────────────────── nCube(TAS) 통신 ─────────────────────────
class TasClient:
    """기존 send_cin() 방식 그대로: {'ctname': 컨테이너, 'con': 값} + '<EOF>'"""

    def __init__(self, host, port, enabled=True, on_message=None):
        self.enabled = enabled
        self.on_message = on_message
        self.sock = None
        if not enabled:
            print("[TAS] --no-tas: nCube로 전송하지 않고 화면에만 출력합니다.")
            return
        for i in range(10):
            try:
                self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.sock.connect((host, port))
                print(f"[TAS] nCube 연결 성공 {host}:{port}")
                break
            except OSError:
                print(f"[TAS] nCube 연결 대기 중... ({i + 1}/10)")
                time.sleep(2)
        else:
            sys.exit("[TAS] nCube(Thyme)에 연결할 수 없습니다. 먼저 'node thyme.js'를 실행하세요.")
        threading.Thread(target=self._recv_loop, daemon=True).start()
        # nCube(Thyme)는 TAS가 해당 컨테이너 이름으로 한 번이라도 보낸 소켓에만 구독 알림을 전달한다.
        # 그래서 시작할 때 bell 컨테이너로 'hello'를 보내 이 소켓을 bell 알림 수신용으로 등록한다.
        self._raw_send("bell", "hello")

    def _raw_send(self, ctname, con):
        msg = json.dumps({"ctname": ctname, "con": con}, ensure_ascii=False) + "<EOF>"
        if self.enabled:
            self.sock.sendall(msg.encode("utf-8"))
        return msg

    def send_cin(self, ctname, con):
        print(f"send {self._raw_send(ctname, con)} to {ctname}")

    def _recv_loop(self):
        """Mobius 구독 알림(예: bell)을 nCube가 TAS 소켓으로 내려줄 때 처리"""
        buf = ""
        while True:
            try:
                data = self.sock.recv(4096)
            except OSError:
                break
            if not data:
                break
            buf += data.decode("utf-8", errors="ignore")
            while "<EOF>" in buf:
                part, buf = buf.split("<EOF>", 1)
                try:
                    msg = json.loads(part)
                except json.JSONDecodeError:
                    continue
                ctname, con = msg.get("ctname"), msg.get("con")
                # nCube는 업로드할 때마다 응답 코드(예: 2001)를, hello에는 hello를 되돌려 보낸다 → 무시
                if con == "hello" or isinstance(con, int) or (isinstance(con, str) and con.isdigit()):
                    continue
                if self.on_message:
                    self.on_message(ctname, con)


# ───────────────────────── 판단 로직 (규칙 기반) ─────────────────────────
class DoorbellLogic:
    """AI 추론 결과(얼굴 점수, 제스처)를 받아 상태를 판단하고, 보낼 데이터를 돌려준다."""

    IDLE, VISITOR, COOLDOWN = "IDLE", "VISITOR", "COOLDOWN"

    def __init__(self, sequence):
        self.sequence = sequence
        self.state = self.IDLE
        self.face_since = None       # 얼굴이 처음 보인 시각
        self.face_last = None        # 얼굴이 마지막으로 보인 시각
        self.auth_start = None
        self.step = 0                # 암호 몇 번째까지 맞혔는지
        self.fails = 0
        self.cooldown_until = 0
        self.cand = None             # 유지 중인 제스처 후보
        self.cand_since = None
        self.last_input = None       # 마지막으로 입력 처리한 제스처 (같은 제스처 중복 입력 방지)
        self.status = "대기"

    def update(self, t, face_score, gesture):
        """t: 현재 시각, face_score: 얼굴 검출 점수(없으면 None), gesture: (이름, 점수) 또는 None
        반환: [(컨테이너, 내용), ...], 스냅샷 저장 여부"""
        out, snapshot = [], False

        if self.state == self.COOLDOWN:
            if t >= self.cooldown_until:
                self.state, self.status = self.IDLE, "대기"
                self.face_since = None
            return out, snapshot

        # 1) 얼굴 유지 시간 판단
        if face_score is not None:
            self.face_last = t
            if self.face_since is None:
                self.face_since = t
        elif self.face_last is not None and t - self.face_last > FACE_LOST_SEC:
            if self.state == self.VISITOR:
                out.append(("visitor", {"detected": False, "time": now_str()}))
                self.status = "방문 종료"
            self.state = self.IDLE
            self.face_since = self.face_last = None
            self.step, self.last_input = 0, None

        if self.state == self.IDLE:
            if self.face_since is not None and t - self.face_since >= FACE_HOLD_SEC:
                self.state = self.VISITOR
                self.auth_start, self.step, self.last_input = t, 0, None
                self.status = "방문자 도착 - 제스처 암호 입력"
                out.append(("visitor", {"detected": True,
                                        "score": round(face_score or 0, 2),
                                        "time": now_str()}))
            return out, snapshot

        # 2) VISITOR: 제한 시간 확인
        if t - self.auth_start > AUTH_WINDOW_SEC:
            o, snapshot = self._fail("timeout", t)
            return out + o, snapshot

        # 3) 제스처가 일정 시간 유지되면 '입력'으로 인정
        name = gesture[0] if gesture and gesture[1] >= GESTURE_MIN_SCORE and gesture[0] != "None" else None
        if name != self.cand:
            self.cand, self.cand_since = name, t
            if name is None:            # 손을 내리면 같은 제스처도 다시 입력 가능
                self.last_input = None
            return out, snapshot
        if name is None or t - self.cand_since < GESTURE_HOLD_SEC or name == self.last_input:
            return out, snapshot

        self.last_input = name
        match = name == self.sequence[self.step]
        out.append(("gesture", {"name": name, "score": round(gesture[1], 2),
                                "step": self.step + 1, "match": match, "time": now_str()}))

        if match:
            self.step += 1
            self.status = f"암호 {self.step}/{len(self.sequence)} 일치"
            if self.step == len(self.sequence):
                self.fails = 0
                out.append(("auth", {"result": "granted", "fails": 0, "time": now_str()}))
                self.status = "인증 성공 - 문 열림"
                self._cooldown(t)
        else:
            o, snapshot = self._fail("wrong", t)
            out += o
        return out, snapshot

    def _fail(self, reason, t):
        self.fails += 1
        out, snapshot = [], False
        if self.fails >= MAX_FAILS:
            out.append(("auth", {"result": "alert", "reason": reason,
                                 "fails": self.fails, "time": now_str()}))
            self.status = "경고 - 3회 실패"
            self.fails = 0
            snapshot = True
            self._cooldown(t)
        else:
            out.append(("auth", {"result": "denied", "reason": reason,
                                 "fails": self.fails, "time": now_str()}))
            self.status = f"인증 실패 {self.fails}/{MAX_FAILS} - 처음부터 다시"
            # 틀린 제스처를 계속 들고 있어도 한 번만 실패로 센다 (손을 바꿔야 다음 입력)
            self.auth_start, self.step = t, 0
            self.last_input = self.cand if reason == "wrong" else None
        return out, snapshot

    def _cooldown(self, t):
        self.state = self.COOLDOWN
        self.cooldown_until = t + COOLDOWN_SEC
        self.step, self.last_input = 0, None


# ───────────────────────── AI 추론 (MediaPipe) ─────────────────────────
def ensure_model(key):
    fname, url = MODELS[key]
    path = os.path.join(MODEL_DIR, fname)
    if not os.path.exists(path):
        os.makedirs(MODEL_DIR, exist_ok=True)
        print(f"[모델] {fname} 다운로드 중...")
        urllib.request.urlretrieve(url, path)
    return path


def create_models():
    VIDEO = vision.RunningMode.VIDEO
    face = vision.FaceDetector.create_from_options(vision.FaceDetectorOptions(
        base_options=BaseOptions(model_asset_path=ensure_model("face")),
        running_mode=VIDEO, min_detection_confidence=0.6))
    gesture = vision.GestureRecognizer.create_from_options(vision.GestureRecognizerOptions(
        base_options=BaseOptions(model_asset_path=ensure_model("gesture")),
        running_mode=VIDEO, num_hands=1))
    return face, gesture


def infer(face_model, gesture_model, frame_bgr, ts_ms):
    rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
    image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)

    face_res = face_model.detect_for_video(image, ts_ms)
    best_face = None   # (점수, bbox) 가장 큰 얼굴 1명만 사용
    for det in face_res.detections:
        b = det.bounding_box
        if best_face is None or b.width * b.height > best_face[1].width * best_face[1].height:
            best_face = (det.categories[0].score, b)

    g_res = gesture_model.recognize_for_video(image, ts_ms)
    gesture, landmarks = None, None
    if g_res.gestures:
        top = g_res.gestures[0][0]
        gesture = (top.category_name, top.score)
        landmarks = g_res.hand_landmarks[0]
    return best_face, gesture, landmarks


# ───────────────────────── 화면 표시 ─────────────────────────
def draw(frame, face, gesture, landmarks, logic):
    h, w, _ = frame.shape
    if face:
        b = face[1]
        cv2.rectangle(frame, (b.origin_x, b.origin_y),
                      (b.origin_x + b.width, b.origin_y + b.height), (255, 0, 0), 2)
        cv2.putText(frame, f"face {face[0]:.2f}", (b.origin_x, b.origin_y - 8),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 0, 0), 2)
    if landmarks:
        for lm in landmarks:
            cv2.circle(frame, (int(lm.x * w), int(lm.y * h)), 3, (0, 255, 0), -1)
    g_text = f"{gesture[0]} {gesture[1]:.2f}" if gesture else "-"
    seq = " > ".join(f"[{s}]" if i < logic.step else s for i, s in enumerate(logic.sequence))
    lines = [f"STATE: {logic.state}", f"GESTURE: {g_text}", f"CODE: {seq}",
             f"FAILS: {logic.fails}/{MAX_FAILS}"]
    for i, ln in enumerate(lines):
        cv2.putText(frame, ln, (10, 25 + i * 25), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                    (255, 255, 255), 2, cv2.LINE_AA)
    return frame


# ───────────────────────── 부저 (Minecraft 초인종 → 실제) ─────────────────────────
def make_buzzer(pin):
    try:
        from gpiozero import Buzzer
        return Buzzer(pin)
    except Exception as e:
        print(f"[부저] GPIO 사용 불가({e}) - 소리 대신 화면 출력으로 대체")
        return None


# ───────────────────────── 메인 ─────────────────────────
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("-fl", "--flip", action="store_true", help="좌우 반전")
    parser.add_argument("--no-tas", action="store_true", help="nCube 없이 테스트")
    parser.add_argument("--camera", type=int, default=0, help="카메라 번호")
    parser.add_argument("--sequence", default=",".join(DEFAULT_SEQUENCE),
                        help="제스처 암호 (쉼표 구분)")
    parser.add_argument("--buzzer-pin", type=int, default=17)
    args = parser.parse_args()

    buzzer = make_buzzer(args.buzzer_pin)

    def on_message(ctname, con):
        if ctname == "bell":
            print(f"[bell] Minecraft 초인종 이벤트 수신: {con}")
            if buzzer:
                buzzer.beep(on_time=0.2, off_time=0.1, n=2)

    tas = TasClient(HOST, PORT, enabled=not args.no_tas, on_message=on_message)
    logic = DoorbellLogic(args.sequence.split(","))
    face_model, gesture_model = create_models()

    cap = cv2.VideoCapture(args.camera)
    t0 = time.time()
    last_ts = -1
    print(f"[시작] 제스처 암호: {' → '.join(logic.sequence)}   (q: 종료)")

    while True:
        ret, frame = cap.read()
        if not ret:
            break
        if args.flip:
            frame = cv2.flip(frame, 1)

        t = time.time()
        ts_ms = int((t - t0) * 1000)
        if ts_ms <= last_ts:            # VIDEO 모드는 타임스탬프가 증가해야 함
            ts_ms = last_ts + 1
        last_ts = ts_ms

        face, gesture, landmarks = infer(face_model, gesture_model, frame, ts_ms)
        events, snapshot = logic.update(t, face[0] if face else None, gesture)

        for ctname, con in events:
            tas.send_cin(ctname, con)
        if snapshot:
            os.makedirs(SNAPSHOT_DIR, exist_ok=True)
            path = os.path.join(SNAPSHOT_DIR, datetime.now().strftime("alert_%Y%m%d_%H%M%S.jpg"))
            cv2.imwrite(path, frame)
            print(f"[경고] 화면 저장: {path}")

        cv2.imshow("AIoT Doorbell", draw(frame, face, gesture, landmarks, logic))
        if cv2.waitKey(1) & 0xFF == ord("q"):
            break

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
