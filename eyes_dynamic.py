"""B 站「动态」解析与整理。

B 站空间动态接口（polymer/web-dynamic）返回的是嵌套很深的前端结构：
- 正文在 ``module_dynamic.desc.text`` 或 ``major.opus.summary.text``；
- 图片在新版 ``major.opus.pics[].url``，旧版 ``major.draw.items[].src``；
- 视频在 ``major.archive``；转发原动态在 ``orig``；
- ``pub_ts`` 是字符串秒。

本模块只做纯解析/格式化，不直接发请求；网络层在 ``eyes_client.BiliClient``。
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from eyes_log import logger

LOG = "[B站之眼·动态]"

SPACE_DYNAMIC_FEATURES = (
    "itemOpusStyle,listOnlyfans,opusBigCover,onlyfansVote,"
    "forwardListHidden,decorationCard,commentsNewVersion"
)

# t.bilibili.com/123456、www.bilibili.com/opus/123456、bilibili.com/dynamic/123456
_DYNAMIC_LINK_RE = re.compile(
    r"(?:t\.bilibili\.com|(?:www\.|m\.)?bilibili\.com/(?:opus|dynamic))/(\d{5,})",
    re.IGNORECASE,
)
# 纯动态链接形态（用于提示块展示）
_DYNAMIC_URL_RE = re.compile(
    r"https?://(?:t\.bilibili\.com|(?:www\.|m\.)?bilibili\.com/(?:opus|dynamic))/(\d{5,})",
    re.IGNORECASE,
)

KIND_LABELS = {
    "video": "视频动态",
    "image": "图文动态",
    "text": "文字动态",
    "forward": "转发动态",
    "article": "专栏动态",
    "live": "直播动态",
    "other": "动态",
}

KIND_ALIASES = {
    "": "all",
    "all": "all",
    "any": "all",
    "全部": "all",
    "所有": "all",
    "video": "video",
    "av": "video",
    "视频": "video",
    "投稿": "video",
    "image": "image",
    "draw": "image",
    "pic": "image",
    "photo": "image",
    "图文": "image",
    "图片": "image",
    "图": "image",
    "text": "text",
    "word": "text",
    "文字": "text",
    "纯文字": "text",
    "forward": "forward",
    "repost": "forward",
    "转发": "forward",
    "article": "article",
    "opus": "article",
    "专栏": "article",
    "文章": "article",
    "live": "live",
    "直播": "live",
}


def normalize_kind_filter(value: Any) -> str:
    """把工具/指令传入的类型筛选词规整成 all/video/image/text/forward/article/live。"""

    token = str(value or "").strip().lower()
    if not token:
        return "all"
    if token in KIND_ALIASES:
        return KIND_ALIASES[token]
    # 支持中文/英文逗号分隔的模糊单值时先只取第一个有效项
    return KIND_ALIASES.get(token.split(",", 1)[0].strip(), "all")


def filter_items_by_kind(items: list["DynamicItem"], kind: str) -> list["DynamicItem"]:
    """按动态类型筛选；all 返回原列表。"""

    target = normalize_kind_filter(kind)
    if target == "all":
        return list(items or [])
    return [item for item in (items or []) if item.kind == target]

CAPTION_SYSTEM_PROMPT = (
    "你是一个客观的图片转述助手。只描述画面里真实可见的内容，不要脑补、不要评价。"
    "遇到文字/截图/表情包时，尽量转述其中可见文字。看不清就直说看不清。"
)
CAPTION_PROMPT = (
    "这是 B 站动态里的一张图片。请用中文客观描述画面内容（人物/场景/文字/表情包），"
    "1-2 句、不超过 120 字；看不清就说看不清，不要编造。"
)


@dataclass
class DynamicImage:
    url: str
    width: int = 0
    height: int = 0


@dataclass
class DynamicVideo:
    bvid: str
    title: str = ""
    duration: str = ""
    cover: str = ""


@dataclass
class DynamicItem:
    dynamic_id: str
    kind: str = "other"
    raw_type: str = ""
    author: str = ""
    author_uid: int = 0
    pub_ts: int = 0
    text: str = ""
    topic: str = ""
    images: list[DynamicImage] = field(default_factory=list)
    video: DynamicVideo | None = None
    article_title: str = ""
    forward: "DynamicItem | None" = None
    like: int = 0
    comment: int = 0
    forward_count: int = 0
    jump_url: str = ""
    comment_type: int = 0
    comment_id: str = ""
    captions: list[str] = field(default_factory=list)
    ocr_texts: list[str] = field(default_factory=list)
    top_comments: list[dict] = field(default_factory=list)


@dataclass
class DynamicPage:
    uid: int = 0
    offset: str = ""
    has_more: bool = False
    total: int = 0
    items: list[DynamicItem] = field(default_factory=list)


# ------------------------------------------------------------------ #
# 链接识别
# ------------------------------------------------------------------ #


def extract_dynamic_ids(text: str) -> list[str]:
    """提取文本里的动态 id（t.bilibili.com / opus / dynamic 链接），保持顺序去重。"""

    return list(dict.fromkeys(_DYNAMIC_LINK_RE.findall(str(text or ""))))


def extract_dynamic_urls(text: str) -> list[str]:
    return list(dict.fromkeys(_DYNAMIC_URL_RE.findall(str(text or ""))))


def extract_dynamic_id(text: str) -> str:
    ids = extract_dynamic_ids(text)
    return ids[0] if ids else ""


# ------------------------------------------------------------------ #
# 解析
# ------------------------------------------------------------------ #


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _text(value: Any) -> str:
    return str(value or "").strip()


def normalize_text(value: Any, limit: int = 1200) -> str:
    """清理动态正文：去零宽字符、压缩空行，保留换行结构。"""

    text = str(value or "").replace("\u200b", "").replace("\ufeff", "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]{2,}", " ", line).strip() for line in text.split("\n")]
    lines = [line for line in lines if line]
    merged = "\n".join(lines)
    if limit > 0 and len(merged) > limit:
        return merged[:limit].rstrip() + "…"
    return merged


def _desc_text(dyn: dict) -> str:
    desc = dyn.get("desc") or {}
    text = normalize_text(desc.get("text"))
    if text:
        return text
    nodes = desc.get("rich_text_nodes") or []
    joined = "".join(_text(node.get("text")) for node in nodes if isinstance(node, dict))
    return normalize_text(joined)


def _stat_count(stat: dict, key: str) -> int:
    value = stat.get(key)
    if isinstance(value, dict):
        return _to_int(value.get("count"))
    return _to_int(value)


def _parse_images(major: dict, dyn: dict, opus: dict) -> list[DynamicImage]:
    images: list[DynamicImage] = []
    for pic in opus.get("pics") or []:
        if not isinstance(pic, dict):
            continue
        url = _text(pic.get("url") or pic.get("src"))
        if url:
            images.append(
                DynamicImage(
                    url=url,
                    width=_to_int(pic.get("width")),
                    height=_to_int(pic.get("height")),
                )
            )
    if not images:
        draw = major.get("draw") or {}
        for pic in draw.get("items") or []:
            if not isinstance(pic, dict):
                continue
            url = _text(pic.get("src") or pic.get("url"))
            if url:
                images.append(
                    DynamicImage(
                        url=url,
                        width=_to_int(pic.get("width")),
                        height=_to_int(pic.get("height")),
                    )
                )
    # 去重并限制单条最多 9 张，避免长图集撑爆
    seen: set[str] = set()
    unique: list[DynamicImage] = []
    for image in images:
        if image.url in seen:
            continue
        seen.add(image.url)
        unique.append(image)
        if len(unique) >= 9:
            break
    return unique


def _parse_video(major: dict) -> DynamicVideo | None:
    archive = major.get("archive") or {}
    bvid = _text(archive.get("bvid"))
    if not bvid:
        return None
    return DynamicVideo(
        bvid=bvid,
        title=normalize_text(archive.get("title"), 160),
        duration=_text(archive.get("duration_text")),
        cover=_text(archive.get("cover") or archive.get("cover_url")),
    )


def parse_dynamic_item(raw: Any, depth: int = 0) -> DynamicItem | None:
    """把一条原始动态解析成精简结构；完全没内容时返回 None。"""

    if not isinstance(raw, dict):
        return None
    modules = raw.get("modules") or {}
    author = modules.get("module_author") or {}
    dyn = modules.get("module_dynamic") or {}
    major = dyn.get("major") or {}
    opus = major.get("opus") or {}
    summary = opus.get("summary") or {}
    article = major.get("article") or {}

    desc_text = _desc_text(dyn)
    opus_text = normalize_text(summary.get("text"))
    text = desc_text or opus_text

    topic = ""
    topic_obj = dyn.get("topic")
    if isinstance(topic_obj, dict):
        topic = _text(topic_obj.get("name"))

    images = _parse_images(major, dyn, opus)
    video = _parse_video(major)
    article_title = normalize_text(
        article.get("title") or opus.get("title"), 160
    )
    if not text and article.get("desc"):
        text = normalize_text(article.get("desc"))

    live = major.get("live_rcmd") or {}
    live_title = ""
    if isinstance(live, dict) and live:
        live_title = normalize_text(live.get("title") or "", 80)

    forward: DynamicItem | None = None
    orig = raw.get("orig")
    if isinstance(orig, dict) and orig and depth < 1:
        forward = parse_dynamic_item(orig, depth + 1)

    stat = modules.get("module_stat") or {}
    like = _stat_count(stat, "like")
    comment = _stat_count(stat, "comment")
    forward_count = _stat_count(stat, "forward")

    if video is not None:
        kind = "video"
    elif forward is not None:
        kind = "forward"
    elif images:
        kind = "image"
    elif article_title or article:
        kind = "article"
    elif live:
        kind = "live"
    elif text:
        kind = "text"
    else:
        kind = "other"

    if not (
        text
        or images
        or video
        or forward
        or article_title
        or live
        or (topic and kind != "other")
    ):
        return None

    basic = raw.get("basic") or {}
    jump_url = _text(basic.get("jump_url"))
    if jump_url.startswith("//"):
        jump_url = "https:" + jump_url

    return DynamicItem(
        dynamic_id=_text(raw.get("id_str") or raw.get("id")),
        kind=kind,
        raw_type=_text(raw.get("type")),
        author=_text(author.get("name")),
        author_uid=_to_int(author.get("mid") or author.get("uid")),
        pub_ts=_to_int(author.get("pub_ts")),
        text=text,
        topic=topic,
        images=images,
        video=video,
        article_title=article_title or live_title,
        forward=forward,
        like=like,
        comment=comment,
        forward_count=forward_count,
        jump_url=jump_url,
        comment_type=_to_int(basic.get("comment_type")),
        comment_id=_text(basic.get("comment_id_str") or basic.get("rid_str")),
    )


def parse_dynamic_page(data: Any, uid: int = 0) -> DynamicPage:
    """解析 feed/space 返回的 data 段。"""

    payload = data if isinstance(data, dict) else {}
    items: list[DynamicItem] = []
    seen: set[str] = set()
    for raw in payload.get("items") or []:
        item = parse_dynamic_item(raw)
        if item is None:
            continue
        key = item.dynamic_id or f"{item.pub_ts}:{item.text[:20]}"
        if key in seen:
            continue
        seen.add(key)
        items.append(item)
    return DynamicPage(
        uid=_to_int(uid),
        offset=_text(payload.get("offset")),
        has_more=bool(payload.get("has_more")),
        total=_to_int(payload.get("total")),
        items=items,
    )


# ------------------------------------------------------------------ #
# 序列化（缓存用）
# ------------------------------------------------------------------ #


def item_to_dict(item: DynamicItem | None) -> dict | None:
    return asdict(item) if item is not None else None


def item_from_dict(payload: Any) -> DynamicItem | None:
    if not isinstance(payload, dict):
        return None
    try:
        images = [
            DynamicImage(
                url=_text(raw.get("url")),
                width=_to_int(raw.get("width")),
                height=_to_int(raw.get("height")),
            )
            for raw in payload.get("images") or []
            if isinstance(raw, dict)
        ]
        video_raw = payload.get("video")
        video = None
        if isinstance(video_raw, dict) and video_raw.get("bvid"):
            video = DynamicVideo(
                bvid=_text(video_raw.get("bvid")),
                title=_text(video_raw.get("title")),
                duration=_text(video_raw.get("duration")),
                cover=_text(video_raw.get("cover")),
            )
        return DynamicItem(
            dynamic_id=_text(payload.get("dynamic_id")),
            kind=_text(payload.get("kind")) or "other",
            raw_type=_text(payload.get("raw_type")),
            author=_text(payload.get("author")),
            author_uid=_to_int(payload.get("author_uid")),
            pub_ts=_to_int(payload.get("pub_ts")),
            text=_text(payload.get("text")),
            topic=_text(payload.get("topic")),
            images=images,
            video=video,
            article_title=_text(payload.get("article_title")),
            forward=item_from_dict(payload.get("forward")),
            like=_to_int(payload.get("like")),
            comment=_to_int(payload.get("comment")),
            forward_count=_to_int(payload.get("forward_count")),
            jump_url=_text(payload.get("jump_url")),
            comment_type=_to_int(payload.get("comment_type")),
            comment_id=_text(payload.get("comment_id")),
            captions=[str(part) for part in (payload.get("captions") or []) if part],
            ocr_texts=[str(part) for part in (payload.get("ocr_texts") or []) if part],
            top_comments=[
                dict(entry)
                for entry in (payload.get("top_comments") or [])
                if isinstance(entry, dict) and entry.get("content")
            ],
        )
    except Exception:
        return None


def page_to_payload(page: DynamicPage, created: float | None = None) -> dict:
    return {
        "uid": int(page.uid or 0),
        "offset": page.offset,
        "has_more": bool(page.has_more),
        "total": int(page.total or 0),
        "items": [item_to_dict(item) for item in page.items if item is not None],
        "created": float(created if created is not None else time.time()),
    }


def page_from_payload(payload: Any) -> DynamicPage | None:
    if not isinstance(payload, dict):
        return None
    items = [
        item
        for item in (item_from_dict(raw) for raw in payload.get("items") or [])
        if item is not None
    ]
    return DynamicPage(
        uid=_to_int(payload.get("uid")),
        offset=_text(payload.get("offset")),
        has_more=bool(payload.get("has_more")),
        total=_to_int(payload.get("total")),
        items=items,
    )


# ------------------------------------------------------------------ #
# 格式化
# ------------------------------------------------------------------ #


def _clock(ts: int) -> str:
    if ts <= 0:
        return "时间未知"
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
    except Exception:
        return "时间未知"


def _clip(value: str, limit: int) -> str:
    text = str(value or "").strip().replace("\r", "")
    if limit > 0 and len(text) > limit:
        return text[:limit].rstrip() + "…"
    return text


def _format_media(
    item: DynamicItem,
    include_stats: bool,
    include_forward: bool,
    include_comments: bool = True,
) -> list[str]:
    lines: list[str] = []
    if item.video is not None and item.video.bvid:
        video = item.video
        title = f"《{video.title}》" if video.title else ""
        duration = f" 时长 {video.duration}" if video.duration else ""
        lines.append(f"视频：{video.bvid} {title}{duration}".strip())
    if item.article_title:
        lines.append(f"标题：{_clip(item.article_title, 100)}")
    if item.topic:
        lines.append(f"话题：#{item.topic}#")
    if item.text:
        lines.append(f"文本：{_clip(item.text.replace(chr(10), ' / '), 260)}")
    if item.images:
        if item.captions:
            captions = [
                f"图{index}：{_clip(caption, 140)}"
                for index, caption in enumerate(item.captions, 1)
                if str(caption).strip()
            ]
            if captions:
                lines.append(
                    f"图片（{len(item.images)} 张，已转述）：" + "；".join(captions)
                )
            else:
                lines.append(f"图片：{len(item.images)} 张（本次未转述）")
        else:
            lines.append(f"图片：{len(item.images)} 张（本次未转述）")
        if item.ocr_texts:
            ocr_bits = [
                f"图{index}：{_clip(text, 180)}"
                for index, text in enumerate(item.ocr_texts, 1)
                if str(text).strip()
            ]
            if ocr_bits:
                lines.append("图片文字（OCR）：" + "；".join(ocr_bits))
    if include_forward and item.forward is not None:
        origin = item.forward
        origin_author = origin.author or "原作者"
        origin_lines = [
            line
            for line in _format_media(origin, include_stats=False, include_forward=False)
            if line
        ]
        origin_desc = " / ".join(origin_lines) if origin_lines else "（原动态无可读内容）"
        lines.append(f"原动态（原作者 {origin_author}）：{origin_desc}")
    if include_stats:
        stats: list[str] = []
        if item.like:
            stats.append(f"点赞 {item.like}")
        if item.comment:
            stats.append(f"评论 {item.comment}")
        if item.forward_count:
            stats.append(f"转发 {item.forward_count}")
        if stats:
            lines.append("互动：" + " / ".join(stats))
    if include_comments and item.top_comments:
        parts = []
        for entry in item.top_comments[:3]:
            uname = _clip(str(entry.get("uname") or "网友"), 20)
            content = _clip(str(entry.get("content") or "").replace(chr(10), " "), 120)
            if not content:
                continue
            tag = "[置顶]" if entry.get("pinned") else ("[UP]" if entry.get("role") == "up" else "")
            like = _to_int(entry.get("like"))
            like_str = f"（{like}赞）" if like > 0 else ""
            parts.append(f"{tag}{uname}: {content}{like_str}")
        if parts:
            lines.append("热评：" + " | ".join(parts))
    return lines


def format_digest(
    page: DynamicPage,
    *,
    name: str = "",
    count: int = 5,
    kind_filter: str = "all",
    include_stats: bool = True,
    include_forward: bool = True,
    include_comments: bool = True,
    max_chars: int = 2000,
    now: float | None = None,
) -> str:
    """把一页动态排成模型/指令可直接读的紧凑文本。"""

    normalized_kind = normalize_kind_filter(kind_filter)
    filtered = filter_items_by_kind(list(page.items or []), normalized_kind)
    items = filtered[: max(1, int(count))]
    uid = int(page.uid or 0)
    who = name or (f"UID {uid}" if uid else "该 UP")
    header_bits = [f"UP：{who}"]
    if uid and name:
        header_bits.append(f"UID {uid}")
    if normalized_kind != "all":
        header_bits.append(f"筛选：{KIND_LABELS.get(normalized_kind, normalized_kind)}")
    header_bits.append(f"最近 {len(items)} 条动态")
    header_bits.append(
        "拉取时间 " + time.strftime("%Y-%m-%d %H:%M", time.localtime(now if now is not None else time.time()))
    )
    lines: list[str] = [" · ".join(header_bits)]
    if not items:
        if normalized_kind != "all":
            lines.append(f"（当前页没有「{KIND_LABELS.get(normalized_kind, normalized_kind)}」）")
        else:
            lines.append("（没有读到任何公开动态）")
        return "\n".join(lines)
    for index, item in enumerate(items, 1):
        label = KIND_LABELS.get(item.kind, "动态")
        lines.append(f"[{index}] {_clock(item.pub_ts)} · {label}")
        for line in _format_media(
            item,
            include_stats,
            include_forward,
            include_comments=include_comments,
        ):
            lines.append("    " + line)
    text = "\n".join(lines)
    if max_chars > 0 and len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
        text += "\n（动态内容较长，已截断）"
    return text


# ------------------------------------------------------------------ #
# 图片转述
# ------------------------------------------------------------------ #


async def describe_images(
    context: Any,
    provider_id: str,
    image_paths: list[str],
    *,
    timeout: int = 45,
) -> list[str]:
    """并发调用视觉模型逐张转述动态图片；失败项返回空串。"""

    if not provider_id or not image_paths:
        return ["" for _ in image_paths]

    async def one(path: str) -> str:
        try:
            response = await asyncio.wait_for(
                context.llm_generate(
                    chat_provider_id=provider_id,
                    prompt=CAPTION_PROMPT,
                    image_urls=[str(path)],
                    system_prompt=CAPTION_SYSTEM_PROMPT,
                    request_max_retries=1,
                ),
                timeout=timeout,
            )
            text = _text(getattr(response, "completion_text", "") or "")
            return _clip(text, 160)
        except Exception as exc:
            logger.warning(f"{LOG} 图片转述失败：{type(exc).__name__}: {exc}")
            return ""

    results = await asyncio.gather(*(one(path) for path in image_paths))
    return [str(item or "") for item in results]



def ocr_images(
    image_paths: list[str],
    *,
    engine_name: str = "auto",
    use_gpu: Any = "auto",
    min_confidence: float = 0.6,
    max_chars: int = 320,
) -> list[str]:
    """批量 OCR 静态图片（复用 eyes_ocr.extract_image_text 与单一模型实例）。"""

    if not image_paths:
        return []
    try:
        import eyes_ocr as ocr

        engine = ocr._make_engine(engine_name, use_gpu=use_gpu)
    except Exception as exc:
        logger.info(f"{LOG} 动态图片 OCR 不可用：{type(exc).__name__}: {exc}")
        return ["" for _ in image_paths]
    outputs: list[str] = []
    for path in image_paths:
        try:
            text, _conf = ocr.extract_image_text(
                path,
                engine_name=engine_name,
                use_gpu=use_gpu,
                min_confidence=min_confidence,
                max_chars=max_chars,
                engine=engine,
            )
            outputs.append(str(text or "").strip())
        except Exception as exc:
            logger.info(f"{LOG} 动态图片 OCR 单张失败：{type(exc).__name__}: {exc}")
            outputs.append("")
    return outputs
