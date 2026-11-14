"""生成她自己的 10 张表情（纯文字版，没有第三方素材）。

用法：`python scripts/make_stickers.py`，输出到 `config/bot/stickers/<id>.png`。

为什么要生成而不是收图：表情库第一版只想验证「名字 → 解析 → 发出去」这条链，
所以图本身就是我们自己的（纯色卡片 + 文字），不涉及任何版权；
以后要换成真图，把同名文件覆盖掉即可，清单不用改。
"""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "config" / "bot" / "stickers"
CATALOG = ROOT / "config" / "bot" / "stickers.json"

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


def watermark(d: ImageDraw.ImageDraw, fg: str) -> None:
    f_tiny = font(22)
    tag = "妲霏雨"
    w3 = d.textlength(tag, font=f_tiny)
    d.text((SIZE - w3 - 24, SIZE - 52), tag, font=f_tiny, fill=fg)


def put(d: ImageDraw.ImageDraw, text: str, box: tuple, f: ImageFont.FreeTypeFont, fg: str) -> None:
    """在 box 里居中画一行字——用 textbbox 而不是拍 y 坐标，换字也不会歪。"""
    x0, y0, x1, y1 = box
    l, t, r, b = d.textbbox((0, 0), text, font=f)
    d.text((x0 + (x1 - x0 - (r - l)) / 2 - l, y0 + (y1 - y0 - (b - t)) / 2 - t), text, font=f, fill=fg)


def draw_think(main: str, sub: str, bg: str, fg: str, path: Path) -> None:
    """想：一朵云 ＋ 两个小泡泡，字在云里。"""
    img = Image.new("RGB", (SIZE, SIZE), bg)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([12, 12, SIZE - 12, SIZE - 12], radius=36, outline=fg, width=3)
    d.rounded_rectangle([70, 84, SIZE - 70, 316], radius=116, outline=fg, width=6)
    d.ellipse([292, 332, 352, 392], outline=fg, width=5)
    d.ellipse([240, 404, 280, 444], outline=fg, width=4)
    put(d, main, (90, 104, SIZE - 90, 296), font(112), fg)
    put(d, sub, (60, 330, 240, 392), font(38), fg)
    watermark(d, fg)
    img.save(path, "PNG", optimize=True)


def draw_sign(main: str, sub: str, bg: str, fg: str, path: Path) -> None:
    """举牌：一个人举着一块牌子，牌子上的字就是 main。"""
    img = Image.new("RGB", (SIZE, SIZE), bg)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([12, 12, SIZE - 12, SIZE - 12], radius=36, outline=fg, width=3)
    d.line([(SIZE / 2, 300), (SIZE / 2, 372)], fill=fg, width=10)  # 棍子
    d.ellipse([SIZE / 2 - 42, 330, SIZE / 2 + 42, 414], fill=fg)  # 头
    d.rounded_rectangle([SIZE / 2 - 72, 396, SIZE / 2 + 72, SIZE - 60], radius=28, fill=fg)  # 身子
    d.rounded_rectangle([64, 72, SIZE - 64, 296], radius=22, outline=fg, width=9)  # 牌子
    put(d, main, (84, 128, SIZE - 84, 286), font(96 if len(main) <= 2 else 72), fg)
    put(d, sub, (84, 78, SIZE - 84, 126), font(26), fg)
    watermark(d, fg)
    img.save(path, "PNG", optimize=True)


def draw_fish(main: str, sub: str, bg: str, fg: str, path: Path) -> None:
    """摸鱼：一条鱼在打盹，字在上半。"""
    img = Image.new("RGB", (SIZE, SIZE), bg)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([12, 12, SIZE - 12, SIZE - 12], radius=36, outline=fg, width=3)
    d.ellipse([96, 300, 344, 414], fill=fg)  # 鱼身
    d.polygon([(344, 356), (410, 312), (410, 400)], fill=fg)  # 尾巴
    d.ellipse([132, 330, 156, 354], fill=bg)  # 闭着的眼
    d.arc([250, 330, 300, 380], 200, 340, fill=bg, width=5)  # 嘴
    for i, x in enumerate((70, 190, 310)):  # 水波
        d.arc([x, 424 + (i % 2) * 6, x + 110, 470 + (i % 2) * 6], 200, 340, fill=fg, width=5)
    put(d, main, (40, 80, SIZE - 40, 200), font(110), fg)
    put(d, sub, (40, 200, SIZE - 40, 258), font(32), fg)
    watermark(d, fg)
    img.save(path, "PNG", optimize=True)


TEMPLATES = {"card": draw_card, "think": draw_think, "sign": draw_sign, "fish": draw_fish}

# 第二批：三个模板版（想／举牌／摸鱼）。模板版与纯字卡的区别只是画法，清单字段一模一样。
# 举牌这一版是留给以后的：牌子上的字想换就换 main，画法不用改。
ITEMS_T = [
    {"id": "xiang", "name": "想", "main": "想", "sub": "让我想想", "bg": "#F1F5FB", "fg": "#22345A",
     "emotion": "思考", "tags": ["想", "想想", "琢磨", "等一下", "我得想想"],
     "use": "他在问你怎么看、而你确实要先想一想的时候", "template": "think"},
    {"id": "jupai", "name": "举牌", "main": "我在", "sub": "举牌", "bg": "#FFF7E6", "fg": "#6B4400",
     "emotion": "回应", "tags": ["举牌", "我在", "收到", "报到", "在的"],
     "use": "他叫你、或者问你在不在，你想表示「人在」的时候", "template": "sign"},
    {"id": "moyu-fish", "name": "摸鱼中", "main": "摸鱼", "sub": "就五分钟", "bg": "#E8F4FF", "fg": "#0F4C81",
     "emotion": "搞怪", "tags": ["摸鱼", "偷懒", "划水", "下班", "歇会儿"],
     "use": "他也在摸鱼、或者你想拉他一起去偷懒的时候", "template": "fish"},
]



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
    for it in ITEMS_T:
        path = OUT / f"{it['id']}.png"
        TEMPLATES[it["template"]](it["main"], it["sub"], it["bg"], it["fg"], path)
        rows.append({
            "id": it["id"],
            "name": it.get("name", it["main"]),
            "emotion": it["emotion"],
            "tags": it["tags"],
            "use": it["use"],
            "file": f"stickers/{it['id']}.png",
            "template": it["template"],
        })
        print(f"{it['id']:10s} {it['main']:4s} {path.stat().st_size:6d} B  ({it['template']})")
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
