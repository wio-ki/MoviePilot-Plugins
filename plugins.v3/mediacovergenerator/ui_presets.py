"""
一键换字体的预设。设置页和 scripts/render_previews.py 共用这份数据。

只换字体，字号和间距仍然跟随风格：不同构图需要的字号差别很大，固定数值反而会破坏排版。
"""

TYPOGRAPHY_PRESETS = [
    {
        "key": "auto",
        "name": "跟随风格",
        "desc": "每款风格用设计好的字体和字号",
        "recommended": True,
        "values": {"zh_font_preset": "auto", "en_font_preset": "auto"},
    },
    {
        "key": "stream",
        "name": "清爽",
        "desc": "未来荧黑配 Inter，流媒体界面的干净感",
        "values": {"zh_font_preset": "glowbold", "en_font_preset": "intersemi"},
    },
    {
        "key": "cinema",
        "name": "影院",
        "desc": "思源宋体配 DM Serif，电影片名的厚重感",
        "values": {"zh_font_preset": "serifblack", "en_font_preset": "dmserif"},
    },
    {
        "key": "poster",
        "name": "海报",
        "desc": "未来荧黑长体配 Anton，紧凑有力",
        "values": {"zh_font_preset": "glowcond", "en_font_preset": "anton"},
    },
    {
        "key": "heavy",
        "name": "重磅",
        "desc": "未来荧黑 Heavy 配 Inter Black，分量最足",
        "values": {"zh_font_preset": "glowheavy", "en_font_preset": "interblack"},
    },
    {
        "key": "smiley",
        "name": "得意",
        "desc": "得意黑配 Inter，轻快的动漫感",
        "values": {"zh_font_preset": "smiley", "en_font_preset": "intersemi"},
    },
    {
        "key": "wide",
        "name": "细宽",
        "desc": "细体配超宽字母，科幻片头感",
        "values": {"zh_font_preset": "notolight", "en_font_preset": "michroma"},
    },
    {
        "key": "brush",
        "name": "笔墨",
        "desc": "庞门正道粗书体配笔刷字母",
        "values": {"zh_font_preset": "pangmen", "en_font_preset": "CaveatBrush"},
    },
    {
        "key": "ink",
        "name": "墨韵",
        "desc": "粗书体配细长无衬线，刚柔对比",
        "values": {"zh_font_preset": "pangmen", "en_font_preset": "JosefinSans"},
    },
]


# ------------------------------------------------------------------
# 整库主题套装（一键按库名称智能匹配不同风格、字体与点缀色，16 库以内不重样）
# ------------------------------------------------------------------

