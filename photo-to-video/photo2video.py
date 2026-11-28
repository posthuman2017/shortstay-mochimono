#!/usr/bin/env python3
"""
photo2video.py - 複数の写真から1本の動画（MP4）を生成するコマンドラインツール

依存: Python 3.9 以上 と ffmpeg（libx264 / aac / drawtext が有効なビルド）
      Python の追加ライブラリは不要です。

主な機能
  - 写真を指定解像度（横長 / 縦長 / 正方形）にレターボックス収納
  - Ken Burns（ゆっくりズーム）効果
  - 写真間のトランジション（fade / dissolve / wipeleft / slideleft / circleopen など）
  - 写真ごとのキャプション、タイトルカード、エンドカード（日本語フォント対応）
  - BGM の付与（自動ループ、フェードイン・アウト、音量調整）
  - JSON 設定ファイルによる写真ごとの表示秒数・キャプション指定

使い方の例
  # フォルダ内の写真をファイル名順に 4 秒ずつ、フェードで繋いで 1080p 動画に
  python3 photo2video.py ./photos -o out.mp4

  # 縦長（SNS 向け）、ズーム効果あり、BGM 付き、タイトル付き
  python3 photo2video.py ./photos -o out.mp4 --preset portrait --kenburns alternate \
      --bgm music.mp3 --title "〇〇苑 夏祭り 2026"

  # JSON 設定で写真ごとにキャプションや秒数を細かく指定
  python3 photo2video.py --config project.json -o out.mp4

JSON 設定ファイルの例（project.json）
  {
    "images": [
      {"path": "photos/01.jpg", "caption": "開会のあいさつ", "duration": 5},
      {"path": "photos/02.jpg", "caption": "盆踊り"},
      {"path": "photos/03.jpg",
       "texts": [
         {"text": "焼きそば屋台", "x": "left", "y": "top", "size": 56, "animation": "slide_up"},
         {"text": "ボランティアの皆さんに感謝", "x": "right", "y": "bottom",
          "color": "yellow", "box": false, "start": 1.0, "animation": "fade"}
       ]}
    ],
    "title": "〇〇苑 夏祭り 2026",
    "ending": "ご参加ありがとうございました",
    "bgm": "music/summer.mp3",
    "bgm_volume": 0.6,
    "preset": "landscape",
    "duration": 4,
    "transition": "fade",
    "transition_duration": 1.0,
    "kenburns": "alternate",
    "fps": 30
  }

文字（texts）の各項目で指定できるキー
  text       表示する文字。\n で改行
  x, y       位置。left / center / right、top / center / bottom、ピクセル数（120）、割合（"10%"）
  size       文字サイズ（px）。省略時は解像度から自動
  color      文字色（white、yellow、0xFFCC00 など）
  box        背景の帯を付けるか（true / false）
  box_color  帯の色と透過（black@0.45 など）
  animation  none / fade / slide_up / scroll（右から左へ流れるテロップ）
  fade       フェードイン・アウトの秒数（animation が fade / slide_up のとき）
  start, end 文字を表示する区間（その写真の先頭からの秒数）。省略時は写真の表示中ずっと
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# 定数
# ---------------------------------------------------------------------------

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic"}

PRESETS = {
    "landscape": (1920, 1080),  # YouTube / PC 表示向け 16:9
    "portrait": (1080, 1920),   # Instagram リール / TikTok 向け 9:16
    "square": (1080, 1080),     # Instagram フィード向け 1:1
    "hd": (1280, 720),          # 容量を抑えたい場合
}

# ffmpeg の xfade フィルタが受け付けるトランジション名（代表的なもの）
TRANSITIONS = [
    "none", "fade", "fadeblack", "fadewhite", "dissolve",
    "wipeleft", "wiperight", "wipeup", "wipedown",
    "slideleft", "slideright", "slideup", "slidedown",
    "circleopen", "circleclose", "smoothleft", "smoothright",
    "radial", "pixelize", "hblur", "zoomin",
]

KENBURNS_MODES = ["none", "in", "out", "alternate"]

TEXT_ANIMATIONS = ["none", "fade", "slide_up", "scroll"]

# 日本語を表示できるフォントの探索候補（上から順に探す）
FONT_CANDIDATES = [
    # ユーザーが環境変数で指定したもの
    os.environ.get("PHOTO2VIDEO_FONT", ""),
    # Linux
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKjp-Regular.otf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/ipafont-gothic/ipagp.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/unifont/unifont_jp.otf",
    # macOS
    "/System/Library/Fonts/ヒラギノ角ゴシック W4.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
    # Windows
    "C:/Windows/Fonts/meiryo.ttc",
    "C:/Windows/Fonts/YuGothM.ttc",
    "C:/Windows/Fonts/msgothic.ttc",
]


# ---------------------------------------------------------------------------
# データ構造
# ---------------------------------------------------------------------------

@dataclass
class Photo:
    path: Path
    caption: str = ""
    duration: Optional[float] = None  # None のときは全体設定の duration を使う
    texts: list[dict] = field(default_factory=list)  # 自由配置の文字（JSON の texts）


@dataclass
class Project:
    images: list[Photo]
    output: Path
    width: int = 1920
    height: int = 1080
    fps: int = 30
    duration: float = 4.0            # 1 枚あたりの表示秒数（トランジション込み）
    transition: str = "fade"
    transition_duration: float = 1.0
    kenburns: str = "alternate"
    kenburns_zoom: float = 1.15      # ズームの最大倍率
    title: str = ""
    ending: str = ""
    card_duration: float = 3.0       # タイトル / エンドカードの表示秒数
    card_color: str = "0x1f2937"     # カードの背景色
    bgm: Optional[Path] = None
    bgm_volume: float = 0.7
    font: Optional[Path] = None
    font_size: int = 0               # 0 のときは解像度から自動計算
    caption_position: str = "bottom" # bottom / top / center
    caption_color: str = "white"
    caption_box: bool = True
    caption_box_color: str = "black@0.45"
    caption_animation: str = "fade"  # none / fade / slide_up / scroll
    caption_fade: float = 0.5        # フェード秒数
    crf: int = 20                    # 画質（小さいほど高画質・大容量）
    background: str = "black"        # レターボックスの余白色
    extra_outputs: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# ユーティリティ
# ---------------------------------------------------------------------------

def die(msg: str, code: int = 1) -> None:
    print(f"エラー: {msg}", file=sys.stderr)
    sys.exit(code)


def find_ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        die("ffmpeg が見つかりません。https://ffmpeg.org/ からインストールし、PATH に追加してください。")
    return exe


def find_font(explicit: Optional[Path]) -> Optional[Path]:
    if explicit:
        if explicit.exists():
            return explicit
        die(f"フォントファイルが見つかりません: {explicit}")
    for cand in FONT_CANDIDATES:
        if cand and Path(cand).exists():
            return Path(cand)
    return None


def collect_images(inputs: list[str]) -> list[Photo]:
    """ファイル / フォルダの混在リストから、画像ファイルをファイル名順に集める"""
    photos: list[Photo] = []
    for item in inputs:
        p = Path(item)
        if p.is_dir():
            files = sorted(
                (f for f in p.iterdir() if f.suffix.lower() in IMAGE_EXTS and f.is_file()),
                key=lambda f: f.name.lower(),
            )
            photos.extend(Photo(path=f) for f in files)
        elif p.is_file():
            photos.append(Photo(path=p))
        else:
            die(f"入力が見つかりません: {item}")
    return photos


def ff_path(p: Path) -> str:
    """ffmpeg フィルタ内で使うパスのエスケープ（Windows のドライブ文字の ':' など）"""
    s = str(p).replace("\\", "/")
    return s.replace(":", "\\:").replace("'", "\\'")


def fmt(x: float) -> str:
    return f"{x:.3f}".rstrip("0").rstrip(".")


# ---------------------------------------------------------------------------
# フィルタグラフの組み立て
# ---------------------------------------------------------------------------

def _pos_expr(value, axis: str, margin: int) -> str:
    """位置指定（left/center/right/top/bottom、px、%）を drawtext の x/y 式に変換する"""
    full, size = ("w", "text_w") if axis == "x" else ("h", "text_h")
    v = str(value).strip().lower()
    if v in ("left", "top"):
        return f"{margin}"
    if v == "center":
        return f"({full}-{size})/2"
    if v in ("right", "bottom"):
        return f"{full}-{size}-{margin}"
    if v.endswith("%"):
        return f"{full}*{float(v[:-1]) / 100:.4f}"
    try:
        return str(int(float(v)))
    except ValueError:
        die(f"文字の位置指定が不正です: {value}（left/center/right/top/bottom、ピクセル数、% のいずれか）")
        return "0"


def text_overlay_filter(spec: dict, textfile: Path, font: Optional[Path],
                        w: int, h: int, clip_dur: float, default_size: int) -> str:
    """1 つの文字要素を描画する drawtext フィルタを組み立てる。
    文字は textfile 経由で渡すことでエスケープ問題を避ける。
    t（秒）はクリップ先頭を 0 とする時刻。"""
    margin = int(h * 0.05)
    size = int(spec.get("size") or default_size)
    anim = spec.get("animation", "none") or "none"
    if anim not in TEXT_ANIMATIONS:
        die(f"animation は {', '.join(TEXT_ANIMATIONS)} のいずれかを指定してください: {anim}")
    fade = float(spec.get("fade", 0.5) or 0)
    start = float(spec.get("start", 0) or 0)
    end = spec.get("end")
    end = float(end) if end is not None else clip_dur
    if end <= start:
        die(f"文字の表示区間が不正です（start={start}, end={end}）: {spec.get('text', '')[:20]}")
    shown = end - start
    fade = max(0.0, min(fade, shown / 2))
    # t をこの文字の表示開始からの相対時刻に直した式
    tt = f"(t-{fmt(start)})"

    x_expr = _pos_expr(spec.get("x", "center"), "x", margin)
    y_expr = _pos_expr(spec.get("y", "bottom"), "y", margin)
    alpha_expr = None

    if anim in ("fade", "slide_up") and fade > 0:
        alpha_expr = (f"if(lt({tt},{fmt(fade)}),{tt}/{fmt(fade)},"
                      f"if(gt({tt},{fmt(shown - fade)}),({fmt(shown)}-{tt})/{fmt(fade)},1))")
    if anim == "slide_up":
        rise = int(h * 0.04)
        slide = fmt(max(fade, 0.3))
        y_expr = f"({y_expr})+{rise}*(1-min({tt}/{slide},1))"
    if anim == "scroll":
        # 右端から現れて左端へ抜けるテロップ。表示区間全体で 1 往路
        x_expr = f"w-(w+text_w)*{tt}/{fmt(shown)}"

    parts = [
        f"textfile='{ff_path(textfile)}'",
        f"fontsize={size}",
        f"fontcolor={spec.get('color', 'white') or 'white'}",
        f"x='{x_expr}'",
        f"y='{y_expr}'",
        "line_spacing=8",
    ]
    if font:
        parts.append(f"fontfile='{ff_path(font)}'")
    if spec.get("box", True):
        parts += ["box=1", f"boxcolor={spec.get('box_color', 'black@0.45') or 'black@0.45'}",
                  f"boxborderw={max(8, size // 3)}"]
    if alpha_expr:
        parts.append(f"alpha='{alpha_expr}'")
    if start > 0 or end < clip_dur:
        parts.append(f"enable='between(t,{fmt(start)},{fmt(end)})'")
    return "drawtext=" + ":".join(parts)


def photo_filter(idx: int, pj: Project, frames: int, kb_mode: str) -> str:
    """1 枚の写真を、指定解像度・フレーム数の映像クリップにするフィルタ列"""
    w, h = pj.width, pj.height
    # ズーム時のジッタ（ガタつき）を抑えるため、いったん 2 倍の解像度に収納してから zoompan する
    big_w, big_h = w * 2, h * 2
    chain = [
        f"scale={big_w}:{big_h}:force_original_aspect_ratio=decrease:flags=lanczos",
        f"pad={big_w}:{big_h}:(ow-iw)/2:(oh-ih)/2:color={pj.background}",
        "setsar=1",
    ]
    z_max = pj.kenburns_zoom
    if kb_mode == "in":
        z_expr = f"min(1+({z_max}-1)*on/{frames},{z_max})"
    elif kb_mode == "out":
        z_expr = f"max({z_max}-({z_max}-1)*on/{frames},1)"
    else:
        z_expr = "1"
    chain.append(
        f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        f":d={frames}:s={w}x{h}:fps={pj.fps}"
    )
    chain.append("format=yuv420p")
    return ",".join(chain)


def card_filter(pj: Project, frames: int) -> str:
    """単色背景カード（タイトル / エンド）用。入力は color ソース"""
    return f"trim=end_frame={frames},setpts=PTS-STARTPTS,format=yuv420p"


def build_command(pj: Project, ffmpeg: str, workdir: Path) -> tuple[list[str], float]:
    """ffmpeg コマンドライン全体と、動画の総秒数を返す"""
    w, h = pj.width, pj.height
    font = find_font(pj.font)
    font_size = pj.font_size or max(28, int(min(w, h) * 0.045))
    card_font_size = int(font_size * 1.6)

    use_xfade = pj.transition != "none" and pj.transition_duration > 0
    td = pj.transition_duration if use_xfade else 0.0

    # ---- クリップ一覧（タイトルカード → 写真 → エンドカード）----
    # 各要素: (種類, Photo or None, 秒数, テキスト)
    clips: list[tuple[str, Optional[Photo], float, str]] = []
    if pj.title:
        clips.append(("card", None, pj.card_duration, pj.title))
    for ph in pj.images:
        clips.append(("photo", ph, ph.duration or pj.duration, ph.caption))
    if pj.ending:
        clips.append(("card", None, pj.card_duration, pj.ending))
    if not clips:
        die("動画にする写真がありません。")

    for kind, ph, dur, _ in clips:
        if use_xfade and dur <= td:
            die(f"表示秒数({dur}s)がトランジション秒数({td}s)以下です: "
                f"{ph.path if ph else 'カード'}")

    inputs: list[str] = []
    filters: list[str] = []
    labels: list[str] = []
    kb_cycle = ["in", "out"]

    for i, (kind, ph, dur, text) in enumerate(clips):
        frames = int(round(dur * pj.fps))
        if kind == "photo":
            assert ph is not None
            inputs += ["-i", str(ph.path)]
            if pj.kenburns == "alternate":
                kb_mode = kb_cycle[i % 2]
            else:
                kb_mode = pj.kenburns
            chain = photo_filter(i, pj, frames, kb_mode)
        else:
            inputs += ["-f", "lavfi", "-i",
                       f"color=c={pj.card_color}:s={w}x{h}:r={pj.fps}:d={fmt(dur + 1)}"]
            chain = card_filter(pj, frames)

        # 文字要素の一覧を作る（キャプションの簡易指定 + 自由配置の texts）
        specs: list[dict] = []
        if kind == "card" and text:
            specs.append({"text": text, "x": "center", "y": "center", "size": card_font_size,
                          "box": False, "animation": "fade" if pj.caption_animation != "none" else "none",
                          "fade": pj.caption_fade})
        elif kind == "photo":
            assert ph is not None
            if text:
                specs.append({"text": text, "x": "center", "y": pj.caption_position,
                              "color": pj.caption_color, "box": pj.caption_box,
                              "box_color": pj.caption_box_color,
                              "animation": pj.caption_animation, "fade": pj.caption_fade})
            for t in ph.texts:
                merged = {"color": pj.caption_color, "box": pj.caption_box,
                          "box_color": pj.caption_box_color, "animation": pj.caption_animation,
                          "fade": pj.caption_fade}
                merged.update(t)
                specs.append(merged)
        for j, spec in enumerate(specs):
            body = str(spec.get("text", "")).replace("\\n", "\n")
            if not body.strip():
                continue
            tf = workdir / f"text_{i:03d}_{j}.txt"
            tf.write_text(body, encoding="utf-8")
            chain += "," + text_overlay_filter(spec, tf, font, w, h, dur, font_size)

        label = f"v{i}"
        filters.append(f"[{i}:v]{chain}[{label}]")
        labels.append(label)

    # ---- 映像の結合（xfade または concat）----
    durations = [c[2] for c in clips]
    if len(clips) == 1:
        filters.append(f"[{labels[0]}]copy[vout]")
        total = durations[0]
    elif use_xfade:
        prev = labels[0]
        offset = 0.0
        for i in range(1, len(clips)):
            offset += durations[i - 1] - td
            out = f"x{i}" if i < len(clips) - 1 else "vout"
            filters.append(
                f"[{prev}][{labels[i]}]xfade=transition={pj.transition}"
                f":duration={fmt(td)}:offset={fmt(offset)}[{out}]"
            )
            prev = out
        total = sum(durations) - td * (len(clips) - 1)
    else:
        filters.append("".join(f"[{l}]" for l in labels) +
                       f"concat=n={len(labels)}:v=1:a=0[vout]")
        total = sum(durations)

    # ---- BGM ----
    n_video_inputs = len(clips)
    maps = ["-map", "[vout]"]
    audio_opts: list[str] = ["-an"]
    if pj.bgm:
        if not pj.bgm.exists():
            die(f"BGM ファイルが見つかりません: {pj.bgm}")
        inputs += ["-stream_loop", "-1", "-i", str(pj.bgm)]
        fade_out = min(3.0, total / 2)
        filters.append(
            f"[{n_video_inputs}:a]volume={fmt(pj.bgm_volume)},"
            f"afade=t=in:st=0:d=1,"
            f"afade=t=out:st={fmt(total - fade_out)}:d={fmt(fade_out)},"
            f"atrim=0:{fmt(total)},asetpts=PTS-STARTPTS[aout]"
        )
        maps += ["-map", "[aout]"]
        audio_opts = ["-c:a", "aac", "-b:a", "192k"]

    cmd = [
        ffmpeg, "-hide_banner", "-y", "-loglevel", "error", "-stats",
        *inputs,
        "-filter_complex", ";\n".join(filters),
        *maps,
        "-r", str(pj.fps),
        "-c:v", "libx264", "-preset", "medium", "-crf", str(pj.crf),
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        *audio_opts,
        "-t", fmt(total),
        str(pj.output),
    ]
    return cmd, total


# ---------------------------------------------------------------------------
# 設定の読み込み
# ---------------------------------------------------------------------------

def load_project(args: argparse.Namespace) -> Project:
    cfg: dict = {}
    base = Path(".")
    if args.config:
        cfg_path = Path(args.config)
        if not cfg_path.exists():
            die(f"設定ファイルが見つかりません: {cfg_path}")
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        base = cfg_path.parent

    def pick(name: str, default):
        """コマンドライン > JSON > 既定値 の優先順で値を決める"""
        v = getattr(args, name, None)
        if v is not None:
            return v
        return cfg.get(name, default)

    # 写真の一覧
    photos: list[Photo] = []
    if args.inputs:
        photos = collect_images(args.inputs)
    elif "images" in cfg:
        for item in cfg["images"]:
            if isinstance(item, str):
                item = {"path": item}
            p = (base / item["path"]).resolve() if not Path(item["path"]).is_absolute() else Path(item["path"])
            if p.is_dir():
                photos.extend(collect_images([str(p)]))
            else:
                if not p.exists():
                    die(f"画像が見つかりません: {p}")
                texts = item.get("texts", [])
                if not isinstance(texts, list) or not all(isinstance(t, dict) for t in texts):
                    die(f"texts は {{\"text\": ...}} の配列で指定してください: {p.name}")
                photos.append(Photo(path=p,
                                    caption=str(item.get("caption", "")).replace("\\n", "\n"),
                                    duration=item.get("duration"),
                                    texts=texts))
    if not photos:
        die("写真が 1 枚も指定されていません。フォルダか画像ファイル、または --config を指定してください。")

    # キャプションの一括指定（--captions-file: 1 行 = 1 枚、空行はキャプションなし）
    if args.captions_file:
        lines = Path(args.captions_file).read_text(encoding="utf-8").splitlines()
        for ph, line in zip(photos, lines):
            # 行中の「\n」（バックスラッシュ + n）は改行に変換する（1 枚に 2 行のキャプション）
            ph.caption = line.strip().replace("\\n", "\n")

    preset = pick("preset", "landscape")
    if preset not in PRESETS:
        die(f"preset は {', '.join(PRESETS)} のいずれかを指定してください。")
    w, h = PRESETS[preset]
    if pick("size", None):
        try:
            w, h = (int(x) for x in str(pick("size", None)).lower().split("x"))
        except ValueError:
            die("--size は 1920x1080 の形式で指定してください。")

    transition = pick("transition", "fade")
    if transition not in TRANSITIONS:
        die(f"transition は {', '.join(TRANSITIONS)} のいずれかを指定してください。")
    if pick("caption_animation", "fade") not in TEXT_ANIMATIONS:
        die(f"caption_animation は {', '.join(TEXT_ANIMATIONS)} のいずれかを指定してください。")
    kenburns = pick("kenburns", "alternate")
    if kenburns not in KENBURNS_MODES:
        die(f"kenburns は {', '.join(KENBURNS_MODES)} のいずれかを指定してください。")

    def opt_path(name: str) -> Optional[Path]:
        """ファイルパス系の設定。JSON 由来の相対パスは設定ファイルの場所を基準に解決する"""
        from_cli = getattr(args, name, None)
        if from_cli:
            return Path(from_cli)
        v = cfg.get(name)
        if not v:
            return None
        p = Path(v)
        return p if p.is_absolute() else (base / p).resolve()

    output = Path(args.output or cfg.get("output", "output.mp4"))

    return Project(
        images=photos,
        output=output,
        width=w, height=h,
        fps=int(pick("fps", 30)),
        duration=float(pick("duration", 4.0)),
        transition=transition,
        transition_duration=float(pick("transition_duration", 1.0)),
        kenburns=kenburns,
        kenburns_zoom=float(pick("kenburns_zoom", 1.15)),
        title=pick("title", ""),
        ending=pick("ending", ""),
        card_duration=float(pick("card_duration", 3.0)),
        card_color=pick("card_color", "0x1f2937"),
        bgm=opt_path("bgm"),
        bgm_volume=float(pick("bgm_volume", 0.7)),
        font=opt_path("font"),
        font_size=int(pick("font_size", 0)),
        caption_position=pick("caption_position", "bottom"),
        caption_color=pick("caption_color", "white"),
        caption_box=not args.no_caption_box if args.no_caption_box else bool(cfg.get("caption_box", True)),
        caption_box_color=pick("caption_box_color", "black@0.45"),
        caption_animation=pick("caption_animation", "fade"),
        caption_fade=float(pick("caption_fade", 0.5)),
        crf=int(pick("crf", 20)),
        background=pick("background", "black"),
    )


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="複数の写真から動画（MP4）を生成します。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("使い方の例", 1)[1] if "使い方の例" in __doc__ else "",
    )
    ap.add_argument("inputs", nargs="*", help="写真ファイルまたはフォルダ（複数可）")
    ap.add_argument("-o", "--output", help="出力ファイル名（既定: output.mp4）")
    ap.add_argument("--config", help="JSON 設定ファイル")
    ap.add_argument("--preset", choices=list(PRESETS), help="解像度プリセット（既定: landscape）")
    ap.add_argument("--size", help="解像度を直接指定（例: 1920x1080）")
    ap.add_argument("--fps", type=int, help="フレームレート（既定: 30）")
    ap.add_argument("--duration", type=float, help="1 枚あたりの表示秒数（既定: 4）")
    ap.add_argument("--transition", choices=TRANSITIONS, help="トランジション（既定: fade）")
    ap.add_argument("--transition-duration", dest="transition_duration", type=float,
                    help="トランジション秒数（既定: 1.0）")
    ap.add_argument("--kenburns", choices=KENBURNS_MODES, help="ズーム効果（既定: alternate）")
    ap.add_argument("--kenburns-zoom", dest="kenburns_zoom", type=float, help="ズーム最大倍率（既定: 1.15）")
    ap.add_argument("--title", help="冒頭のタイトルカードの文字")
    ap.add_argument("--ending", help="最後のエンドカードの文字")
    ap.add_argument("--card-duration", dest="card_duration", type=float, help="カードの表示秒数（既定: 3）")
    ap.add_argument("--card-color", dest="card_color", help="カード背景色（既定: 0x1f2937）")
    ap.add_argument("--bgm", help="BGM ファイル（mp3 / m4a / wav など）")
    ap.add_argument("--bgm-volume", dest="bgm_volume", type=float, help="BGM 音量 0.0〜1.0（既定: 0.7）")
    ap.add_argument("--captions-file", dest="captions_file",
                    help="キャプション一覧テキスト（1 行 = 写真 1 枚。行中の \\n で改行）")
    ap.add_argument("--caption-position", dest="caption_position", choices=["bottom", "top", "center"],
                    help="キャプション位置（既定: bottom）")
    ap.add_argument("--caption-color", dest="caption_color", help="キャプション文字色（既定: white）")
    ap.add_argument("--no-caption-box", dest="no_caption_box", action="store_true",
                    help="キャプションの背景の帯を付けない")
    ap.add_argument("--caption-box-color", dest="caption_box_color",
                    help="帯の色と透過（既定: black@0.45）")
    ap.add_argument("--caption-animation", dest="caption_animation", choices=TEXT_ANIMATIONS,
                    help="文字の動き none / fade / slide_up / scroll（既定: fade）")
    ap.add_argument("--caption-fade", dest="caption_fade", type=float,
                    help="フェードイン・アウトの秒数（既定: 0.5）")
    ap.add_argument("--font", help="フォントファイル（日本語表示に必要。未指定時は自動探索）")
    ap.add_argument("--font-size", dest="font_size", type=int, help="キャプションの文字サイズ")
    ap.add_argument("--crf", type=int, help="画質 15〜28（既定: 20、小さいほど高画質）")
    ap.add_argument("--background", help="余白の色（既定: black）")
    ap.add_argument("--dry-run", action="store_true", help="ffmpeg コマンドを表示するだけで実行しない")
    return ap.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    ffmpeg = find_ffmpeg()
    pj = load_project(args)
    pj.output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="photo2video_") as tmp:
        cmd, total = build_command(pj, ffmpeg, Path(tmp))
        print(f"写真 {len(pj.images)} 枚 / {pj.width}x{pj.height} {pj.fps}fps / "
              f"約 {total:.1f} 秒 / トランジション: {pj.transition} / ズーム: {pj.kenburns}")
        if args.dry_run:
            print(" ".join(repr(c) if ("\n" in c or " " in c) else c for c in cmd))
            return 0
        try:
            subprocess.run(cmd, check=True)
        except subprocess.CalledProcessError as e:
            die(f"ffmpeg が異常終了しました（終了コード {e.returncode}）。")
    print(f"完了: {pj.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
