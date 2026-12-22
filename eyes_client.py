"""B 站数据层：视频信息 / 字幕 / 评论 / 弹幕密度 / 取流截帧 / UP 查询。

全部方法为同步实现，插件侧用 asyncio.to_thread 调用，避免阻塞事件循环。
"""

from __future__ import annotations

import base64
import html
import json
import math
import random
import re
import string
import subprocess
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from eyes_clean import (
    danmaku_keywords,
    extract_time_marks,
    is_low_value_comment,
)
from eyes_wbi import UA, BiliHTTP


class BiliError(Exception):
    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}")


SPACE_DYNAMIC_FEATURES = (
    "itemOpusStyle,listOnlyfans,opusBigCover,onlyfansVote,"
    "forwardListHidden,decorationCard,commentsNewVersion"
)
_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VIDEO_SIZE_RE = re.compile(r"Video:[^\n]*?(\d{2,5})x(\d{2,5})")


def parse_ffmpeg_probe(stderr: str) -> tuple[int, int, int]:
    """解析 `ffmpeg -i` 的 stderr，返回 (时长秒, 宽, 高)。

    imageio-ffmpeg 只带 ffmpeg 不带 ffprobe，所以这里用 `ffmpeg -i`
    打印的媒体信息探测本地视频；任何字段缺失都返回 0。
    """

    text = str(stderr or "")
    duration = 0
    match = _DURATION_RE.search(text)
    if match:
        hours, minutes, seconds = match.groups()
        duration = int(
            round(int(hours) * 3600 + int(minutes) * 60 + float(seconds))
        )
    width = height = 0
    size = _VIDEO_SIZE_RE.search(text)
    if size:
        width, height = int(size.group(1)), int(size.group(2))
    return duration, width, height


def local_video_key(digest: str) -> str:
    """由文件内容摘要生成稳定的本地视频伪 BVID，用于缓存/帧目录。"""

    return f"LOCAL_{str(digest or '')[:12].upper()}"


BV_RE = re.compile(r"BV[0-9A-Za-z]{10}")
AV_RE = re.compile(r"av(\d+)", re.IGNORECASE)
SPACE_RE = re.compile(r"space\.bilibili\.com/(\d+)")
URL_RE = re.compile(r"https?://[^\s，。！？、）)】\]]+")
B23_RE = re.compile(r"https?://b23\.tv/[0-9A-Za-z]+")


def extract_video_refs(text: str) -> list[str]:
    """提取视频标识（BV/av/短链），保持出现顺序，去重。"""

    refs: list[str] = []
    for match in BV_RE.finditer(text or ""):
        if match.group(0) not in refs:
            refs.append(match.group(0))
    for match in AV_RE.finditer(text or ""):
        ref = "av" + match.group(1)
        if ref not in refs:
            refs.append(ref)
    for match in B23_RE.finditer(text or ""):
        if match.group(0) not in refs:
            refs.append(match.group(0))
    return refs


def extract_space_refs(text: str) -> list[str]:
    return list(dict.fromkeys(SPACE_RE.findall(text or "")))


def extract_page(text: str) -> int | None:
    match = re.search(r"[?&]p=(\d+)", text or "")
    if match:
        try:
            return max(1, int(match.group(1)))
        except Exception:
            return None
    return None


UID_QUERY_RE = re.compile(r"(?i)^\s*uid\s*[:：]?\s*(\d+)\s*$")


def normalize_up_query(text: str) -> str:
    """宽容解析 UP 查询：uid:123 / uid：123 / UID:123 / uid 123 / uid123 / 123。"""

    value = str(text or "").strip()
    match = UID_QUERY_RE.match(value)
    if match:
        return match.group(1)
    return value


def parse_time_point(value: str | int | float) -> float | None:
    """解析时间点：30 / "30" / "00:30" / "1:02:03"；非法返回 None。"""

    text = str(value or "").strip()
    if not text:
        return None
    try:
        if ":" not in text:
            seconds = float(text)
        else:
            parts = [part.strip() for part in text.split(":")]
            if not 2 <= len(parts) <= 3:
                return None
            numbers = [float(part) for part in parts]
            seconds = 0.0
            for number in numbers:
                seconds = seconds * 60 + number
        if seconds < 0 or seconds != seconds:
            return None
        return round(seconds, 2)
    except Exception:
        return None


@dataclass
class VideoInfo:
    bvid: str
    aid: int
    cid: int
    page: int
    page_count: int
    title: str
    up_name: str
    up_uid: int
    duration: int
    desc: str
    pubdate: int = 0
    views: int = 0
    danmaku: int = 0
    replies: int = 0
    likes: int = 0
    coins: int = 0
    favorites: int = 0
    shares: int = 0


@dataclass
class CommentItem:
    uname: str
    content: str
    like: int
    replies: list[str] = field(default_factory=list)
    pinned: bool = False
    role: str = "audience"
    time_marks: list[str] = field(default_factory=list)


@dataclass
class UpInfo:
    uid: int
    name: str
    sign: str
    level: int
    fans: int
    archives: list[str]
    archive_count: int = 0
    archive_source: str = "official"


