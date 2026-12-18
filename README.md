# 손 제스처 암호 기반 스마트 출입 관리 AIoT 디지털 트윈

라즈베리파이 5 카메라로 **방문자 얼굴을 검출**하고 **손 제스처 3개의 순서를 암호로 인식**하여 출입을 인증하는 AIoT 디바이스입니다.
판단 결과는 oneM2M 표준 IoT 서버 **Mobius**에 저장되어 **리소스 브라우저**로 확인할 수 있고, **Minecraft 가상 현관(디지털 트윈)**에 실시간으로 반영됩니다.
Minecraft 속 초인종을 치면 실제 부저가 울리는 **양방향 연동**도 지원합니다.

> 한신대학교 자율지능 IoT 시스템 기말 프로젝트 (202378157 박태현)

![시스템 구성도](docs/system_architecture.png)

## 구성

| 요소 | 실행 위치 | 파일 |
|---|---|---|
| AIoT 디바이스 (MediaPipe 인식 + 판단 + 부저) | 라즈베리파이 5 | `raspberrypi/doorbell_recognition.py` |
| nCube 설정 (AE·컨테이너·구독) | 라즈베리파이 5 | `raspberrypi/conf.js` |
| 카메라 없이 테스트하는 시뮬레이터 | 라즈베리파이 / PC | `raspberrypi/simulate_events.py` |
| Minecraft 디지털 트윈 연동 | PC (노트북) | `pc/minecraft_doorbell_twin.py` |
| IoT 서버 / 모니터링 | PC (노트북) | Mobius, oneM2M Resource Browser |

### AI 모델
- **MediaPipe Face Detector** (BlazeFace short-range): 방문자 얼굴 검출
- **MediaPipe Gesture Recognizer**: 손 제스처 분류 (Closed_Fist, Open_Palm, Pointing_Up, Thumb_Down, Thumb_Up, Victory, ILoveYou)

모델 파일은 처음 실행할 때 `raspberrypi/models/`에 자동으로 내려받습니다.

### 판단 로직

![상태 전이도](docs/state_diagram.png)

| 판단 | 조건 → 대응 |
|---|---|
| 방문자 도착 | 얼굴 2초 이상 연속 검출 → `visitor` 저장, 램프 켜짐 |
| 제스처 입력 | 점수 0.7 이상, 0.6초 이상 유지 → `gesture` 저장 |
| 인증 성공 | 10초 안에 암호 3개 순서 일치 → `auth(granted)`, 문 5초 열림 |
| 인증 실패 | 틀린 제스처 또는 10초 초과 → `auth(denied)` |
| 경고 | 3회 연속 실패 → `auth(alert)`, 화면 캡처, 붉은 경고 표식 |

기본 암호: **Victory ✌️ → Closed_Fist ✊ → Thumb_Up 👍** (`--sequence` 옵션으로 변경)

### Mobius 리소스 (`/Mobius/DOORBELL`)

| 컨테이너 | 데이터 | 생성 주체 |
|---|---|---|
| `visitor` | `{detected, score, time}` | 라즈베리파이 |
| `gesture` | `{name, score, step, match, time}` | 라즈베리파이 |
| `auth` | `{result, reason, fails, time}` | 라즈베리파이 |
| `bell` | `{from, time}` (구독 `sub-bell`) | Minecraft (PC) |

### Minecraft 가상 현관

![Minecraft 가상 현관](docs/minecraft_porch.png)

① 상태 패널(회색 대기 / 노랑 방문자 / 초록 성공 / 주황 실패 / 빨강 경고) ② 램프 ③ 문 ④ 암호 진행 표시 ⑤ 초인종(금 블록, 검으로 우클릭)

## 실행 방법

### 1. PC (노트북)
```powershell
# ① Mobius 서버 (MySQL, Mosquitto 실행 중이어야 함)
cd <Mobius 폴더>
node mobius.js

# ② Minecraft 서버 (Spigot + RaspberryJuice 플러그인)
cd <서버 폴더>
java -jar spigot-<버전>.jar nogui

# ③ Minecraft 게임에서 localhost로 접속한 뒤, 디지털 트윈 연동 실행
cd pc
pip install -r requirements.txt
python minecraft_doorbell_twin.py
```
라즈베리파이가 접속할 수 있도록 PC 방화벽에서 **7579(Mobius)**, **1883(MQTT)** 포트를 열어야 합니다.

### 2. 라즈베리파이 5
```bash
# ① conf.js의 cse.host를 PC의 Wi-Fi IPv4 주소로 수정한 뒤 nCube 폴더에 복사하고 실행
cd <nCube-Thyme-Nodejs 폴더>
node thyme.js

# ② 새 터미널에서 인식 코드 실행
cd raspberrypi
python3 -m venv --system-site-packages venv
source venv/bin/activate
pip install -r requirements.txt
python doorbell_recognition.py            # nCube로 전송
python doorbell_recognition.py --no-tas   # nCube 없이 인식만 테스트
```

| 옵션 | 설명 |
|---|---|
| `--no-tas` | nCube로 보내지 않고 인식만 확인 |
| `--camera N` | 카메라 번호 (기본 0) |
| `--flip` | 좌우 반전 |
| `--sequence A,B,C` | 제스처 암호 변경 |
| `--buzzer-pin N` | 부저 GPIO 번호 (기본 17) |

### 3. 카메라 없이 테스트
```bash
python simulate_events.py                                  # nCube를 거쳐 전송 (라즈베리파이)
python simulate_events.py --direct --mobius <PC IP>        # Mobius로 직접 전송
python simulate_events.py --scenario success               # all / success / fail / alert
```

## 데이터 흐름
1. 인식 코드 → nCube TAS 소켓(`127.0.0.1:3105`)에 `{"ctname": 컨테이너, "con": 데이터}<EOF>` 전송
2. nCube → Mobius에 HTTP로 contentInstance 생성
3. PC 연동 코드 → 0.5초마다 각 컨테이너 최신값(`/la`) 조회 → Minecraft 블록 변경
4. (역방향) Minecraft 초인종 → Mobius `bell` 생성 → MQTT 구독 알림 → nCube → 인식 코드 → 부저

nCube는 해당 컨테이너 이름으로 한 번이라도 데이터를 보낸 소켓에만 알림을 전달하므로, 인식 코드는 시작할 때 `bell`로 `hello`를 보내 알림 수신을 등록합니다.

## 개발 환경
- Raspberry Pi 5, USB 웹캠, 부저(GPIO 17)
- Python 3.13, MediaPipe 1.2.3, OpenCV, gpiozero, nCube-Thyme-Nodejs 2.3.3
- Windows 노트북: Mobius(Node.js 22), MySQL 8.0, Mosquitto
- Spigot 26.3 + RaspberryJuice 1.12.1, Python 3.11, mcpi 1.2.1

## 참고
- [MediaPipe Gesture Recognizer](https://developers.google.com/edge/mediapipe/solutions/vision/gesture_recognizer)
- [MediaPipe Face Detector](https://developers.google.com/edge/mediapipe/solutions/vision/face_detector)
- [IoTKETI/Mobius](https://github.com/IoTKETI/Mobius), [IoTKETI/nCube-Thyme-Nodejs](https://github.com/IoTKETI/nCube-Thyme-Nodejs)
- [zhuowei/RaspberryJuice](https://github.com/zhuowei/RaspberryJuice), [martinohanlon/mcpi](https://github.com/martinohanlon/mcpi)

코딩 보조 AI로 Anthropic Claude를 활용하여 작성하였으며, 모든 코드는 라즈베리파이와 노트북에서 직접 실행하여 동작을 확인했습니다.
