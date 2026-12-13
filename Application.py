import asyncio
import websockets
import json
import requests
from bs4 import BeautifulSoup
import urllib.parse
import threading
import tkinter as tk
from tkinter.scrolledtext import ScrolledText
import time
import sys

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
    "Midnight": "Midnight",
    # 他の名前が異なるテラーがあれば、ここに追記
}

# ==========================
# WikiからTerror情報を取得
# ==========================
def build_wiki_url(terror_name: str) -> str:
    base = "https://wikiwiki.jp/ton_jp/"
    return base + urllib.parse.quote(terror_name)

def fetch_terror_info(name: str) -> str:
    """テラー性能情報を取得"""
    url = build_wiki_url(name)
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        r = requests.get(url, headers=headers)
        r.raise_for_status()
    except Exception as e:
        return f"⚠ Terror {name} の情報を取得できませんでした: {e}"

    soup = BeautifulSoup(r.text, "html.parser")
    table = None
    # ページのすべてのテーブルを検索し、<th>タグに「タイプ」と「詳細」があるものを探す
    for tbl in soup.find_all("table"):
        th_list = [th.get_text(strip=True) for th in tbl.find_all("th")]
        if "タイプ" in th_list and "詳細" in th_list:
            table = tbl
            break
    
    if not table:
        return f"ℹ {name} の性能表は見つかりませんでした。"

    details = []
    for row in table.find_all("tr"):
        cols = [c.get_text(strip=True) for c in row.find_all(["th", "td"])]
        if len(cols) == 2:
            details.append(f"{cols[0]}: {cols[1]}")

    return "\n".join(details)

def fetch_terror_achievement(name: str) -> str:
    """実績条件を取得（早見表ページから）"""
    url = "https://wikiwiki.jp/ton_jp/実績持ちテラー早見表"
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        r = requests.get(url, headers=headers)
        r.raise_for_status()
    except Exception as e:
        return f"⚠ 実績情報を取得できませんでした: {e}"

    soup = BeautifulSoup(r.text, "html.parser")
    table = soup.find("table")
    if not table:
        return "ℹ 実績早見表が見つかりません。"

    achievements = []
    for row in table.find_all("tr"):
        cols = row.find_all(["td", "th"])
        # テラー名が含まれるセルのインデックスを見つける
        name_cell_index = -1
        for i, col in enumerate(cols):
            if name in col.get_text(strip=True):
                name_cell_index = i
                break
        
        # テラー名が見つかった場合、その後のすべてのセルから情報を取得
        if name_cell_index != -1:
            achievement_details = []
            for j in range(name_cell_index + 1, len(cols)):
                # get_text(separator='\n')を使って、改行を維持して情報を取得
                detail_text = cols[j].get_text(separator='\n', strip=True)
                if detail_text:
                    achievement_details.append(detail_text)
            
            if achievement_details:
                # 取得したすべての情報を結合して1つの実績としてリストに追加
                achievements.append(" ".join(achievement_details))
    
    if achievements:
        return "\n".join(f"- {a}" for a in achievements)
    else:
        return f"ℹ {name} の実績条件は見つかりませんでした。"

# ==========================
# カスタムログ出力
# ==========================
class LogOutput:
    def __init__(self, original_stdout):
        self.log_box = None
        self.stdout = original_stdout
        self.log_enabled = True

    def write(self, text):
        # 元のstdoutに書き込む
        if self.stdout:
            self.stdout.write(text)
        
        # ログボックスが実際に存在し、有効な状態であるかを確認
        if self.log_enabled and self.log_box and self.log_box.winfo_exists():
            self.log_box.insert(tk.END, text)
            self.log_box.see(tk.END)
    
    def flush(self):
        if self.stdout:
            self.stdout.flush()