# B 站空间接口的风控参数；仿照 yt-dlp 每次随机生成，固定值反而更容易 412
def dm_params() -> dict[str, str]:
    width, height = random.choice(
        ((1920, 1080), (1366, 768), (1536, 864), (1280, 720))
    )
    rnd = math.floor(114 * random.random())
    wh = [2 * width + 2 * height + 3 * rnd, 4 * width - height + rnd, rnd]
    rnd2 = math.floor(514 * random.random())
    of = [3 * 10 + 2 * 10 + rnd2, 4 * 10 - 4 * 10 + 2 * rnd2, rnd2]
    return {
        "dm_img_list": "[]",
        "dm_img_str": base64.b64encode(
            "".join(random.choices(string.printable, k=random.randint(16, 64))).encode()
        )[:-2].decode(),
        "dm_cover_img_str": base64.b64encode(
            "".join(random.choices(string.printable, k=random.randint(32, 128))).encode()
        )[:-2].decode(),
        "dm_img_inter": json.dumps(
            {"ds": [], "wh": wh, "of": of}, separators=(",", ":")
        ),
    }


@dataclass
class LoginStatus:
    is_login: bool
    uid: int = 0
    uname: str = ""
    message: str = ""


@dataclass
class SubtitleTrack:
    lang: str
    lang_doc: str
    lines: list[tuple[float, str]] = field(default_factory=list)
    role: str = "primary"
    is_ai: bool = False
    bilingual: bool = False
    origin: str = "official"
    confidence: float = 1.0


@dataclass
class Material:
    video: VideoInfo
    subtitles: list[tuple[float, str]] = field(default_factory=list)
    subtitle_source: str = "official"
    ocr_status: str = "unknown"
    subtitle_lang: str = ""
    subtitle_lang_doc: str = ""
    subtitle_tracks: list[SubtitleTrack] = field(default_factory=list)
    secondary_subtitles: list[tuple[float, str]] = field(default_factory=list)
    secondary_lang: str = ""
    secondary_lang_doc: str = ""
    official_status: str = "unknown"
    asr_subtitles: list[tuple[float, str]] = field(default_factory=list)
    asr_status: str = "unknown"
    asr_fingerprint: str = ""
    audio_transcript_partial: bool = False
    frame_plan: dict = field(default_factory=dict)
    frame_layout: list[dict] = field(default_factory=list)
    enhanced_sheet: bool = False
    comments: list[CommentItem] = field(default_factory=list)
    danmaku_peaks: list[float] = field(default_factory=list)
    danmaku_keywords: list[tuple[float, str]] = field(default_factory=list)
    view_points: list[float] = field(default_factory=list)
    frames: list[Path] = field(default_factory=list)
    frame_times: list[float] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    cached_digest: str | None = None
    # 聊天里直接发送/引用的视频文件；有值时走本地视频管线，
    # 不访问 B站播放器/字幕/评论接口，只分析画面与声音。
    local_video: Path | None = None


@dataclass
class StreamInfo:
    video_url: str
    audio_url: str
    height: int