THEME_PACKS = [
    {
        "id": "director_mix",
        "name": "导演全能混搭",
        "tagline": "按库名精准配不同风格，全库不重样",
        "desc": "根据每个媒体库的名称智能匹配专属动态风格（如电影→巨幕、国产剧→详情、美剧→序幕、韩剧→百叶、日剧→展墙、日番→叠影、国漫→对开、综艺→预告、合集→月洞），16 库以内绝不重复。",
        "recommended": True,
        "swatches": ["#2FA97C", "#D4A359", "#E57A9E", "#6FA8DC"],
        "variant": "animated",
        "zh_font_preset": "auto",
        "en_font_preset": "auto",
        "bg_color_mode": "auto",
        "custom_bg_color": "",
        "rules": [
            (("4k", "remux", "原盘", "蓝光", "uhd", "hdr"), [13, 2, 15, 5]),
            (("悬疑", "惊悚", "恐怖", "犯罪", "罪案"), [16, 3, 15, 6]),
            (("国漫", "国产动画", "国产动漫"), [10, 14, 8, 9, 12]),
            (("日番", "番剧", "新番", "日漫", "动漫", "动画", "anime"), [14, 8, 10, 12, 9]),
            (("国产剧", "华语剧", "陆剧"), [7, 1, 6, 9, 10]),
            (("美剧", "欧美剧", "英剧"), [1, 6, 13, 7, 15]),
            (("韩剧",), [9, 11, 10, 14, 7]),
            (("日剧",), [12, 11, 1, 9, 7]),
            (("泰剧", "港台剧", "港剧", "台剧"), [6, 4, 9, 10, 7]),
            (("纪录", "记录", "探索", "自然", "历史", "doc"), [15, 12, 11, 2, 1]),
            (("综艺", "真人秀", "脱口秀", "晚会", "variety"), [4, 6, 8, 5, 3]),
            (("音乐", "演唱", "live", "mv", "concert"), [5, 3, 4, 15, 8]),
            (("儿童", "少儿", "亲子", "家庭", "相册", "照片", "vlog", "kids"), [8, 10, 14, 9, 4]),
            (("短剧", "微短剧", "short"), [3, 6, 4, 7, 9]),
            (("合集", "系列", "专题", "collection", "boxset"), [11, 12, 14, 2, 5]),
            (("电视", "剧集", "日韩剧", "tv"), [7, 1, 6, 9, 10, 12]),
            (("电影", "华语", "外语", "欧美", "经典", "院线", "movie"), [2, 13, 15, 5, 1]),
        ],
        "sequence": [2, 7, 14, 10, 1, 9, 12, 6, 4, 11, 15, 13, 8, 5, 3, 16],
    },
    {
        "id": "cinema_dark",
        "name": "暗夜影院",
        "tagline": "厚重粗宋体 × 暖金电影质感",
        "desc": "以巨幕、胶卷、序幕、焦距与月洞为主轴，搭配思源宋体影院排版与暗金色点缀，还原独立影厅氛围。",
        "recommended": False,
        "swatches": ["#1C1917", "#D4A359", "#8C6239", "#E6D5B8"],
        "variant": "animated",
        "zh_font_preset": "serifblack",
        "en_font_preset": "dmserif",
        "bg_color_mode": "custom",
        "custom_bg_color": "#D4A359",
        "rules": [
            (("纪录", "历史", "经典"), [15, 12, 2]),
            (("4k", "原盘", "蓝光"), [13, 2, 15]),
            (("动漫", "番剧", "国漫", "动画"), [11, 14, 10]),
            (("美剧", "日剧", "韩剧", "国产剧", "泰剧", "剧", "tv"), [1, 7, 12, 6, 9, 10]),
            (("合集", "系列"), [11, 14, 12]),
            (("综艺",), [4, 5, 6]),
            (("电影", "movie"), [2, 13, 15]),
        ],
        "sequence": [2, 15, 1, 13, 11, 14, 7, 12, 5, 6, 10, 9, 4, 8, 3, 16],
    },
    {
        "id": "gallery_poster",
        "name": "美术馆海报墙",
        "tagline": "完整竖版海报 × 逐片智能取色",
        "desc": "以叠影、月洞、展墙、对开、百叶、扇面六款海报构图为主，完整保留竖版海报与片名，配色随画面呼吸。",
        "recommended": False,
        "swatches": ["#B5845C", "#4E7B6A", "#7C6F9F", "#C4635C"],
        "variant": "animated",
        "zh_font_preset": "auto",
        "en_font_preset": "auto",
        "bg_color_mode": "auto",
        "custom_bg_color": "",
        "rules": [
            (("电影", "经典", "movie"), [14, 11, 12]),
            (("国漫", "番剧", "动漫", "动画"), [10, 8, 14]),
            (("纪录", "人文", "艺术"), [12, 11, 15]),
            (("合集", "系列"), [11, 12, 14]),
            (("剧", "tv"), [9, 10, 12, 11, 8, 14]),
            (("儿童", "亲子", "综艺"), [8, 9, 10]),
        ],
        "sequence": [14, 11, 12, 10, 9, 8, 1, 7, 2, 6, 4, 5, 13, 15, 3, 16],
    },
    {
        "id": "cyber_motion",
        "name": "赛博光影",
        "tagline": "高张力动效 × 霓虹暗黑对比",
        "desc": "聚焦 404 故障闪切、微单双帘快门焦距、环幕包覆、35mm 胶卷与景深推镜，适合追求强烈动态节奏的片库。",
        "recommended": False,
        "swatches": ["#0F172A", "#58DDA3", "#38BDF8", "#A855F7"],
        "variant": "animated",
        "zh_font_preset": "glowheavy",
        "en_font_preset": "interblack",
        "bg_color_mode": "auto",
        "custom_bg_color": "",
        "rules": [
            (("科幻", "动作", "4k", "原盘"), [13, 3, 5]),
            (("悬疑", "恐怖", "惊悚"), [16, 3, 15]),
            (("动漫", "番剧", "国漫"), [3, 14, 6]),
            (("音乐", "演唱"), [5, 4, 3]),
            (("纪录", "电影"), [15, 2, 13]),
            (("剧", "tv"), [6, 1, 7, 4, 5, 13]),
        ],
        "sequence": [3, 13, 5, 6, 15, 4, 16, 1, 7, 2, 14, 10, 9, 11, 12, 8],
    },
    {
        "id": "anime_vivid",
        "name": "二次元番剧",
        "tagline": "得意黑轻快排版 × 明快海报节奏",
        "desc": "以叠影、对开、扇面、详情与百叶串联轻快视觉节奏，配合得意黑字体与逐图取色，动漫与日韩剧库尤为出彩。",
        "recommended": False,
        "swatches": ["#E57A9E", "#F59E0B", "#38BDF8", "#58DDA3"],
        "variant": "animated",
        "zh_font_preset": "smiley",
        "en_font_preset": "intersemi",
        "bg_color_mode": "auto",
        "custom_bg_color": "",
        "rules": [
            (("国漫",), [10, 8, 14]),
            (("番剧", "新番", "动漫", "日漫", "动画"), [14, 8, 10]),
            (("日剧", "韩剧", "泰剧", "国产剧", "美剧", "剧"), [9, 7, 1, 6, 12, 11]),
            (("综艺", "短剧"), [4, 6, 8]),
            (("电影", "剧场"), [2, 7, 13]),
        ],
        "sequence": [14, 10, 8, 7, 9, 1, 4, 6, 12, 11, 2, 5, 13, 15, 3, 16],
    },
    {
        "id": "minimal_mono",
        "name": "极简画廊",
        "tagline": "低饱和银灰 × 克制留白美学",
        "desc": "采用展墙、月洞、序幕与巨幕等大留白构图，搭配细宽字距与冷灰银点缀，适合极简主义桌面与客厅大屏。",
        "recommended": False,
        "swatches": ["#334155", "#94A3B8", "#CBD5E1", "#64748B"],
        "variant": "animated",
        "zh_font_preset": "notolight",
        "en_font_preset": "michroma",
        "bg_color_mode": "custom",
        "custom_bg_color": "#94A3B8",
        "rules": [
            (("纪录", "艺术", "人文"), [12, 15, 11]),
            (("电影", "movie"), [2, 13, 15]),
            (("合集", "系列"), [11, 12, 14]),
            (("剧", "tv"), [1, 7, 10, 9, 6, 14]),
        ],
        "sequence": [12, 11, 2, 1, 14, 10, 7, 9, 15, 6, 8, 13, 4, 5, 3, 16],
    },
]