# ==========================
# tkinter ウィンドウ
# ==========================
class TerrorWindow:
    def __init__(self, root):
        self.root = root
        self.root.title("ToN Terror 情報表示")
        self.root.geometry("600x400")
        self.root.attributes("-topmost", True)
        self.root.configure(bg="#1A1A1A")
        self.is_debug = tk.BooleanVar()
        self.log_window = None
        self.log_box = None
        self.client = None

        info_frame = tk.Frame(self.root, bg="#1A1A1A")
        info_frame.grid(row=0, column=0, padx=10, pady=10, sticky="nsew")
        
        self.info_title = tk.Label(info_frame, text="特性情報", font=("Helvetica", 10, "bold"), bg="#1A1A1A", fg="#CC0000")
        self.info_title.pack(fill="x")
        
        self.info_box = ScrolledText(
            info_frame,
            wrap="word",
            font=("Courier", 8),
            bg="#000000",
            fg="#CC0000",
            insertbackground="#CC0000",
            borderwidth=0,
            highlightthickness=0,
            state="disabled"
        )
        self.info_box.pack(fill="both", expand=True)

        achv_frame = tk.Frame(self.root, bg="#1A1A1A")
        achv_frame.grid(row=0, column=1, padx=10, pady=10, sticky="nsew")

        self.achv_title = tk.Label(achv_frame, text="実績情報", font=("Helvetica", 10, "bold"), bg="#1A1A1A", fg="#CC0000")
        self.achv_title.pack(fill="x")

        self.achv_box = ScrolledText(
            achv_frame,
            wrap="word",
            font=("Courier", 8),
            bg="#000000",
            fg="#CC0000",
            insertbackground="#CC0000",
            borderwidth=0,
            highlightthickness=0,
            state="disabled"
        )
        self.achv_box.pack(fill="both", expand=True)

        self.map_mode_frame = tk.Frame(self.root, bg="#1A1A1A")
        self.map_mode_frame.grid(row=1, column=0, columnspan=2, padx=10, pady=5, sticky="we")
        self.map_mode_frame.grid_columnconfigure(0, weight=1)

        self.map_mode_label = tk.Label(self.map_mode_frame, text="", font=("Helvetica", 12, "bold"), bg="#1A1A1A", fg="#CC0000", anchor="center")
        self.map_mode_label.grid(row=0, column=0, sticky="we")

        bottom_frame = tk.Frame(self.root, bg="#1A1A1A")
        bottom_frame.grid(row=2, column=0, columnspan=2, sticky="we")
        bottom_frame.grid_columnconfigure(0, weight=1)
        bottom_frame.grid_columnconfigure(1, weight=1)

        self.status = tk.Label(bottom_frame, text="⏳ 接続待機中...", anchor="w", bg="#1A1A1A", fg="#CC0000")
        self.status.grid(row=0, column=0, sticky="we")

        self.debug_check = tk.Checkbutton(bottom_frame, text="デバッグモード", variable=self.is_debug, 
                                        bg="#1A1A1A", fg="#CC0000", selectcolor="#000000",
                                        command=self.toggle_debug)
        self.debug_check.grid(row=0, column=1, sticky="e")

        self.root.grid_rowconfigure(0, weight=1)
        self.root.grid_columnconfigure(0, weight=1)
        self.root.grid_columnconfigure(1, weight=1)

    def set_status(self, msg: str):
        self.status.config(text=msg)

    def update_map_mode_info(self, map_name: str, mode_name: str):
        self.map_mode_label.config(text=f"マップ: {map_name} | モード: {mode_name}")

    def show_terror(self, info: str, achv: str):
        self.info_box.config(state="normal")
        self.achv_box.config(state="normal")

        self.info_box.delete("1.0", tk.END)
        self.info_box.insert(tk.END, info)
        self.info_box.see(tk.END)

        self.achv_box.delete("1.0", tk.END)
        self.achv_box.insert(tk.END, achv)
        self.achv_box.see(tk.END)

        self.info_box.config(state="disabled")
        self.achv_box.config(state="disabled")
        
    def append_terror(self, name: str, info: str, achv: str):
        self.info_box.config(state="normal")
        self.achv_box.config(state="normal")
        
        # 既存のテキストに追記
        new_info = f"\n\n=== {name} ===\n\n{info}\n"
        new_achv = f"\n\n=== {name} ===\n\n{achv}\n"
        
        self.info_box.insert(tk.END, new_info)
        self.achv_box.insert(tk.END, new_achv)
        
        self.info_box.see(tk.END)
        self.achv_box.see(tk.END)

        self.info_box.config(state="disabled")
        self.achv_box.config(state="disabled")


    def toggle_debug(self):
        if self.is_debug.get():
            if not self.log_window or not self.log_window.winfo_exists():
                self.create_log_window()
            self.log_window.deiconify()
        else:
            if self.log_window and self.log_window.winfo_exists():
                self.log_window.withdraw()
        
        if self.client:
            self.client.is_debug_mode = self.is_debug.get()
            print(f"デバッグモードが {'オン' if self.is_debug.get() else 'オフ'} になりました。")
            if 'stdout_redirector' in globals():
                stdout_redirector.log_enabled = self.is_debug.get()

    def create_log_window(self):
        self.log_window = tk.Toplevel(self.root)
        self.log_window.title("アプリケーションログ")
        self.log_window.geometry("600x400")
        self.log_window.configure(bg="#1A1A1A")
        
        self.log_box = ScrolledText(
            self.log_window,
            wrap="word",
            bg="#000000",
            fg="#00CC00",
            insertbackground="#00CC00"
        )
        self.log_box.pack(expand=True, fill="both")
        
        if 'stdout_redirector' in globals():
            stdout_redirector.log_box = self.log_box


    def set_client(self, client):
        self.client = client
        
