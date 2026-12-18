"""
Minecraft 디지털 트윈 - 스마트 출입 관리 가상 현관 (PC에서 실행)

  Mobius /Mobius/DOORBELL/visitor, gesture, auth  ──(HTTP 조회)──▶  Minecraft 가상 현관
  Minecraft 초인종 블록 타격                       ──(HTTP 생성)──▶  Mobius /Mobius/DOORBELL/bell
                                                                     └▶ nCube ▶ 라즈베리파이 부저

가상 현관 구성 (시작할 때 플레이어 앞에 자동으로 지음)
  - 철문(2칸)      : 인증 성공 시 5초간 열림
  - 현관 램프      : 방문자가 있으면 켜짐
  - 상태 패널(2x2) : 회색=대기, 노랑=방문자, 초록=인증 성공, 주황=인증 실패, 빨강=경고
  - 암호 진행 표시 : 제스처 3개를 맞힐 때마다 한 칸씩 연두색
  - 경고 표식      : 3회 실패 시 벽 위에 붉은 양털 줄
  - 초인종(금 블록): 검을 들고 우클릭하면 Mobius bell에 기록 → 실제 부저

실행 순서: Minecraft 서버(RaspberryJuice) 접속 → Mobius 실행 → 이 스크립트 실행
    python minecraft_doorbell_twin.py --mobius 192.168.0.10
"""

import argparse
import json
import time
import urllib.request
from datetime import datetime

from mcpi.minecraft import Minecraft

# ───────── 블록 ID (Minecraft Pi / RaspberryJuice 호환) ─────────
AIR = 0
STONE = 1
STONE_BRICK = 98
IRON_BLOCK = 42        # 닫힌 문
GOLD_BLOCK = 41        # 초인종
GLOWSTONE = 89         # 켜진 램프
WOOL = 35
# 양털 색 data 값
GRAY, LIME, YELLOW, ORANGE, RED, GREEN, BLACK = 7, 5, 4, 1, 14, 13, 15

STATE_COLOR = {"idle": GRAY, "visitor": YELLOW, "granted": GREEN, "denied": ORANGE, "alert": RED}
DOOR_OPEN_SEC = 5
DENIED_SHOW_SEC = 2
POLL_SEC = 0.5


# ───────── Mobius (oneM2M REST) ─────────
class Mobius:
    def __init__(self, host, port, cse, ae, origin="SDOORBELL_MC"):
        self.base = f"http://{host}:{port}/{cse}/{ae}"
        self.origin = origin
        self.rqi = 0

    def _headers(self, extra=None):
        self.rqi += 1
        h = {"Accept": "application/json", "X-M2M-RI": f"req{self.rqi}",
             "X-M2M-Origin": self.origin}
        if extra:
            h.update(extra)
        return h

    def latest(self, cnt):
        """컨테이너의 최신 데이터(la). 없으면 None"""
        req = urllib.request.Request(f"{self.base}/{cnt}/la", headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=3) as r:
                cin = json.loads(r.read().decode("utf-8"))["m2m:cin"]
        except Exception:
            return None
        con = cin.get("con")
        if isinstance(con, str):
            try:
                con = json.loads(con)
            except json.JSONDecodeError:
                pass
        return cin.get("ri"), con

    def create(self, cnt, con):
        body = json.dumps({"m2m:cin": {"con": con}}).encode("utf-8")
        req = urllib.request.Request(f"{self.base}/{cnt}", data=body, method="POST",
                                     headers=self._headers({"Content-Type": "application/json;ty=4"}))
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status


# ───────── 가상 현관 ─────────
class VirtualPorch:
    WIDTH = 11   # 벽 가로 (x: 0~10)

    def __init__(self, mc, ox, oy, oz):
        self.mc = mc
        self.o = (ox, oy, oz)
        o = self.o
        self.door = [(o[0] + 5, o[1], o[2] + 4), (o[0] + 5, o[1] + 1, o[2] + 4)]
        self.lamp = (o[0] + 5, o[1] + 3, o[2] + 4)
        self.panel = [(o[0] + x, o[1] + y, o[2] + 4) for x in (1, 2) for y in (2, 3)]
        self.progress = [(o[0] + x, o[1] + 3, o[2] + 4) for x in (7, 8, 9)]
        self.bell = (o[0] + 7, o[1] + 1, o[2] + 4)
        self.alert_row = [(o[0] + x, o[1] + 5, o[2] + 4) for x in range(self.WIDTH)]

    def build(self):
        mc, (x, y, z) = self.mc, self.o
        mc.setBlocks(x - 1, y, z - 6, x + self.WIDTH, y + 6, z + 5, AIR)       # 공간 비우기
        mc.setBlocks(x - 1, y - 1, z - 6, x + self.WIDTH, y - 1, z + 5, STONE)  # 바닥
        mc.setBlocks(x, y, z + 4, x + self.WIDTH - 1, y + 4, z + 4, STONE_BRICK)  # 현관 벽
        self.set_door(False)
        self.set_lamp(False)
        self.set_panel("idle")
        self.set_progress(0)
        self.set_alert(False)
        mc.setBlock(*self.bell, GOLD_BLOCK)
        mc.player.setTilePos(x + 5, y, z - 3)                                 # 현관 앞에 플레이어 배치

    def set_door(self, opened):
        for p in self.door:
            self.mc.setBlock(*p, AIR if opened else IRON_BLOCK)

    def set_lamp(self, on):
        if on:
            self.mc.setBlock(*self.lamp, GLOWSTONE)
        else:
            self.mc.setBlock(*self.lamp, WOOL, BLACK)

    def set_panel(self, state):
        for p in self.panel:
            self.mc.setBlock(*p, WOOL, STATE_COLOR[state])

    def set_progress(self, n):
        for i, p in enumerate(self.progress):
            self.mc.setBlock(*p, WOOL, LIME if i < n else GRAY)

    def set_alert(self, on):
        for p in self.alert_row:
            self.mc.setBlock(*p, *((WOOL, RED) if on else (AIR,)))