def get_theme_pack(pack_id: str):
    """按 ID 或中文名查找内置整库主题套装。"""
    key = str(pack_id or "").strip().lower()
    if not key:
        return None
    for pack in THEME_PACKS:
        if pack["id"].lower() == key or pack["name"].lower() == key:
            return pack
    for pack in THEME_PACKS:
        if key in pack["name"].lower() or key in pack["id"].lower():
            return pack
    return None


def resolve_theme_pack_style_index(
    pack: dict, library_name: str, fallback_cursor: int = 0, used_indices: set | None = None
) -> int:
    """根据主题套装的库名规则偏好列表与全局去重，为每个媒体库挑选不同风格（1-16）。"""
    lowered = str(library_name or "").strip().lower()
    used = used_indices if used_indices is not None else set()
    for keywords, preferred in pack.get("rules") or []:
        if any(kw in lowered for kw in keywords):
            candidates = [int(preferred)] if isinstance(preferred, int) else [int(x) for x in preferred]
            for cand in candidates:
                if cand not in used:
                    return cand
            # 偏好列表均已用完，退回到套装序列中尚未使用的风格
            break

    seq = [int(x) for x in (pack.get("sequence") or [1])]
    for offset in range(len(seq)):
        cand = seq[(fallback_cursor + offset) % len(seq)]
        if cand not in used:
            return cand
    return int(seq[fallback_cursor % len(seq)])


def theme_packs_payload():
    """返回前端展示所需的精简主题套装清单。"""
    return [
        {
            "id": p["id"],
            "name": p["name"],
            "tagline": p["tagline"],
            "desc": p["desc"],
            "recommended": bool(p.get("recommended", False)),
            "swatches": list(p.get("swatches") or []),
            "variant": p.get("variant", "animated"),
            "preview_styles": list((p.get("sequence") or [])[:4]),
        }
        for p in THEME_PACKS
    ]
