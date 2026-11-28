# photo-to-video: 複数の写真から動画を生成するツール

介護・障がい・保育などの施設で撮りためた写真（行事、日常の様子、施設紹介）から、
キャプションと BGM 付きのスライドショー動画（MP4）を 1 コマンドで作るための Python スクリプトです。
インストールするのは Python と ffmpeg だけで、追加ライブラリは不要です。

同じフォルダの `requirements.md` に、このスクリプトを核にした「専用アプリ」の要件定義（MECE 構成）を置いています。

## 必要なもの

| 項目 | 内容 |
| --- | --- |
| Python | 3.9 以上 |
| ffmpeg | 6.x 推奨（libx264、aac、drawtext が有効なビルド。公式配布版・Homebrew 版・apt 版はいずれも可） |
| 日本語フォント | Noto Sans CJK、IPA ゴシック、メイリオ、ヒラギノなど。未指定でも代表的な場所を自動探索します |

ffmpeg の導入例

```
# macOS
brew install ffmpeg
# Ubuntu / Debian
sudo apt install ffmpeg fonts-noto-cjk
# Windows
winget install Gyan.FFmpeg
```

## 使い方

```
# フォルダ内の写真をファイル名順に 4 秒ずつ、フェードで繋いで 1920x1080 の動画に
python3 photo2video.py ./photos -o out.mp4

# 縦長（Instagram リール / TikTok 向け）、BGM とタイトル付き
python3 photo2video.py ./photos -o out.mp4 --preset portrait \
    --bgm music.mp3 --title "〇〇苑 夏祭り 2026" --ending "ご参加ありがとうございました"

# キャプションを 1 行 1 枚のテキストで一括指定（空行はキャプションなし）
python3 photo2video.py ./photos -o out.mp4 --captions-file captions.txt

# JSON 設定で写真ごとの秒数・キャプションを細かく指定
python3 photo2video.py --config project.json -o out.mp4

# 実行せずに ffmpeg コマンドだけ確認
python3 photo2video.py ./photos --dry-run
```

JSON 設定ファイルの例は `sample_project.json` を参照してください。
コマンドライン引数、JSON、既定値の順に優先されます。

## 主なオプション

| オプション | 既定値 | 説明 |
| --- | --- | --- |
| `--preset` | landscape | landscape 1920x1080 / portrait 1080x1920 / square 1080x1080 / hd 1280x720 |
| `--size` | なし | 解像度を直接指定（例 1920x1080） |
| `--duration` | 4 | 1 枚あたりの表示秒数（トランジション時間を含む） |
| `--transition` | fade | none / fade / dissolve / wipeleft / slideleft / circleopen など ffmpeg xfade の名称 |
| `--transition-duration` | 1.0 | トランジション秒数 |
| `--kenburns` | alternate | none / in / out / alternate（ズームイン・アウトを交互） |
| `--kenburns-zoom` | 1.15 | ズーム最大倍率 |
| `--title` `--ending` | なし | 冒頭・末尾の文字カード |
| `--bgm` `--bgm-volume` | なし / 0.7 | BGM ファイルと音量。動画の長さに合わせて自動ループし、フェードアウトします |
| `--captions-file` | なし | キャプション一覧テキスト（1 行 = 写真 1 枚。行中の `\n` で 2 行目に改行） |
| `--caption-position` | bottom | bottom / top / center |
| `--caption-color` | white | キャプション文字色（white、yellow、0xFFCC00 など） |
| `--no-caption-box` | 帯あり | 背景の半透明の帯を付けない |
| `--caption-box-color` | black@0.45 | 帯の色と透過度 |
| `--caption-animation` | fade | none / fade / slide_up（下から浮き上がる）/ scroll（右から左へ流れるテロップ） |
| `--caption-fade` | 0.5 | フェードイン・アウトの秒数 |
| `--font` | 自動探索 | 日本語フォントファイル。環境変数 PHOTO2VIDEO_FONT でも指定可 |
| `--crf` | 20 | 画質。15 で高画質・大容量、28 で低画質・小容量 |
| `--background` | black | 写真の縦横比が合わないときの余白色 |

## 文字を自由な位置に複数入れる（JSON の texts）

1 枚の写真に複数の文字を、位置・大きさ・色・動き・表示タイミングを変えて入れられます。

```json
{"path": "photos/03.jpg", "duration": 5,
 "texts": [
   {"text": "焼きそば屋台", "x": "left", "y": "top", "size": 64, "animation": "slide_up"},
   {"text": "ボランティアの皆さんに感謝", "x": "right", "y": "bottom",
    "color": "yellow", "box": false, "start": 1.5, "animation": "fade"},
   {"text": "速報：来場者 120 名", "x": "center", "y": "80%",
    "animation": "scroll", "box_color": "red@0.6"}
 ]}
```

| キー | 内容 |
| --- | --- |
| `text` | 表示する文字。`\n` で改行 |
| `x` `y` | 位置。left / center / right、top / center / bottom、ピクセル数（120）、割合（"10%"） |
| `size` | 文字サイズ（px）。省略時は解像度から自動計算 |
| `color` | 文字色 |
| `box` `box_color` | 帯の有無と色 |
| `animation` | none / fade / slide_up / scroll |
| `fade` | フェード秒数 |
| `start` `end` | 表示する区間（その写真の先頭からの秒数）。省略時は写真の表示中ずっと |

`caption` は「中央下に帯付きで 1 つ」の簡易指定で、`texts` と併用できます。

## 仕組み

1. 各写真を目標解像度の 2 倍にレターボックス収納し、`zoompan` でゆっくりズームする映像クリップにします（2 倍にするのはズーム時のガタつきを抑えるためです）。
2. 文字は `drawtext` フィルタで描画します。文字はテキストファイル経由で渡すため、記号や改行を含む日本語でも問題ありません。フェードは `alpha` 式、浮き上がりとテロップは `y` `x` の時間式、表示区間は `enable` で実現しています。
3. クリップ同士を `xfade` フィルタで重ねて繋ぎます（none のときは `concat`）。
4. BGM は無限ループ入力を動画の長さで切り、フェードイン・アウトを付けて AAC で合成します。
5. H.264（libx264）、yuv420p、faststart で書き出すため、スマートフォン、LINE、YouTube、PowerPoint にそのまま使えます。

## 動作確認

このリポジトリでは ffmpeg 6.1.1、Python 3.12、Unifont-JP フォントの環境で、
5 枚の写真（横長・縦長・正方形の混在）、タイトル、キャプション、BGM、3 種類のプリセットで生成できることを確認しています。

## 制限事項

- HEIC（iPhone の既定形式）は ffmpeg のビルドによっては読めません。その場合は iPhone 側の設定を「互換性優先」にするか、事前に JPEG に変換してください。
- 写真 1 枚あたりの処理時間は 1080p で 1〜2 秒程度です（CPU 性能に依存）。
- 利用者やご家族が写った写真を外部に公開する場合は、肖像権と個人情報保護の観点から事前の同意取得が必要です。詳細は `requirements.md` のセキュリティ・コンプライアンス要件を参照してください。
