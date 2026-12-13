"""SteamVR のオーバーレイとして、コントローラー（既定は左手首）にテラー情報を表示する。

必要なもの: pip install -r requirements-vr.txt（openvr, Pillow） / SteamVR（PCVR）
- SteamVR が起動していなければ、起動するまで10秒おきに再試行する
- SteamVR が終了したら、再び起動を待つ
- コントローラーが見つからない間は、見つかるまで1秒おきに探す
"""
import math
import os
import sys
import tempfile
import threading
import time

import openvr
from PIL import Image, ImageDraw, ImageFont

OVERLAY_KEY = "ton.terror.info.wrist"
OVERLAY_NAME = "ToN Terror Info"
RETRY_INIT_SEC = 10

IMG_WIDTH = 720
PAD = 28
BG = (18, 18, 20, 235)
CARD = (30, 30, 34, 255)
ACCENT = (255, 77, 77, 255)
TEXT = (240, 240, 240, 255)
SUB = (175, 175, 175, 255)

FONT_CANDIDATES_BOLD = [
    r"C:\Windows\Fonts\BIZ-UDGothicB.ttc", r"C:\Windows\Fonts\YuGothB.ttc", r"C:\Windows\Fonts\meiryob.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
]
FONT_CANDIDATES_REGULAR = [
    r"C:\Windows\Fonts\BIZ-UDGothicR.ttc", r"C:\Windows\Fonts\YuGothM.ttc", r"C:\Windows\Fonts\meiryo.ttc",
    r"C:\Windows\Fonts\msgothic.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]


def _load_font(candidates: list[str], size: int, override: str = ""):
    for path in ([override] if override else []) + candidates:
        if path and os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def summarize_info(info_rows: list, keys: list[str], max_lines: int) -> list:
    """優先項目（keys に前方一致）を先に、残りを後に並べて max_lines 件に絞る"""
    def rank(row):
        return next((i for i, k in enumerate(keys) if row[0].startswith(k)), len(keys))
    return sorted(info_rows, key=rank)[:max_lines]


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, width: int, max_lines: int = 2) -> list[str]:
    """日本語も折り返せるよう1文字ずつ詰める。max_lines を超えたら「…」で切る"""
    lines, cur = [], ""
    for ch in text.replace("\n", " "):
        if draw.textlength(cur + ch, font=font) <= width:
            cur += ch
            continue
        lines.append(cur)
        cur = ch
        if len(lines) == max_lines:
            break
    else:
        if cur:
            lines.append(cur)
        return lines
    last = lines[-1]
    while last and draw.textlength(last + "…", font=font) > width:
        last = last[:-1]
    lines[-1] = last + "…"
    return lines


def render_overlay_image(snapshot: dict, summary_keys: list[str], max_info_lines: int,
                         show_achievements: bool, font_path: str = "") -> Image.Image:
    """状態から手首表示用の画像を作る（SteamVRなしでもテストできるよう独立させている）"""
    f_name = _load_font(FONT_CANDIDATES_BOLD, 46, font_path)
    f_head = _load_font(FONT_CANDIDATES_REGULAR, 26, font_path)
    f_body = _load_font(FONT_CANDIDATES_REGULAR, 30, font_path)
    f_small = _load_font(FONT_CANDIDATES_REGULAR, 24, font_path)

    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    inner = IMG_WIDTH - PAD * 2
    ops = []  # (y, text, font, color) を後でまとめて描く
    y = PAD

    def add(text, font, color, gap=8, wrap_lines=2, indent=0):
        nonlocal y
        for line in _wrap(probe, text, font, inner - indent, wrap_lines):
            ops.append((PAD + indent, y, line, font, color))
            y += int(font.size * 1.25) if hasattr(font, "size") else 16
        y += gap

    add(f"{snapshot['mode']}  /  {snapshot['map']}", f_head, SUB, gap=10, wrap_lines=1)
    if not snapshot["connected"]:
        add(snapshot["status"], f_small, (255, 204, 0, 255))
    if snapshot["message"]:
        add(snapshot["message"], f_body, ACCENT)

    card_spans = []
    multi = len(snapshot["terrors"]) > 1
    if multi:  # 複数テラーのときは1体あたりの行数を減らす
        max_info_lines = min(max_info_lines, 2)
    for t in snapshot["terrors"]:
        top = y
        y += 10
        add(t["name"], f_name, ACCENT, gap=4, wrap_lines=1, indent=14)
        if snapshot["phase"] == "loading":
            add("取得中…", f_body, SUB, indent=14)
        else:
            if t["info_error"]:
                add(t["info_error"], f_small, SUB, indent=14)
            for k, v in summarize_info(t["info"], summary_keys, max_info_lines):
                add(f"{k}: {v}", f_body, TEXT, gap=2, wrap_lines=1 if multi else 2, indent=14)
            if show_achievements and t["achievements"]:
                add("実績: " + " / ".join(t["achievements"][:1 if multi else 2]), f_small, SUB, gap=2,
                    wrap_lines=1 if multi else 2, indent=14)
        y += 10
        card_spans.append((top, y))
        y += 10

    height = max(y + PAD - 10, 120)
    img = Image.new("RGBA", (IMG_WIDTH, height), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, IMG_WIDTH - 1, height - 1), radius=24, fill=BG)
    for top, bottom in card_spans:
        d.rounded_rectangle((PAD - 6, top, IMG_WIDTH - PAD + 6, bottom), radius=12, fill=CARD)
        d.rectangle((PAD - 6, top, PAD, bottom), fill=ACCENT)
    for x, yy, text, font, color in ops:
        d.text((x, yy), text, font=font, fill=color)
    return img


