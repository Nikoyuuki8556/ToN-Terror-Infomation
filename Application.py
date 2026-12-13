import asyncio
import json
import queue
import re
import sys
import threading
import time
import urllib.parse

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
        self._info_cache: dict[str, str] = {}
        self._achv_soup = None
        self._achv_fetched_at = 0.0

    def _get(self, url: str) -> str:
        r = self.session.get(url, timeout=HTTP_TIMEOUT)
        r.raise_for_status()
        return r.text

    def fetch_terror_info(self, wiki_name: str) -> str:
        """テラー性能情報を取得（成功した結果はキャッシュする）"""
        with self._lock:
            if wiki_name in self._info_cache:
                return self._info_cache[wiki_name]

        url = WIKI_BASE + urllib.parse.quote(wiki_name)
        try:
            html = self._get(url)
        except Exception as e:
            return f"⚠ {wiki_name} の情報を取得できませんでした: {e}"

        soup = BeautifulSoup(html, "html.parser")
        table = None
        # <th>に「タイプ」と「詳細」があるテーブルを探す
        for tbl in soup.find_all("table"):
            th_list = [th.get_text(strip=True) for th in tbl.find_all("th")]
            if "タイプ" in th_list and "詳細" in th_list:
                table = tbl
                break

        if not table:
            return f"ℹ {wiki_name} の性能表は見つかりませんでした。"

        details = []
        for row in table.find_all("tr"):
            cols = [c.get_text(strip=True) for c in row.find_all(["th", "td"])]
            if len(cols) == 2 and cols != ["タイプ", "詳細"]:  # 見出し行は除く
                details.append(f"{cols[0]}: {cols[1]}")

        result = "\n".join(details) if details else f"ℹ {wiki_name} の性能表は空でした。"
        with self._lock:
            self._info_cache[wiki_name] = result
        return result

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

    def fetch_terror_achievement(self, *names: str) -> str:
        """実績条件を取得。names にはゲーム内名・Wiki名など表記違いをまとめて渡す"""
        try:
            soup = self._achievement_soup()
        except Exception as e:
            return f"⚠ 実績情報を取得できませんでした: {e}"

        tables = soup.find_all("table")
        if not tables:
            return "ℹ 実績早見表が見つかりません。"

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
            return "\n".join(f"- {a}" for a in achievements)
        return f"ℹ {names[0]} の実績条件は見つかりませんでした。"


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
# tkinter はスレッドセーフではないため、他スレッドからは post() 経由でのみ操作する。
# 将来 VR / 配信向けの表示（ローカルWebページ等）を足す場合も、
# ToNClient から呼ばれる show_* / set_status / update_* と同じメソッドを持つクラスを作ればよい。
# ==========================
class TerrorWindow:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("ToN Terror 情報表示")
        self.root.geometry("640x460")
        self.root.minsize(420, 300)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=COLOR_BG)
        self.is_debug = tk.BooleanVar()
        self.log_window = None
        self.log_box = None
        self.client = None
        self._queue: "queue.Queue[tuple]" = queue.Queue()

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

        # --- 下部: 状態 / デバッグ ---
        bottom_frame = tk.Frame(self.root, bg=COLOR_BG)
        bottom_frame.grid(row=3, column=0, columnspan=2, padx=12, pady=(0, 8), sticky="we")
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
        box = ScrolledText(frame, wrap="word", width=1, height=1, font=self.font_body, bg=COLOR_PANEL, fg=COLOR_TEXT,
                           insertbackground=COLOR_TEXT, borderwidth=0, highlightthickness=0,
                           padx=8, pady=6, state="disabled")
        box.tag_configure("head", font=self.font_head, foreground=COLOR_ACCENT)
        box.pack(fill="both", expand=True)
        return box

    # ---------- 表示更新（メインスレッドで呼ばれる） ----------
    def set_status(self, msg: str, level: str = "info"):
        color = {"ok": COLOR_OK, "warn": COLOR_WARN, "error": COLOR_ACCENT}.get(level, COLOR_SUB)
        self.status.config(text=msg, fg=color)

    def update_map_mode_info(self, map_name: str, mode_name: str):
        self.map_mode_label.config(text=f"マップ: {map_name} | モード: {mode_name}")

    def set_terror_title(self, text: str):
        self.terror_label.config(text=text)

    def show_terrors(self, entries: list[tuple[str, str, str]]):
        """entries: [(テラー名, 特性, 実績), ...]。表示は先頭から読めるよう一番上に戻す"""
        for box, idx in ((self.info_box, 1), (self.achv_box, 2)):
            box.config(state="normal")
            box.delete("1.0", tk.END)
            for n, entry in enumerate(entries):
                if n:
                    box.insert(tk.END, "\n")
                box.insert(tk.END, f"■ {entry[0]}\n", "head")
                box.insert(tk.END, f"{entry[idx]}\n")
            box.see("1.0")
            box.config(state="disabled")

    def show_message(self, info: str, achv: str = ""):
        for box, text in ((self.info_box, info), (self.achv_box, achv)):
            box.config(state="normal")
            box.delete("1.0", tk.END)
            box.insert(tk.END, text)
            box.see("1.0")
            box.config(state="disabled")

    def append_log(self, text: str):
        if not (self.log_box and self.log_box.winfo_exists()):
            return
        self.log_box.insert(tk.END, text)
        # 長時間プレイでメモリが増え続けないよう古い行を捨てる
        line_count = int(self.log_box.index("end-1c").split(".")[0])
        if line_count > LOG_MAX_LINES:
            self.log_box.delete("1.0", f"{line_count - LOG_MAX_LINES}.0")
        self.log_box.see(tk.END)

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
    def __init__(self, window: TerrorWindow, wiki: WikiClient):
        self.window = window
        self.wiki = wiki
        self.is_fog = False
        self.is_debug_mode = False
        self.map_name = "不明"
        self.mode_name = "不明"
        # ラウンドが進んだ後に、前のラウンドの遅れた取得結果で表示を上書きしないための番号
        self._round_token = 0
        self._fetch_task: asyncio.Task | None = None

    def ui(self, func, *args):
        self.window.post(func, *args)

    async def connect(self):
        while True:
            try:
                print("WebSocketに接続を試行中...")
                async with websockets.connect(WS_URL) as ws:
                    self.ui(self.window.set_status, "✅ ToNSaveManager に接続済み", "ok")
                    print("✅ 接続に成功しました。")
                    async for message in ws:
                        await self.process_raw(message)
            except (ConnectionRefusedError, OSError) as e:
                self.ui(self.window.set_status,
                        "⚠ ToNSaveManager に接続できません（起動しているか確認してください）", "warn")
                print(f"⚠ 接続できません: {e}")
            except websockets.ConnectionClosed as e:
                self.ui(self.window.set_status, "⚠ 接続が切断されました。再接続します...", "warn")
                print(f"⚠ 切断: {e}")
            except Exception as e:
                self.ui(self.window.set_status, f"⚠ 接続エラー: {e}", "error")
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
            if name == "Intermission":
                self.mode_name = "ラウンド終了"
            else:
                self.mode_name = name
            print(f"ラウンドタイプ: {self.mode_name}")
            if name in MULTI_TERROR_ROUNDS:
                print(f"{name} - 複数のテラーが出現します。")
                self.ui(self.window.set_terror_title, "複数のテラーが出現します")
                self.ui(self.window.show_message, "複数のテラーが出現します...", "")
            self.ui(self.window.update_map_mode_info, self.map_name, self.mode_name)

        elif msg_type == "LOCATION":
            self.map_name = data.get("Name") or "不明"
            print(f"マップ名: {self.map_name}")
            self.ui(self.window.update_map_mode_info, self.map_name, self.mode_name)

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
        self.ui(self.window.set_terror_title, " / ".join(names))
        self.ui(self.window.show_message, "取得中...", "取得中...")
        self._fetch_task = asyncio.create_task(self.fetch_and_show(names, self._round_token))

    def _fetch_one(self, name: str) -> tuple[str, str, str]:
        wiki_name = TERROR_NAME_MAPPING.get(name, name)
        print(f"Terror {name} の情報を取得中...")
        info = self.wiki.fetch_terror_info(wiki_name)
        achv = self.wiki.fetch_terror_achievement(name, wiki_name)
        return name, info, achv

    async def fetch_and_show(self, names: list[str], token: int):
        # 複数テラーは並列に取得し、表示順はゲームから来た順を保つ
        entries = await asyncio.gather(*(asyncio.to_thread(self._fetch_one, n) for n in names))
        if token != self._round_token:
            print("前のラウンドの取得結果のため表示しません。")
            return
        self.ui(self.window.show_terrors, list(entries))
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


def main():
    original_stdout = sys.stdout
    stdout_redirector = LogOutput(original_stdout)
    sys.stdout = stdout_redirector

    enable_windows_dpi_awareness()
    root = tk.Tk()
    window = TerrorWindow(root)
    stdout_redirector.window = window
    client = ToNClient(window, WikiClient())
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
