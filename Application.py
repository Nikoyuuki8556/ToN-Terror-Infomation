import asyncio
import copy
import json
import os
import queue
import re
import sys
import threading
import time
import urllib.parse
import webbrowser

import requests
import tkinter as tk
import tkinter.font as tkfont
from tkinter.scrolledtext import ScrolledText
import websockets
from bs4 import BeautifulSoup

# ==========================
# ToNSaveManager WebSocket URL
# ==========================
WS_URL = "ws://127.0.0.1:11398"

# ==========================
# Terror名とWiki名のマッピングリスト
# ゲーム内での名前がWikiと異なる場合、ここに追記してください
# 例: "ゲーム内の名前": "Wikiでの名前"
# ==========================
TERROR_NAME_MAPPING = {
    "Tainted One": "Tainted_One",
    "Corrupted One": "Corrupted_One",
    "Angry Munci": "Angry_Munci",
    # 他の名前が異なるテラーがあれば、ここに追記
}

WIKI_BASE = "https://wikiwiki.jp/ton_jp/"
ACHIEVEMENT_PAGE = "実績持ちテラー早見表"
HTTP_HEADERS = {"User-Agent": "Mozilla/5.0"}
HTTP_TIMEOUT = (5, 10)          # (接続, 読み込み) 秒。無指定だと永遠に待つ
ACHIEVEMENT_CACHE_TTL = 30 * 60  # 実績早見表は30分キャッシュ
RECONNECT_DELAY = 5
LOG_MAX_LINES = 2000

# 複数テラーが出るラウンド
MULTI_TERROR_ROUNDS = {"Bloodbath", "Midnight"}

# ==========================
# 設定（settings.json）
# exe / スクリプトと同じフォルダに置く。無ければ初回起動時に既定値で作成する
# ==========================
DEFAULT_SETTINGS = {
    # オーバーレイで優先して表示する特性の項目名（前方一致）。Wikiの表の項目名に合わせて調整する
    "summary_keys": ["速度", "スタン", "対処", "特性"],
    "web_overlay": {
        "enabled": True,
        "port": 11399,
    },
    "steamvr_overlay": {
        "enabled": False,          # 使うには requirements-vr.txt のインストールが必要
        "hand": "left",            # "left" / "right"
        "width_m": 0.16,           # 表示幅（メートル）
        "position": [0.0, 0.02, 0.10],  # コントローラーから見た位置 [x, y, z]（m）。+zは手前（手首側）
        "pitch_deg": -90,          # 傾き。-90でコントローラーの上に寝かせて上向き
        "show_when_idle": False,   # ラウンド外も表示し続けるか
        "max_info_lines": 3,
        "show_achievements": True,
        "font_path": "",           # 空なら自動選択
    },
}


