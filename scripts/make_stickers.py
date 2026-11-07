"""生成她自己的 10 张表情（纯文字版，没有第三方素材）。

用法：`python scripts/make_stickers.py`，输出到 `config/stickers/<id>.png`。

为什么要生成而不是收图：表情库第一版只想验证「名字 → 解析 → 发出去」这条链，
所以图本身就是我们自己的（纯色卡片 + 文字），不涉及任何版权；
以后要换成真图，把同名文件覆盖掉即可，清单不用改。
"""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "config" / "stickers"
CATALOG = ROOT / "config" / "stickers.json"

SIZE = 480
FONT_CANDIDATES = [
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
]

# id, 主字, 副字, 底色, 字色, 情绪, 标签, 什么时候用
ITEMS = [
    ("wuyu", "无语", "……", "#E8EEF7", "#2B3A55", "无语", ["无语", "离谱", "不想说话", "无话可说"],
     "他说了很离谱的话，但你懒得反驳时"),
    ("beikua", "被夸", "嘿嘿", "#FFF1D6", "#7A4C00", "得意", ["被夸", "开心", "嘿嘿", "害羞"],
     "他夸你的时候，别太飘，收着乐"),
    ("dengwo", "等我", "马上", "#E7F6EC", "#14532D", "思考", ["等我", "稍等", "马上", "在处理"],
     "事情还没做完、要他等一下的时候"),
    ("haoye", "好耶", "！", "#FFE8F0", "#8A1C4A", "开心", ["好耶", "成了", "庆祝", "上线"],
     "事情办成了、或者他说了个好消息"),
    ("moyu", "摸鱼", "中", "#E6F0FF", "#10365C", "搞怪", ["摸鱼", "偷懒", "下班", "划水"],
     "不是正事、在闲聊或者一起去摸鱼时"),
    ("jiuming", "救命", "！", "#FFE9E3", "#7A2000", "害怕", ["救命", "崩了", "急", "求助"],
     "真出事了、或者他给你挖了个大坑"),
    ("chigua", "吃瓜", "看戏", "#F3E8FF", "#4C1D95", "搞怪", ["吃瓜", "看戏", "八卦", "围观"],
     "有热闹可看、或者他在讲别人的事"),
    ("bixin", "比心", "♥", "#FFE4EA", "#9F1239", "喜欢", ["比心", "喜欢", "谢谢", "暖心"],
     "他说了让你高兴的话，想表达一下"),
    ("buxing", "不行", "别闹", "#EDEDED", "#333333", "拒绝", ["不行", "拒绝", "别闹", "不可以"],
     "他要你做事但你做不了、或者不该做"),
    ("daoqian", "对不起", "抱歉", "#E9EFF9", "#243B53", "道歉", ["道歉", "抱歉", "对不起", "我的错"],
     "确实是你没做好、或者回晚了"),
]


def font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    raise SystemExit("找不到可用的中文字体，把 FONT_CANDIDATES 里加一个路径")


def draw_card(main: str, sub: str, bg: str, fg: str, path: Path) -> None:
    img = Image.new("RGB", (SIZE, SIZE), bg)
    d = ImageDraw.Draw(img)
    # 一圈细边 + 圆角，避免纯色块看起来像加载失败
    d.rounded_rectangle([12, 12, SIZE - 12, SIZE - 12], radius=36, outline=fg, width=3)
    f_main = font(150 if len(main) <= 3 else 110)
    w = d.textlength(main, font=f_main)
    d.text(((SIZE - w) / 2, SIZE / 2 - 130), main, font=f_main, fill=fg)
    f_sub = font(40)
    w2 = d.textlength(sub, font=f_sub)
    d.text(((SIZE - w2) / 2, SIZE / 2 + 60), sub, font=f_sub, fill=fg)
    f_tiny = font(22)
    tag = "妲霏雨"
    w3 = d.textlength(tag, font=f_tiny)
    d.text((SIZE - w3 - 24, SIZE - 52), tag, font=f_tiny, fill=fg)
    img.save(path, "PNG", optimize=True)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    for sid, main, sub, bg, fg, emotion, tags, use in ITEMS:
        path = OUT / f"{sid}.png"
        draw_card(main, sub, bg, fg, path)
        rows.append({
            "id": sid,
            "name": main,
            "emotion": emotion,
            "tags": tags,
            "use": use,
            "file": f"stickers/{sid}.png",
        })
        print(f"{sid:10s} {main:4s} {path.stat().st_size:6d} B")
    CATALOG.write_text(
        json.dumps(
            {
                "_note": (
                    "她能发的表情（不是 QQ 原生表情，是图片）。file 相对本文件所在目录；"
                    "同 id 的图可以直接覆盖，清单不用改。use 是「什么时候用」，检索和选图都靠它，"
                    "别写成形容词。图片由 scripts/make_stickers.py 生成，都是我们自己的，没有第三方素材。"
                ),
                "items": rows,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"写好了 {CATALOG.relative_to(ROOT)}（{len(rows)} 条）")


if __name__ == "__main__":
    main()