def _make_transform(position: list[float], pitch_deg: float) -> "openvr.HmdMatrix34_t":
    """コントローラー基準の位置と、X軸まわりの回転（傾き）から変換行列を作る"""
    a = math.radians(pitch_deg)
    c, s = math.cos(a), math.sin(a)
    x, y, z = (list(position) + [0, 0, 0])[:3]
    rows = [[1, 0, 0, x], [0, c, -s, y], [0, s, c, z]]
    m = openvr.HmdMatrix34_t()
    for i in range(3):
        for j in range(4):
            m.m[i][j] = float(rows[i][j])
    return m


class SteamVROverlay(threading.Thread):
    def __init__(self, vr_settings: dict, summary_keys: list[str]):
        super().__init__(daemon=True, name="steamvr-overlay")
        self.cfg = vr_settings
        self.summary_keys = summary_keys
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._pending = None
        self._last = None
        self._tmpdir = tempfile.mkdtemp(prefix="ton_overlay_")
        self._flip = 0

    def publish(self, snapshot: dict):
        with self._lock:
            self._pending = snapshot
        self._wake.set()

    # ---------- 内部 ----------
    def _log(self, msg: str):
        print(f"[SteamVR] {msg}")

    def _visible(self, s: dict) -> bool:
        if self.cfg.get("show_when_idle"):
            return True
        return s["phase"] in ("loading", "active") or bool(s["message"])

    def _write_image(self, s: dict) -> str:
        img = render_overlay_image(s, self.summary_keys, int(self.cfg.get("max_info_lines", 3)),
                                   bool(self.cfg.get("show_achievements", True)), self.cfg.get("font_path", ""))
        # 同じパスだと更新されない場合に備えて2つのファイルを交互に使う
        self._flip ^= 1
        path = os.path.join(self._tmpdir, f"overlay_{self._flip}.png")
        img.save(path)
        return path

    def run(self):
        while True:
            try:
                openvr.init(openvr.VRApplication_Overlay)
            except Exception as e:
                self._log(f"SteamVRに接続できません（{RETRY_INIT_SEC}秒後に再試行）: {e}")
                time.sleep(RETRY_INIT_SEC)
                continue
            self._log("SteamVRに接続しました。")
            try:
                self._session()
            except Exception as e:
                self._log(f"エラーが発生しました: {e!r}")
            finally:
                try:
                    openvr.shutdown()
                except Exception:
                    pass
            self._log("SteamVRから切断しました。再接続を待ちます。")
            time.sleep(RETRY_INIT_SEC)

    def _session(self):
        overlay = openvr.IVROverlay()
        system = openvr.VRSystem()
        handle = overlay.createOverlay(OVERLAY_KEY, OVERLAY_NAME)
        try:
            overlay.setOverlayWidthInMeters(handle, float(self.cfg.get("width_m", 0.16)))
            role = (openvr.TrackedControllerRole_RightHand if self.cfg.get("hand") == "right"
                    else openvr.TrackedControllerRole_LeftHand)
            transform = _make_transform(self.cfg.get("position", [0, 0.02, 0.1]), self.cfg.get("pitch_deg", -90))
            attached = openvr.k_unTrackedDeviceIndexInvalid
            event = openvr.VREvent_t()
            self._last = None  # 再接続時は必ず描き直す
            shown = False

            while True:
                while system.pollNextEvent(event):
                    if event.eventType == openvr.VREvent_Quit:
                        system.acknowledgeQuit_Exiting()
                        return

                device = system.getTrackedDeviceIndexForControllerRole(role)
                if device != attached and device != openvr.k_unTrackedDeviceIndexInvalid:
                    overlay.setOverlayTransformTrackedDeviceRelative(handle, device, transform)
                    attached = device
                    self._log(f"コントローラー（index {device}）に表示を取り付けました。")

                with self._lock:
                    snap = self._pending
                if snap is not None and snap is not self._last:
                    self._last = snap
                    if self._visible(snap):
                        overlay.setOverlayFromFile(handle, self._write_image(snap))
                        if not shown:
                            overlay.showOverlay(handle)
                            shown = True
                    elif shown:
                        overlay.hideOverlay(handle)
                        shown = False

                self._wake.wait(1.0)
                self._wake.clear()
        finally:
            try:
                overlay.destroyOverlay(handle)
            except Exception:
                pass


if __name__ == "__main__":
    # 動作確認用: SteamVRなしで表示画像だけ書き出す
    sample = {"mode": "Bloodbath", "map": "Fazbear's Pizzeria", "connected": True, "status": "",
              "message": "", "phase": "active",
              "terrors": [{"name": "Tainted One", "info": [["速度", "とても速い"], ["スタン", "可"]],
                           "info_error": None, "achievements": ["生存する"], "achv_error": None}]}
    out = sys.argv[1] if len(sys.argv) > 1 else "overlay_preview.png"
    render_overlay_image(sample, ["速度", "スタン"], 3, True).save(out)
    print(out)