def app_dir() -> str:
    """exe化している場合はexeのあるフォルダ、そうでなければこのファイルのフォルダ"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def resource_path(*parts: str) -> str:
    """同梱ファイルのパス（PyInstallerの --add-data に対応）"""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, *parts)


def _deep_merge(base: dict, override: dict) -> dict:
    result = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = v
    return result


def load_settings() -> dict:
    path = os.path.join(app_dir(), "settings.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                return _deep_merge(DEFAULT_SETTINGS, json.load(f))
        except Exception as e:
            print(f"⚠ settings.json を読み込めませんでした（既定値で起動します）: {e}")
            return copy.deepcopy(DEFAULT_SETTINGS)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_SETTINGS, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    return copy.deepcopy(DEFAULT_SETTINGS)


# ==========================
# 配色・フォント
# 本文は明るいグレー、赤は見出しと警告だけに使う（コントラスト比 4.5:1 以上）
# ==========================
COLOR_BG = "#121212"
COLOR_PANEL = "#1C1C1E"
COLOR_TEXT = "#E6E6E6"
COLOR_SUB = "#A0A0A0"
COLOR_ACCENT = "#FF4D4D"
COLOR_OK = "#4CD964"
COLOR_WARN = "#FFCC00"
COLOR_LOG = "#00CC00"

FONT_CANDIDATES = ["BIZ UDGothic", "BIZ UDゴシック", "Yu Gothic UI", "Meiryo UI", "Meiryo",
                   "Noto Sans CJK JP", "Noto Sans JP"]


# ==========================
# 共有状態
# ゲームの状態はここに1つだけ持ち、デスクトップ画面・Webオーバーレイ・SteamVRオーバーレイに配る
# ==========================
class StateHub:
    def __init__(self, summary_keys: list[str]):
        self._lock = threading.Lock()
        self._listeners = []
        self._state = {
            "seq": 0,
            "status": "⏳ 接続待機中...",
            "status_level": "warn",
            "connected": False,
            "map": "不明",
            "mode": "不明",
            # idle: 待機 / loading: 取得中 / active: 表示中 / ended: ラウンド終了
            "phase": "idle",
            "message": "",
            # [{"name", "info": [[項目, 内容], ...], "info_error", "achievements": [...], "achv_error"}]
            "terrors": [],
            "summary_keys": summary_keys,
        }

    def subscribe(self, listener):
        """listener(snapshot) はどのスレッドからも呼ばれうる。重い処理はしないこと"""
        self._listeners.append(listener)
        listener(self.snapshot())

    def snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._state)

    def update(self, **changes):
        with self._lock:
            self._state.update(changes)
            self._state["seq"] += 1
            snap = copy.deepcopy(self._state)
        for listener in list(self._listeners):
            try:
                listener(snap)
            except Exception as e:
                if sys.__stdout__:
                    sys.__stdout__.write(f"表示の更新に失敗: {e!r}\n")


# ==========================
# Wiki取得（ブロッキング処理。必ず別スレッドから呼ぶ）
# ==========================
def normalize_name(name: str) -> str:
    """空白とアンダースコアの違い・大文字小文字の違いを吸収する"""
    return re.sub(r"[\s_]+", " ", name).strip().lower()


def name_pattern(name: str) -> re.Pattern:
    """テラー名を「単語として」探す正規表現。
    単純な部分一致だと短い名前が別テラー名の一部にヒットするため、前後が英数字でないことを条件にする"""
    words = [re.escape(w) for w in normalize_name(name).split(" ") if w]
    body = r"[\s_]+".join(words)
    return re.compile(rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9])", re.IGNORECASE)


class WikiClient:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(HTTP_HEADERS)
        self._lock = threading.Lock()
        self._info_cache: dict[str, list] = {}
        self._achv_soup = None
        self._achv_fetched_at = 0.0

    def _get(self, url: str) -> str:
        r = self.session.get(url, timeout=HTTP_TIMEOUT)
        r.raise_for_status()
        return r.text

    def fetch_terror_info(self, wiki_name: str) -> tuple[list, str | None]:
        """テラー性能情報を [[項目, 内容], ...] で返す。失敗時は ([], エラーメッセージ)"""
        with self._lock:
            if wiki_name in self._info_cache:
                return self._info_cache[wiki_name], None

        url = WIKI_BASE + urllib.parse.quote(wiki_name)
        try:
            html = self._get(url)
        except Exception as e:
            return [], f"⚠ {wiki_name} の情報を取得できませんでした: {e}"

        soup = BeautifulSoup(html, "html.parser")
        table = None
        # <th>に「タイプ」と「詳細」があるテーブルを探す
        for tbl in soup.find_all("table"):
            th_list = [th.get_text(strip=True) for th in tbl.find_all("th")]
            if "タイプ" in th_list and "詳細" in th_list:
                table = tbl
                break

        if not table:
            return [], f"ℹ {wiki_name} の性能表は見つかりませんでした。"

        rows = []
        for row in table.find_all("tr"):
            cols = [c.get_text(strip=True) for c in row.find_all(["th", "td"])]
            if len(cols) == 2 and cols != ["タイプ", "詳細"]:  # 見出し行は除く
                rows.append(cols)

        if not rows:
            return [], f"ℹ {wiki_name} の性能表は空でした。"
        with self._lock:
            self._info_cache[wiki_name] = rows
        return rows, None

    def _achievement_soup(self):
        """実績早見表は全テラー共通なので、1回取得して使い回す"""
        with self._lock:
            if self._achv_soup is not None and time.time() - self._achv_fetched_at < ACHIEVEMENT_CACHE_TTL:
                return self._achv_soup
        html = self._get(WIKI_BASE + urllib.parse.quote(ACHIEVEMENT_PAGE))
        soup = BeautifulSoup(html, "html.parser")
        with self._lock:
            self._achv_soup = soup
            self._achv_fetched_at = time.time()
        return soup

    def fetch_terror_achievement(self, *names: str) -> tuple[list, str | None]:
        """実績条件をリストで返す。names にはゲーム内名・Wiki名など表記違いをまとめて渡す"""
        try:
            soup = self._achievement_soup()
        except Exception as e:
            return [], f"⚠ 実績情報を取得できませんでした: {e}"

        tables = soup.find_all("table")
        if not tables:
            return [], "ℹ 実績早見表が見つかりません。"

        patterns = [name_pattern(n) for n in dict.fromkeys(names) if n]
        achievements = []
        for table in tables:  # ページ内のすべての表を対象にする
            for row in table.find_all("tr"):
                cols = row.find_all(["td", "th"])
                name_cell_index = -1
                for i, col in enumerate(cols):
                    text = col.get_text(" ", strip=True)
                    if any(p.search(text) for p in patterns):
                        name_cell_index = i
                        break

                if name_cell_index == -1:
                    continue

                details = []
                for col in cols[name_cell_index + 1:]:
                    detail_text = col.get_text(separator="\n", strip=True)
                    if detail_text:
                        details.append(detail_text)
                if details:
                    achievements.append(" ".join(details))

        if achievements:
            return achievements, None
        return [], f"ℹ {names[0]} の実績条件は見つかりませんでした。"


# ==========================
# カスタムログ出力
# どのスレッドから print しても、UIへの反映はメインスレッドで行う
# ==========================
class LogOutput:
    def __init__(self, original_stdout):
        self.stdout = original_stdout
        self.window = None

    def write(self, text):
        if self.stdout:
            try:
                self.stdout.write(text)
            except Exception:
                pass
        if self.window is not None:
            self.window.post(self.window.append_log, text)

    def flush(self):
        if self.stdout:
            try:
                self.stdout.flush()
            except Exception:
                pass


# ==========================
# tkinter ウィンドウ
# tkinter はスレッドセーフではないため、他スレッドからは post() 経由でのみ操作する
# ==========================
class TerrorWindow:
    def __init__(self, root: tk.Tk, overlay_url: str | None = None):
        self.root = root
        self.root.title("ToN Terror 情報表示")
        self.root.geometry("640x480")
        self.root.minsize(420, 300)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=COLOR_BG)
        self.is_debug = tk.BooleanVar()
        self.log_window = None
        self.log_box = None
        self.client = None
        self.overlay_url = overlay_url
        self._queue: "queue.Queue[tuple]" = queue.Queue()
        self._last_terror_key = None

        family = self._pick_font()
        self.font_body = (family, 10)
        self.font_head = (family, 10, "bold")
        self.font_terror = (family, 16, "bold")
        self.font_map = (family, 11, "bold")
        self.font_small = (family, 9)

        # --- 上部: 現在のテラー名（一目で分かるように大きく） ---
        self.terror_label = tk.Label(self.root, text="テラー待機中", font=self.font_terror,
                                     bg=COLOR_BG, fg=COLOR_ACCENT, anchor="w")
        self.terror_label.grid(row=0, column=0, columnspan=2, padx=12, pady=(10, 0), sticky="we")

        self.map_mode_label = tk.Label(self.root, text="マップ: 不明 | モード: 不明", font=self.font_map,
                                       bg=COLOR_BG, fg=COLOR_SUB, anchor="w")
        self.map_mode_label.grid(row=1, column=0, columnspan=2, padx=12, pady=(0, 6), sticky="we")

        # --- 中央: 特性 / 実績 ---
        self.info_box = self._make_panel(row=2, column=0, title="特性情報")
        self.achv_box = self._make_panel(row=2, column=1, title="実績情報")

        # --- オーバーレイ操作 ---
        if overlay_url:
            ov = tk.Frame(self.root, bg=COLOR_BG)
            ov.grid(row=3, column=0, columnspan=2, padx=12, pady=(2, 0), sticky="we")
            tk.Label(ov, text="オーバーレイ:", font=self.font_small, bg=COLOR_BG,
                     fg=COLOR_SUB).pack(side="left")
            for text, cmd in (("配信用URLをコピー", self.copy_stream_url),
                              ("VR表示を開く", self.open_vr_view)):
                tk.Button(ov, text=text, command=cmd, font=self.font_small, bg=COLOR_PANEL,
                          fg=COLOR_TEXT, activebackground="#2C2C2E", activeforeground=COLOR_TEXT,
                          relief="flat", padx=8).pack(side="left", padx=(6, 0))

        # --- 下部: 状態 / デバッグ ---
        bottom_frame = tk.Frame(self.root, bg=COLOR_BG)
        bottom_frame.grid(row=4, column=0, columnspan=2, padx=12, pady=(4, 8), sticky="we")
        bottom_frame.grid_columnconfigure(0, weight=1)

        self.status = tk.Label(bottom_frame, text="⏳ 接続待機中...", anchor="w", font=self.font_small,
                               bg=COLOR_BG, fg=COLOR_WARN)
        self.status.grid(row=0, column=0, sticky="we")

        self.debug_check = tk.Checkbutton(bottom_frame, text="デバッグモード", variable=self.is_debug,
                                          font=self.font_small, bg=COLOR_BG, fg=COLOR_SUB,
                                          activebackground=COLOR_BG, activeforeground=COLOR_TEXT,
                                          selectcolor=COLOR_PANEL, command=self.toggle_debug)
        self.debug_check.grid(row=0, column=1, sticky="e")

        self.root.grid_rowconfigure(2, weight=1)
        self.root.grid_columnconfigure(0, weight=3)  # 特性の方を広めに
        self.root.grid_columnconfigure(1, weight=2)

        self.root.after(50, self._drain_queue)

    # ---------- スレッド間連携 ----------
    def post(self, func, *args):
        """どのスレッドからでも呼べる。実際の処理はメインスレッドで行われる"""
        self._queue.put((func, args))

    def on_state(self, snapshot: dict):
        """StateHub から（任意のスレッドで）呼ばれる"""
        self.post(self.render_state, snapshot)

    def _drain_queue(self):
        try:
            while True:
                func, args = self._queue.get_nowait()
                try:
                    func(*args)
                except Exception as e:
                    if sys.__stdout__:
                        sys.__stdout__.write(f"UI更新エラー: {e}\n")
        except queue.Empty:
            pass
        self.root.after(50, self._drain_queue)

    # ---------- 部品 ----------
    def _pick_font(self) -> str:
        available = set(tkfont.families(self.root))
        for name in FONT_CANDIDATES:
            if name in available:
                return name
        return "TkDefaultFont"

    def _make_panel(self, row: int, column: int, title: str) -> ScrolledText:
        frame = tk.Frame(self.root, bg=COLOR_BG)
        frame.grid(row=row, column=column, padx=(12 if column == 0 else 6, 12 if column == 1 else 6),
                   pady=4, sticky="nsew")
        tk.Label(frame, text=title, font=self.font_head, bg=COLOR_BG, fg=COLOR_ACCENT,
                 anchor="w").pack(fill="x")
        box = ScrolledText(frame, wrap="word", width=1, height=1, font=self.font_body, bg=COLOR_PANEL,
                           fg=COLOR_TEXT, insertbackground=COLOR_TEXT, borderwidth=0, highlightthickness=0,
                           padx=8, pady=6, state="disabled")
        box.tag_configure("head", font=self.font_head, foreground=COLOR_ACCENT)
        box.pack(fill="both", expand=True)
        return box

    @staticmethod
    def _fill(box: ScrolledText, chunks: list[tuple[str, str | None]]):
        box.config(state="normal")
        box.delete("1.0", tk.END)
        for text, tag in chunks:
            box.insert(tk.END, text, tag) if tag else box.insert(tk.END, text)
        box.see("1.0")
        box.config(state="disabled")

    # ---------- 表示更新（メインスレッドで呼ばれる） ----------
    def render_state(self, s: dict):
        color = {"ok": COLOR_OK, "warn": COLOR_WARN, "error": COLOR_ACCENT}.get(s["status_level"], COLOR_SUB)
        self.status.config(text=s["status"], fg=color)
        self.map_mode_label.config(text=f"マップ: {s['map']} | モード: {s['mode']}")

        names = [t["name"] for t in s["terrors"]]
        if names:
            self.terror_label.config(text=" / ".join(names))
        elif s["message"]:
            self.terror_label.config(text=s["message"])

        # 本文はテラー or 取得状態が変わったときだけ書き換える（スクロール位置を保つため）
        key = (tuple(names), s["phase"], s["message"])
        if key == self._last_terror_key:
            return
        self._last_terror_key = key

        if s["phase"] == "loading":
            self._fill(self.info_box, [("取得中...", None)])
            self._fill(self.achv_box, [("取得中...", None)])
            return
        if not s["terrors"]:
            if s["message"]:
                self._fill(self.info_box, [(s["message"] + "...", None)])
                self._fill(self.achv_box, [])
            return

        info_chunks, achv_chunks = [], []
        for n, t in enumerate(s["terrors"]):
            sep = "\n" if n else ""
            info_chunks.append((f"{sep}■ {t['name']}\n", "head"))
            achv_chunks.append((f"{sep}■ {t['name']}\n", "head"))
            if t["info_error"]:
                info_chunks.append((t["info_error"] + "\n", None))
            for k, v in t["info"]:
                info_chunks.append((f"{k}: {v}\n", None))
            if t["achv_error"]:
                achv_chunks.append((t["achv_error"] + "\n", None))
            for a in t["achievements"]:
                achv_chunks.append((f"- {a}\n", None))
        self._fill(self.info_box, info_chunks)
        self._fill(self.achv_box, achv_chunks)

    def append_log(self, text: str):
        if not (self.log_box and self.log_box.winfo_exists()):
            return
        self.log_box.insert(tk.END, text)
        # 長時間プレイでメモリが増え続けないよう古い行を捨てる
        line_count = int(self.log_box.index("end-1c").split(".")[0])
        if line_count > LOG_MAX_LINES:
            self.log_box.delete("1.0", f"{line_count - LOG_MAX_LINES}.0")
        self.log_box.see(tk.END)

    # ---------- オーバーレイ ----------
    def copy_stream_url(self):
        url = f"{self.overlay_url}/stream"
        self.root.clipboard_clear()
        self.root.clipboard_append(url)
        print(f"配信用URLをコピーしました: {url}（OBSの「ブラウザ」ソースに貼り付けてください）")

    def open_vr_view(self):
        webbrowser.open(f"{self.overlay_url}/vr")

    # ---------- デバッグ ----------
    def toggle_debug(self):
        on = self.is_debug.get()
        if on:
            if not self.log_window or not self.log_window.winfo_exists():
                self.create_log_window()
            self.log_window.deiconify()
        elif self.log_window and self.log_window.winfo_exists():
            self.log_window.withdraw()

        if self.client:
            self.client.is_debug_mode = on
        print(f"デバッグモードが {'オン' if on else 'オフ'} になりました。")

    def create_log_window(self):
        self.log_window = tk.Toplevel(self.root)
        self.log_window.title("アプリケーションログ")
        self.log_window.geometry("600x400")
        self.log_window.configure(bg=COLOR_BG)
        # ×で閉じたらチェックも外す（非表示にするだけで破棄しない）
        self.log_window.protocol("WM_DELETE_WINDOW", self._close_log_window)

        self.log_box = ScrolledText(self.log_window, wrap="word", font=self.font_small,
                                    bg="#000000", fg=COLOR_LOG, insertbackground=COLOR_LOG)
        self.log_box.pack(expand=True, fill="both")

    def _close_log_window(self):
        self.is_debug.set(False)
        self.toggle_debug()

    def set_client(self, client):
        self.client = client


# ==========================
# WebSocket クライアント（別スレッドの asyncio ループで動く）
# ==========================
class ToNClient:
    def __init__(self, hub: StateHub, wiki: WikiClient):
        self.hub = hub
        self.wiki = wiki
        self.is_fog = False
        self.is_debug_mode = False
        # ラウンドが進んだ後に、前のラウンドの遅れた取得結果で表示を上書きしないための番号
        self._round_token = 0
        self._fetch_task: asyncio.Task | None = None

    async def connect(self):
        while True:
            try:
                print("WebSocketに接続を試行中...")
                async with websockets.connect(WS_URL) as ws:
                    self.hub.update(status="✅ ToNSaveManager に接続済み", status_level="ok", connected=True)
                    print("✅ 接続に成功しました。")
                    async for message in ws:
                        await self.process_raw(message)
            except (ConnectionRefusedError, OSError) as e:
                self.hub.update(status="⚠ ToNSaveManager に接続できません（起動しているか確認してください）",
                                status_level="warn", connected=False)
                print(f"⚠ 接続できません: {e}")
            except websockets.ConnectionClosed as e:
                self.hub.update(status="⚠ 接続が切断されました。再接続します...", status_level="warn",
                                connected=False)
                print(f"⚠ 切断: {e}")
            except Exception as e:
                self.hub.update(status=f"⚠ 接続エラー: {e}", status_level="error", connected=False)
                print(f"⚠ 接続エラー: {e!r}")
            print(f"{RECONNECT_DELAY}秒後に再接続を試行します...")
            await asyncio.sleep(RECONNECT_DELAY)

    async def process_raw(self, message):
        """1メッセージの処理失敗で接続まで切らないよう、ここで例外を止める"""
        try:
            data = json.loads(message)
        except (json.JSONDecodeError, TypeError) as e:
            print(f"⚠ 不正なメッセージを無視しました: {e}")
            return
        if self.is_debug_mode:
            print(f"受信データ: {json.dumps(data, indent=2, ensure_ascii=False)}")
        try:
            await self.handle_message(data)
        except Exception as e:
            print(f"⚠ メッセージ処理中にエラー（接続は維持します）: {e!r}")

    async def handle_message(self, data: dict):
        msg_type = data.get("Type")

        if msg_type == "ROUND_TYPE":
            name = data.get("Name") or "不明"
            self.is_fog = name == "Fog"
            print(f"ラウンドタイプ: {name}")
            if name == "Intermission":
                self.hub.update(mode="ラウンド終了", phase="ended", message="")
            elif name in MULTI_TERROR_ROUNDS:
                print(f"{name} - 複数のテラーが出現します。")
                self.hub.update(mode=name, phase="idle", terrors=[], message="複数のテラーが出現します")
            else:
                self.hub.update(mode=name)

        elif msg_type == "LOCATION":
            map_name = data.get("Name") or "不明"
            print(f"マップ名: {map_name}")
            self.hub.update(map=map_name)

        elif msg_type == "TERRORS":
            if data.get("Command") in [0, 1]:
                names = [n for n in data.get("Names", []) if n]
                if names:
                    print(f"ゲーム開始: Terrorは {', '.join(names)} です。")
                    self.start_fetch(names)

    def start_fetch(self, names: list[str]):
        """取得は裏で走らせ、WebSocketの受信は止めない"""
        self._round_token += 1
        if self._fetch_task and not self._fetch_task.done():
            self._fetch_task.cancel()
        placeholder = [{"name": n, "info": [], "info_error": None, "achievements": [], "achv_error": None}
                       for n in names]
        self.hub.update(phase="loading", terrors=placeholder, message="")
        self._fetch_task = asyncio.create_task(self.fetch_and_show(names, self._round_token))

    def _fetch_one(self, name: str) -> dict:
        wiki_name = TERROR_NAME_MAPPING.get(name, name)
        print(f"Terror {name} の情報を取得中...")
        info, info_error = self.wiki.fetch_terror_info(wiki_name)
        achievements, achv_error = self.wiki.fetch_terror_achievement(name, wiki_name)
        return {"name": name, "info": info, "info_error": info_error,
                "achievements": achievements, "achv_error": achv_error}

    async def fetch_and_show(self, names: list[str], token: int):
        # 複数テラーは並列に取得し、表示順はゲームから来た順を保つ
        entries = await asyncio.gather(*(asyncio.to_thread(self._fetch_one, n) for n in names))
        if token != self._round_token:
            print("前のラウンドの取得結果のため表示しません。")
            return
        self.hub.update(phase="active", terrors=list(entries))
        print("情報取得完了。")


# ==========================
# メイン
# ==========================
def enable_windows_dpi_awareness():
    """Windowsの表示スケール（125%/150%等）でぼやけないようにする"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def start_overlays(settings: dict, hub: StateHub) -> str | None:
    """有効なオーバーレイを起動し、WebオーバーレイのベースURLを返す"""
    overlay_url = None

    web = settings["web_overlay"]
    if web.get("enabled"):
        try:
            from web_overlay import OverlayServer
            server = OverlayServer("127.0.0.1", int(web["port"]), resource_path("overlay", "overlay.html"))
            server.start()
            hub.subscribe(server.publish)
            overlay_url = server.base_url
            print(f"Webオーバーレイ: {overlay_url}/stream（配信用） / {overlay_url}/vr（VR用）")
        except Exception as e:
            print(f"⚠ Webオーバーレイを起動できませんでした: {e!r}")

    vr = settings["steamvr_overlay"]
    if vr.get("enabled"):
        try:
            from vr_overlay import SteamVROverlay
            overlay = SteamVROverlay(vr, settings["summary_keys"])
            overlay.start()
            hub.subscribe(overlay.publish)
        except ImportError as e:
            print(f"⚠ SteamVRオーバーレイには追加ライブラリが必要です（pip install -r requirements-vr.txt）: {e}")
        except Exception as e:
            print(f"⚠ SteamVRオーバーレイを起動できませんでした: {e!r}")

    return overlay_url


def main():
    original_stdout = sys.stdout
    stdout_redirector = LogOutput(original_stdout)
    sys.stdout = stdout_redirector

    settings = load_settings()
    hub = StateHub(settings["summary_keys"])

    enable_windows_dpi_awareness()
    root = tk.Tk()
    overlay_url = start_overlays(settings, hub)
    window = TerrorWindow(root, overlay_url)
    stdout_redirector.window = window
    hub.subscribe(window.on_state)
    client = ToNClient(hub, WikiClient())
    window.set_client(client)

    try:
        threading.Thread(target=lambda: asyncio.run(client.connect()), daemon=True).start()
        root.mainloop()
    except Exception as e:
        sys.stdout = original_stdout
        print(f"アプリケーションでエラーが発生しました: {e}")
    finally:
        sys.stdout = original_stdout


if __name__ == "__main__":
    main()