class BiliClient:
    def __init__(
        self,
        sessdata: str = "",
        user_agent: str = "",
        timeout: int = 20,
        interval: float = 0.8,
        archive_fallback_enabled: bool = True,
        archive_fallback_api: str = "https://uapis.cn/api/v1/social/bilibili",
    ):
        self.http = BiliHTTP(sessdata, user_agent, interval)
        self.timeout = int(timeout)
        self.archive_fallback_enabled = bool(archive_fallback_enabled)
        self.archive_fallback_api = str(archive_fallback_api or "").strip().rstrip("/")
        self._ffmpeg: str | None = None

    # -- 基础 ---------------------------------------------------------

    def _api(self, path: str) -> str:
        return "https://api.bilibili.com" + path

    def _check(self, payload: dict, what: str) -> dict:
        code = payload.get("code")
        if code != 0:
            if code in (-101, -111):
                raise BiliError("need_login", f"{what} 需要登录态（code={code}）")
            if code in (-412, -352, -799):
                raise BiliError("rate_limited", f"{what} 触发风控（code={code}）")
            if code == -404:
                raise BiliError("not_found", f"{what} 不存在（code={code}）")
            raise BiliError("api_error", f"{what} 失败 code={code} {payload.get('message')}")
        return payload.get("data") or {}

    def resolve_short(self, url: str) -> str:
        try:
            final = self.http.request(url)  # 会跟随重定向
            text = final.decode("utf-8", "replace")
        except Exception as exc:
            raise BiliError("network", f"短链解析失败：{exc}") from exc
        match = BV_RE.search(text)
        if match:
            return match.group(0)
        raise BiliError("not_found", "短链里没有找到 BV 号")

    def get_video(self, ref: str, page: int | None = None) -> VideoInfo:
        if ref.startswith("http"):
            if "b23.tv" in ref:
                ref = self.resolve_short(ref)
            else:
                match = BV_RE.search(ref)
                if match:
                    ref = match.group(0)
        if ref.startswith("BV"):
            data = self._check(
                self.http.get_json(
                    self._api(f"/x/web-interface/view?bvid={ref}"),
                    timeout=self.timeout,
                ),
                "视频信息",
            )
        elif ref.lower().startswith("av"):
            data = self._check(
                self.http.get_json(
                    self._api(f"/x/web-interface/view?aid={ref[2:]}"),
                    timeout=self.timeout,
                ),
                "视频信息",
            )
        else:
            raise BiliError("not_found", f"无法识别的视频标识：{ref}")

        pages = data.get("pages") or []
        page_count = len(pages) or 1
        index = min(max(1, page or 1), page_count)
        page_data = pages[index - 1] if pages else data
        stat = data.get("stat") or {}
        video = VideoInfo(
            bvid=str(data.get("bvid") or ref),
            aid=int(data.get("aid") or 0),
            cid=int(page_data.get("cid") or data.get("cid") or 0),
            page=index,
            page_count=page_count,
            title=str(data.get("title") or ""),
            up_name=str((data.get("owner") or {}).get("name") or ""),
            up_uid=int((data.get("owner") or {}).get("mid") or 0),
            duration=int(page_data.get("duration") or data.get("duration") or 0),
            desc=str(data.get("desc") or ""),
            pubdate=int(data.get("pubdate") or 0),
            views=int(stat.get("view") or 0),
            danmaku=int(stat.get("danmaku") or 0),
            replies=int(stat.get("reply") or 0),
            likes=int(stat.get("like") or 0),
            coins=int(stat.get("coin") or 0),
            favorites=int(stat.get("favorite") or 0),
            shares=int(stat.get("share") or 0),
        )
        return video

    # -- 播放器 / 字幕 -------------------------------------------------

    def get_player(self, bvid: str, cid: int) -> dict:
        url = self.http.wbi_url(
            self._api("/x/player/wbi/v2"), {"bvid": bvid, "cid": cid}
        )
        return self._check(self.http.get_json(url, timeout=self.timeout), "播放器信息")

    def get_view_point_times(self, player: dict) -> list[float]:
        points = []
        for item in player.get("view_points") or []:
            if not isinstance(item, dict):
                continue
            for key in ("time", "from", "start", "timestamp"):
                value = item.get(key)
                if isinstance(value, (int, float)) and value >= 0:
                    points.append(float(value))
                    break
        return points

    @staticmethod
    def lang_family(lang: str) -> str:
        value = str(lang or "").strip().lower().replace("_", "-")
        if value.startswith("ai-"):
            value = value[3:]
        if not value:
            return ""
        if value.startswith("zh") or value in {"chinese", "zh-cn", "zh-hans"}:
            return "zh"
        if value.startswith("en") or value in {"english"}:
            return "en"
        if value.startswith("ja") or value in {"jp", "japanese"}:
            return "ja"
        if value.startswith("ko") or value in {"korean"}:
            return "ko"
        return value.split("-", 1)[0]

    @staticmethod
    def _subtitle_meta(item: dict) -> dict:
        return {
            "lan": str(item.get("lan") or "").strip(),
            "lang_doc": str(item.get("lan_doc") or item.get("lan") or "").strip(),
            "url": str(item.get("subtitle_url") or "").strip(),
            "is_ai": bool(item.get("ai_type"))
            or str(item.get("lan") or "").lower().startswith("ai-"),
        }

    @classmethod
    def _ordered_subtitle_metas(
        cls,
        metas: list[dict],
        langs: list[str],
        *,
        exclude_families: set[str] | None = None,
        exclude_urls: set[str] | None = None,
    ) -> list[dict]:
        wanted = [str(item).strip().lower() for item in langs if str(item).strip()]
        blocked_families = exclude_families or set()
        blocked_urls = exclude_urls or set()

        def score(meta: dict) -> tuple[int, int, int, int]:
            lang = str(meta.get("lan") or "").lower()
            family = cls.lang_family(lang)
            exact = next(
                (i for i, value in enumerate(wanted) if value == lang),
                len(wanted),
            )
            family_match = next(
                (
                    i
                    for i, value in enumerate(wanted)
                    if cls.lang_family(value) == family
                ),
                len(wanted),
            )
            return (exact, family_match, 1 if meta.get("is_ai") else 0, metas.index(meta))

        candidates = [
            meta
            for meta in metas
            if meta.get("url")
            and cls.lang_family(str(meta.get("lan") or "")) not in blocked_families
            and meta.get("url") not in blocked_urls
        ]
        return sorted(candidates, key=score)

    def _fetch_subtitle_track(
        self,
        meta: dict,
        role: str,
        max_lines: int,
    ) -> SubtitleTrack | None:
        try:
            url = self.http.absolute(str(meta.get("url") or ""))
        except Exception:
            return None
        if not url:
            return None
        try:
            payload = self.http.get_json(url, timeout=self.timeout)
        except Exception:
            return None
        lines: list[tuple[float, str]] = []
        for item in (payload.get("body") or [])[:max_lines]:
            content = str(item.get("content") or "").strip()
            if not content:
                continue
            try:
                stamp = float(item.get("from") or 0)
            except (TypeError, ValueError):
                stamp = 0.0
            lines.append((stamp, content))
        if not lines:
            return None
        sample = " ".join(content for _stamp, content in lines[:40])
        cjk = len(re.findall(r"[一-鿿]", sample))
        latin = len(re.findall(r"[A-Za-z]", sample))
        return SubtitleTrack(
            lang=str(meta.get("lan") or ""),
            lang_doc=str(meta.get("lang_doc") or meta.get("lan") or ""),
            lines=lines,
            role=role,
            is_ai=bool(meta.get("is_ai")),
            bilingual=cjk >= 4 and latin >= 12,
            origin="ai" if meta.get("is_ai") else "official",
            confidence=1.0,
        )

    def get_subtitle_tracks(
        self,
        player: dict,
        langs: list[str],
        secondary_langs: list[str] | None = None,
        dual: bool = True,
        max_lines: int = 2000,
    ) -> list[SubtitleTrack]:
        """选择主字幕轨，并在启用时补充一条不同语系的辅轨。"""

        raw = (player.get("subtitle") or {}).get("subtitles") or []
        metas: list[dict] = []
        seen_urls: set[str] = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            meta = self._subtitle_meta(item)
            if not meta["url"] or meta["url"] in seen_urls:
                continue
            seen_urls.add(meta["url"])
            metas.append(meta)
        if not metas:
            return []

        primary: SubtitleTrack | None = None
        primary_url = ""
        for meta in self._ordered_subtitle_metas(metas, langs):
            primary = self._fetch_subtitle_track(meta, "primary", max_lines)
            if primary is not None:
                primary_url = str(meta.get("url") or "")
                break
        if primary is None:
            return []

        tracks = [primary]
        if not dual:
            return tracks
        secondary_candidates = self._ordered_subtitle_metas(
            metas,
            secondary_langs or [],
            exclude_families={self.lang_family(primary.lang)},
            exclude_urls={primary_url},
        )
        if not secondary_candidates:
            secondary_candidates = self._ordered_subtitle_metas(
                metas,
                [],
                exclude_families={self.lang_family(primary.lang)},
                exclude_urls={primary_url},
            )
        for meta in secondary_candidates:
            secondary = self._fetch_subtitle_track(meta, "secondary", max_lines)
            if secondary is not None:
                tracks.append(secondary)
                break
        return tracks

    def get_subtitles(
        self,
        player: dict,
        langs: list[str],
        max_lines: int = 2000,
    ) -> list[tuple[float, str]]:
        tracks = self.get_subtitle_tracks(
            player,
            langs,
            secondary_langs=[],
            dual=False,
            max_lines=max_lines,
        )
        return tracks[0].lines if tracks else []

    # -- 评论 -----------------------------------------------------------

    def get_comments(
        self,
        aid: int,
        limit: int = 12,
        reply_limit: int = 3,
        filter_ads: bool = True,
        include_pinned: bool = True,
        up_uid: int = 0,
        *,
        comment_type: int = 1,
    ) -> list[CommentItem]:
        url = self._api(
            f"/x/v2/reply?type={int(comment_type)}&oid={aid}&pn=1&ps={max(1, min(limit, 20))}&sort=2"
        )
        data = self._check(self.http.get_json(url, timeout=self.timeout), "评论")
        result: list[CommentItem] = []
        seen: set[str] = set()

        def add(item: dict, pinned: bool = False) -> None:
            content = str((item.get("content") or {}).get("message") or "").strip()
            if not content or content in seen:
                return
            if filter_ads and _looks_like_ad(content):
                return
            if not pinned and is_low_value_comment(content):
                return
            mid = int((item.get("member") or {}).get("mid") or 0)
            role = "up" if up_uid and mid == int(up_uid) else "audience"
            sub = []
            for child in (item.get("replies") or [])[:reply_limit]:
                child_content = str(
                    (child.get("content") or {}).get("message") or ""
                ).strip()
                if child_content:
                    sub.append(child_content[:200])
            seen.add(content)
            result.append(
                CommentItem(
                    uname=str((item.get("member") or {}).get("uname") or ""),
                    content=content[:500],
                    like=int(item.get("like") or 0),
                    replies=sub,
                    pinned=pinned,
                    role=role,
                    time_marks=extract_time_marks(content),
                )
            )

        if include_pinned:
            for item in data.get("top_replies") or []:
                add(item, pinned=True)
                if len(result) >= limit:
                    break
        for item in data.get("replies") or []:
            add(item)
            if len(result) >= limit:
                break
        return result

    # -- 弹幕密度 -------------------------------------------------------

    def get_danmaku_insights(
        self, cid: int, duration: int, top: int = 8, keyword_limit: int = 6
    ) -> tuple[list[float], list[tuple[float, str]]]:
        """返回 (高能时间点, [(时间点, 关键词)])，过滤打卡/666 等刷屏。"""

        try:
            raw = self.http.request(
                self._api(f"/x/v1/dm/list.so?oid={cid}"), timeout=self.timeout
            )
        except Exception:
            return [], []
        text = raw.decode("utf-8", "replace")
        entries = re.findall(r'<d p="([^"]+)">(.*?)</d>', text, re.S)
        step = max(1, int(duration or 0) // 60)
        buckets: dict[int, list[str]] = {}
        counts: dict[int, int] = {}
        for param, content in entries:
            try:
                timestamp = float(param.split(",")[0])
            except Exception:
                continue
            bin_index = int(timestamp // step)
            counts[bin_index] = counts.get(bin_index, 0) + 1
            cleaned = html.unescape(re.sub(r"<[^>]+>", "", content)).strip()
            if cleaned:
                buckets.setdefault(bin_index, []).append(cleaned)
        if not counts:
            return [], []
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:top]
        peaks = [bin_index * step + step / 2 for bin_index, _ in ranked]
        keywords: list[tuple[float, str]] = []
        for bin_index, _count in ranked:
            words = danmaku_keywords(buckets.get(bin_index, []), keyword_limit)
            if words:
                keywords.append((bin_index * step + step / 2, "、".join(words)))
        return peaks, keywords

    # -- 取流 / 截帧 ----------------------------------------------------

    def get_stream_info(self, bvid: str, cid: int) -> StreamInfo:
        """取视频流和音频流；没有独立音轨时 audio_url 为空。"""

        url = self.http.wbi_url(
            self._api("/x/player/wbi/playurl"),
            {"bvid": bvid, "cid": cid, "qn": 32, "fnval": 16, "fourk": 1},
        )
        data = self._check(self.http.get_json(url, timeout=self.timeout), "播放地址")
        dash = data.get("dash") or {}
        videos = [
            item
            for item in dash.get("video") or []
            if item.get("baseUrl") or item.get("base_url")
        ]
        video_url = ""
        height = 0
        if videos:
            videos.sort(key=lambda item: int(item.get("height") or 0))
            chosen = next(
                (v for v in videos if int(v.get("height") or 0) >= 360), videos[-1]
            )
            video_url = str(chosen.get("baseUrl") or chosen.get("base_url"))
            height = int(chosen.get("height") or 0)
        else:
            durl = [item for item in data.get("durl") or [] if item.get("url")]
            if durl:
                video_url = str(durl[0]["url"])

        audio_url = ""
        audios = [
            item
            for item in dash.get("audio") or []
            if item.get("baseUrl") or item.get("base_url")
        ]
        if audios:
            # ASR 只需要清晰人声，选低码率音轨以减少下载量。
            audios.sort(key=lambda item: int(item.get("bandwidth") or 0))
            audio_url = str(
                audios[0].get("baseUrl") or audios[0].get("base_url")
            )
        if not video_url:
            raise BiliError("no_stream", "播放接口没有返回可用视频流")
        return StreamInfo(video_url=video_url, audio_url=audio_url, height=height)

    def get_playurl(self, bvid: str, cid: int) -> tuple[str, int]:
        """兼容旧调用：只返回视频流和高度。"""

        info = self.get_stream_info(bvid, cid)
        return info.video_url, info.height

    def _ffmpeg_exe(self) -> str:
        if self._ffmpeg:
            return self._ffmpeg
        try:
            import imageio_ffmpeg  # type: ignore

            self._ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            self._ffmpeg = "ffmpeg"
        return self._ffmpeg

    @staticmethod
    def _is_http_source(source: object) -> bool:
        return isinstance(source, str) and source.startswith(("http://", "https://"))

    def _source_usable(self, source: object) -> bool:
        """支持 B站 http 流和聊天视频落地后的本地文件。"""

        if self._is_http_source(source):
            return True
        if not isinstance(source, (str, Path)) or not str(source):
            return False
        try:
            return Path(source).is_file()
        except OSError:
            return False

    def _input_header_args(self, source: object, referer: str) -> list[str]:
        """B站流需要 Referer；本地文件不能带 http 协议参数。"""

        if not self._is_http_source(source):
            return []
        headers = (
            f"Referer: {referer}\r\n"
            f"User-Agent: {self.http._headers.get('User-Agent', '')}\r\n"
        )
        return ["-headers", headers]

    def probe_media(self, path: str | Path) -> tuple[int, int, int]:
        """探测本地视频时长与分辨率；失败返回 (0, 0, 0)。"""

        if not self._source_usable(path):
            return 0, 0, 0
        try:
            result = subprocess.run(
                [self._ffmpeg_exe(), "-hide_banner", "-i", str(path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=30,
            )
        except Exception:
            return 0, 0, 0
        return parse_ffmpeg_probe((result.stderr or b"").decode("utf-8", "replace"))

    def select_timestamps(
        self,
        duration: int,
        view_points: list[float],
        danmaku_peaks: list[float],
        count: int,
        subtitles: list[tuple[float, str]] | None = None,
    ) -> list[float]:
        candidates: list[float] = []
        candidates.extend(view_points)
        candidates.extend(danmaku_peaks)
        # 字幕高信息段：优先选择字数多/带问号的句子
        subtitle_candidates: list[tuple[int, float]] = []
        for timestamp, text in subtitles or []:
            plain = re.sub(r"\s+", "", str(text or ""))
            if len(plain) < 6:
                continue
            score = len(plain) + (4 if any(ch in plain for ch in "？?！!") else 0)
            subtitle_candidates.append((score, float(timestamp)))
        subtitle_candidates.sort(reverse=True)
        for _score, timestamp in subtitle_candidates[: max(2, count // 3)]:
            candidates.append(timestamp)
        # 均匀保底
        for index in range(count):
            candidates.append(
                duration * (0.05 + 0.9 * index / max(1, count - 1))
            )
        chosen: list[float] = []
        lower = duration * 0.05 if duration else 0
        upper = duration * 0.95 if duration else 0
        for value in candidates:
            if value < lower or value > upper:
                continue
            if all(abs(value - existing) >= 3 for existing in chosen):
                chosen.append(round(value, 1))
            if len(chosen) >= count:
                break
        return sorted(chosen)[:count]

    def extract_frames(
        self,
        stream_url: str,
        timestamps: list[float],
        out_dir: Path,
        height: int = 480,
        max_mb: float = 3.0,
        referer: str = "https://www.bilibili.com/",
    ) -> list[tuple[Path, float]]:
        if not self._source_usable(stream_url):
            return []
        out_dir.mkdir(parents=True, exist_ok=True)
        header_args = self._input_header_args(stream_url, referer)
        frames: list[tuple[Path, float]] = []
        for index, seconds in enumerate(timestamps, start=1):
            out = out_dir / f"frame_{index:02d}_{int(seconds)}s.jpg"
            cmd = [
                self._ffmpeg_exe(),
                "-hide_banner",
                "-loglevel",
                "error",
                *header_args,
                "-ss",
                f"{seconds:.1f}",
                "-i",
                stream_url,
                "-frames:v",
                "1",
                "-vf",
                f"scale=-2:{height}",
                "-q:v",
                "3",
                "-y",
                str(out),
            ]
            try:
                subprocess.run(cmd, check=True, capture_output=True, timeout=60)
            except Exception:
                continue
            if out.exists() and out.stat().st_size <= max_mb * 1024 * 1024:
                frames.append((out, seconds))
        return frames

    def iter_lowres_frames(
        self,
        stream_url: str,
        fps: int = 2,
        max_seconds: int = 1200,
        width: int = 64,
        height: int = 36,
        referer: str = "https://www.bilibili.com/",
    ):
        """单进程低分辨率采样，供增强模式计算画面变化分。"""

        if not self._source_usable(stream_url):
            return
        header_args = self._input_header_args(stream_url, referer)
        cmd = [
            self._ffmpeg_exe(),
            "-hide_banner",
            "-loglevel",
            "error",
            *header_args,
            "-i",
            stream_url,
            "-t",
            str(max(1, int(max_seconds))),
            "-vf",
            f"fps={max(1, int(fps))},scale={int(width)}:{int(height)}",
            "-an",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ]
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        frame_size = max(1, int(width)) * max(1, int(height)) * 3
        index = 0
        try:
            assert process.stdout is not None
            while True:
                raw = process.stdout.read(frame_size)
                if not raw or len(raw) < frame_size:
                    break
                yield index / max(1, int(fps)), raw
                index += 1
        finally:
            try:
                process.terminate()
                process.wait(timeout=3)
            except Exception:
                try:
                    process.kill()
                except Exception:
                    pass

    def iter_subtitle_frames(
        self,
        stream_url: str,
        duration: float,
        fps: int = 1,
        region: str = "auto",
        max_seconds: int = 1200,
        width: int = 960,
        height: int = 320,
        step: float = 1.0,
        referer: str = "https://www.bilibili.com/",
    ):
        """按 fps 输出裁剪后的字幕区域 RGB 帧，供 OCR 使用。"""

        if not self._source_usable(stream_url):
            return
        key = str(region or "auto").strip().lower()
        if key == "top":
            crop = "crop=iw:ih*0.35:0:0"
        else:
            crop = "crop=iw:ih*0.32:0:ih*0.68"
        header_args = self._input_header_args(stream_url, referer)
        limit = min(
            max(1, int(max_seconds or 1200)),
            max(1, int(duration or max_seconds or 1200)),
        )
        cmd = [
            self._ffmpeg_exe(),
            "-hide_banner",
            "-loglevel",
            "error",
            *header_args,
            "-i",
            stream_url,
            "-t",
            str(limit),
            "-vf",
            f"fps={1.0 / max(0.25, float(step)):.6f},{crop},scale={int(width)}:{int(height)}",
            "-an",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ]
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        frame_size = max(1, int(width)) * max(1, int(height)) * 3
        index = 0
        try:
            assert process.stdout is not None
            while True:
                raw = process.stdout.read(frame_size)
                if not raw or len(raw) < frame_size:
                    break
                yield index * max(0.25, float(step)), raw
                index += 1
        finally:
            try:
                process.terminate()
                process.wait(timeout=3)
            except Exception:
                try:
                    process.kill()
                except Exception:
                    pass

    def grab_subtitle_frame(
        self,
        stream_url: str,
        seconds: float,
        region: str = "auto",
        width: int = 960,
        height: int = 320,
        referer: str = "https://www.bilibili.com/",
    ) -> bytes:
        """精确抓取某一时刻的字幕区域 RGB 帧，供边界复核/候选帧 OCR。"""

        if not self._source_usable(stream_url):
            return b""
        key = str(region or "auto").strip().lower()
        crop = (
            "crop=iw:ih*0.35:0:0"
            if key == "top"
            else "crop=iw:ih*0.32:0:ih*0.68"
        )
        header_args = self._input_header_args(stream_url, referer)
        cmd = [
            self._ffmpeg_exe(),
            "-hide_banner",
            "-loglevel",
            "error",
            *header_args,
            "-ss",
            f"{max(0.0, float(seconds)):.3f}",
            "-i",
            stream_url,
            "-frames:v",
            "1",
            "-vf",
            f"{crop},scale={int(width)}:{int(height)}",
            "-an",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ]
        try:
            import subprocess

            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=20,
            )
            frame_size = max(1, int(width)) * max(1, int(height)) * 3
            raw = result.stdout or b""
            return raw if len(raw) >= frame_size else b""
        except Exception:
            return b""

    def extract_audio(
        self,
        stream_url: str,
        output_path: Path,
        max_seconds: int = 600,
        max_mb: float = 20.0,
        start_seconds: int = 0,
        referer: str = "https://www.bilibili.com/",
    ) -> bool:
        """从 B站流抽取轻量单声道音频，供 STT 使用。

        统一转成 16kHz / 单声道 / 32kbps mp3；没有独立音轨时也可直接传视频流。
        """

        if not self._source_usable(stream_url):
            return False
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            self._ffmpeg_exe(),
            "-hide_banner",
            "-loglevel",
            "error",
            *self._input_header_args(stream_url, referer),
        ]
        if int(start_seconds or 0) > 0:
            # 放在 -i 前是快速 seek，适合从远程流按段抽取。
            cmd.extend(["-ss", str(int(start_seconds))])
        cmd.extend(
            [
                "-i",
                stream_url,
                "-t",
                str(max(1, int(max_seconds))),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-b:a",
                "32k",
                "-y",
                str(output_path),
            ]
        )
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=90)
        except Exception:
            output_path.unlink(missing_ok=True)
            return False
        if not output_path.exists() or output_path.stat().st_size <= 0:
            return False
        if output_path.stat().st_size > max_mb * 1024 * 1024:
            output_path.unlink(missing_ok=True)
            return False
        return True

    # -- UP -------------------------------------------------------------

    def _fallback_archives(self, uid: int) -> tuple[list[str], int]:
        """官方空间接口被风控时，用可配置的第三方 API 兜底（只发送 UID，不带 Cookie）。"""

        if not self.archive_fallback_enabled or not self.archive_fallback_api:
            return [], 0
        url = (
            f"{self.archive_fallback_api}/archives"
            f"?mid={uid}&pn=1&ps=5&orderby=pubdate"
        )
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=min(self.timeout, 10)) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except Exception:
            return [], 0
        titles: list[str] = []
        for item in payload.get("videos") or []:
            title = str(item.get("title") or "").strip()
            if title:
                titles.append(title[:80])
        try:
            total = int(payload.get("total") or 0)
        except Exception:
            total = 0
        return titles[:5], total

    def get_up_profile(self, uid: int) -> UpInfo:
        """UP 主页信息。

        优先用 `x/web-interface/card`（游客可用），`space/wbi/acc/info` 在游客态
        很容易 -352/-799 风控，只作为兜底。
        """

        self.http.ensure_buvid()
        name = ""
        sign = ""
        level = 0
        fans = 0
        archive_count = 0
        try:
            card = self._check(
                self.http.get_json(
                    self._api(f"/x/web-interface/card?mid={uid}"),
                    timeout=min(self.timeout, 8),
                ),
                "UP 信息",
            )
            card_data = card.get("card") or {}
            name = str(card_data.get("name") or "")
            sign = str(card_data.get("sign") or "")
            level = int(((card_data.get("level_info") or {}).get("current_level")) or 0)
            fans = int(card_data.get("fans") or card.get("follower") or 0)
            archive_count = int(card.get("archive_count") or 0)
        except Exception:
            pass
        if not name:
            try:
                data = self._check(
                    self.http.get_json(
                        self.http.wbi_url(
                            self._api("/x/space/wbi/acc/info"), {"mid": uid}
                        ),
                        timeout=min(self.timeout, 8),
                    ),
                    "UP 信息",
                )
                name = str(data.get("name") or "")
                sign = str(data.get("sign") or "")
                level = int(
                    ((data.get("level_info") or {}).get("current_level")) or 0
                )
            except Exception:
                pass
        if fans <= 0:
            try:
                relation = self.http.get_json(
                    self.http.wbi_url(
                        self._api("/x/relation/stat"), {"vmid": uid}
                    ),
                    timeout=min(self.timeout, 8),
                )
                fans = int((relation.get("data") or {}).get("follower") or 0)
            except Exception:
                pass
        archives = []
        # 重试统一由 BiliHTTP.get_json 的指数退避处理，这里只尝试一次
        for _attempt in range(1):
            try:
                arc_data = self._check(
                    self.http.get_json(
                        self.http.wbi_url(
                            self._api("/x/space/wbi/arc/search"),
                            {
                                "mid": uid,
                                "ps": 5,
                                "pn": 1,
                                "order": "pubdate",
                                **dm_params(),
                            },
                        ),
                        timeout=min(self.timeout, 8),
                        headers={
                            "Referer": f"https://space.bilibili.com/{uid}/video",
                            "Origin": "https://space.bilibili.com",
                        },
                    ),
                    "UP 投稿",
                )
                for item in ((arc_data.get("list") or {}).get("vlist") or [])[:5]:
                    title = str(item.get("title") or "").strip()
                    if title:
                        archives.append(title[:80])
                if not archive_count:
                    archive_count = int(
                        (arc_data.get("page") or {}).get("count") or 0
                    )
                break
            except Exception:
                archives.clear()
        archive_source = "official" if archives else "none"
        if not archives:
            fallback_titles, fallback_total = self._fallback_archives(uid)
            if fallback_titles:
                archives = fallback_titles
                archive_source = "fallback"
                if fallback_total and not archive_count:
                    archive_count = fallback_total
        if not name:
            raise BiliError("need_login", f"找不到 UID {uid} 的公开主页信息")
        return UpInfo(
            uid=uid,
            name=name,
            sign=sign,
            level=level,
            fans=fans,
            archives=archives,
            archive_count=archive_count,
            archive_source=archive_source,
        )

    def search_up(self, keyword: str, limit: int = 5, exact: bool = True) -> list[UpInfo]:
        self.http.ensure_buvid()
        url = self._api(
            f"/x/web-interface/search/type?search_type=bili_user&keyword="
            + _quote(str(keyword))
        )
        try:
            payload = self.http.get_json(
                url,
                timeout=min(self.timeout, 8),
                headers={"Referer": "https://search.bilibili.com/"},
            )
        except Exception as exc:
            raise BiliError("network", f"UP 搜索失败：{exc}") from exc
        if payload.get("code") not in (0, None):
            raise BiliError("api_error", f"UP 搜索失败 code={payload.get('code')}")
        users = ((payload.get("data") or {}).get("result") or [])
        result: list[UpInfo] = []
        target = str(keyword).strip()
        for item in users:
            name = re.sub(r"<[^>]+>", "", str(item.get("uname") or "")).strip()
            if exact and name != target:
                continue
            result.append(
                UpInfo(
                    uid=int(item.get("mid") or item.get("uid") or 0),
                    name=name,
                    sign=str(item.get("usign") or ""),
                    level=int(item.get("level") or 0),
                    fans=int(item.get("fans") or 0),
                    archives=[],
                )
            )
            if len(result) >= limit:
                break
        return result

    # -- 动态 ---------------------------------------------------------

    def get_space_dynamics(
        self, uid: int, offset: str = "", page: int = 1
    ) -> dict:
        """UP 主空间动态列表（polymer/web-dynamic），返回 data 段。"""

        self.http.ensure_buvid()
        params = {
            "host_mid": int(uid),
            "offset": str(offset or ""),
            "page": max(1, int(page)),
            "timezone_offset": -480,
            "features": SPACE_DYNAMIC_FEATURES,
            **dm_params(),
        }
        url = self.http.wbi_url(
            self._api("/x/polymer/web-dynamic/v1/feed/space"), params
        )
        try:
            payload = self.http.get_json(
                url,
                timeout=min(self.timeout, 12),
                headers={
                    "Referer": f"https://space.bilibili.com/{int(uid)}/dynamic",
                    "Origin": "https://space.bilibili.com",
                },
            )
        except Exception as exc:
            raise BiliError("network", f"动态列表请求失败：{exc}") from exc
        self._check(payload, "UP 动态")
        return payload.get("data") or {}

    def get_dynamic_detail(self, dynamic_id: str) -> dict:
        """单条动态详情（t.bilibili.com / opus 链接用），返回 item 原始结构。"""

        did = re.sub(r"\D", "", str(dynamic_id or ""))
        if not did:
            raise BiliError("not_found", "动态 id 为空")
        self.http.ensure_buvid()
        url = self.http.wbi_url(
            self._api("/x/polymer/web-dynamic/v1/detail"),
            {"id": did, "timezone_offset": -480},
        )
        try:
            payload = self.http.get_json(
                url,
                timeout=min(self.timeout, 12),
                headers={"Referer": f"https://t.bilibili.com/{did}"},
            )
        except Exception as exc:
            raise BiliError("network", f"动态详情请求失败：{exc}") from exc
        self._check(payload, "动态详情")
        item = (payload.get("data") or {}).get("item")
        if not isinstance(item, dict) or not item:
            raise BiliError("not_found", "动态不存在或已被删除")
        return item

    def get_dynamic_comments(
        self,
        comment_type: int,
        comment_id: str | int,
        *,
        limit: int = 3,
        reply_limit: int = 2,
        filter_ads: bool = True,
        include_pinned: bool = True,
        up_uid: int = 0,
    ) -> list[CommentItem]:
        """读取单条动态的置顶/热评（复用 /x/v2/reply）。

        不同动态类型必须使用接口 ``basic.comment_type`` / ``basic.comment_id_str``：
        AV=1, DRAW=11, ARTICLE=12, FORWARD/WORD=17。
        """

        ctype = int(comment_type or 0)
        oid = re.sub(r"\D", "", str(comment_id or ""))
        if ctype <= 0 or not oid:
            return []
        url = self._api(
            f"/x/v2/reply?type={ctype}&oid={oid}&pn=1&ps={max(1, min(int(limit or 3), 20))}&sort=2"
        )
        try:
            payload = self.http.get_json(
                url,
                timeout=min(self.timeout, 12),
                headers={"Referer": "https://t.bilibili.com/"},
            )
        except Exception as exc:
            raise BiliError("network", f"动态评论请求失败：{exc}") from exc
        data = self._check(payload, "动态评论")
        result: list[CommentItem] = []
        seen: set[str] = set()

        def add(item: dict, pinned: bool = False) -> None:
            content = str((item.get("content") or {}).get("message") or "").strip()
            if not content or content in seen:
                return
            if filter_ads and _looks_like_ad(content):
                return
            if not pinned and is_low_value_comment(content):
                return
            mid = int((item.get("member") or {}).get("mid") or 0)
            role = "up" if up_uid and mid == int(up_uid) else "audience"
            sub = []
            for child in (item.get("replies") or [])[: max(0, int(reply_limit))]:
                child_content = str(
                    (child.get("content") or {}).get("message") or ""
                ).strip()
                if child_content:
                    sub.append(child_content[:160])
            seen.add(content)
            result.append(
                CommentItem(
                    uname=str((item.get("member") or {}).get("uname") or ""),
                    content=content[:300],
                    like=int(item.get("like") or 0),
                    replies=sub,
                    pinned=pinned,
                    role=role,
                    time_marks=extract_time_marks(content),
                )
            )

        if include_pinned:
            for item in data.get("top_replies") or []:
                add(item, pinned=True)
                if len(result) >= limit:
                    break
        for item in data.get("replies") or []:
            add(item)
            if len(result) >= limit:
                break
        return result

    def fetch_image(
        self,
        url: str,
        max_bytes: int = 3 * 1024 * 1024,
        *,
        suffix: str = "@480w_300h_1c.webp",
    ) -> bytes:
        """下载动态图片；优先取轻量缩放版，失败回退原图。"""

        raw_url = str(url or "").strip()
        if not raw_url:
            raise BiliError("network", "图片地址为空")
        base = raw_url.split("@")[0].split("?")[0]
        candidates = [f"{base}{suffix}", base] if suffix else [base]
        last_error = ""
        for candidate in candidates:
            try:
                raw = self.http.request(
                    candidate,
                    timeout=min(self.timeout, 12),
                    headers={"Referer": "https://www.bilibili.com/"},
                )
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                continue
            if raw and len(raw) <= max_bytes:
                return raw
            last_error = f"图片过大或为空（{len(raw) if raw else 0} bytes）"
        raise BiliError("network", f"图片下载失败：{last_error}")

    def check_login(self) -> LoginStatus:
        """用 nav 接口检查 SESSDATA 是否有效。"""

        try:
            payload = self.http.get_json(
                self._api("/x/web-interface/nav"), timeout=min(self.timeout, 5)
            )
        except Exception as exc:
            raise BiliError("network", f"登录态检查失败：{exc}") from exc
        data = payload.get("data") or {}
        if payload.get("code") == 0 and data.get("isLogin"):
            return LoginStatus(
                is_login=True,
                uid=int(data.get("mid") or 0),
                uname=str(data.get("uname") or ""),
                message=str(payload.get("message") or ""),
            )
        return LoginStatus(
            is_login=False,
            uid=int(data.get("mid") or 0),
            uname=str(data.get("uname") or ""),
            message=str(payload.get("message") or ""),
        )


def _looks_like_ad(text: str) -> bool:
    markers = ("抽奖", "广告", "接龙", "互关", "关注我", "私信", "代练", "推广")
    return any(marker in text for marker in markers)


def _quote(value: str) -> str:
    import urllib.parse

    return urllib.parse.quote(value)