# ───────── 상태 반영 ─────────
class Twin:
    def __init__(self, mc, mobius, porch):
        self.mc, self.mobius, self.porch = mc, mobius, porch
        self.last_ri = {}
        self.door_close_at = None
        self.panel_reset_at = None
        self.visitor = False

    def chat(self, msg):
        self.mc.postToChat(f"[DOORBELL] {msg}")
        print(f"{datetime.now():%H:%M:%S} {msg}")

    def skip_old(self):
        """시작 전에 쌓여 있던 데이터는 다시 실행하지 않는다"""
        for cnt in ("visitor", "gesture", "auth"):
            r = self.mobius.latest(cnt)
            self.last_ri[cnt] = r[0] if r else None

    def poll(self):
        for cnt in ("visitor", "gesture", "auth"):
            r = self.mobius.latest(cnt)
            if not r or r[0] == self.last_ri.get(cnt):
                continue
            self.last_ri[cnt] = r[0]
            con = r[1] if isinstance(r[1], dict) else {}
            getattr(self, f"on_{cnt}")(con)

    def on_visitor(self, con):
        p = self.porch
        if con.get("detected"):
            self.visitor = True
            p.set_lamp(True); p.set_panel("visitor"); p.set_progress(0); p.set_alert(False)
            self.chat("Visitor arrived - waiting for gesture code")
        else:
            self.visitor = False
            p.set_lamp(False); p.set_panel("idle"); p.set_progress(0)
            self.chat("Visitor left")

    def on_gesture(self, con):
        name, step = con.get("name", "?"), int(con.get("step", 1))
        if con.get("match"):
            self.porch.set_progress(step)
            self.chat(f"Gesture {step}/3: {name} OK")
        else:
            self.chat(f"Gesture {step}/3: {name} WRONG")

    def on_auth(self, con):
        p, result = self.porch, con.get("result")
        if result == "granted":
            p.set_panel("granted"); p.set_progress(3); p.set_door(True); p.set_alert(False)
            self.door_close_at = time.time() + DOOR_OPEN_SEC
            self.chat("Access granted - door open")
        elif result == "denied":
            p.set_panel("denied"); p.set_progress(0)
            self.panel_reset_at = time.time() + DENIED_SHOW_SEC
            self.chat(f"Access denied ({con.get('fails', '?')}/3, {con.get('reason', '')})")
        elif result == "alert":
            p.set_panel("alert"); p.set_progress(0); p.set_alert(True)
            self.chat("WARNING: 3 failed attempts - photo saved")

    def timers(self):
        now = time.time()
        if self.door_close_at and now >= self.door_close_at:
            self.porch.set_door(False)
            self.porch.set_panel("visitor" if self.visitor else "idle")
            self.door_close_at = None
            self.chat("Door closed")
        if self.panel_reset_at and now >= self.panel_reset_at:
            self.porch.set_panel("visitor" if self.visitor else "idle")
            self.panel_reset_at = None

    def bell_hits(self):
        for hit in self.mc.events.pollBlockHits():
            if (hit.pos.x, hit.pos.y, hit.pos.z) == self.porch.bell:
                try:
                    self.mobius.create("bell", {"from": "minecraft",
                                                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
                    self.chat("Ding-dong! (bell sent to Mobius)")
                except Exception as e:
                    self.chat(f"Bell upload failed: {e}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mc-host", default="localhost", help="Minecraft 서버 주소")
    ap.add_argument("--mc-port", type=int, default=4711)
    ap.add_argument("--mobius", default="localhost", help="Mobius 서버 주소")
    ap.add_argument("--mobius-port", type=int, default=7579)
    ap.add_argument("--cse", default="Mobius")
    ap.add_argument("--ae", default="DOORBELL")
    ap.add_argument("--origin", nargs=3, type=int, metavar=("X", "Y", "Z"),
                    help="현관을 지을 좌표 (생략하면 현재 플레이어 위치 앞)")
    args = ap.parse_args()

    mc = Minecraft.create(args.mc_host, args.mc_port)
    if args.origin:
        ox, oy, oz = args.origin
    else:
        pos = mc.player.getTilePos()
        ox, oy, oz = pos.x - 5, pos.y, pos.z + 3
    porch = VirtualPorch(mc, ox, oy, oz)
    porch.build()

    mobius = Mobius(args.mobius, args.mobius_port, args.cse, args.ae)
    twin = Twin(mc, mobius, porch)
    twin.skip_old()
    twin.chat(f"Digital twin porch ready at ({ox},{oy},{oz}). Hit the gold block with a sword to ring.")

    while True:
        twin.poll()
        twin.bell_hits()
        twin.timers()
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    main()
