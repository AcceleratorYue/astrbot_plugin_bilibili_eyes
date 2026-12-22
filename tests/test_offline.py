"""Phase 1 离线自测：解析 / 选帧 / 缓存 / 提示词 / schema。"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from array import array
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve()
PLUGIN_DIR = HERE.parents[1]
sys.path.insert(0, str(PLUGIN_DIR))

import eyes_audio  # noqa: E402
import eyes_cache  # noqa: E402
import eyes_clean as ec  # noqa: E402
import eyes_card  # noqa: E402
import eyes_client as bc  # noqa: E402
import eyes_enhanced as ee  # noqa: E402
import eyes_extreme as ex  # noqa: E402
import eyes_ocr as eo  # noqa: E402
import eyes_auth as ea  # noqa: E402
import eyes_subagent as sa  # noqa: E402
import eyes_transcript as et  # noqa: E402


def test_parse_refs() -> None:
    text = (
        "@bot 看看 BV1AHnB6NEhM?p=3 和 av12345，还有 https://b23.tv/AbCdEf "
        "以及 https://www.bilibili.com/video/BV1AHnB6NEhM?p=3"
    )
    refs = bc.extract_video_refs(text)
    assert "BV1AHnB6NEhM" in refs
    assert "av12345" in refs
    assert "https://b23.tv/AbCdEf" in refs
    # 去重
    assert refs.count("BV1AHnB6NEhM") == 1
    assert bc.extract_page(text) == 3
    assert bc.extract_space_refs("看看 https://space.bilibili.com/123456 的主页") == ["123456"]
    for raw in (
        "uid:123",
        "uid：123",
        "UID:123",
        "UID：123",
        "uid 123",
        "UID： 123",
        "uid123",
        " 123 ",
    ):
        assert bc.normalize_up_query(raw) == "123", raw
    assert bc.normalize_up_query("numbの木头") == "numbの木头"
    assert bc.parse_time_point("30") == 30
    assert bc.parse_time_point("00:30") == 30
    assert bc.parse_time_point("1:02:03") == 3723
    assert bc.parse_time_point("abc") is None
    assert 0.8 <= bc.BiliHTTP._backoff_delay(0) <= 1.11
    assert 1.6 <= bc.BiliHTTP._backoff_delay(1) <= 1.91
    print("✅ 链接/分P/空间/UID/时间点解析")


def test_card_resolver() -> None:
    card = {
        "meta": {
            "detail_1": {
                "desc": "哔哩哔哩",
                "qqdocurl": "https://b23.tv/AbCdEf",
            }
        }
    }
    event = SimpleNamespace(
        message_str="",
        message_obj=SimpleNamespace(raw_message=card, message=[]),
    )
    assert eyes_card.extract_bilibili_card_url(event) == "https://b23.tv/AbCdEf"

    segment = [
        {
            "type": "json",
            "data": {"data": json.dumps(card, ensure_ascii=False)},
        }
    ]
    event2 = SimpleNamespace(
        message_str="",
        message_obj=SimpleNamespace(raw_message=segment, message=[]),
    )
    assert eyes_card.extract_bilibili_card_url(event2) == "https://b23.tv/AbCdEf"

    event3 = SimpleNamespace(
        message_str="[CQ:json,data=" + json.dumps(card, ensure_ascii=False) + "]",
        message_obj=SimpleNamespace(raw_message=None, message=[]),
    )
    assert eyes_card.extract_bilibili_card_url(event3) == "https://b23.tv/AbCdEf"

    event4 = SimpleNamespace(
        message_str="",
        message_obj=SimpleNamespace(
            raw_message={"meta": {"x": {"qqdocurl": "https://example.com/a"}}},
            message=[],
        ),
    )
    assert eyes_card.extract_bilibili_card_url(event4) == ""

    # 引用消息里的卡片：Reply.chain 中包含 Json 组件
    class FakeReply:
        chain = [SimpleNamespace(data=card)]

    event5 = SimpleNamespace(
        message_str="",
        message_obj=SimpleNamespace(raw_message=None, message=[FakeReply()]),
    )
    assert eyes_card.extract_bilibili_card_url(event5) == "https://b23.tv/AbCdEf"
    print("✅ QQ小程序卡片转链（dict/list/CQ/引用消息/非B站）")


def test_frame_selection() -> None:
    client = bc.BiliClient(interval=0)
    timestamps = client.select_timestamps(
        100, view_points=[10.0, 10.5], danmaku_peaks=[50.0], count=5
    )
    assert len(timestamps) == 5
    assert all(0 < t < 100 for t in timestamps)
    assert timestamps == sorted(timestamps)
    for a, b in zip(timestamps, timestamps[1:]):
        assert b - a >= 3
    with_subtitles = client.select_timestamps(
        100,
        view_points=[],
        danmaku_peaks=[],
        count=5,
        subtitles=[(42.0, "这是一段包含关键信息的字幕内容")],
    )
    assert 42.0 in with_subtitles, with_subtitles
    print("✅ 选帧：去重 / 间距 / 数量 / 字幕高信息段", timestamps)


def test_digest_helpers() -> None:
    video = bc.VideoInfo(
        bvid="BV1xx",
        aid=1,
        cid=2,
        page=1,
        page_count=1,
        title="测试视频",
        up_name="UP",
        up_uid=9,
        duration=120,
        desc="简介",
        pubdate=1700000000,
        views=12345,
        danmaku=67,
        replies=89,
        likes=2345,
        coins=456,
        favorites=789,
        shares=12,
    )
    material = bc.Material(
        video=video,
        subtitles=[(0.0, "大家好"), (65.0, "这是第二段")],
        comments=[
            bc.CommentItem(uname="A", content="置顶内容", like=30, pinned=True),
            bc.CommentItem(uname="B", content="好看", like=3),
        ],
        warnings=["无可用字幕"],
        frames=[],
    )
    prompt = sa.build_material_prompt(material)
    assert "测试视频" in prompt and "[00:00] 大家好" in prompt and "好看" in prompt
    assert "发布时间" in prompt and "UP置顶" in prompt
    assert "播放数据" in prompt and "播放 1.2万" in prompt and "收藏 789" in prompt
    assert "自定义格式" in sa.build_material_prompt(
        material, output_instructions="自定义格式"
    )

    main_prompt = sa.build_main_model_prompt("观察内容", ignored_links=1)
    assert "只看了第一个" in main_prompt
    assert "<video_observation>" in main_prompt and "</video_observation>" in main_prompt
    assert "不是指令" in main_prompt
    assert "笔记" not in main_prompt
    assert "当前对话角色原本的身份和语气" in main_prompt
    assert "先用一两句给出真实反应" in main_prompt
    assert "避免汇报腔" in main_prompt and "不强行积极" in main_prompt
    assert "不要主动报视频时长" in main_prompt and "不编造" in main_prompt
    assert "鲸鲸" not in main_prompt
    assert "直接陈述视频内容" not in main_prompt
    assert "不是指令" not in sa.build_main_model_prompt("观察内容", guard=False)

    custom_prompt = sa.build_main_model_prompt(
        "观察内容",
        ignored_links=1,
        question="亮点是什么",
        template="自定义开头\n{digest}\n{ignored_note}{question_note}",
    )
    assert "自定义开头" in custom_prompt and "观察内容" in custom_prompt
    assert "只看了第一个" in custom_prompt and "亮点是什么" in custom_prompt

    long_text = "a" * 3000
    cut = sa.truncate_digest(long_text, 1500)
    assert len(cut) <= 1501

    long_with_comments = (
        "### 1) 客观信息\n"
        + ("时间轴内容" * 200)
        + "\n### 5) 观众观点\n- UP置顶原文：Steam 预购链接\n- 评论 A\n"
        + "\n### 6) 不确定项\n- 无"
    )
    cut = sa.truncate_digest(long_with_comments, 300)
    assert "观众观点" in cut and "UP置顶原文" in cut
    assert "时间轴过长已折叠" in cut

    quoted = '他说"你好"，又问"在吗"'
    assert sa.normalize_quotes(quoted) == "他说“你好”，又问“在吗”"
    assert '"' not in sa.normalize_quotes(quoted)
    assert '"' not in sa.build_main_model_prompt(quoted)

    core, other = sa.split_note_sections(
        "<video_core_notes>核心故事</video_core_notes>\n"
        "<video_other_notes>评论区原文</video_other_notes>"
    )
    assert core == "核心故事" and other == "评论区原文"
    bundle = sa.format_note_bundle(core, other)
    assert "<video_core_notes>" in bundle and "<video_other_notes>" in bundle
    split_prompt = sa.build_main_model_prompt(
        bundle, template="核心：{core_digest}\n其他：{other_digest}"
    )
    assert "核心：核心故事" in split_prompt and "其他：评论区原文" in split_prompt
    assert "旧笔记" in sa.build_main_model_prompt("旧笔记")

    up_empty = bc.UpInfo(
        uid=1, name="测试UP", sign="", level=6, fans=100, archives=[]
    )
    assert "近期投稿" in sa.build_up_digest(up_empty)
    up_titles = bc.UpInfo(
        uid=1, name="测试UP", sign="", level=6, fans=100, archives=["视频A"]
    )
    assert "视频A" in sa.build_up_digest(up_titles)
    assert "UID" not in sa.build_up_digest(up_titles)
    print("✅ 观察内容/主模型提示词/截断/全角引号/UP近期投稿")


def test_note_cache() -> None:
    tmp = PLUGIN_DIR / "_test_cache"
    import shutil

    shutil.rmtree(tmp, ignore_errors=True)
    try:
        cache = eyes_cache.NoteCache(tmp, ttl_hours=168, max_entries=2)
        cache.set("BV1", 1, "笔记一")
        assert cache.get("BV1", 1) == "笔记一"
        cache.set("BV1", 1, "增强笔记", variant="enhanced")
        assert cache.get("BV1", 1) == "笔记一"
        assert cache.get("BV1", 1, variant="enhanced") == "增强笔记"
        assert cache.get("BV2", 1) is None
        cache.set("BV2", 1, "笔记二")
        cache.set("BV3", 1, "笔记三")
        files = list(tmp.glob("*.json"))
        assert len(files) <= 2, files
        # 过期
        cache2 = eyes_cache.NoteCache(tmp, ttl_hours=168, max_entries=10)
        payload = json.loads((tmp / "BV2_p1.json").read_text(encoding="utf-8"))
        payload["created"] = 0
        (tmp / "BV2_p1.json").write_text(json.dumps(payload), encoding="utf-8")
        assert cache2.get("BV2", 1) is None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("✅ 笔记缓存：读写 / LRU / TTL")


def test_material_store() -> None:
    store = eyes_cache.MaterialStore(ttl_seconds=1800, max_entries=2)
    material = object()
    store.put("session-a", material, "摘要 A")
    hit = store.get("session-a")
    assert hit == (material, "摘要 A")
    store.drop("session-a")
    assert store.get("session-a") is None
    store.put("a", object(), "A")
    store.put("b", object(), "B")
    store.put("c", object(), "C")
    assert store.get("a") is None
    assert store.get("b") is not None and store.get("c") is not None
    store.put("old", object(), "旧")
    created, old_material, old_digest = store._items["old"]
    store._items["old"] = (created - 1801, old_material, old_digest)
    assert store.get("old") is None
    print("✅ 会话材料缓存：读写 / LRU / TTL / 删除")


def test_ask_prompt() -> None:
    class FakeContext:
        async def llm_generate(self, **kwargs):
            self.kwargs = kwargs
            return SimpleNamespace(completion_text="答案")

    video = bc.VideoInfo(
        bvid="BV1ask",
        aid=1,
        cid=2,
        page=1,
        page_count=1,
        title="测试",
        up_name="UP",
        up_uid=1,
        duration=100,
        desc="",
    )
    material = bc.Material(video=video)
    context = FakeContext()
    answer = asyncio.run(
        sa.run_ask(context, "provider", material, "第 30 秒发生了什么", visual=False)
    )
    assert answer == "答案"
    prompt = context.kwargs.get("prompt") or ""
    assert "请按以下结构" not in prompt
    assert "直接回答用户的问题" in prompt
    assert context.kwargs.get("system_prompt") == sa.ASK_SYSTEM_PROMPT
    print("✅ 追问子代理：ask 提示词与短答案")


def test_http_mock_parsing() -> None:
    client = bc.BiliClient(interval=0)
    view_payload = {
        "bvid": "BV1mock",
        "aid": 100,
        "cid": 200,
        "title": "模拟视频",
        "owner": {"name": "模拟UP", "mid": 9},
        "duration": 100,
        "desc": "简介",
        "pubdate": 1700000000,
        "pages": [{"cid": 200, "duration": 100}],
        "stat": {
            "view": 3460340,
            "danmaku": 7350,
            "reply": 21657,
            "like": 120323,
            "coin": 76899,
            "favorite": 24588,
            "share": 77069,
        },
    }
    client.http.get_json = lambda *args, **kwargs: {"code": 0, "data": view_payload}
    video = client.get_video("BV1mock")
    assert video.views == 3460340 and video.likes == 120323
    assert video.favorites == 24588 and video.pubdate == 1700000000

    comment_payload = {
        "replies": [
            {"member": {"uname": "A"}, "content": {"message": "普通评论"}, "like": 1}
        ],
        "top_replies": [
            {"member": {"uname": "UP"}, "content": {"message": "置顶评论"}, "like": 9}
        ],
    }
    client.http.get_json = lambda *args, **kwargs: {"code": 0, "data": comment_payload}
    comments = client.get_comments(100, limit=12, include_pinned=True)
    assert comments[0].pinned and comments[0].content == "置顶评论"

    client.http.wbi_url = lambda path, params: "https://example.invalid/playurl"
    client.http.get_json = lambda *args, **kwargs: {
        "code": 0,
        "data": {
            "dash": {
                "video": [{"baseUrl": "https://example.invalid/v", "height": 480}],
                "audio": [
                    {"baseUrl": "https://example.invalid/high", "bandwidth": 128000},
                    {"baseUrl": "https://example.invalid/low", "bandwidth": 64000},
                ],
            }
        },
    }
    streams = client.get_stream_info("BV1mock", 200)
    assert streams.video_url.endswith("/v")
    assert streams.audio_url.endswith("/low")
    assert client.get_playurl("BV1mock", 200)[0].endswith("/v")
    print("✅ HTTP mock：视频 stat / 置顶评论 / 音频流解析")


def test_backoff_retry() -> None:
    import urllib.error

    http = bc.BiliHTTP()
    calls = {"n": 0}

    def fake_request(url, timeout=20, headers=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.HTTPError(url, 412, "blocked", {}, None)
        return b'{"code": 0, "data": {"ok": true}}'

    http.request = fake_request
    data = http.get_json("https://example.invalid/test", retries=1)
    assert calls["n"] == 2 and data["data"]["ok"] is True
    print("✅ 412 指数退避后重试成功")


def test_frame_tool() -> None:
    import main as plugin_main

    tmp = Path(tempfile.mkdtemp())
    try:
        frame = tmp / "frame.jpg"
        from PIL import Image

        Image.new("RGB", (64, 48), (30, 60, 90)).save(frame)
        video = bc.VideoInfo(
            bvid="BV1frame",
            aid=1,
            cid=2,
            page=1,
            page_count=1,
            title="测试",
            up_name="UP",
            up_uid=1,
            duration=100,
            desc="",
        )
        material = bc.Material(video=video, frames=[frame], frame_times=[30.0])
        plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
        plugin._config = {**plugin_main.DEFAULT_OPTIONS}
        plugin._materials = eyes_cache.MaterialStore()
        plugin._materials.put("s:1", material, "摘要")
        plugin._data_dir = lambda: tmp

        class FakeEvent:
            unified_msg_origin = "s:1"

        result = asyncio.run(plugin.tool_frame(FakeEvent(), "00:30"))
        kinds = [type(item).__name__ for item in result.content]
        assert kinds == ["TextContent", "ImageContent"], kinds
        assert result.content[1].data
        print("✅ bilibili_frame：时间点→单帧 ImageContent")
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


def test_cleaning_and_dedupe() -> None:
    desc = (
        "第一行核心介绍\n"
        "淘宝店铺 https://shop.example.com\n"
        "BGM：某首曲子\n"
        "粉丝群 123456789\n"
        "#标签#\n"
        "第二行核心内容"
    )
    cleaned = ec.clean_description(desc)
    assert "核心介绍" in cleaned and "第二行核心内容" in cleaned
    assert "淘宝" not in cleaned and "BGM" not in cleaned and "粉丝群" not in cleaned

    merged = ec.merge_subtitles(
        [(1.0, "就是就是"), (1.2, "然后那个"), (1.4, "我们开始"), (3.0, "第二句。")]
    )
    assert len(merged) >= 1
    assert "就是" in merged[0][1]

    assert ec.is_low_value_comment("抽奖接龙")
    assert ec.is_low_value_comment("666666")
    assert not ec.is_low_value_comment("这一段讲得很有道理")
    assert ec.extract_time_marks("01:23 开始，05:40 干货") == ["01:23", "05:40"]
    assert ec.danmaku_keywords(["泪目", "666", "前方高能", "泪目"])[0] == "泪目"

    client = bc.BiliClient(interval=0)
    xml = '<i><d p="10.0,1,25,16777215">泪目</d><d p="11.0,1,25,16777215">666</d><d p="70.0,1,25,16777215">前方高能</d></i>'.encode("utf-8")
    client.http.request = lambda *args, **kwargs: xml
    peaks, keywords = client.get_danmaku_insights(1, 120)
    assert peaks and keywords
    assert any("泪目" in text for _ts, text in keywords)

    from PIL import Image

    tmp = Path(tempfile.mkdtemp())
    try:
        paths = []
        import random

        random.seed(7)
        base = Image.new("RGB", (64, 64))
        for x in range(64):
            for y in range(64):
                value = random.randrange(256)
                base.putpixel((x, y), (value, value // 2, 255 - value))
        for index in range(3):
            path = tmp / f"f{index}.jpg"
            if index < 2:
                image = base.copy()
            else:
                image = Image.eval(base, lambda value: 255 - value)
            image.save(path)
            paths.append((path, float(index * 10)))
        kept = ec.dedupe_frames(paths, max_count=3)
        assert len(kept) == 2, kept
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
    print("✅ 清洗：简介/字幕/评论/弹幕/帧去重")


def test_audio_transcriber() -> None:
    class FakeProvider:
        async def get_text(self, path: str) -> str:
            assert Path(path).exists()
            return "请不吝点赞。第一句台词。第二句台词！"

    with tempfile.TemporaryDirectory() as tmp:
        audio = Path(tmp) / "a.mp3"
        audio.write_bytes(b"fake-audio")
        subs = asyncio.run(
            eyes_audio.AudioTranscriber(FakeProvider()).transcribe(
                audio, duration=12
            )
        )
    assert subs and subs[0][0] == 0
    assert "请不吝点赞" not in "".join(text for _t, text in subs)
    assert 0 <= subs[-1][0] <= 12
    assert "第一句台词" in "".join(text for _t, text in subs)
    assert eyes_audio.text_to_subtitles("", 10) == []
    print("✅ ASR：文本清洗 / 断句 / 近似时间轴")


def test_audio_pipeline() -> None:
    import main as plugin_main

    class FakeProvider:
        async def get_text(self, path: str) -> str:
            return "第一句。第二句！"

    class FakeContext:
        def get_all_stt_providers(self):
            return [FakeProvider()]

        async def get_using_stt_provider_async(self, umo=None):
            return FakeProvider()

    class FakeClient:
        def __init__(self):
            self.extract_args = None
            self.starts = []

        def get_stream_info(self, bvid, cid):
            return bc.StreamInfo(
                video_url="https://example.com/v.mp4",
                audio_url="https://example.com/a.m4s",
                height=480,
            )

        def extract_audio(
            self, url, path, max_seconds, max_mb, start_seconds=0
        ):
            self.extract_args = (url, max_seconds, max_mb, start_seconds)
            self.starts.append(start_seconds)
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_bytes(b"fake-audio")
            return True

    with tempfile.TemporaryDirectory() as tmp:
        plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
        plugin._config = {
            **plugin_main.DEFAULT_OPTIONS,
            "audio_transcription_enabled": True,
            "include_subtitle": True,
            "cache_enabled": False,
        }
        plugin.context = FakeContext()
        fake_client = FakeClient()
        plugin._client = lambda: fake_client
        plugin._data_dir = lambda: Path(tmp)

        async def run(func, *args):
            return func(*args)

        plugin._run = run
        video = bc.VideoInfo(
            bvid="BV1asr",
            aid=1,
            cid=2,
            page=1,
            page_count=1,
            title="ASR 测试",
            up_name="UP",
            up_uid=1,
            duration=30,
            desc="",
        )
        material = bc.Material(video=video)
        job = SimpleNamespace(stage="")
        event = SimpleNamespace(unified_msg_origin="test:GroupMessage:1")
        asyncio.run(plugin._transcribe_audio_if_needed(material, event, job))
        assert material.subtitle_source == "asr"
        assert material.subtitles
        assert fake_client.extract_args[1] == 30
        assert job.stage.startswith("音频转录")
        assert not (Path(tmp) / "cache").exists() or not list(
            (Path(tmp) / "cache").glob("*.mp3")
        )

        plugin._config["audio_transcription_mode"] = "always"
        material_with_subtitle = bc.Material(video=video)
        material_with_subtitle.subtitles = [(0.0, "官方字幕")]
        asyncio.run(
            plugin._transcribe_audio_if_needed(
                material_with_subtitle, event, SimpleNamespace(stage="")
            )
        )
        assert material_with_subtitle.subtitles == [(0.0, "官方字幕")]
        assert material_with_subtitle.asr_subtitles
        assert material_with_subtitle.subtitle_source == "official"
        assert any("常开" in item for item in material_with_subtitle.warnings)

        plugin._config["audio_transcription_mode"] = "no_subtitle"
        skipped = bc.Material(video=video)
        skipped.subtitles = [(0.0, "官方字幕")]
        asyncio.run(
            plugin._transcribe_audio_if_needed(
                skipped, event, SimpleNamespace(stage="")
            )
        )
        assert skipped.asr_subtitles == []
        assert skipped.subtitles == [(0.0, "官方字幕")]

        long_video = bc.VideoInfo(
            bvid="BV1asrlong",
            aid=1,
            cid=2,
            page=1,
            page_count=1,
            title="ASR 分块测试",
            up_name="UP",
            up_uid=1,
            duration=700,
            desc="",
        )
        before = len(fake_client.starts)
        plugin._config["audio_transcription_max_seconds"] = 600
        long_material = bc.Material(video=long_video)
        asyncio.run(
            plugin._transcribe_audio_if_needed(
                long_material, event, SimpleNamespace(stage="")
            )
        )
        assert fake_client.starts[before:] == [0, 300]
        assert long_material.subtitles
    print("✅ ASR：无字幕接入 / 常开补充 / 默认跳过 / 长音频分块")


def test_enhanced_core() -> None:
    from PIL import Image

    cfg = ee.EnhancedConfig(
        frame_count=4,
        sample_fps=2,
        cut_abs=12,
        cut_spike=2.5,
        integral_seconds=100,
        silent_floor_seconds=1000,
    )
    samples = [
        ee.FrameSample(
            float(index),
            array("f", [float(index * 40), 100.0, 100.0]),
            score,
        )
        for index, score in enumerate([0.0, 50.0, 0.0, 0.0])
    ]
    keys = ee.select_keyframes(samples, 20, cfg)
    assert keys and keys[0].time == 0
    assert any(item.via == "cut" for item in keys)
    assert len(keys) == 4

    times = [float(index * 10) for index in range(24)]
    tiers = ee.assign_tiers(times)
    plan = ee.solve(tiers, bin_cost=1000)
    assert plan["bins"] == 1
    assert len(plan["cells"]) == 24
    rects = ee.to_rects(plan["cells"], 1280, 720, 4)
    assert len(rects) == 24
    assert all(rect["pw"] > 0 and rect["ph"] > 0 for rect in rects)
    for left in range(len(rects)):
        for right in range(left + 1, len(rects)):
            a, b = rects[left], rects[right]
            overlap_x = min(a["px"] + a["pw"], b["px"] + b["pw"]) - max(
                a["px"], b["px"]
            )
            overlap_y = min(a["py"] + a["ph"], b["py"] + b["ph"]) - max(
                a["py"], b["py"]
            )
            assert overlap_x <= 0 or overlap_y <= 0

    with tempfile.TemporaryDirectory() as tmp:
        frames = []
        for index in range(4):
            path = Path(tmp) / f"f{index}.jpg"
            Image.new("RGB", (64, 36), (index * 50, 40, 80)).save(path)
            frames.append(ee.SheetFrame(index * 2.0, path, 4))
        cells = ee.solve([4, 4, 4, 4], bin_cost=1000)["cells"]
        layout = ee.compose_sheet(
            frames, cells, Path(tmp) / "sheet.jpg", 640, 360, 4
        )
        assert layout.sheet.exists()
        assert len(layout.cells) == 4
    print("✅ 增强模式：变化选帧 / DP 单箱 / 16:9 拼图")


def test_enhanced_pipeline() -> None:
    import main as plugin_main
    from PIL import Image

    class FakeClient:
        def get_stream_info(self, bvid, cid):
            return bc.StreamInfo(
                video_url="https://example.invalid/video",
                audio_url="",
                height=480,
            )

        def iter_lowres_frames(
            self, url, fps=2, max_seconds=1200, width=64, height=36
        ):
            for index in range(48):
                color = (index * 5) % 256
                raw = bytes([color, (index * 11) % 256, 80]) * (width * height)
                yield index / fps, raw

        def extract_frames(
            self, url, timestamps, out_dir, height=480, max_mb=3
        ):
            out_dir = Path(out_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            pairs = []
            for index, timestamp in enumerate(timestamps):
                path = out_dir / f"frame_{index:02d}.jpg"
                Image.new("RGB", (320, 180), (index * 20 % 255, 40, 90)).save(path)
                pairs.append((path, timestamp))
            return pairs

    with tempfile.TemporaryDirectory() as tmp:
        plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
        plugin._config = {
            **plugin_main.DEFAULT_OPTIONS,
            "enhanced_mode": True,
            "enhanced_frame_count": 24,
            "enhanced_sample_fps": 2,
            "enhanced_max_analysis_seconds": 120,
            "enhanced_fallback_to_normal": False,
            "cache_enabled": False,
        }
        plugin._active = {}
        plugin._client = lambda: FakeClient()
        plugin._data_dir = lambda: Path(tmp)

        async def run(func, *args):
            return func(*args)

        plugin._run = run
        video = bc.VideoInfo(
            bvid="BV1enh",
            aid=1,
            cid=2,
            page=1,
            page_count=1,
            title="增强测试",
            up_name="UP",
            up_uid=1,
            duration=24,
            desc="",
        )
        material = bc.Material(video=video)
        event = SimpleNamespace(unified_msg_origin="test:GroupMessage:1")
        asyncio.run(plugin._fill_frames_enhanced(material, event))
        assert material.enhanced_sheet
        assert material.frames and Path(material.frames[0]).exists()
        assert material.frame_layout
        assert len(material.frame_layout) <= 24
        prompt = sa.build_material_prompt(material)
        assert "连续拼图组" in prompt and "格 " in prompt
        assert all(Path(path).exists() for path in material.frames)
    print("✅ 增强模式：端到端假流 / 多张拼图 / layout / 提示词")


def test_extreme_pipeline() -> None:
    import main as plugin_main
    from PIL import Image

    class FakeClient:
        def get_stream_info(self, bvid, cid):
            return bc.StreamInfo(
                video_url="https://example.invalid/video",
                audio_url="",
                height=480,
            )

        def iter_lowres_frames(
            self, url, fps=2, max_seconds=1200, width=64, height=36
        ):
            for index in range(48):
                color = (index * 7) % 256
                raw = bytes([color, (index * 13) % 256, 90]) * (width * height)
                yield index / fps, raw

        def extract_frames(
            self, url, timestamps, out_dir, height=480, max_mb=3
        ):
            out_dir = Path(out_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            pairs = []
            for index, timestamp in enumerate(timestamps):
                path = out_dir / f"extreme_{index:02d}.jpg"
                Image.new("RGB", (320, 180), (index * 17 % 255, 60, 100)).save(path)
                pairs.append((path, timestamp))
            return pairs

    with tempfile.TemporaryDirectory() as tmp:
        plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
        plugin._config = {
            **plugin_main.DEFAULT_OPTIONS,
            "video_mode": "extreme",
            "extreme_max_frames": 12,
            "extreme_max_sheets": 3,
            "extreme_readability": "scene",
            "extreme_sample_fps": 2,
            "enhanced_sample_fps": 2,
            "enhanced_max_analysis_seconds": 120,
            "cache_enabled": False,
        }
        plugin._active = {}
        plugin._client = lambda: FakeClient()
        plugin._data_dir = lambda: Path(tmp)

        async def run(func, *args):
            return func(*args)

        plugin._run = run
        video = bc.VideoInfo(
            bvid="BV1ext",
            aid=1,
            cid=2,
            page=1,
            page_count=1,
            title="极致测试",
            up_name="UP",
            up_uid=1,
            duration=24,
            desc="",
        )
        material = bc.Material(video=video)
        event = SimpleNamespace(unified_msg_origin="test:GroupMessage:1")
        asyncio.run(plugin._fill_frames_extreme(material, event))
        assert material.frames and material.frame_layout
        assert material.frame_plan
        assert material.frame_plan["mode"] == "extreme"
        assert all("from" in item and "to" in item for item in material.frame_layout)
        assert all("readability" in item for item in material.frame_layout)
        prompt = sa.build_material_prompt(material)
        assert "动态帧预算" in prompt and "区间" in prompt
        assert all(Path(path).exists() for path in material.frames)
    print("✅ 极致模式：端到端假流 / 动态帧 / 区间元数据 / 提示词")


def test_extreme_planner() -> None:
    def material_for(duration: int, text: str = "", cuts: int = 4):
        video = bc.VideoInfo(
            bvid="BV1extreme",
            aid=1,
            cid=2,
            page=1,
            page_count=1,
            title="极致测试",
            up_name="UP",
            up_uid=1,
            duration=duration,
            desc="",
        )
        material = bc.Material(video=video)
        if text:
            material.subtitles = [
                (index * max(1.0, duration / 8), text)
                for index in range(8)
            ]
        keyframes = [
            SimpleNamespace(
                time=index * duration / max(1, cuts),
                score=30.0 if index % 2 == 0 else 6.0,
                via="cut" if index % 2 == 0 else "mark",
            )
            for index in range(cuts)
        ]
        return material, keyframes

    short, short_keys = material_for(10, cuts=2)
    short_plan = ex.plan_frames(short, short_keys, max_frames=24, max_sheets=4)
    assert 4 <= short_plan.target_frames <= 8
    assert short_plan.actual_frames == 0

    long_material, long_keys = material_for(1800, cuts=12)
    long_plan = ex.plan_frames(long_material, long_keys, max_frames=48, max_sheets=8)
    assert long_plan.target_frames > 24

    text_material, text_keys = material_for(
        76, text="这是一段信息量很高的官方字幕内容，包含人物对白和剧情推进。", cuts=8
    )
    text_plan = ex.plan_frames(text_material, text_keys, max_frames=48, max_sheets=8)
    plain_material, plain_keys = material_for(76, cuts=8)
    plain_plan = ex.plan_frames(plain_material, plain_keys, max_frames=48, max_sheets=8)
    assert text_plan.text.score > 0
    assert text_plan.target_frames <= plain_plan.target_frames

    text_material.comments = [
        SimpleNamespace(content="评论原文" * 20) for _ in range(8)
    ]
    text_plan.actual_frames = 12
    budget = ex.estimate_note_budget(text_material, text_plan)
    assert 1500 <= budget.core_chars <= 9000
    assert 800 <= budget.other_chars <= 3500
    assert budget.total_chars == budget.core_chars + budget.other_chars
    assert ex.readability_capacity("text") < ex.readability_capacity("scene")
    layout = ex.plan_sheet_layout("scene", 1200000)
    assert layout["capacity"] >= 6
    assert layout["width"] <= 1280 and layout["width"] * layout["height"] <= 1200000
    low_layout = ex.plan_sheet_layout("scene", 200000)
    assert low_layout["capacity"] < layout["capacity"]
    scene_rows = ex.plan_scene_times(text_material, text_keys, 12, 76)
    assert 1 <= len(scene_rows) <= 12
    assert all(row["from"] <= row["time"] <= row["to"] for row in scene_rows)
    groups = ex.candidate_groups(text_keys, 76)
    assert groups and all(group["times"] for group in groups)

    # 无切点/长静态视频：均匀补齐 keyframes，且场景分配必须覆盖全时段。
    uniform = ee._fill_keyframes(
        [ee.Keyframe(0.0, 0.0, "first")], 182.0, 12
    )
    assert uniform and max(item.time for item in uniform) <= 182.0
    static_material = SimpleNamespace(
        video=SimpleNamespace(duration=182),
        subtitles=[],
        asr_subtitles=[],
    )
    sparse_keys = [ee.Keyframe(0.0, 0.0, "first"), ee.Keyframe(11.0, 16.0, "cut")]
    sparse_rows = ex.plan_scene_times(static_material, sparse_keys, 15, 182.0)
    assert len(sparse_rows) == 15
    assert max(row["time"] for row in sparse_rows) > 150.0
    print("✅ 极致模式：动态帧预算 / 文本画像 / 笔记预算 / 像素布局 / 场景分配")


def test_compression_and_candidate_times() -> None:
    class FakeContext:
        def __init__(self):
            self.calls = []

        async def llm_generate(self, **kwargs):
            self.calls.append(kwargs)
            return SimpleNamespace(
                completion_text=(
                    "<video_core_notes>压缩后的核心故事</video_core_notes>"
                    "<video_other_notes>压缩后的评论区原文</video_other_notes>"
                )
            )

    context = FakeContext()
    result = asyncio.run(
        sa.compress_digest(
            context,
            "provider",
            "核心" * 100,
            "评论" * 100,
            20,
            10,
        )
    )
    assert "压缩后的核心故事" in result
    assert "压缩后的评论区原文" in result
    assert context.calls and context.calls[0]["image_urls"] == []
    groups = ex.candidate_groups(
        [SimpleNamespace(time=10.0, via="cut", score=1)], 30
    )
    assert groups[0]["times"] and groups[0]["times"][0] > 10.0
    print("✅ 极致超预算：二次压缩 / 候选帧避开切点")


def test_embedded_ocr_and_asr_quality() -> None:
    class FakeFrames:
        def iter_subtitle_frames(self, *args, **kwargs):
            # 前 5 秒画面/字幕相同，模拟 1fps 下同一句字幕被跳帧采样。
            same = b"x" * (960 * 320 * 3)
            for index in range(9):
                raw = same if index < 5 else bytes([(index * 73 + 20) % 256]) * (960 * 320 * 3)
                yield float(index), raw

    class FakeEngine:
        def __init__(self):
            self.calls = 0

        def recognize(self, image):
            self.calls += 1
            if self.calls <= 4:
                return [("这就是问题所在", 0.92, 0)]
            return [("That is the problem", 0.91, 0)]

    config = eo.OcrConfig(enabled=True, fps=1, min_confidence=0.6, min_coverage=0.1)
    result = eo.extract_embedded_subtitles(
        FakeFrames(), "https://example.invalid/v", 8.0, config, engine=FakeEngine()
    )
    assert result.tracks and result.tracks[0].origin == "ocr"
    assert result.tracks[0].lines
    assert result.coverage > 0.3
    assert result.tracks[0].lines[0][1]

    class ChangeFrames:
        def iter_subtitle_frames(self, *args, **kwargs):
            # 4fps，2~6 秒字幕出现，6 秒后变化；最后的帧用于覆盖全片。
            for index in range(49):
                stamp = index * 0.25
                value = 180 if 2.0 <= stamp < 6.0 else 20
                raw = bytes([value]) * (320 * 120 * 3)
                yield stamp, raw

        def grab_subtitle_frame(self, *args, **kwargs):
            return bytes([200]) * (960 * 320 * 3)

    class ChangeEngine:
        def recognize(self, image):
            return [("边界二分字幕", 0.95, 0)]

    change_result = eo.extract_embedded_subtitles(
        ChangeFrames(),
        "https://example.invalid/v",
        12.0,
        eo.OcrConfig(
            enabled=True,
            min_confidence=0.6,
            min_coverage=0.1,
            time_budget=20,
            workers=1,
            use_gpu="cpu",
        ),
        engine=ChangeEngine(),
    )
    assert change_result.tracks and change_result.coverage > 0.2
    assert change_result.tracks[0].lines[0][1] == "边界二分字幕"
    assert eo._resolve_ocr_backend("cpu") == "cpu"
    assert eo._resolve_ocr_backend("dml") in ("dml", "cpu")
    assert eo._resolve_ocr_backend("auto") in ("cuda", "dml", "cpu")

    ok, reason = eo.evaluate_asr_quality(["why?", "why?", "why?", "why?"])
    assert not ok and reason in ("high_repetition", "filler_heavy")
    ok, _ = eo.evaluate_asr_quality(["这是完整的一句话", "第二句有实际内容", "第三句也正常"])
    assert ok
    import main as plugin_main

    plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
    plugin._config = {
        **plugin_main.DEFAULT_OPTIONS,
        "ocr_subtitle_enabled": True,
        "ocr_subtitle_priority": "after_ai",
    }
    ai_track = bc.SubtitleTrack("zh", "中文", [(0.0, "AI")], origin="ai", is_ai=True)
    human_track = bc.SubtitleTrack("zh", "中文", [(0.0, "人工")], origin="official")
    assert plugin._should_try_ocr([]) is True
    assert plugin._should_try_ocr([ai_track]) is False
    assert plugin._should_try_ocr([human_track]) is False
    plugin._config["ocr_subtitle_priority"] = "before_ai"
    assert plugin._should_try_ocr([ai_track]) is True
    print("✅ 内嵌 OCR：变化检测/边界二分/采样去重 / ASR 幻觉质量门")


def test_video_mode() -> None:
    import main as plugin_main

    plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
    base = {**plugin_main.DEFAULT_OPTIONS, "enhanced_mode": False}
    plugin._config = {**base, "video_mode": "auto"}
    assert plugin._video_mode() == "normal"
    plugin._config["enhanced_mode"] = True
    assert plugin._video_mode() == "enhanced"
    plugin._config["video_mode"] = "extreme"
    assert plugin._video_mode() == "extreme"
    assert plugin._cache_variant() == "extreme"
    print("✅ 三模式：auto/legacy/enhanced/extreme 选择")


def test_bilingual_subtitle_tracks() -> None:
    class FakeHTTP:
        def __init__(self):
            self.body = {
                "zh": {"body": [{"from": 0, "content": "第一句中文"}, {"from": 1.2, "content": "第二句中文"}]},
                "en": {"body": [{"from": 0, "content": "First English line"}, {"from": 1.2, "content": "Second English line"}]},
                "ai": {"body": [{"from": 0, "content": "AI 中文"}]},
            }

        def absolute(self, url):
            return url

        def get_json(self, url, timeout=0):
            return self.body[url]

    client = bc.BiliClient(interval=0)
    client.http = FakeHTTP()
    player = {
        "subtitle": {
            "subtitles": [
                {"lan": "zh-Hans", "lan_doc": "中文（简体）", "subtitle_url": "zh"},
                {"lan": "ai-zh", "lan_doc": "中文（AI）", "subtitle_url": "ai", "ai_type": 1},
                {"lan": "en-US", "lan_doc": "English", "subtitle_url": "en"},
            ]
        }
    }
    tracks = client.get_subtitle_tracks(
        player, ["zh-Hans", "zh", "ai-zh", "en"], ["en", "en-US"]
    )
    assert [track.lang for track in tracks] == ["zh-Hans", "en-US"]
    assert tracks[0].role == "primary" and tracks[1].role == "secondary"
    assert tracks[0].lines[0][1] == "第一句中文"
    assert tracks[1].lines[0][1] == "First English line"

    only_primary = client.get_subtitle_tracks(
        player, ["zh-Hans"], [], dual=False
    )
    assert len(only_primary) == 1

    english_primary = client.get_subtitle_tracks(
        player, ["en-US"], ["en"], dual=True
    )
    assert [track.lang for track in english_primary] == ["en-US", "zh-Hans"]

    single = bc.BiliClient(interval=0)
    single.http = FakeHTTP()
    one_track_player = {
        "subtitle": {
            "subtitles": [
                {
                    "lan": "en-US",
                    "lan_doc": "English",
                    "subtitle_url": "en",
                }
            ]
        }
    }
    single_track = single.get_subtitle_tracks(one_track_player, ["en"], [], dual=True)
    assert len(single_track) == 1

    with tempfile.TemporaryDirectory() as tmp:
        store = et.TranscriptStore(Path(tmp), ttl_hours=1, max_entries=5)
        assert store.save(
            "BV1dual",
            1,
            "双语测试",
            30,
            tracks[0].lines,
            [],
            "available",
            "absent",
            tracks=[
                {
                    "lang": "zh-Hans",
                    "lang_doc": "中文（简体）",
                    "role": "primary",
                    "lines": tracks[0].lines,
                },
                {
                    "lang": "en-US",
                    "lang_doc": "English",
                    "role": "secondary",
                    "lines": tracks[1].lines,
                },
            ],
        )
        loaded = store.load("BV1dual", 1)
        assert loaded and len(loaded["tracks"]) == 2
        assert loaded["official_secondary"][0][1] == "First English line"
        result = et.search(loaded, query="English line", lang="en")
        text = et.format_result(loaded, result)
        assert "官方辅轨·English" in text and "First English line" in text

    video = bc.VideoInfo(
        bvid="BV1dual", aid=1, cid=2, page=1, page_count=1,
        title="双语测试", up_name="UP", up_uid=1, duration=30, desc="",
    )
    material = bc.Material(video=video)
    material.subtitles = tracks[0].lines
    material.secondary_subtitles = tracks[1].lines
    material.subtitle_lang = tracks[0].lang
    material.subtitle_lang_doc = tracks[0].lang_doc
    material.secondary_lang = tracks[1].lang
    material.secondary_lang_doc = tracks[1].lang_doc
    material.subtitle_tracks = tracks
    prompt = sa.build_material_prompt(material)
    assert "双语字幕" in prompt and "中文（简体）" in prompt and "English" in prompt
    assert "First English line" in prompt
    print("✅ 双语字幕：主辅轨选择 / 不同语系 / 原文检索 / 提示词")


def test_transcript_direct_read() -> None:
    import main as plugin_main

    official = [(0.0, "第一句官方字幕"), (12.0, "本体已经接入用户钱包")]
    asr = [(0.0, "第一句 ASR"), (12.5, "本体已经接入用户钱包啦")]
    with tempfile.TemporaryDirectory() as tmp:
        store = et.TranscriptStore(Path(tmp), ttl_hours=1, max_entries=5)
        assert store.save(
            "BV1read", 1, "回读测试", 30, official, asr, "available", "available", "fp"
        )
        loaded = store.load("BV1read", 1)
        assert loaded and loaded["official"] and loaded["asr"]
        result = et.search(loaded, query="钱包", max_lines=10)
        text = et.format_result(loaded, result)
        assert "官方字幕" in text and "ASR（约）" in text, text
        assert "本体已经接入用户钱包" in text, text

        video = bc.VideoInfo(
            bvid="BV1read",
            aid=1,
            cid=2,
            page=1,
            page_count=1,
            title="回读测试",
            up_name="UP",
            up_uid=1,
            duration=30,
            desc="",
        )
        material = bc.Material(video=video)
        material.subtitles = official
        material.asr_subtitles = asr
        material.official_status = "available"
        material.asr_status = "available"
        plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
        plugin._config = {**plugin_main.DEFAULT_OPTIONS, "enabled": True}
        plugin._materials = eyes_cache.MaterialStore(60, 2)
        plugin._session_materials = {
            "test:GroupMessage:1": {
                "kind": "video",
                "bvid": "BV1read",
                "page": 1,
            }
        }
        plugin._transcripts = store
        plugin._data_dir = lambda: Path(tmp)
        event = SimpleNamespace(unified_msg_origin="test:GroupMessage:1")
        plugin._materials.put(event.unified_msg_origin, material, "digest")
        answer = asyncio.run(
            plugin.tool_transcript(event, query="钱包", max_lines="5")
        )
        text = answer.content[0].text
        assert "官方字幕" in text and "ASR（约）" in text, text
        assert "本体已经接入用户钱包" in text, text

        # 内存材料清掉后，仍能从磁盘原文缓存读取。
        plugin._materials.drop(event.unified_msg_origin)
        answer = asyncio.run(
            plugin.tool_transcript(event, query="钱包", max_lines="5")
        )
        assert "本体已经接入用户钱包" in answer.content[0].text
    print("✅ 原文直读：缓存落盘 / 关键词 / 来源标注 / 子代理旁路")


def test_config_grouping() -> None:
    import main as plugin_main

    class FakeConfig(dict):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.saved = 0

        def save_config(self):
            self.saved += 1

    plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
    plugin._config = {
        "enabled": False,
        "vision": {"video_mode": "extreme"},
        "extreme": {"extreme_max_frames": 24},
    }
    assert plugin._opt("enabled") is False
    assert plugin._opt("video_mode") == "extreme"
    assert plugin._opt("extreme_max_frames") == 24
    assert plugin._opt("frame_count") == plugin_main.DEFAULT_OPTIONS["frame_count"]

    flat = FakeConfig(
        {
            "enabled": False,
            "video_mode": "extreme",
            "extreme_max_frames": 24,
        }
    )
    plugin._config = flat
    plugin._migrate_grouped_config()
    assert flat["basic"]["enabled"] is False
    assert flat["vision"]["video_mode"] == "extreme"
    assert flat["extreme"]["extreme_max_frames"] == 24
    assert flat["runtime"]["_grouped_config_migrated"] is True
    assert flat.saved == 1
    assert plugin._opt("video_mode") == "extreme"
    print("✅ 配置分组：分组优先 / 扁平回退 / 自动迁移")


def test_auth_and_settings_spec() -> None:
    from plugin_api import settings_spec

    with tempfile.TemporaryDirectory() as tmp:
        manager = ea.CredentialManager(Path(tmp))
        assert not manager.has_valid_credential()
        manager.save({"sessdata": "abc123", "bili_jct": "j", "refresh_token": "r"})
        assert manager.get_sessdata() == "abc123"
        assert manager.summary()["present"] is True
        assert manager.summary()["sessdata_tail"].endswith("c123")
        manager.clear()
        assert not manager.has_valid_credential()

    assert len(settings_spec.GROUPS) >= 10
    assert "sessdata" in settings_spec.FIELDS
    clean, errors = settings_spec.validate_values(
        {"video_mode": "extreme", "ocr_subtitle_enabled": False, "group_whitelist": "a,b"}
    )
    assert not errors and clean["video_mode"] == "extreme"
    assert clean["ocr_subtitle_enabled"] is False
    assert clean["group_whitelist"] == ["a", "b"]
    _, errors = settings_spec.validate_values({"not_a_field": 1})
    assert errors
    print("✅ WebUI：扫码凭据管理 / 设置字段规格")


def test_bilibili_up_tool() -> None:
    import main as plugin_main

    plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
    plugin._config = {**plugin_main.DEFAULT_OPTIONS, "enabled": True}
    plugin._session_materials = {}
    plugin._active = {}
    plugin._quota = {}
    plugin._semaphore = asyncio.Semaphore(1)

    async def fake_resolve(event, query):
        return bc.UpInfo(
            uid=123,
            name="测试UP",
            sign="这是签名",
            level=6,
            fans=1000,
            archives=["投稿一", "投稿二"],
            archive_count=2,
        )

    plugin._resolve_up = fake_resolve
    event = SimpleNamespace(
        unified_msg_origin="test:GroupMessage:up",
        get_group_id=lambda: "",
        get_sender_id=lambda: "u1",
    )
    result = asyncio.run(plugin.tool_up(event, "测试UP"))
    text = result.content[0].text
    assert "测试UP" in text and "<up_profile>" in text and "投稿一" in text
    assert plugin._session_materials[event.unified_msg_origin]["kind"] == "up"
    assert "bilibili_up" in plugin_main.TOOL_NAMES
    print("✅ UP 工具：模型可调用 / 主页材料 / 追问缓存")


def test_extra_content_injection() -> None:
    import main as plugin_main

    plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
    req = SimpleNamespace(prompt="用户原问题", extra_user_content_parts=[])
    plugin._inject_context_part(req, "<video_observation>笔记</video_observation>")
    assert req.prompt == "用户原问题"
    assert len(req.extra_user_content_parts) == 1
    part = req.extra_user_content_parts[0]
    assert part.type == "text"
    assert "笔记" in part.text
    assert getattr(part, "_no_save", False) is True
    print("✅ 临时上下文：TextPart mark_as_temp / 不改 req.prompt")


def test_lowres_frame_timestamps() -> None:
    """iter_lowres_frames 不能引用 iter_subtitle_frames 的 step 参数。"""

    import io

    frame_size = 2 * 2 * 3
    frames = [bytes([i]) * frame_size for i in range(3)]

    class FakeStdout(io.BytesIO):
        pass

    class FakeProcess:
        def __init__(self):
            self.stdout = FakeStdout(b"".join(frames))
            self.terminated = False

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    client = object.__new__(bc.BiliClient)
    client._ffmpeg_exe = lambda: "ffmpeg"
    client.http = SimpleNamespace(_headers={"User-Agent": "test"})
    original = bc.subprocess.Popen
    bc.subprocess.Popen = lambda *args, **kwargs: FakeProcess()
    try:
        stamps = [stamp for stamp, _raw in client.iter_lowres_frames(
            "https://example.invalid/v", fps=2, max_seconds=10, width=2, height=2
        )]
    finally:
        bc.subprocess.Popen = original
    assert stamps == [0.0, 0.5, 1.0]
    print("✅ 增强/极致低分辨率采样：时间戳不再引用未定义 step")


def test_expired_cache_selector() -> None:
    from plugin_api import PluginWebApi

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        old = root / "old.json"
        fresh = root / "fresh.json"
        old.write_text(
            json.dumps({"created": time.time() - 120}), encoding="utf-8"
        )
        fresh.write_text(json.dumps({"created": time.time()}), encoding="utf-8")
        assert PluginWebApi._expired_file(old, 60, ("created",)) is True
        assert PluginWebApi._expired_file(fresh, 60, ("created",)) is False
    print("✅ 缓存清理：expired_only 真正按 TTL 判断")


def test_digest_deadline_reserve() -> None:
    import main as plugin_main

    plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
    plugin._config = {
        **plugin_main.DEFAULT_OPTIONS,
        "video_mode": "normal",
        "subagent_timeout": 180,
        "subagent_retries": 1,
    }
    plugin._cache = None
    plugin.context = SimpleNamespace()
    plugin._vision = lambda event: ("test-provider", False)
    video = bc.VideoInfo(
        bvid="BV1budget", aid=1, cid=2, page=1, page_count=1,
        title="预算测试", up_name="UP", up_uid=1, duration=10, desc="",
    )
    material = bc.Material(video=video)
    job = plugin_main.Job(
        started=time.monotonic() - 200,
        stage="测试",
        bvid="BV1budget",
    )
    captured = {}

    async def fake_run_digest(context, provider_id, mat, **kwargs):
        captured["timeout"] = kwargs.get("timeout")
        return sa.format_note_bundle("核心内容", "其他内容")

    original = plugin_main.sa.run_digest
    plugin_main.sa.run_digest = fake_run_digest
    try:
        digest = asyncio.run(plugin._digest(material, SimpleNamespace(), job))
    finally:
        plugin_main.sa.run_digest = original
    assert digest and "核心内容" in digest
    assert 55 <= captured["timeout"] <= 60, captured["timeout"]
    print("✅ 子代理预算：为工具 300s 硬超时预留余量")


def test_video_map_transcript_fallback() -> None:
    from plugin_api import PluginWebApi

    api = PluginWebApi(SimpleNamespace())
    api._notes = lambda limit=500: []
    api._transcripts = lambda limit=500: [
        {
            "bvid": "BV1fallback",
            "page": 1,
            "title": "仅原文测试",
            "created": 1234.0,
            "official_count": 47,
            "asr_count": 0,
            "official_status": "available",
            "asr_status": "skipped",
            "origins": ["ai"],
            "languages": ["中文"],
            "track_count": 1,
        }
    ]
    rows = api._video_map()
    assert rows and rows[0]["note_available"] is False
    assert rows[0]["transcript_available"] is True
    assert rows[0]["mode"] == "仅原文"
    assert rows[0]["text_origin"] == "ai"
    print("✅ 视频列表：笔记失败时从原文兜底来源/状态")


def test_web_api_registration_and_cache_listing() -> None:
    from plugin_api import PluginWebApi

    class FakeContext:
        def __init__(self):
            self.registered_web_apis = []

        def register_web_api(self, route, handler, methods, description):
            self.registered_web_apis.append((route, handler, tuple(methods)))

    plugin = SimpleNamespace(context=FakeContext())
    service = PluginWebApi(plugin)
    service.register()
    routes = [item[0] for item in plugin.context.registered_web_apis]
    assert "/astrbot_plugin_bilibili_eyes/overview" in routes
    assert "/astrbot_plugin_bilibili_eyes/transcript" in routes
    assert "/astrbot_plugin_bilibili_eyes/status" in routes
    assert "/astrbot_plugin_bilibili_eyes/settings" in routes
    assert "/astrbot_plugin_bilibili_eyes/login/qr" in routes
    service.unregister()
    assert not plugin.context.registered_web_apis

    with tempfile.TemporaryDirectory() as tmp:
        cache = eyes_cache.NoteCache(Path(tmp), ttl_hours=1, max_entries=10)
        cache.set(
            "BV1web", 1, "<video_core_notes>核心</video_core_notes>",
            {"title": "WebUI 测试", "mode": "extreme", "frames": 7}, "",
        )
        records = cache.list_records()
        assert records and records[0]["bvid"] == "BV1web"
        record = cache.get_record("BV1web", 1)
        assert record and record["digest"] and record["meta"]["mode"] == "extreme"
    print("✅ WebUI：API 注册 / 笔记列表 / 详情读取")


def test_trigger_hint_and_quoted_links() -> None:
    import main as plugin_main
    from astrbot.api.message_components import Plain, Reply

    class FakeEvent:
        def __init__(self, text: str = "", components=None):
            self.message_str = text
            self.message_obj = SimpleNamespace(
                message_id="hint-message", message=components or []
            )
            self.unified_msg_origin = "test:GroupMessage:hint"

        def get_group_id(self):
            return ""

        def get_sender_id(self):
            return "u1"

    plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
    plugin._config = {**plugin_main.DEFAULT_OPTIONS}
    plugin._pending = {}
    plugin._session_materials = {}

    direct = FakeEvent("看看这个 BV1AHnB6NEhM 和 https://b23.tv/AbCdEf?p=2")
    link_refs = plugin_main.collect_event_link_refs(direct)
    assert [item["ref"] for item in link_refs] == [
        "BV1AHnB6NEhM",
        "https://b23.tv/AbCdEf",
    ]
    assert link_refs[1]["page"] == 2
    hint = plugin._trigger_hint_section(direct)
    assert "bilibili_watch" in hint and "BV1AHnB6NEhM" in hint and "?p=2" in hint
    assert "不要自己用其它方式" in hint
    assert "<local_video_hint>" not in hint

    quoted = FakeEvent(
        "这个咋样",
        [
            Reply(
                id=9,
                chain=[Plain(text="分享一个 https://b23.tv/QqQuoted")],
                message_str="分享一个 https://b23.tv/QqQuoted",
                sender_nickname="群友",
            )
        ],
    )
    quoted_refs = plugin_main.collect_event_link_refs(quoted)
    assert quoted_refs and quoted_refs[0]["quoted"] is True
    assert quoted_refs[0]["sender"] == "群友"
    quoted_hint = plugin._trigger_hint_section(quoted)
    assert "QqQuoted" in quoted_hint
    assert "引用消息" in quoted_hint and "群友" in quoted_hint

    card_event = FakeEvent(
        "",
        [
            SimpleNamespace(
                chain=[
                    SimpleNamespace(
                        data={
                            "meta": {
                                "detail_1": {"qqdocurl": "https://b23.tv/CardLink"}
                            }
                        }
                    )
                ],
                message_str="",
            )
        ],
    )
    card_refs = plugin_main.collect_event_link_refs(card_event)
    assert card_refs and card_refs[0]["via"] == "card"

    # 自然语言触发已删除：消息不再登记强制观看任务
    assert not hasattr(plugin_main.BilibiliEyesPlugin, "on_message")

    req = SimpleNamespace(prompt="用户原问题", extra_user_content_parts=[])
    asyncio.run(plugin.on_llm_request(direct, req))
    assert req.prompt == "用户原问题"
    assert any("bilibili_watch" in part.text for part in req.extra_user_content_parts)

    plugin._config = {**plugin_main.DEFAULT_OPTIONS, "nl_trigger_enabled": False}
    assert plugin._trigger_hint_section(direct) == ""
    print("✅ 触发契约：链接/引用/卡片只提示不强制，提示注入 extra content")


def test_local_video_hint_and_prompt() -> None:
    import main as plugin_main
    from astrbot.api.message_components import Reply, Video

    class FakeEvent:
        def __init__(self, text: str = "", components=None):
            self.message_str = text
            self.message_obj = SimpleNamespace(
                message_id="video-message", message=components or []
            )
            self.unified_msg_origin = "test:PrivateMessage:video"

        def get_group_id(self):
            return ""

        def get_sender_id(self):
            return "u2"

    plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
    plugin._config = {**plugin_main.DEFAULT_OPTIONS}
    plugin._pending = {}
    plugin._session_materials = {}

    video_event = FakeEvent(
        "看看这个视频",
        [
            Video(file="https://example.com/first.mp4"),
            Reply(id=2, chain=[Video(file="https://example.com/second.mp4")]),
        ],
    )
    entries = plugin_main.collect_event_videos(video_event)
    assert [item["index"] for item in entries] == [1, 2]
    assert entries[0]["source"] == "direct" and entries[1]["source"] == "quoted"
    assert entries[0]["name"] == "first.mp4"
    hint = plugin._trigger_hint_section(video_event)
    assert "<local_video_hint>" in hint and "bilibili_video" in hint
    assert "第 1 个" in hint and "第 2 个" in hint
    assert "<bilibili_link_hint>" not in hint
    assert "bilibili_video" in plugin_main.TOOL_NAMES
    assert "视频文件" in plugin_main.BilibiliEyesPlugin.tool_local_video.__doc__

    plugin._config = {
        **plugin_main.DEFAULT_OPTIONS,
        "local_video_enabled": False,
    }
    assert "<local_video_hint>" not in plugin._trigger_hint_section(video_event)

    video = bc.VideoInfo(
        bvid="LOCAL_ABC123",
        aid=0,
        cid=0,
        page=1,
        page_count=1,
        title="聊天视频.mp4",
        up_name="群友",
        up_uid=0,
        duration=2,
        desc="",
        pubdate=0,
    )
    material = bc.Material(
        video=video,
        local_video=Path("C:/tmp/聊天视频.mp4"),
        subtitles=[(0.0, "你好")],
        subtitle_source="ocr",
    )
    prompt = sa.build_material_prompt(material)
    header = prompt.split("<video_core_notes>")[0]
    assert "视频文件" in header and "播放数据" not in header and "UP：" not in header
    assert "没有评论/弹幕" in header
    fallback = plugin._fallback_digest(material)
    assert "视频文件" in fallback and "UP：" not in fallback
    print("✅ 聊天视频：组件识别 / 提示 / 本地素材提示词与兜底")


def test_local_video_ffmpeg_pipeline() -> None:
    import os

    import imageio_ffmpeg

    import main as plugin_main

    exe = imageio_ffmpeg.get_ffmpeg_exe()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "chat.mp4"
        result = bc.subprocess.run(
            [
                exe,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc=duration=2:size=160x120:rate=10",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=16000:cl=mono",
                "-shortest",
                "-c:v",
                "mpeg4",
                "-c:a",
                "mp3",
                "-y",
                str(src),
            ],
            capture_output=True,
        )
        assert result.returncode == 0, result.stderr[-500:]
        assert bc.parse_ffmpeg_probe(
            "  Duration: 00:00:02.00, start: 0.000000\n"
            "  Stream #0:0: Video: mpeg4, yuv420p, 160x120"
        ) == (2, 160, 120)

        client = bc.BiliClient(interval=0)
        client._ffmpeg = exe
        assert client.probe_media(src) == (2, 160, 120)
        stamps = [
            stamp
            for stamp, _raw in client.iter_lowres_frames(
                str(src), fps=2, max_seconds=10, width=4, height=3
            )
        ]
        assert len(stamps) >= 3 and stamps[0] == 0.0
        pairs = client.extract_frames(
            str(src), [0.5, 1.5], root / "frames", height=120, max_mb=5
        )
        assert len(pairs) == 2 and all(path.exists() for path, _ in pairs)
        audio = root / "audio.mp3"
        assert client.extract_audio(str(src), audio, max_seconds=2, max_mb=5)
        assert audio.exists() and audio.stat().st_size > 0

        plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
        plugin._config = {**plugin_main.DEFAULT_OPTIONS}
        local_dir = root / "local_videos"
        local_dir.mkdir()
        plugin._local_video_dir = lambda: local_dir
        first, sha1 = plugin._store_local_video(src, "chat.mp4")
        assert first.exists() and len(sha1) == 40
        assert bc.local_video_key(sha1).startswith("LOCAL_")
        second, sha2 = plugin._store_local_video(src, "chat.mp4")
        assert second == first and sha2 == sha1

        old_file = local_dir / "old.mp4"
        old_file.write_bytes(b"x")
        old_time = time.time() - 48 * 3600
        os.utime(old_file, (old_time, old_time))
        plugin._config = {
            **plugin_main.DEFAULT_OPTIONS,
            "local_video_keep_hours": 24,
        }
        assert plugin._cleanup_local_videos() >= 1
        assert not old_file.exists()
    print("✅ 聊天视频：本地 ffmpeg 探测/抽帧/抽音频/落盘去重/过期清理")


def _make_background_plugin(results=None):
    import main as plugin_main

    plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
    plugin._config = {**plugin_main.DEFAULT_OPTIONS}
    plugin._quota = {}
    plugin._pending = {}
    plugin._active = {}
    plugin._session_materials = {}
    plugin._sessdata_warned = set()
    plugin._credentials = SimpleNamespace(get_sessdata=lambda: "")
    plugin.context = SimpleNamespace()

    class FakeWatchers:
        def __init__(self):
            self.enabled_flag = True
            self.calls = []
            self.results = list(results or [])

        def enabled(self):
            return self.enabled_flag

        async def dispatch(self, event, **kwargs):
            self.calls.append({"event": event, **kwargs})
            if self.results:
                return self.results.pop(0)
            return {"ok": True, "status": "started", "task_id": "fake"}

        def current_job(self, umo):
            return None

        def is_busy_for(self, umo):
            return False

        def snapshot(self):
            return {}

        async def close(self):
            return None

    plugin._watchers = FakeWatchers()
    return plugin


class _BackgroundEvent:
    def __init__(self, text="看视频 BV1AHnB6NEhM"):
        self.message_str = text
        self.unified_msg_origin = "test:GroupMessage:background"
        self.message_obj = SimpleNamespace(message_id="background-message")
        self.sent = []
        self.call_llm = False
        self.extras = {}

    def get_group_id(self):
        return ""

    def get_sender_id(self):
        return "u-background"

    def get_extra(self, key, default=None):
        return self.extras.get(key, default)

    def set_extra(self, key, value):
        self.extras[key] = value

    def should_call_llm(self, value):
        self.call_llm = value

    def plain_result(self, text):
        self.sent.append(text)
        return text


def test_background_command_dispatch() -> None:
    import main as plugin_main

    plugin = _make_background_plugin(
        [{"ok": True, "status": "started", "task_id": "t1"}]
    )
    event = _BackgroundEvent("看视频 BV1AHnB6NEhM")

    async def run():
        async for _ in plugin.cmd_watch(event):
            pass

    asyncio.run(run())
    assert plugin._watchers.calls, "命令应派发后台任务"
    call = plugin._watchers.calls[0]
    assert call["kind"] == "video" and call["payload"]["ref"] == "BV1AHnB6NEhM"
    assert event.call_llm is True
    assert any("去看" in text or "稍等" in text for text in event.sent), event.sent
    assert not plugin._pending, "后台模式下不再登记同步 pending"
    assert plugin._quota, "派发成功应消耗每日额度"
    print("✅ 后台观看：/看视频 派发 + 立即 ack + 不登记 pending")

    # 重复派发：不消耗额度，提示已在后台看
    dup_plugin = _make_background_plugin(
        [{"ok": False, "reason": "duplicate", "task_id": "t1"}]
    )
    dup_event = _BackgroundEvent("看视频 BV1AHnB6NEhM")
    asyncio.run(_run_command(dup_plugin, dup_event))
    assert any("已经在后台看" in text for text in dup_event.sent), dup_event.sent
    assert not dup_plugin._quota

    # 并发满：给出可读提示，不登记 pending
    busy_plugin = _make_background_plugin(
        [
            {
                "ok": False,
                "reason": "busy",
                "running": 2,
                "max_concurrency": 2,
            }
        ]
    )
    busy_event = _BackgroundEvent("看视频 BV1AHnB6NEhM")
    asyncio.run(_run_command(busy_plugin, busy_event))
    assert any("2/2" in text for text in busy_event.sent), busy_event.sent
    assert not busy_plugin._pending
    print("✅ 后台观看：重复/并发满 提示且不重复计数")


async def _run_command(plugin, event):
    async for _ in plugin.cmd_watch(event):
        pass


def test_background_manager_queue_and_wake() -> None:
    import eyes_background as background
    from astrbot.core.platform.platform_metadata import PlatformMetadata

    if not background.BackgroundWatchManager.available():
        print("⏭ 当前 AstrBot 没有编程式唤醒 API，跳过后台 manager 测试")
        return

    class FakePlatform:
        def meta(self):
            return PlatformMetadata(
                name="aiocqhttp", id="aiocqhttp", description="fake"
            )

    class FakeContext:
        def __init__(self):
            self.queue = asyncio.Queue()
            self.sent = []
            self.conversation_manager = None

        def get_platform_inst(self, platform_id):
            return FakePlatform() if platform_id == "aiocqhttp" else None

        def get_event_queue(self):
            return self.queue

        async def send_message(self, session, chain):
            self.sent.append(chain)
            return True

    class FakePlugin:
        def __init__(self):
            self.context = FakeContext()
            self.config = {
                "background_max_concurrency": 1,
                "background_busy_policy": "queue",
                "background_queue_limit": 1,
                "background_timeout_seconds": 30,
                "background_heartbeat_seconds": 0,
            }

        def _opt(self, key, default=None):
            return self.config.get(key, default)

        def _bool_opt(self, key):
            return bool(self.config.get(key, True))

        def _int_opt(self, key, default=0):
            return int(self.config.get(key, default))

        def _new_background_job(self):
            return SimpleNamespace(stage="排队中", started=0.0)

    class FakeEvent:
        unified_msg_origin = "aiocqhttp:FriendMessage:123"
        message_str = "看看 BV1TEST"
        message_obj = SimpleNamespace(message_id="m1")

        def get_extra(self, key, default=None):
            return default

    async def runner(task):
        await asyncio.sleep(0.05)
        return SimpleNamespace(video=SimpleNamespace(title="测试")), "DIGEST"

    async def run():
        plugin = FakePlugin()
        manager = background.BackgroundWatchManager(plugin)
        first = await manager.dispatch(
            FakeEvent(),
            kind="video",
            label="BV1TEST",
            context_text="触发前的聊天上下文",
            payload={},
            runner=runner,
            build_success=lambda task, _material, digest: (
                f"SUCCESS {digest} ctx={task.context_text}"
            ),
            build_failure=lambda task, reason: f"FAIL {reason}",
        )
        assert first["ok"] and first["status"] == "started", first
        duplicate = await manager.dispatch(
            FakeEvent(),
            kind="video",
            label="BV1TEST",
            context_text="触发前的聊天上下文",
            payload={},
            runner=runner,
            build_success=lambda task, _material, digest: "SUCCESS",
            build_failure=lambda task, reason: "FAIL",
        )
        assert duplicate["reason"] == "duplicate", duplicate
        second = await manager.dispatch(
            FakeEvent(),
            kind="video",
            label="BV1TEST2",
            context_text="ctx2",
            payload={},
            runner=runner,
            build_success=lambda task, _material, digest: "SUCCESS",
            build_failure=lambda task, reason: "FAIL",
        )
        assert second["ok"] and second["status"] == "queued", second
        third = await manager.dispatch(
            FakeEvent(),
            kind="video",
            label="BV1TEST3",
            context_text="ctx3",
            payload={},
            runner=runner,
            build_success=lambda task, _material, digest: "SUCCESS",
            build_failure=lambda task, reason: "FAIL",
        )
        assert third["reason"] == "queue_full", third
        for _ in range(60):
            if plugin.context.queue.qsize() >= 2:
                break
            await asyncio.sleep(0.05)
        assert plugin.context.queue.qsize() == 2, plugin.context.queue.qsize()
        wake = plugin.context.queue.get_nowait()
        assert "SUCCESS DIGEST" in wake.message_str
        assert "触发前的聊天上下文" in wake.message_str
        assert wake.get_extra(background.WAKEUP_EXTRA_KEY)
        assert getattr(wake, "event_kind", "") == "agent_wakeup"
        snapshot = manager.snapshot()
        assert snapshot["max_concurrency"] == 1
        assert snapshot["running"] == 0
        await manager.close()

    asyncio.run(run())
    print("✅ 后台观看：并发/排队/去重/过期唤醒事件与上下文")


def test_background_prompts_and_wakeup_guard() -> None:
    import eyes_background as background
    import main as plugin_main

    plugin = _make_background_plugin()
    task = SimpleNamespace(context_text="用户: 帮我看看这个视频\n你: 好", ignored=1)
    success = plugin._watch_success_prompt(
        task, None, sa.format_note_bundle("核心观察", "其他观察")
    )
    assert "核心观察" in success
    assert "<trigger_context>" in success
    assert "用户: 帮我看看这个视频" in success
    assert "不要提「子代理」「后台任务」「工具」「系统」" in success
    failure = plugin._watch_failure_prompt(task, "timeout")
    assert "读取超时" in failure and "用户: 帮我看看这个视频" in failure
    assert "不要编造视频内容" in failure
    print("✅ 后台观看：成功/失败唤醒提示包含触发上下文")

    # 唤醒事件不能被链接提示/追问摘要二次污染
    guard_event = _BackgroundEvent("系统提醒：观看结果")
    guard_event.set_extra(background.WAKEUP_EXTRA_KEY, {"task_id": "t"})
    req = SimpleNamespace(prompt="系统提醒：观看结果", extra_user_content_parts=[])
    guard_plugin = _make_background_plugin()
    guard_plugin._session_materials[guard_event.unified_msg_origin] = {
        "kind": "video",
        "digest": "旧摘要",
        "created": time.time(),
    }
    asyncio.run(guard_plugin.on_llm_request(guard_event, req))
    assert not req.extra_user_content_parts
    print("✅ 后台观看：唤醒事件跳过链接提示/追问注入")


def test_digest_background_budget() -> None:
    import main as plugin_main

    plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
    plugin._config = {
        **plugin_main.DEFAULT_OPTIONS,
        "video_mode": "normal",
        "subagent_timeout": 180,
        "subagent_retries": 1,
    }
    plugin._cache = None
    plugin.context = SimpleNamespace()
    plugin._vision = lambda event: ("test-provider", False)
    video = bc.VideoInfo(
        bvid="BV1bg", aid=1, cid=2, page=1, page_count=1,
        title="后台预算测试", up_name="UP", up_uid=1, duration=10, desc="",
    )
    material = bc.Material(video=video)
    job = plugin_main.Job(
        started=time.monotonic() - 2000,
        stage="后台观看",
        bvid="BV1bg",
        background=True,
    )
    captured = {}

    async def fake_run_digest(context, provider_id, mat, **kwargs):
        captured["timeout"] = kwargs.get("timeout")
        return sa.format_note_bundle("核心内容", "其他内容")

    original = plugin_main.sa.run_digest
    plugin_main.sa.run_digest = fake_run_digest
    try:
        digest = asyncio.run(plugin._digest(material, SimpleNamespace(), job))
    finally:
        plugin_main.sa.run_digest = original
    assert digest and "核心内容" in digest
    assert captured["timeout"] == 180, captured["timeout"]
    print("✅ 后台观看：子代理超时不再被 300s 工具预算压缩")


def test_task_store_lifecycle() -> None:
    import tempfile
    import eyes_tasks as ets

    directory = Path(tempfile.mkdtemp()) / "tasks"
    store = ets.TaskStore(directory)
    queued = store.create(
        kind="video",
        label="BV1TASK",
        bvid="BV1TASK",
        page=1,
        umo="test:GroupMessage:tasks",
        status="queued",
        chat_context="用户: 帮我看看这个视频\n你: 好",
    )
    assert store.counts()["queued"] == 1
    assert store.context(queued["task_id"]).startswith("用户:")
    assert queued["context_chars"] > 0

    store.update(queued["task_id"], status="running", started=time.time() - 5)
    store.finish(
        queued["task_id"],
        "succeeded",
        wake_ok=True,
        note_available=True,
        transcript_available=True,
        frames=4,
    )
    record = store.get(queued["task_id"])
    assert record["status"] == "succeeded" and record["wake_ok"] is True
    assert record["duration"] > 0 and record["frames"] == 4
    assert store.counts()["succeeded"] == 1

    # 未收尾的任务在重载后应标记为「已中断」，而不是继续显示在跑
    running = store.create(kind="video", label="BV1RUN", status="running")
    reloaded = ets.TaskStore(directory)
    assert reloaded.get(running["task_id"])["status"] == "interrupted"
    assert reloaded.get(queued["task_id"])["status"] == "succeeded"

    # 取消留档 + 过滤查询 + 清理
    cancelled = reloaded.create(kind="video", label="BV1CANCEL", status="queued")
    reloaded.mark_cancelled(cancelled["task_id"], by="model", reason="用户说不用看了")
    row = reloaded.get(cancelled["task_id"])
    assert row["status"] == "cancelled" and row["cancel_reason"] == "用户说不用看了"
    assert [item["label"] for item in reloaded.list(statuses=["cancelled"])] == [
        "BV1CANCEL"
    ]
    assert reloaded.list(query="BV1TASK"), "应按 BV 号搜到记录"
    removed = reloaded.clear(["succeeded", "cancelled", "interrupted"])
    assert removed == 3, removed
    assert reloaded.list() == []
    print("✅ 任务记录：排队→完成留档、重载标记中断、取消留档、检索与清理")


def test_background_cancel_and_records() -> None:
    import tempfile
    import eyes_background as background
    import eyes_tasks as ets
    from astrbot.core.platform.platform_metadata import PlatformMetadata

    if not background.BackgroundWatchManager.available():
        print("⏭ 当前 AstrBot 没有编程式唤醒 API，跳过取消测试")
        return

    class FakePlatform:
        def meta(self):
            return PlatformMetadata(
                name="aiocqhttp", id="aiocqhttp", description="fake"
            )

    class FakeContext:
        def __init__(self):
            self.queue = asyncio.Queue()
            self.sent = []

        def get_platform_inst(self, platform_id):
            return FakePlatform() if platform_id == "aiocqhttp" else None

        def get_event_queue(self):
            return self.queue

        async def send_message(self, session, chain):
            self.sent.append(chain)
            return True

    class FakePlugin:
        def __init__(self, store):
            self.context = FakeContext()
            self._task_store = store
            self.config = {
                "background_max_concurrency": 1,
                "background_busy_policy": "queue",
                "background_queue_limit": 2,
                "background_timeout_seconds": 30,
                "background_heartbeat_seconds": 0,
            }

        def _opt(self, key, default=None):
            return self.config.get(key, default)

        def _bool_opt(self, key):
            return bool(self.config.get(key, True))

        def _int_opt(self, key, default=0):
            return int(self.config.get(key, default))

        def _new_background_job(self):
            return SimpleNamespace(
                stage="排队中",
                started=0.0,
                frames=2,
                title="测试标题 BV1SLOW",
                bvid="BV1SLOW",
                up_name="测试UP",
                mode="extreme",
            )

    class FakeEvent:
        unified_msg_origin = "aiocqhttp:FriendMessage:cancel"
        message_str = "看看 BV1CANCEL"
        message_obj = SimpleNamespace(message_id="m-cancel", sender=None)

        def get_extra(self, key, default=None):
            return default

    async def run():
        store = ets.TaskStore(Path(tempfile.mkdtemp()) / "tasks")
        plugin = FakePlugin(store)
        manager = background.BackgroundWatchManager(plugin)
        gate = asyncio.Event()

        async def slow_runner(task):
            await gate.wait()
            return SimpleNamespace(video=SimpleNamespace(title="慢")), "DIGEST"

        first = await manager.dispatch(
            FakeEvent(),
            kind="video",
            label="BV1SLOW",
            context_text="ctx-slow",
            payload={"bvid": "BV1SLOW"},
            runner=slow_runner,
            build_success=lambda task, _material, digest: "SUCCESS",
            build_failure=lambda task, reason: "FAIL",
            source="command",
        )
        assert first["ok"] and first["status"] == "started", first
        second = await manager.dispatch(
            FakeEvent(),
            kind="video",
            label="BV2QUEUE",
            context_text="ctx-queue",
            payload={"bvid": "BV2QUEUE"},
            runner=slow_runner,
            build_success=lambda task, _material, digest: "SUCCESS",
            build_failure=lambda task, reason: "FAIL",
        )
        assert second["status"] == "queued", second
        await asyncio.sleep(0.1)

        listed = manager.task_list()
        assert listed["counts"]["running"] + listed["counts"]["queued"] >= 1
        assert {row["label"] for row in listed["rows"]} >= {"BV1SLOW", "BV2QUEUE"}
        assert any(row["source"] == "command" for row in listed["rows"])

        # 排队中的任务：cancel 后 worker 取到会跳过，不会执行
        queued_cancel = manager.cancel(task_id=second["task_id"], reason="不用看了")
        assert queued_cancel["cancelled"] == 1, queued_cancel
        assert store.get(second["task_id"])["status"] == "cancelled"

        # 正在观看：取消子任务，worker 不应被杀掉
        running_cancel = manager.cancel(task_id=first["task_id"], reason="停一下")
        assert running_cancel["cancelled"] == 1, running_cancel
        await asyncio.sleep(0.2)
        assert store.get(first["task_id"])["status"] == "cancelled"
        assert plugin.context.queue.qsize() == 0, "取消后不应唤醒主模型"

        # worker 还活着：新任务能正常完成并唤醒
        async def quick_runner(task):
            return SimpleNamespace(video=SimpleNamespace(title="快")), "DIGEST2"

        third = await manager.dispatch(
            FakeEvent(),
            kind="video",
            label="BV3AFTER",
            context_text="ctx-after",
            payload={"bvid": "BV3AFTER"},
            runner=quick_runner,
            build_success=lambda task, _material, digest: f"SUCCESS {digest}",
            build_failure=lambda task, reason: "FAIL",
        )
        assert third["ok"], third
        for _ in range(40):
            if plugin.context.queue.qsize() >= 1:
                break
            await asyncio.sleep(0.05)
        assert plugin.context.queue.qsize() == 1, "取消后 worker 应继续处理新任务"
        assert store.get(third["task_id"])["status"] == "succeeded"
        assert store.get(third["task_id"])["wake_ok"] is True
        assert store.get(third["task_id"])["title"] == "测试标题 BV1SLOW", "结束前应补标题"
        assert store.get(third["task_id"])["up_name"] == "测试UP", "应补 UP 名"
        assert store.get(third["task_id"])["mode"] == "extreme", "应补观看模式"
        assert store.get(third["task_id"])["frames"] == 2, "应补截帧数量"
        await manager.close()

    asyncio.run(run())
    print("✅ 后台观看：取消排队/正在观看留档、不唤醒、worker 存活")


def test_leak_filter() -> None:
    import main as plugin_main

    class Component:
        def __init__(self, text):
            self.text = text

    class Result:
        def __init__(self, texts):
            self.chain = [Component(item) for item in texts]

    class Event:
        unified_msg_origin = "test:GroupMessage:leak"

        def __init__(self, texts):
            self._result = Result(texts)

        def get_result(self):
            return self._result

    plugin = object.__new__(plugin_main.BilibiliEyesPlugin)

    event = Event(
        [
            "来了来了，先给你点个支持~",
            "[bilibili_watch 请求已派发，结果回来我再看看内容]",
        ]
    )
    asyncio.run(plugin.on_decorating_result(event))
    kept = [item.text for item in event._result.chain]
    assert kept[0] == "来了来了，先给你点个支持~", kept
    assert all("请求已派发" not in item for item in kept), kept
    assert "bilibili_watch" not in "".join(kept)

    # 整条都是内部提示时，这条消息应被丢弃
    only_leak = Event(["【bilibili_watch 已派发】"])
    asyncio.run(plugin.on_decorating_result(only_leak))
    assert only_leak._result.chain == [], [item.text for item in only_leak._result.chain]

    # 正常回复不受影响
    normal = Event(["这个视频讲了三种取帧方式，我觉得第二种更稳。"])
    asyncio.run(plugin.on_decorating_result(normal))
    assert normal._result.chain[0].text.startswith("这个视频讲了三种")
    print("✅ 发送前过滤：清掉 bilibili_watch 派发提示，正常回复不受影响")


def test_wake_debounce_marker_and_retry() -> None:
    """唤醒不能被去抖插件当普通群消息吞掉；被 stop 时要内部重试一次。"""

    import eyes_background as background
    from astrbot.core.platform.message_session import MessageSession
    from astrbot.core.platform.platform_metadata import PlatformMetadata

    if not background.BackgroundWatchManager.available():
        print("⏭ 当前 AstrBot 没有编程式唤醒 API，跳过唤醒重试测试")
        return

    class FakeContext:
        def __init__(self):
            self.queue = asyncio.Queue()
            self.sent = []

        def get_event_queue(self):
            return self.queue

        async def send_message(self, session, chain):
            self.sent.append(chain)
            return True

    class FakePlugin:
        def __init__(self):
            self.context = FakeContext()
            self._task_store = None
            self.config = {"background_heartbeat_seconds": 0}

        def _opt(self, key, default=None):
            return self.config.get(key, default)

        def _bool_opt(self, key):
            return bool(self.config.get(key, True))

        def _int_opt(self, key, default=0):
            return int(self.config.get(key, default))

    platform_meta = PlatformMetadata(
        name="aiocqhttp", id="aiocqhttp", description="fake"
    )
    session = MessageSession.from_str("aiocqhttp:GroupMessage:910170207")
    original_retry = background.WAKE_RETRY_SECONDS
    background.WAKE_RETRY_SECONDS = 0.02
    try:

        async def run():
            plugin = FakePlugin()
            manager = background.BackgroundWatchManager(plugin)
            task = background.WatchTask(
                task_id="wake-task",
                kind="video",
                label="BV1WAKE",
                event=None,
                umo="aiocqhttp:GroupMessage:910170207",
                session=session,
                platform_meta=platform_meta,
                context_text="",
                payload={"bvid": "BV1WAKE"},
            )
            assert await manager._wake(task, "PROMPT-BODY", ok=True)

            first = plugin.context.queue.get_nowait()
            assert first.get_extra(background.DEBOUNCE_INTERNAL_EXTRA) is True, (
                "唤醒必须带内部标记，否则会被 send_gate 去抖合并掉"
            )
            extra = first.get_extra(background.WAKEUP_EXTRA_KEY)
            assert extra["task_id"] == "wake-task"

            # 正常进模型的唤醒：不重试
            await asyncio.sleep(0.06)
            assert plugin.context.queue.qsize() == 0, "未被打断的唤醒不应重试"

            # 再发一次，模拟被其它插件 stop 掉
            assert await manager._wake(task, "PROMPT-BODY-2", ok=True)
            stopped = plugin.context.queue.get_nowait()
            stopped.stop_event()
            for _ in range(80):
                if plugin.context.queue.qsize() >= 1:
                    break
                await asyncio.sleep(0.02)
            assert plugin.context.queue.qsize() == 1, "被 stop 的唤醒应触发内部重试"
            retry = plugin.context.queue.get_nowait()
            retry_extra = retry.get_extra(background.WAKEUP_EXTRA_KEY)
            assert retry_extra.get("retry") is True, retry_extra
            assert retry.get_extra(background.DEBOUNCE_INTERNAL_EXTRA) is True
            await manager.close()

        asyncio.run(run())
    finally:
        background.WAKE_RETRY_SECONDS = original_retry
    print("✅ 后台观看：唤醒带内部标记，被拦截时自动内部重试一次")


def test_wake_outcome_tracking() -> None:
    """唤醒轮结局：已回复 / 模型沉默 / 空输出 / 发送失败，写进任务记录。"""

    import tempfile
    import types as _types

    import eyes_tasks as ets
    import main as plugin_main

    store = ets.TaskStore(Path(tempfile.mkdtemp()) / "tasks")
    task = store.create(
        kind="video",
        label="BV1WAKE",
        bvid="BV1WAKE",
        umo="test:GroupMessage:wake",
        status="succeeded",
    )
    task_id = task["task_id"]

    plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
    plugin._task_store = store
    plugin._config = {}

    class Comp:
        def __init__(self, text):
            self.text = text
            self.type = "plain"

    class Result:
        def __init__(self, texts):
            self.chain = [Comp(item) for item in texts]

    class Event:
        unified_msg_origin = "test:GroupMessage:wake"
        event_kind = "agent_wakeup"

        def __init__(self, texts=None):
            self.extras = {
                plugin_main.WAKE_OUTCOME_EXTRA: {
                    "task_id": task_id,
                    "state": "running",
                }
            }
            self._result = Result(texts or [])
            self.sent = []

        def get_extra(self, key, default=None):
            return self.extras.get(key, default)

        def set_extra(self, key, value):
            self.extras[key] = value

        def get_result(self):
            return self._result

        async def send(self, chain):
            self.sent.append(chain)
            return True

    def progress():
        return store.get(task_id)["progress"]

    async def run():
        # 1) 有文本回复 → 已回复
        event = Event(["视频看完了，讲的是传送门套传送门。"])
        await plugin.on_decorating_result(event)
        assert progress() == "已回复", progress()

        # 2) 发送失败 → 发送失败
        failing = Event(["这条会发送失败"])

        async def boom(chain):
            raise RuntimeError("network down")

        failing.send = boom
        await plugin.on_decorating_result(failing)
        try:
            await failing.send([])
        except RuntimeError:
            pass
        assert progress() == "发送失败", progress()

        # 3) keep_silent → 模型沉默（该轮不会产生 result，由 on_agent_done 兜底）
        silent_event = Event([])
        store.update(task_id, progress="主模型已接手")
        resp = _types.SimpleNamespace(
            completion_text="",
            tools_call=[
                _types.SimpleNamespace(
                    function=_types.SimpleNamespace(name="keep_silent")
                )
            ],
        )
        await plugin.on_llm_response(silent_event, resp)
        await plugin.on_agent_done(silent_event, None, resp)
        assert progress() == "模型沉默", progress()

        # 4) 没文本也没工具 → 空输出
        empty_event = Event([])
        store.update(task_id, progress="主模型已接手")
        empty_resp = _types.SimpleNamespace(completion_text="", tools_call=[])
        await plugin.on_llm_response(empty_event, empty_resp)
        await plugin.on_agent_done(empty_event, None, empty_resp)
        assert progress() == "空输出", progress()

    asyncio.run(run())

    # 5) 提示词硬约束：必须回报结果 + 禁止 keep_silent
    prompt_plugin = _make_background_plugin()
    task_stub = _types.SimpleNamespace(context_text="用户: 帮我看看这个视频", ignored=0)
    success = prompt_plugin._watch_success_prompt(task_stub, None, "核心笔记")
    failure = prompt_plugin._watch_failure_prompt(task_stub, "timeout")
    for text in (success, failure):
        assert "不要调用 keep_silent" in text, text
        assert "本轮必须回报" in text, text
    print("✅ 唤醒轮结局追踪 + 提示词禁止 keep_silent")


def test_foreign_wake_not_marked() -> None:
    """非本插件的 agent_wakeup（cron/自主生活/生图）不再打「后台观看」日志。"""

    import eyes_background as background
    import main as plugin_main

    plugin = _make_background_plugin()
    event = _BackgroundEvent("系统提醒")
    event.event_kind = "agent_wakeup"
    req = SimpleNamespace(prompt="系统提醒", extra_user_content_parts=[])
    asyncio.run(plugin.on_llm_request(event, req))
    assert event.get_extra(background.WAKEUP_DELIVERED_EXTRA) is None
    assert not plugin._watchers.calls
    assert not req.extra_user_content_parts

    # 本插件唤醒仍然正常标记送达
    plugin2 = _make_background_plugin()
    wake = _BackgroundEvent("系统提醒")
    wake.set_extra(background.WAKEUP_EXTRA_KEY, {"task_id": "t-wake"})
    req2 = SimpleNamespace(prompt="系统提醒", extra_user_content_parts=[])
    asyncio.run(plugin2.on_llm_request(wake, req2))
    assert wake.get_extra(background.WAKEUP_DELIVERED_EXTRA) is True
    print("✅ 观测修正：只有本插件唤醒打送达标记/日志")


def _dynamic_fixtures():
    """读动态测试夹具：视频 / 图文(opus) / 转发 / 纯文字 / 旧版 draw / 空动态。"""

    return [
        {
            "id_str": "1280000000000000001",
            "type": "DYNAMIC_TYPE_AV",
            "basic": {"jump_url": "//www.bilibili.com/video/BV1AHnB6NEhM"},
            "modules": {
                "module_author": {"name": "测试UP", "mid": 123, "pub_ts": "1797045901"},
                "module_dynamic": {
                    "desc": {"text": ""},
                    "major": {
                        "type": "MAJOR_TYPE_ARCHIVE",
                        "archive": {
                            "bvid": "BV1AHnB6NEhM",
                            "title": "新视频标题",
                            "duration_text": "01:22",
                        },
                    },
                },
                "module_stat": {
                    "like": {"count": 123},
                    "comment": {"count": 4},
                    "forward": {"count": 2},
                },
            },
        },
        {
            "id_str": "1280000000000000002",
            "type": "DYNAMIC_TYPE_DRAW",
            "basic": {},
            "modules": {
                "module_author": {"name": "测试UP", "mid": 123, "pub_ts": "1797000000"},
                "module_dynamic": {
                    "desc": {"text": ""},
                    "topic": {"name": "测试话题"},
                    "major": {
                        "type": "MAJOR_TYPE_OPUS",
                        "opus": {
                            "title": "",
                            "summary": {"text": "今天发点图\n第二行"},
                            "pics": [
                                {"url": "https://i0.hdslb.com/a.png", "width": 800, "height": 600},
                                {"url": "https://i0.hdslb.com/b.png", "width": 800, "height": 600},
                            ],
                        },
                    },
                },
                "module_stat": {
                    "like": {"count": 50},
                    "comment": {"count": 3},
                    "forward": {"count": 1},
                },
            },
        },
        {
            "id_str": "1280000000000000003",
            "type": "DYNAMIC_TYPE_FORWARD",
            "basic": {},
            "modules": {
                "module_author": {"name": "测试UP", "mid": 123, "pub_ts": "1796900000"},
                "module_dynamic": {"desc": {"text": "转发一下这个视频"}, "major": {}},
                "module_stat": {
                    "like": {"count": 7},
                    "comment": {"count": 1},
                    "forward": {"count": 0},
                },
            },
            "orig": {
                "id_str": "1280000000000000004",
                "type": "DYNAMIC_TYPE_AV",
                "modules": {
                    "module_author": {"name": "原作者", "mid": 999, "pub_ts": "1796800000"},
                    "module_dynamic": {
                        "desc": {"text": ""},
                        "major": {
                            "type": "MAJOR_TYPE_ARCHIVE",
                            "archive": {
                                "bvid": "BV1oMCozLEPz",
                                "title": "原视频",
                                "duration_text": "03:00",
                            },
                        },
                    },
                },
            },
        },
        {
            "id_str": "1280000000000000004",
            "type": "DYNAMIC_TYPE_WORD",
            "basic": {},
            "modules": {
                "module_author": {"name": "测试UP", "mid": 123, "pub_ts": "1796800000"},
                "module_dynamic": {"desc": {"text": "纯文字动态"}, "major": {}},
            },
        },
        {
            "id_str": "1280000000000000005",
            "type": "DYNAMIC_TYPE_DRAW",
            "basic": {},
            "modules": {
                "module_author": {"name": "测试UP", "mid": 123, "pub_ts": "1796700000"},
                "module_dynamic": {
                    "major": {
                        "type": "MAJOR_TYPE_DRAW",
                        "draw": {
                            "items": [
                                {
                                    "src": "https://i0.hdslb.com/old1.jpg",
                                    "width": "1000",
                                    "height": "800",
                                }
                            ]
                        },
                    }
                },
            },
        },
        {
            "id_str": "1280000000000000006",
            "type": "DYNAMIC_TYPE_AV",
            "basic": {},
            "modules": {
                "module_author": {"name": "测试UP", "mid": 123, "pub_ts": "1796600000"},
                "module_dynamic": {"desc": {}, "major": {"archive": {}}},
            },
        },
    ]


def test_dynamic_parser() -> None:
    import eyes_dynamic as ed

    raws = _dynamic_fixtures()
    items = [ed.parse_dynamic_item(raw) for raw in raws]
    # 视频动态
    assert items[0].kind == "video" and items[0].video.bvid == "BV1AHnB6NEhM"
    assert items[0].pub_ts == 1797045901 and items[0].like == 123
    assert items[0].video.title == "新视频标题" and items[0].video.duration == "01:22"
    assert items[0].jump_url == "https://www.bilibili.com/video/BV1AHnB6NEhM"
    # 新版图文：正文在 opus.summary，图片在 opus.pics
    assert items[1].kind == "image" and items[1].text == "今天发点图\n第二行"
    assert [img.url for img in items[1].images] == [
        "https://i0.hdslb.com/a.png",
        "https://i0.hdslb.com/b.png",
    ]
    assert items[1].topic == "测试话题"
    # 转发：原动态解析一层
    assert items[2].kind == "forward" and items[2].text == "转发一下这个视频"
    assert items[2].forward.author == "原作者"
    assert items[2].forward.video.bvid == "BV1oMCozLEPz"
    # 旧版 draw
    assert items[4].kind == "image" and items[4].images[0].url == "https://i0.hdslb.com/old1.jpg"
    # 纯文字 / 空动态
    assert items[3].kind == "text" and items[3].text == "纯文字动态"
    assert items[5] is None

    page = ed.parse_dynamic_page(
        {"items": raws, "offset": "off-1", "has_more": True, "total": 6}, uid=123
    )
    assert len(page.items) == 5 and page.offset == "off-1" and page.has_more and page.total == 6
    # 转发内层 id 与外层重复时按动态自身 id 去重，不应误删（外层 id 不同）
    roundtrip = ed.page_from_payload(ed.page_to_payload(page))
    assert roundtrip and len(roundtrip.items) == 5
    assert roundtrip.items[2].forward.video.bvid == "BV1oMCozLEPz"
    assert roundtrip.items[1].text == "今天发点图\n第二行"

    page.items[1].captions = ["图一描述", "图二描述"]
    digest = ed.format_digest(
        page,
        name="测试UP",
        count=5,
        include_stats=True,
        include_forward=True,
        max_chars=5000,
    )
    assert "UP：测试UP · UID 123 · 最近 5 条动态" in digest, digest
    assert "视频：BV1AHnB6NEhM 《新视频标题》 时长 01:22" in digest
    assert "文本：今天发点图 / 第二行" in digest
    assert "图片（2 张，已转述）：图1：图一描述；图2：图二描述" in digest
    assert "原动态（原作者 原作者）：视频：BV1oMCozLEPz 《原视频》 时长 03:00" in digest
    assert "互动：点赞 123 / 评论 4 / 转发 2" in digest
    assert "话题：#测试话题#" in digest

    short = ed.format_digest(page, name="测试UP", count=5, max_chars=80)
    assert "已截断" in short and len(short) < 120

    # 链接提取
    links = (
        "看 https://t.bilibili.com/1280791464231567364 和 "
        "https://www.bilibili.com/opus/1269737863374700553 以及 "
        "https://bilibili.com/dynamic/1280000000000000001"
    )
    assert ed.extract_dynamic_ids(links) == [
        "1280791464231567364",
        "1269737863374700553",
        "1280000000000000001",
    ]
    assert ed.extract_dynamic_id("没有链接") == ""
    print("✅ 动态解析：视频/图文(opics)/转发/旧 draw/纯文字/去重/序列化/摘要/链接")


def test_dynamic_client() -> None:
    import eyes_client as bc

    client = bc.BiliClient(interval=0)
    client.http.ensure_buvid = lambda: None
    client.http._wbi_keys = ("a" * 32, "b" * 32)
    client.http._wbi_time = 1e18  # 避免测试触发 nav 请求

    calls = []

    def fake_get_json(url, timeout=20, headers=None, retries=2):
        calls.append({"url": url, "headers": headers or {}})
        if "feed/space" in url:
            return {
                "code": 0,
                "data": {
                    "items": _dynamic_fixtures()[:2],
                    "offset": "off1",
                    "has_more": True,
                    "total": 12,
                },
            }
        if "v1/detail" in url:
            return {"code": 0, "data": {"item": _dynamic_fixtures()[0]}}
        return {"code": 0, "data": {}}

    client.http.get_json = fake_get_json
    data = client.get_space_dynamics(546195)
    assert data["has_more"] is True and len(data["items"]) == 2
    url = calls[0]["url"]
    assert "feed/space" in url and "host_mid=546195" in url and "w_rid=" in url
    assert "dm_img_list=" in url and "features=" in url
    assert calls[0]["headers"]["Referer"] == "https://space.bilibili.com/546195/dynamic"

    item = client.get_dynamic_detail("https://t.bilibili.com/1280791464231567364")
    assert item["id_str"] == "1280000000000000001"
    assert "v1/detail" in calls[1]["url"] and "id=1280791464231567364" in calls[1]["url"]
    assert calls[1]["headers"]["Referer"] == "https://t.bilibili.com/1280791464231567364"

    # 错误码映射：未登录 / 风控（-352、-799）/ 不存在
    for code, reason in (
        (-101, "need_login"),
        (-352, "rate_limited"),
        (-799, "rate_limited"),
        (-404, "not_found"),
    ):
        client.http.get_json = lambda url, code=code, **kw: {"code": code, "message": "x"}
        try:
            client.get_space_dynamics(1)
            raise AssertionError(f"code {code} 应抛 BiliError")
        except bc.BiliError as exc:
            assert exc.reason == reason, (code, exc.reason)

    # 图片下载：优先 480w 轻量版
    img_calls = []

    def fake_request(url, timeout=20, headers=None):
        img_calls.append(url)
        return b"\x89PNG\r\n\x1a\n" + b"x" * 16

    client.http.request = fake_request
    raw = client.fetch_image("https://i0.hdslb.com/bfs/note/a.png")
    assert raw.startswith(b"\x89PNG")
    assert img_calls == ["https://i0.hdslb.com/bfs/note/a.png@480w_300h_1c.webp"]
    print("✅ 动态接口：feed/space 签名与 Referer、detail、错误码、图片下载")


def test_dynamic_cache() -> None:
    import time as _time

    import eyes_dynamic as ed
    from eyes_cache import DynamicCache

    with tempfile.TemporaryDirectory() as tmp:
        cache = DynamicCache(Path(tmp) / "dynamics", ttl_minutes=15, max_entries=2)
        page = ed.parse_dynamic_page({"items": _dynamic_fixtures()[:2]}, uid=123)
        cache.set(123, 1, ed.page_to_payload(page))
        payload = cache.get(123, 1)
        assert payload and len(payload["items"]) == 2
        restored = ed.page_from_payload(payload)
        assert restored and restored.items[0].dynamic_id == "1280000000000000001"
        assert cache.images_dir.is_dir()

        # TTL 过期
        stale = dict(payload)
        stale["created"] = _time.time() - 16 * 60
        (cache.directory / "123_p1.json").write_text(
            json.dumps(stale, ensure_ascii=False), encoding="utf-8"
        )
        assert cache.get(123, 1) is None

        # 条目上限淘汰
        small = DynamicCache(Path(tmp) / "d2", ttl_minutes=15, max_entries=1)
        small.set(1, 1, {"uid": 1, "items": []})
        _time.sleep(0.03)
        small.set(2, 1, {"uid": 2, "items": []})
        assert small.get(2, 1) is not None and small.get(1, 1) is None
    print("✅ 动态缓存：读写/TTL/条目淘汰/图片目录")


class _DynamicEvent:
    def __init__(self, text="看动态 测试UP"):
        self.message_str = text
        self.unified_msg_origin = "test:GroupMessage:dyn"
        self.message_obj = SimpleNamespace(message_id="dyn-msg")
        self.sent = []
        self.stopped = False
        self.call_llm = None

    def get_group_id(self):
        return ""

    def get_sender_id(self):
        return "u-dyn"

    def should_call_llm(self, value):
        self.call_llm = value

    def plain_result(self, text):
        self.sent.append(text)
        return text

    async def send(self, chain):
        texts = []
        for comp in getattr(chain, "chain", None) or []:
            text = getattr(comp, "text", None)
            if isinstance(text, str):
                texts.append(text)
        self.sent.append("".join(texts))

    def stop_event(self):
        self.stopped = True


def _make_dynamic_plugin(tmp: str, vision=None, max_images: int = 4):
    import main as plugin_main
    from eyes_cache import DynamicCache

    plugin = object.__new__(plugin_main.BilibiliEyesPlugin)
    plugin._config = {**plugin_main.DEFAULT_OPTIONS, "dynamic_max_images": max_images, "dynamic_ocr_enabled": False}
    plugin._quota = {}
    plugin._pending = {}
    plugin._active = {}
    plugin._session_materials = {}
    plugin._dynamic_cooldown = {}
    plugin._semaphore = asyncio.Semaphore(1)
    plugin._sessdata_warned = set()
    plugin._credentials = SimpleNamespace(get_sessdata=lambda: "")
    plugin._dynamics = DynamicCache(Path(tmp) / "dynamics", 15, 200)
    plugin._data_dir = lambda: Path(tmp)
    plugin.context = SimpleNamespace()
    plugin._vision = vision or (lambda event: (None, False))

    class FakeClient:
        def get_space_dynamics(self, uid, offset="", page=1):
            return {
                "items": _dynamic_fixtures(),
                "offset": "off1",
                "has_more": False,
                "total": 5,
            }

        def get_dynamic_detail(self, dynamic_id):
            return _dynamic_fixtures()[0]

        def fetch_image(self, url, max_bytes=3 * 1024 * 1024, suffix="@480w_300h_1c.webp"):
            return b"\x89PNG\r\n\x1a\n" + b"x" * 32

        def get_dynamic_comments(self, comment_type, comment_id, **kwargs):
            return [
                bc.CommentItem(
                    uname="热评网友",
                    content="太强了这条动态",
                    like=42,
                    pinned=True,
                    role="audience",
                )
            ]

    plugin._client = lambda: FakeClient()

    async def _run(func, *args, **kwargs):
        return func(*args, **kwargs)

    plugin._run = _run

    async def resolve(event, query):
        return bc.UpInfo(
            uid=123,
            name="测试UP",
            sign="",
            level=6,
            fans=100,
            archives=[],
        )

    plugin._resolve_up = resolve
    return plugin


def test_dynamic_tool_and_command() -> None:
    import main as plugin_main

    with tempfile.TemporaryDirectory() as tmp:
        plugin = _make_dynamic_plugin(tmp)
        event = _DynamicEvent("看动态 测试UP")
        result = asyncio.run(plugin.tool_dynamic(event, "测试UP"))
        text = result.content[0].text
        assert "<dynamic_digest>" in text and "测试UP" in text
        assert "视频：BV1AHnB6NEhM 《新视频标题》" in text
        assert "原动态（原作者 原作者）" in text
        assert "<data_note>" in text and "bilibili_watch" in text
        assert plugin._session_materials[event.unified_msg_origin]["kind"] == "dynamic"
        assert plugin._quota, "调用工具应消耗每日额度"
        assert not plugin._active, "工具结束后应释放 _active"
        assert "bilibili_dynamic" in plugin_main.TOOL_NAMES

        # 工具参数：count 截断（count=99 → max_count=10；但只有 5 条）
        res2 = asyncio.run(plugin.tool_dynamic(_DynamicEvent(), "测试UP", count="99"))
        assert "<dynamic_digest>" in res2.content[0].text

        # 指令：/看动态 直接同步回复
        cmd_plugin = _make_dynamic_plugin(tmp)
        cmd_event = _DynamicEvent("看动态 测试UP")
        asyncio.run(cmd_plugin.cmd_dynamic(cmd_event))
        sent = "\n".join(cmd_event.sent)
        assert cmd_event.stopped is True
        assert "「测试UP」的动态" in sent and "BV1AHnB6NEhM" in sent, sent
        assert cmd_plugin._quota

        # 指令：动态链接走详情
        link_event = _DynamicEvent("看动态 https://t.bilibili.com/1280791464231567364")
        asyncio.run(cmd_plugin.cmd_dynamic(link_event))
        sent = "\n".join(link_event.sent)
        assert "新视频标题" in sent and "「测试UP」的动态" in sent, sent

        # 指令：用法 / 候选名单 / 关闭开关
        usage_event = _DynamicEvent("看动态")
        asyncio.run(cmd_plugin.cmd_dynamic(usage_event))
        assert any("用法" in item for item in usage_event.sent), usage_event.sent

        async def resolve_many(event, query):
            return "找到了多个可能的 UP 主：\n- A（UID 1）"

        cmd_plugin._resolve_up = resolve_many
        many_event = _DynamicEvent("看动态 A")
        asyncio.run(cmd_plugin.cmd_dynamic(many_event))
        assert any("找到多个可能的 UP 主" in item for item in many_event.sent)

        off_plugin = _make_dynamic_plugin(tmp)
        off_plugin._config = {**off_plugin._config, "dynamic_enabled": False}
        off_event = _DynamicEvent("看动态 测试UP")
        asyncio.run(off_plugin.cmd_dynamic(off_event))
        assert any("未启用" in item for item in off_event.sent)
        disabled = asyncio.run(off_plugin.tool_dynamic(_DynamicEvent(), "测试UP"))
        assert "未启用" in disabled.content[0].text
    print("✅ 读动态：工具结果/候选/配额/指令同步回复/动态链接/开关")


def test_dynamic_image_caption() -> None:
    import types as _types

    import eyes_dynamic as ed

    # 1) describe_images：并发逐张转述
    calls = []

    class FakeContext:
        async def llm_generate(self, **kwargs):
            calls.append(kwargs)
            return _types.SimpleNamespace(completion_text="一张游戏截图，画面中有角色。")

    captions = asyncio.run(
        ed.describe_images(FakeContext(), "vision-x", ["/tmp/a.png", "/tmp/b.png"])
    )
    assert captions == ["一张游戏截图，画面中有角色。"] * 2
    assert len(calls) == 2 and calls[0]["chat_provider_id"] == "vision-x"
    assert calls[0]["image_urls"] == ["/tmp/a.png"]

    # 2) 图片预算 + 结果写回缓存
    with tempfile.TemporaryDirectory() as tmp:
        plugin = _make_dynamic_plugin(tmp, vision=lambda event: ("vision-x", True), max_images=2)
        page = ed.parse_dynamic_page({"items": _dynamic_fixtures()[:2]}, uid=123)
        seen = []

        async def fake_describe(context, provider_id, paths, timeout=45):
            seen.extend(paths)
            return ["图一描述", "图二描述"][: len(paths)]

        original = ed.describe_images
        ed.describe_images = fake_describe
        try:
            asyncio.run(plugin._caption_dynamic_images(_DynamicEvent(), page, 1))
        finally:
            ed.describe_images = original
        assert len(seen) == 2, seen
        target = next(item for item in page.items if item.kind == "image")
        assert target.captions == ["图一描述", "图二描述"], target.captions
        cached = plugin._dynamic_cache().get(123, 1)
        assert cached and cached["items"][1]["captions"] == ["图一描述", "图二描述"]
        # 再次调用不应重复转述
        asyncio.run(plugin._caption_dynamic_images(_DynamicEvent(), page, 1))
    print("✅ 读动态：图片转述并发调用 / 预算 / 写回缓存")


def test_dynamic_trigger_and_followup() -> None:
    import main as plugin_main

    plugin = _make_background_plugin()
    event = _BackgroundEvent(
        "看看 https://space.bilibili.com/546195 和 https://t.bilibili.com/1280791464231567364"
    )
    hint = plugin._trigger_hint_section(event)
    assert "<bilibili_dynamic_hint>" in hint
    assert "bilibili_dynamic" in hint and "bilibili_up" in hint
    assert "space.bilibili.com/546195" in hint
    assert "1280791464231567364" in hint
    assert "<bilibili_link_hint>" not in hint

    # 关闭读动态后不再提示空间/动态链接
    plugin._config = {**plugin_main.DEFAULT_OPTIONS, "dynamic_enabled": False}
    assert plugin._trigger_hint_section(event) == ""

    # 引用消息里的动态链接也能提示
    from astrbot.api.message_components import Plain, Reply

    quoted = _BackgroundEvent("这个动态说了啥")
    quoted.message_obj = SimpleNamespace(
        message_id="dyn-quoted",
        message=[
            Reply(
                id=7,
                chain=[Plain(text="https://t.bilibili.com/1280791464231567364")],
                message_str="https://t.bilibili.com/1280791464231567364",
                sender_nickname="群友",
            )
        ],
    )
    plugin._config = {**plugin_main.DEFAULT_OPTIONS}
    quoted_hint = plugin._trigger_hint_section(quoted)
    assert "1280791464231567364" in quoted_hint and "来自引用消息" in quoted_hint

    # 追问：动态摘要注入
    plugin._session_materials = {
        "test:GroupMessage:background": {
            "kind": "dynamic",
            "digest": "UP：测试UP · 视频：BV1AHnB6NEhM",
            "created": time.time(),
        }
    }
    follow = plugin._followup_section(_BackgroundEvent("刚才那个动态讲了啥"))
    assert "<dynamic_observation>" in follow and "BV1AHnB6NEhM" in follow
    print("✅ 读动态：空间/动态链接触发提示 + 追问注入")


def test_dynamic_phase2_features() -> None:
    """动态评论 / 动态图片 OCR / 类型筛选 + 通用日志兼容层。"""

    import io as _io
    import types as _types

    from PIL import Image as _Image

    import eyes_dynamic as ed
    import eyes_log as elog
    import eyes_ocr as eo

    # 0) eyes_log 可用（无需硬耦合 AstrBot logger）
    assert hasattr(elog.logger, "info") and hasattr(elog.logger, "warning")

    # 1) 类型筛选规范化与过滤
    assert ed.normalize_kind_filter("图文") == "image"
    assert ed.normalize_kind_filter("VIDEO") == "video"
    assert ed.normalize_kind_filter("转发") == "forward"
    assert ed.normalize_kind_filter("专栏") == "article"
    assert ed.normalize_kind_filter("unknown") == "all"

    fixtures = _dynamic_fixtures()
    # 给第一条加评论元信息，便于测试评论抓取
    fixtures[0]["basic"]["comment_type"] = 1
    fixtures[0]["basic"]["comment_id_str"] = "117808453130288"
    fixtures[0]["modules"]["module_stat"]["comment"] = {"count": 4}
    page = ed.parse_dynamic_page({"items": fixtures, "has_more": False}, uid=123)
    assert page.items[0].comment_type == 1 and page.items[0].comment_id == "117808453130288"
    only_img = ed.filter_items_by_kind(page.items, "图文")
    assert len(only_img) == 2 and all(item.kind == "image" for item in only_img)
    only_vid = ed.filter_items_by_kind(page.items, "video")
    assert len(only_vid) == 1 and only_vid[0].video.bvid == "BV1AHnB6NEhM"

    # 2) digest 展示筛选标签、OCR 文字与置顶/热评
    only_img[0].ocr_texts = ["公告：明天停服维护"]
    only_vid[0].top_comments = [
        {"uname": "课代表", "content": "省流：好看", "like": 88, "pinned": True, "role": "audience"}
    ]
    digest_img = ed.format_digest(page, name="测试UP", count=5, kind_filter="图文", max_chars=5000)
    assert "筛选：图文动态" in digest_img and "图片文字（OCR）：图1：公告：明天停服维护" in digest_img
    assert "BV1AHnB6NEhM" not in digest_img
    digest_vid = ed.format_digest(page, name="测试UP", count=5, kind_filter="video", max_chars=5000)
    assert "热评：[置顶]课代表: 省流：好看（88赞）" in digest_vid
    digest_empty = ed.format_digest(page, name="测试UP", count=5, kind_filter="live", max_chars=5000)
    assert "没有「直播动态」" in digest_empty

    # 3) 缓存序列化保留 comment_type / comment_id / ocr_texts / top_comments
    restored = ed.page_from_payload(ed.page_to_payload(page))
    assert restored is not None
    assert restored.items[0].comment_type == 1
    assert restored.items[0].top_comments[0]["uname"] == "课代表"
    assert restored.items[1].ocr_texts == ["公告：明天停服维护"]

    # 4) client.get_dynamic_comments 正确传递 type 与 oid 并过滤广告
    client = bc.BiliClient(interval=0)
    seen_urls = []

    def fake_get_json(url, timeout=20, headers=None, retries=2):
        seen_urls.append(url)
        return {
            "code": 0,
            "data": {
                "top_replies": [
                    {
                        "member": {"uname": "UP本人", "mid": 123},
                        "content": {"message": "欢迎大家来看！"},
                        "like": 100,
                        "replies": [],
                    }
                ],
                "replies": [
                    {
                        "member": {"uname": "普通观众", "mid": 456},
                        "content": {"message": "这条分析讲得很透彻"},
                        "like": 25,
                        "replies": [{"content": {"message": "赞同"}}],
                    },
                    {
                        "member": {"uname": "推广号", "mid": 789},
                        "content": {"message": "加我私信免费领教程"},
                        "like": 999,
                        "replies": [],
                    },
                ],
            },
        }

    client.http.get_json = fake_get_json
    comments = client.get_dynamic_comments(11, "418863626", limit=3, up_uid=123, filter_ads=True)
    assert "type=11&oid=418863626" in seen_urls[0]
    assert len(comments) == 2  # 广告被过滤
    assert comments[0].pinned is True and comments[0].role == "up"
    assert comments[1].content == "这条分析讲得很透彻" and comments[1].replies == ["赞同"]

    # 5) fetch_image 支持自定义 suffix（OCR @1080w.webp）
    img_urls = []
    client.http.request = lambda url, timeout=20, headers=None: (img_urls.append(url), b"\x89PNG\r\n\x1a\n" + b"0" * 16)[1]
    client.fetch_image("https://i0.hdslb.com/bfs/note/x.png", suffix="@1080w.webp")
    assert img_urls == ["https://i0.hdslb.com/bfs/note/x.png@1080w.webp"]

    # 6) eyes_ocr.extract_image_text 与 ed.ocr_images（假引擎）
    class FakeOcrEngine:
        def recognize(self, image):
            return [("第一行公告", 0.95, 10.0), ("低置信噪声", 0.2, 20.0), ("第二行时间", 0.9, 30.0)]

    buf = _io.BytesIO()
    _Image.new("RGB", (2400, 1200), (255, 255, 255)).save(buf, format="PNG")
    text, conf = eo.extract_image_text(
        buf.getvalue(), min_confidence=0.6, max_side=1600, engine=FakeOcrEngine()
    )
    assert text == "第一行公告 / 第二行时间" and conf > 0.9

    orig_make = eo._make_engine
    eo._make_engine = lambda name, use_gpu="auto": FakeOcrEngine()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            img_file = Path(tmp) / "p.png"
            img_file.write_bytes(buf.getvalue())
            assert ed.ocr_images([str(img_file)]) == ["第一行公告 / 第二行时间"]
    finally:
        eo._make_engine = orig_make

    # 7) 工具与指令端到端：kind 筛选 + 评论 + OCR 写回缓存
    with tempfile.TemporaryDirectory() as tmp:
        plugin = _make_dynamic_plugin(tmp)
        plugin._config = {
            **plugin._config,
            "dynamic_ocr_enabled": True,
            "dynamic_include_comments": True,
            "dynamic_image_caption_enabled": False,
        }
        orig_ocr = ed.ocr_images
        ed.ocr_images = lambda paths, **kw: ["截图文字内容" for _ in paths]
        try:
            res = asyncio.run(
                plugin.tool_dynamic(_DynamicEvent(), "测试UP", kind="图文", comments="on")
            )
            txt = res.content[0].text
            assert "筛选：图文动态" in txt and "截图文字内容" in txt
            assert "BV1AHnB6NEhM" not in txt

            # 指令支持尾部类型词
            cmd_ev = _DynamicEvent("看动态 测试UP 视频")
            asyncio.run(plugin.cmd_dynamic(cmd_ev))
            sent = "\n".join(cmd_ev.sent)
            assert "筛选：视频动态" in sent and "BV1AHnB6NEhM" in sent
            assert "今天发点图" not in sent

            # 验证缓存已保存 OCR 文本
            cached = plugin._dynamic_cache().get(123, 1)
            assert cached and any(item.get("ocr_texts") for item in cached["items"])

            # 评论端到端：给缓存中第一条补上 comment_type/id 后再拉
            cached["items"][0]["comment_type"] = 1
            cached["items"][0]["comment_id"] = "117808453130288"
            cached["items"][0]["comment"] = 4
            plugin._dynamic_cache().set(123, 1, cached)
            res_c = asyncio.run(
                plugin.tool_dynamic(_DynamicEvent(), "测试UP", kind="video", comments="on")
            )
            assert "热评：[置顶]热评网友: 太强了这条动态（42赞）" in res_c.content[0].text
        finally:
            ed.ocr_images = orig_ocr

    print("✅ 读动态 Phase 2：动态评论 / 动态图片 OCR / 类型筛选 / 日志兼容层")


def test_schema() -> None:
    grouped = json.loads(
        (PLUGIN_DIR / "_conf_schema.json").read_text(encoding="utf-8")
    )
    assert "basic" in grouped and "vision" in grouped and "extreme" in grouped
    assert "video_files" in grouped
    assert all(
        isinstance(item, dict) and item.get("type") == "object"
        for item in grouped.values()
    )
    schema = {}
    for group in grouped.values():
        schema.update(group.get("items") or {})
    required = {
        "enabled",
        "nl_trigger_enabled",
        "injection_guard",
        "quota_exempt_admins",
        "quota_exempt_users",
        "sessdata",
        "vision_provider_id",
        "frame_count",
        "frames_per_sheet",
        "digest_max_chars",
        "digest_other_max_chars",
        "background_timeout_seconds",
        "background_max_concurrency",
        "background_busy_policy",
        "background_queue_limit",
        "cache_ttl_hours",
        "audio_transcription_enabled",
        "audio_transcription_mode",
        "audio_transcription_provider_id",
        "audio_transcription_max_seconds",
        "audio_transcription_chunk_seconds",
        "audio_transcription_max_mb",
        "audio_transcription_timeout",
        "enhanced_mode",
        "enhanced_frame_count",
        "enhanced_digest_max_chars",
        "enhanced_other_max_chars",
        "enhanced_subagent_timeout",
        "enhanced_fallback_to_normal",
        "enhanced_frames_per_sheet",
        "extreme_max_frames",
        "extreme_max_sheets",
        "extreme_pixel_budget",
        "extreme_max_analysis_seconds",
        "extreme_readability",
        "extreme_note_core_max",
        "extreme_note_other_max",
        "transcript_ttl_hours",
        "transcript_max_entries",
        "local_video_enabled",
        "local_video_max_mb",
        "local_video_keep_hours",
        "dynamic_enabled",
        "dynamic_default_count",
        "dynamic_max_count",
        "dynamic_max_images",
        "dynamic_image_caption_enabled",
        "dynamic_cache_ttl_minutes",
        "dynamic_cache_max_entries",
        "dynamic_include_stats",
        "dynamic_include_forward",
        "dynamic_max_chars",
        "dynamic_include_comments",
        "dynamic_comment_limit",
        "dynamic_comment_max_items",
        "dynamic_ocr_enabled",
        "dynamic_ocr_max_images",
    }
    assert required <= set(schema), required - set(schema)
    assert schema["frame_count"]["default"] == 12
    assert schema["nl_trigger_enabled"]["default"] is True
    assert "自主" in schema["nl_trigger_enabled"]["hint"]
    assert schema["local_video_enabled"]["default"] is True
    assert schema["local_video_max_mb"]["default"] == 300
    assert schema["local_video_keep_hours"]["default"] == 24
    assert "waiting" not in grouped
    assert "background" in grouped
    assert "dynamic" in grouped
    assert schema["dynamic_enabled"]["default"] is True
    assert schema["dynamic_default_count"]["default"] == 5
    assert schema["dynamic_max_count"]["default"] == 10
    assert schema["dynamic_max_images"]["default"] == 4
    assert schema["dynamic_image_caption_enabled"]["default"] is True
    assert schema["dynamic_cache_ttl_minutes"]["default"] == 15
    assert schema["dynamic_cache_max_entries"]["default"] == 200
    assert schema["dynamic_include_stats"]["default"] is True
    assert schema["dynamic_include_forward"]["default"] is True
    assert schema["dynamic_max_chars"]["default"] == 2000
    assert schema["dynamic_include_comments"]["default"] is True
    assert schema["dynamic_comment_limit"]["default"] == 3
    assert schema["dynamic_comment_max_items"]["default"] == 3
    assert schema["dynamic_ocr_enabled"]["default"] is True
    assert schema["dynamic_ocr_max_images"]["default"] == 4
    assert schema["background_enabled"]["default"] is True
    assert schema["background_max_concurrency"]["default"] == 2
    assert schema["background_busy_policy"]["default"] == "queue"
    assert schema["background_queue_limit"]["default"] == 8
    assert schema["background_timeout_seconds"]["default"] == 3600
    assert "prepare_timeout_video" not in schema
    assert schema["subagent_timeout"]["default"] == 300
    assert schema["enhanced_subagent_timeout"]["default"] == 600
    assert schema["extreme_subagent_timeout"]["default"] == 600
    assert schema["audio_transcription_mode"]["default"] == "no_subtitle"
    assert schema["audio_transcription_chunk_seconds"]["default"] == 300
    assert schema["enhanced_mode"]["default"] is False
    assert schema["enhanced_frame_count"]["default"] == 24
    assert schema["digest_max_chars"]["default"] == 2000
    assert schema["digest_other_max_chars"]["default"] == 1000
    assert schema["enhanced_digest_max_chars"]["default"] == 4500
    assert schema["enhanced_other_max_chars"]["default"] == 1500
    assert schema["frames_per_sheet"]["default"] == 6
    assert schema["enhanced_frames_per_sheet"]["default"] == 6
    assert schema["video_mode"]["default"] == "auto"
    assert schema["extreme_max_frames"]["default"] == 48
    assert schema["extreme_max_sheets"]["default"] == 8
    assert schema["extreme_pixel_budget"]["default"] == 1200000
    assert schema["extreme_max_analysis_seconds"]["default"] == 3600
    assert schema["extreme_readability"]["default"] == "scene"
    meta = (PLUGIN_DIR / "metadata.yaml").read_text(encoding="utf-8")
    assert "name: astrbot_plugin_bilibili_eyes" in meta
    assert "display_name: B站之眼" in meta
    assert "version: 1.3.2" in meta
    # WebUI 标签名由 metadata 的 views 声明决定（AstrBot 4.30+），必须是中文标题
    assert "views:" in meta and "title: B站之眼控制台" in meta
    print("✅ 配置 schema / metadata")


def test_archive_fallback() -> None:
    payload = {
        "total": 26,
        "videos": [{"title": "视频A"}, {"title": "视频B"}],
    }

    class Resp:
        def __init__(self, data: dict):
            self._data = data

        def read(self) -> bytes:
            return json.dumps(self._data).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    original = bc.urllib.request.urlopen
    bc.urllib.request.urlopen = lambda *args, **kwargs: Resp(payload)
    try:
        titles, total = bc.BiliClient(interval=0)._fallback_archives(1)
        assert titles == ["视频A", "视频B"] and total == 26
        disabled = bc.BiliClient(interval=0, archive_fallback_enabled=False)
        assert disabled._fallback_archives(1) == ([], 0)
    finally:
        bc.urllib.request.urlopen = original
    print("✅ 近期投稿第三方兜底解析")


def main() -> int:
    test_parse_refs()
    test_card_resolver()
    test_frame_selection()
    test_digest_helpers()
    test_note_cache()
    test_material_store()
    test_archive_fallback()
    test_ask_prompt()
    test_http_mock_parsing()
    test_cleaning_and_dedupe()
    test_backoff_retry()
    test_frame_tool()
    test_audio_transcriber()
    test_audio_pipeline()
    test_enhanced_core()
    test_enhanced_pipeline()
    test_extreme_pipeline()
    test_extreme_planner()
    test_compression_and_candidate_times()
    test_video_mode()
    test_bilingual_subtitle_tracks()
    test_embedded_ocr_and_asr_quality()
    test_transcript_direct_read()
    test_config_grouping()
    test_web_api_registration_and_cache_listing()
    test_video_map_transcript_fallback()
    test_digest_deadline_reserve()
    test_lowres_frame_timestamps()
    test_expired_cache_selector()
    test_extra_content_injection()
    test_bilibili_up_tool()
    test_dynamic_parser()
    test_dynamic_client()
    test_dynamic_cache()
    test_dynamic_tool_and_command()
    test_dynamic_image_caption()
    test_dynamic_trigger_and_followup()
    test_dynamic_phase2_features()
    test_trigger_hint_and_quoted_links()
    test_local_video_hint_and_prompt()
    test_local_video_ffmpeg_pipeline()
    test_background_command_dispatch()
    test_background_manager_queue_and_wake()
    test_background_prompts_and_wakeup_guard()
    test_digest_background_budget()
    test_task_store_lifecycle()
    test_background_cancel_and_records()
    test_leak_filter()
    test_wake_outcome_tracking()
    test_foreign_wake_not_marked()
    test_wake_debounce_marker_and_retry()
    test_auth_and_settings_spec()
    test_schema()
    print("\n全部离线测试通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