# ==========================
# WebSocket クライアント
# ==========================
class ToNClient:
    def __init__(self, window: TerrorWindow):
        self.window = window
        self.is_fog = False
        self.is_debug_mode = False
        self.map_name = "不明"
        self.mode_name = "不明"

    async def connect(self):
        while True:
            try:
                print("WebSocketに接続を試行中...")
                async with websockets.connect(WS_URL) as ws:
                    self.window.set_status("✅ 接続済み")
                    print("✅ 接続に成功しました。")
                    async for message in ws:
                        data = json.loads(message)
                        if self.is_debug_mode:
                            print(f"受信データ: {json.dumps(data, indent=2)}")
                        await self.handle_message(data)
            except Exception as e:
                self.window.set_status(f"⚠ 接続エラー: {e}")
                print(f"⚠ 接続エラー: {e}")
                print("5秒後に再接続を試行します...")
                await asyncio.sleep(5)

    async def handle_message(self, data):
        if data.get("Type") == "ROUND_TYPE":
            if data.get("Name") == "Fog":
                self.is_fog = True
                self.mode_name = "Fog"
            elif data.get("Name") in ["Bloodbath", "Midnight"]:
                self.mode_name = data.get("Name")
                print(f"ラウンドタイプ: {self.mode_name} - 複数のテラーが出現します。")
                self.window.show_terror("情報", "複数のテラーが出現します...", "")
            elif data.get("Name") == "Intermission":
                self.mode_name = "ラウンド終了"
            
            print(f"ラウンドタイプ: {self.mode_name}")
            self.window.update_map_mode_info(self.map_name, self.mode_name)

        elif data.get("Type") == "LOCATION":
            self.map_name = data.get("Name", "不明")
            print(f"マップ名: {self.map_name}")
            self.window.update_map_mode_info(self.map_name, self.mode_name)
        
        elif data.get("Type") == "TERRORS":
            if data.get("Command") in [0, 1]:
                names = data.get("Names", [])
                if names:
                    print(f"ゲーム開始: Terrorは {', '.join(names)} です。")
                    
                    if len(names) > 1:
                        self.window.show_terror("", "")
                        for name in names:
                            self.fetch_and_show_and_append(name)
                    else:
                        self.fetch_and_show(names[0])
                    
    def fetch_and_show(self, name: str):
        wiki_name = TERROR_NAME_MAPPING.get(name, name)
        
        print(f"Terror {name} の情報を取得中...")
        info = fetch_terror_info(wiki_name)
        achv = fetch_terror_achievement(wiki_name)
        
        info_text = f"=== {name} ===\n\n{info}\n"
        achv_text = f"=== {name} ===\n\n{achv}\n"
        self.window.show_terror(info_text, achv_text)
        print("情報取得完了。")
        
    def fetch_and_show_and_append(self, name: str):
        wiki_name = TERROR_NAME_MAPPING.get(name, name)
        
        print(f"Terror {name} の情報を取得中...")
        info = fetch_terror_info(wiki_name)
        achv = fetch_terror_achievement(wiki_name)
        self.window.append_terror(name, info, achv)
        print("情報取得完了。")

# ==========================
# メイン
# ==========================
def main():
    global stdout_redirector
    original_stdout = sys.stdout
    stdout_redirector = LogOutput(original_stdout)
    sys.stdout = stdout_redirector

    root = tk.Tk()
    window = TerrorWindow(root)
    client = ToNClient(window)
    window.set_client(client)

    try:
        def start_loop():
            asyncio.run(client.connect())
        
        threading.Thread(target=start_loop, daemon=True).start()
        root.mainloop()
    except Exception as e:
        sys.stdout = original_stdout
        print(f"アプリケーションでエラーが発生しました: {e}")
    finally:
        sys.stdout = original_stdout

if __name__ == "__main__":
    main()