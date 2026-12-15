# Daiku Editor 開発者向け

[English](DEVELOPMENT.md) | **日本語**

利用者向けの説明は [README.ja.md](README.ja.md)、機能の一覧は [FEATURES.ja.md](FEATURES.ja.md) を参照してください。

Daiku Editor の開発には AI を利用しています。仕様の決定と実際の Minecraft での動作確認は作者が行っています。

## ソースから実行

Python 3.13 をインストールし、初回は必要なライブラリを `.venv` に入れてから `run.bat` を実行します。

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install pygame PyOpenGL PyOpenGL-accelerate nbtlib numpy
run.bat
```

コードは `src/daiku` にあります（Python パッケージ名は `daiku`。0.1.0 の前までは `mcedit` でした）。起動点は `daiku.pygame_app:main` です。

## 配布パッケージの作り方

`.venv` に上記ライブラリと PyInstaller を入れてから、ビルドスクリプトを実行します。

```powershell
.venv\Scripts\python.exe -m pip install pyinstaller
```

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

`dist\DaikuEditor\`（exe と DLL 一式、ライセンス文書、利用者向けの文書）と `dist\DaikuEditor-<版>-alpha-win64.zip` ができます。pygame/SDL を差し替え可能な DLL のまま同梱するため（LGPL）、1ファイル exe ではなくフォルダ形式です。

- `packaging\daiku_editor.spec`：PyInstaller の設定
- `packaging\launcher.py`：exe の起動点（エラー時の `daiku-editor-error.log`、異常終了時の `daiku-editor-crash.log`）
- `packaging\version_info.txt`：exe のバージョン情報
- `packaging\*.txt` / `packaging\*.html`：同梱する利用者向けの文書（英語版と日本語版）

ビルドの動作確認は、ワールドの**コピー**を指定して次のように行えます（開いて描画し、画像を保存して終了します）。

```powershell
$env:DAIKU_SMOKE_WORLD="C:\path\to\copy_of_world"; $env:DAIKU_SMOKE_IMAGE="$env:TEMP\smoke.png"; Start-Process dist\DaikuEditor\DaikuEditor.exe -Wait; Get-Content "$env:TEMP\smoke.txt"
```

## 環境変数

| 名前 | 内容 |
| --- | --- |
| `DAIKU_MINECRAFT_JAR` | テクスチャ・ブロック一覧に使う Minecraft クライアントの JAR（既定は `%APPDATA%\.minecraft\versions\1.21.11\1.21.11.jar`、なければ入っている 1.18 以降で最新の版） |
| `DAIKU_SETTINGS_DIR` | 設定フォルダ（既定は `%APPDATA%\DaikuEditor`）。テストでは必ず使い捨てのフォルダを指定する |
| `DAIKU_SMOKE_WORLD` / `DAIKU_SMOKE_IMAGE` | パッケージ版の動作確認（上記） |

旧称の `MCEDIT_*`（`MCEDIT_MINECRAFT_JAR` など）も、同じ意味でそのまま使えます。設定フォルダは、旧フォルダ `%APPDATA%\MCEditNext` があり新しいフォルダがまだないとき、初回起動時に丸ごとコピーして引き継ぎます（`daiku/recent.py`）。

## 内部の構成メモ

- 対応バージョン：1.6～1.21.11（`daiku/versions.py`）。ブロック一覧はワールドと同じバージョンの JAR（`.minecraft/versions/<版>/<版>.jar` の blockstates）から作り、ない場合は 1.21.11 の一覧と、ランチャーで起動を促す表示
- 1.17 以前（Anvil `.mca`）のワールドは `daiku/world/legacy_chunks.py` が 1.18 の形のビューに読み込み、保存時に元の形式へ書き戻す（編集していないブロック・セクションはそのまま）
  - 1.13～1.17：Level.Sections の Palette / BlockStates（1.16 より前は long をまたぐ詰め方）、数値バイオーム（1.15 から3D）、TileEntities、1.17 より前は Entities もチャンク内。ブロック名は今の名前（grass → short_grass、sign → oak_sign、塀の接続、大釜など）に直し、保存時に戻す。1.14 以降は isLightOn = 0 でゲームに光を計算させる
  - 1.2～1.12：Blocks / Add / Data の数値 ID。各セクションのパレットが元の id:data を覚えているので、編集していないブロックは元の値のまま。編集したブロックはゲームの 1.13 変換表（1.21.11 の JAR から読み込み）の逆引き。Forge の MOD ブロックは level.dat の登録名で表示して保持
  - 1.13 以前は光をチャンクに持つため、保存時に編集したチャンクと周りのチャンクの空の光・ブロックの光を計算（`daiku/world/lighting.py`）。HeightMap も計算し直し、1.12 以前は LightPopulated = 0 でゲームにも確認させる
  - Mob フィルターはそのバージョンの ID（1.11 より前は "Cow" など）で書き込み、貼り付けた Mob の UUID は 1.16 より前は UUIDMost / UUIDLeast
  - 1.12 以前のベッドの色・旗の色・頭の種類・植木鉢の植物・音符ブロックの音程はブロックエンティティ（1.6 の植木鉢はデータ値）から表示し、編集したときはそのブロックエンティティも書く
- ブロックエンティティは、コピーで 1.21.11 の形式に、貼り付けで貼り付け先のバージョンの形式に変換（`daiku/formats/block_entity_versions.py`）。`.schem` / `.litematic` / `.nbt` も、書き出しはファイルのバージョンの形式、読み込みは今の形式。コピーしたタグの元の形は内部タグ `mcedit_next:original` に保持（互換のため名前は変えない）
- エンティティも同様に変換：ID（1.11 より前の "EntityHorse" + Type、Skeleton の SkeletonType など）、装備とドロップ率（equipment ↔ HandItems / ArmorItems ↔ 1.8 の Equipment）、鞍、ステータス効果、名前、額縁・絵画の向きと位置、村人の職業、飼い主の UUID、乗っている Mob
- 言語：UI は英語の文言を `daiku/data/lang/<コード>.json`（`%APPDATA%\DaikuEditor\lang` で上書き・追加可）で描画時に翻訳（`daiku/i18n.py`）。ブロック・Mob・バイオーム・ポーション効果の名前はゲームの言語ファイル（en_us は JAR、他は `.minecraft/assets` の言語データ）から表示（`daiku/game_names.py`）。日本語フォントにない記号（▸ ◀ など）は Segoe UI Symbol で描く
- 同時編集の抑止は `session.lock` で行う

## 文書の分担

英語版が正（`*.md`）、日本語版は `*.ja.md`。内容を変えるときは両方を更新する。

- `README.md` / `README.ja.md`：利用者向けの表紙（できること・導入・使い方・保存場所）。配布物に同梱
- `FEATURES.md` / `FEATURES.ja.md`：機能の詳細な一覧。新しい機能はここに追記する。配布物に同梱
- `DEVELOPMENT.md` / `DEVELOPMENT.ja.md`：このファイル。配布物には入れない
- 同梱の利用者向け文書（`packaging\`）：英語版 `Read Me First.txt` / `How to Report Bugs.txt` / `Guide.html`、日本語版 `はじめにお読みください.txt` / `不具合の報告方法.txt` / `操作ガイド.html`
