# ToN Terror Infomation

VRChat の Terrors of Nowhere（ToN）で、出現したテラーの性能と実績条件を
[ToN 日本語 Wiki](https://wikiwiki.jp/ton_jp/) から取得して表示するツールです。
ToNSaveManager の WebSocket API からテラー名を受け取って動きます。

表示先は3つあり、同時に使えます。

| 表示先 | 用途 | 必要なもの |
|---|---|---|
| デスクトップ画面 | 通常のプレイ | なし |
| Web オーバーレイ `/stream` | 配信（OBS） | なし |
| Web オーバーレイ `/vr` | VR（ウィンドウ取り込み） | XSOverlay / OVR Toolkit / Desktop+ など |
| SteamVR 手首オーバーレイ | VR（直接表示） | SteamVR（PCVR）と追加ライブラリ |

## 使い方

1. ToNSaveManager を起動し、WebSocket API を有効にする（ポート 11398）
2. 依存ライブラリを入れて起動する

```bash
pip install -r requirements.txt
```

```bash
python Application.py
```

初回起動時に、同じフォルダへ `settings.json` が作られます。

## 配信で使う（OBS）

1. アプリの「配信用URLをコピー」を押す（`http://127.0.0.1:11399/stream`）
2. OBS で「ソースを追加 → ブラウザ」を選び、URL に貼り付ける
3. 幅 900、高さ 700 程度にして、画面の端に配置する

- 背景は透過です。ラウンドの外では自動で非表示になります。
- URL の後ろにパラメータを付けると、表示を調整できます。

| パラメータ | 意味 | 既定値 |
|---|---|---|
| `scale` | 全体の拡大率 | `1` |
| `lines` | テラー1体あたりの特性の行数 | `3`（VR は `4`） |
| `achv` | 実績を出すか（`1` / `0`） | `0`（VR は `1`） |
| `hideidle` | ラウンド外は隠すか（`1` / `0`） | `1`（VR は `0`） |
| `side` | `right` で右寄せ | `left` |

例：`http://127.0.0.1:11399/stream?scale=1.3&side=right`

色やフォントは、OBS のブラウザソースの「カスタム CSS」で上書きできます。
例：`:root { --accent: #8A5CFF; }`

## VR で使う

### A. ウィンドウ取り込み（かんたん）

1. アプリの「VR表示を開く」を押す（`http://127.0.0.1:11399/vr` がブラウザで開きます）
2. XSOverlay / OVR Toolkit / Desktop+ など（SteamVR 上で動くウィンドウ取り込みツール）で、そのブラウザのウィンドウを取り込み、手首や視界の端に固定する

アドレスバーのない小さなウィンドウにしたい場合は、Chrome または Edge のアプリモードが便利です（コマンドプロンプトで実行）。

```bash
start msedge --app=http://127.0.0.1:11399/vr --window-size=480,600
```

### B. SteamVR の手首オーバーレイ（ほかのツール不要・PCVR のみ）

1. 追加ライブラリを入れる

```bash
pip install -r requirements-vr.txt
```

2. `settings.json` の `steamvr_overlay.enabled` を `true` にして、アプリを起動する
3. SteamVR が起動していれば、左手のコントローラーの上に表示されます（SteamVR は後から起動しても構いません）

位置は `settings.json` で調整します。

| 項目 | 意味 |
|---|---|
| `hand` | `left` / `right` |
| `width_m` | 表示の幅（メートル） |
| `position` | コントローラーから見た位置 `[x, y, z]`（メートル。+z が手前＝手首側） |
| `pitch_deg` | 傾き（`-90` でコントローラーの上に寝かせて上向き） |
| `show_when_idle` | ラウンド外も表示するか |
| `max_info_lines` / `show_achievements` | 表示する量 |

> コントローラーの種類によって、向きが異なります。見づらい場合は、`pitch_deg` と `position` を少しずつ変えてください。

## 表示する項目の優先順位

オーバーレイでは、特性の表のうち `settings.json` の `summary_keys` に前方一致する項目を先に表示します
（既定値：`速度` → `スタン` → `対処` → `特性`）。
Wiki の表の項目名に合わせて変更してください。

## exe 化（PyInstaller）

```bash
pyinstaller --noconsole --onefile --icon EXEICON.ico --add-data "overlay;overlay" Application.py
```

- `--add-data` の区切り文字は、Windows では `;`、macOS / Linux では `:` です。
- `settings.json` は exe と同じフォルダに作られます。

## 注意

- テラー情報の出典は [Terrors of Nowhere 日本語 Wiki](https://wikiwiki.jp/ton_jp/) です。
- Web オーバーレイは、このPCの中（127.0.0.1）からしか見えません。
