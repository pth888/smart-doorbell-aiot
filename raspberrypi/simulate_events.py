"""
카메라 없이 테스트하는 시뮬레이터

doorbell_recognition.py가 카메라로 인식했을 때 보내는 데이터(visitor / gesture / auth)를
똑같은 형식으로 보내서, nCube → Mobius → 리소스 브라우저 → Minecraft 흐름을 확인한다.
Minecraft 초인종(bell) 알림이 오면 화면에 표시하고, 라즈베리파이라면 부저도 울린다.

사용법
  # 1) nCube를 거쳐 보내기 (라즈베리파이에서, node thyme.js 실행 후) ← 실제와 같은 경로
  python simulate_events.py

  # 2) nCube 없이 Mobius에 바로 보내기 (PC에서도 가능)
  python simulate_events.py --direct --mobius 192.168.190.1

  # 시나리오 고르기: all(기본) / success / fail / alert
  python simulate_events.py --scenario success
"""

import argparse
import json
import socket
import threading
import time
import urllib.request
from datetime import datetime

SEQ = ["Victory", "Closed_Fist", "Thumb_Up"]


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class ViaNcube:
    """doorbell_recognition.py와 같은 방식: TAS 소켓(127.0.0.1:3105)"""

    def __init__(self, host, port, buzzer_pin):
        self.sock = socket.create_connection((host, port), timeout=5)
        self.sock.settimeout(None)
        self.buzzer = None
        try:
            from gpiozero import Buzzer
            self.buzzer = Buzzer(buzzer_pin)
        except Exception:
            pass
        threading.Thread(target=self._recv, daemon=True).start()
        self._raw("bell", "hello")          # bell 알림 수신 등록
        print(f"[nCube] 연결됨 {host}:{port}  (bell 알림 대기 중)")

    def _raw(self, ctname, con):
        self.sock.sendall((json.dumps({"ctname": ctname, "con": con}, ensure_ascii=False) + "<EOF>").encode())

    def send(self, ctname, con):
        self._raw(ctname, con)
        print(f"  → {ctname}: {json.dumps(con, ensure_ascii=False)}")

    def _recv(self):
        buf = ""
        while True:
            data = self.sock.recv(4096)
            if not data:
                print("[nCube] 연결 끊김")
                return
            buf += data.decode("utf-8", errors="ignore")
            while "<EOF>" in buf:
                part, buf = buf.split("<EOF>", 1)
                try:
                    msg = json.loads(part)
                except json.JSONDecodeError:
                    continue
                con = msg.get("con")
                if msg.get("ctname") == "bell" and con != "hello" and not str(con).isdigit():
                    print(f"\n🔔 [bell] Minecraft 초인종 알림 수신: {con}")
                    if self.buzzer:
                        self.buzzer.beep(on_time=0.2, off_time=0.1, n=2)
                elif str(con).isdigit() and str(con) != "2001":
                    print(f"  ! nCube 응답 코드 {con} ({msg.get('ctname')})")


class ViaMobius:
    """nCube 없이 Mobius REST API로 직접 생성"""

    def __init__(self, host, port, ae):
        self.base = f"http://{host}:{port}/Mobius/{ae}"
        self.n = 0
        print(f"[Mobius] 직접 전송 {self.base}  (이 모드에서는 bell 알림을 받지 않음)")

    def send(self, ctname, con):
        self.n += 1
        req = urllib.request.Request(
            f"{self.base}/{ctname}", method="POST",
            data=json.dumps({"m2m:cin": {"con": con}}).encode(),
            headers={"Accept": "application/json", "X-M2M-RI": f"sim{self.n}",
                     "X-M2M-Origin": "SDOORBELL_SIM", "Content-Type": "application/json;ty=4"})
        with urllib.request.urlopen(req, timeout=5) as r:
            print(f"  → {ctname}: {json.dumps(con, ensure_ascii=False)}  [{r.status}]")


def visitor(tx, detected=True):
    tx.send("visitor", {"detected": detected, "score": 0.93, "time": now_str()} if detected
            else {"detected": False, "time": now_str()})


def gesture(tx, name, step, match):
    tx.send("gesture", {"name": name, "score": 0.88, "step": step, "match": match, "time": now_str()})


def auth(tx, result, fails=0, reason=None):
    con = {"result": result, "fails": fails, "time": now_str()}
    if reason:
        con["reason"] = reason
    tx.send("auth", con)


def success(tx, gap):
    print("\n[시나리오] 방문자 도착 → 암호 3개 성공 → 문 열림")
    visitor(tx); time.sleep(gap)
    for i, g in enumerate(SEQ, 1):
        gesture(tx, g, i, True); time.sleep(gap)
    auth(tx, "granted"); time.sleep(6)          # 문 열림 5초 확인
    visitor(tx, False); time.sleep(gap)


def fail_once(tx, gap):
    print("\n[시나리오] 방문자 도착 → 틀린 제스처 1회 → 실패")
    visitor(tx); time.sleep(gap)
    gesture(tx, "Victory", 1, True); time.sleep(gap)
    gesture(tx, "Open_Palm", 2, False); auth(tx, "denied", 1, "wrong"); time.sleep(gap + 1)
    visitor(tx, False); time.sleep(gap)


def alert(tx, gap):
    print("\n[시나리오] 방문자 도착 → 3회 연속 실패 → 경고")
    visitor(tx); time.sleep(gap)
    for n in (1, 2):
        gesture(tx, "Open_Palm", 1, False); auth(tx, "denied", n, "wrong"); time.sleep(gap + 1)
    gesture(tx, "Thumb_Down", 1, False); auth(tx, "alert", 3, "wrong"); time.sleep(gap + 3)
    visitor(tx, False); time.sleep(gap)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--direct", action="store_true", help="nCube 없이 Mobius로 직접 전송")
    ap.add_argument("--mobius", default="10.60.9.69")
    ap.add_argument("--mobius-port", type=int, default=7579)
    ap.add_argument("--ae", default="DOORBELL")
    ap.add_argument("--tas-host", default="127.0.0.1")
    ap.add_argument("--tas-port", type=int, default=3105)
    ap.add_argument("--scenario", choices=["all", "success", "fail", "alert"], default="all")
    ap.add_argument("--gap", type=float, default=2.0, help="단계 사이 간격(초)")
    ap.add_argument("--buzzer-pin", type=int, default=17)
    args = ap.parse_args()

    tx = (ViaMobius(args.mobius, args.mobius_port, args.ae) if args.direct
          else ViaNcube(args.tas_host, args.tas_port, args.buzzer_pin))

    runs = {"success": [success], "fail": [fail_once], "alert": [alert],
            "all": [success, fail_once, alert]}[args.scenario]
    for fn in runs:
        fn(tx, args.gap)

    print("\n시나리오 끝. Minecraft에서 금 블록(초인종)을 검으로 우클릭해 부저 테스트를 할 수 있습니다.")
    if not args.direct:
        print("(Ctrl+C로 종료)")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
