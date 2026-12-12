"""本地测试：只依赖标准库，不需要飞书授权。

运行：python -m unittest discover -s tests -v
"""

import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent / "skills" / "feishu-video-pick" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from lib import config, lark, media  # noqa: E402
import main  # noqa: E402


def box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload) + 8) + kind + payload


class ParseTableUrlTests(unittest.TestCase):
    def test_plain_base_url(self):
        self.assertEqual(
            config.parse_table_url("https://x.feishu.cn/base/bascnABC123?table=tblXYZ789"),
            ("bascnABC123", "tblXYZ789"),
        )

    def test_url_with_view_and_fragment(self):
        url = "https://x.feishu.cn/base/bascnABC?table=tblXYZ&view=vew123#gid=1"
        self.assertEqual(config.parse_table_url(url), ("bascnABC", "tblXYZ"))

    def test_surrounding_whitespace(self):
        self.assertEqual(
            config.parse_table_url("  https://x.feishu.cn/base/bascnABC?table=tblXYZ \n"),
            ("bascnABC", "tblXYZ"),
        )

    def test_wiki_link_is_rejected(self):
        with self.assertRaises(config.UrlError):
            config.parse_table_url("https://x.feishu.cn/wiki/ABCDEF?table=tblXYZ")

    def test_missing_table_is_rejected(self):
        with self.assertRaises(config.UrlError):
            config.parse_table_url("https://x.feishu.cn/base/bascnABC")

    def test_not_a_table_link(self):
        with self.assertRaises(config.UrlError):
            config.parse_table_url("https://x.feishu.cn/docx/ABCDEF")


class FakeCli:
    """替身 lark.run：把记录写成 ndjson 到 cwd，并返回清单。"""

    def __init__(self, pages, manifest):
        self.pages = list(pages)
        self.manifest = manifest
        self.calls = []
        self.workdirs = []

    def __call__(self, args, timeout=300, cwd=None):
        self.calls.append(args)
        self.workdirs.append(cwd)
        index = len(self.calls) - 1
        page = self.pages[min(index, len(self.pages) - 1)]
        name = args[args.index("--output") + 1]
        Path(cwd, name).write_text(
            "\n".join(json.dumps(item, ensure_ascii=False) for item in page) + "\n",
            encoding="utf-8",
        )
        return json.dumps(self.manifest(min(index, len(self.pages) - 1)))

    def offsets(self):
        return [call[call.index("--offset") + 1] for call in self.calls]


def rec(record_id, annotator=""):
    return {"record_id": record_id, "fields": {"标注者": annotator, "视频附件": []}}


class ListRecordsTests(unittest.TestCase):
    def run_list(self, fake, limit):
        with mock.patch.object(lark, "run", fake):
            return lark.list_records("base", "tbl", ["标注者"], limit=limit)

    def test_stops_when_manifest_says_no_more(self):
        fake = FakeCli(
            pages=[[rec("r1"), rec("r2")], [rec("r3"), rec("r4")]],
            manifest=lambda i: {"has_more": i == 0, "next_offset": 2 * (i + 1)},
        )
        rows = self.run_list(fake, limit=2)
        self.assertEqual([r["record_id"] for r in rows], ["r1", "r2", "r3", "r4"])
        self.assertEqual(fake.offsets(), ["0", "2"])

    def test_stops_on_unreadable_manifest_when_page_is_short(self):
        fake = FakeCli(pages=[[rec("r1"), rec("r2")]], manifest=lambda i: "not json at all")
        rows = self.run_list(fake, limit=5)
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(fake.calls), 1)

    def test_manifest_more_wins_over_short_page(self):
        # 服务端按自己的上限截断（本页没取满）但清单说还有下一页：以清单为准，不能漏记录
        fake = FakeCli(
            pages=[[rec("r1")], [rec("r2")]],
            manifest=lambda i: {"has_more": i == 0, "next_offset": 1},
        )
        rows = self.run_list(fake, limit=3)
        self.assertEqual([r["record_id"] for r in rows], ["r1", "r2"])
        self.assertEqual(fake.offsets(), ["0", "1"])

    def test_repeated_page_stops_instead_of_looping(self):
        # 清单不可读、且接口对任何 offset 都返回同一页：必须尽快停下，不能重复收集
        fake = FakeCli(pages=[[rec("r1")], [rec("r2")]], manifest=lambda i: "")
        rows = self.run_list(fake, limit=1)
        self.assertEqual([r["record_id"] for r in rows], ["r1", "r2"])
        self.assertEqual(fake.offsets(), ["0", "1", "2"])

    def test_temp_files_are_removed(self):
        fake = FakeCli(pages=[[rec("r1")]], manifest=lambda i: {"has_more": False})
        self.run_list(fake, limit=5)
        self.assertFalse(Path(fake.workdirs[0]).exists())

    def test_max_records_stops_early(self):
        # 只要前 N 条（行区间用得到），取够就停，不翻多余页
        fake = FakeCli(
            pages=[[rec("r1"), rec("r2")], [rec("r3"), rec("r4")]],
            manifest=lambda i: {"has_more": True},
        )
        with mock.patch.object(lark, "run", fake):
            rows = lark.list_records("base", "tbl", ["标注者"], limit=2, max_records=3)
        self.assertEqual([r["record_id"] for r in rows], ["r1", "r2", "r3"])
        self.assertEqual(len(fake.calls), 2)


class RowRangeTests(unittest.TestCase):
    def test_accepts_plain_range(self):
        self.assertIsNone(main.row_range_problem(100, 5000))

    def test_accepts_open_ended(self):
        self.assertIsNone(main.row_range_problem(100, None))
        self.assertIsNone(main.row_range_problem(None, 5000))

    def test_rejects_reversed_range(self):
        self.assertIn("写反了", main.row_range_problem(5000, 100) or "")

    def test_rejects_non_positive(self):
        self.assertIsNotNone(main.row_range_problem(0, 10))
        self.assertIsNotNone(main.row_range_problem(10, 0))


class ArgumentGuardTests(unittest.TestCase):
    def test_positive_problem(self):
        self.assertIsNone(main.positive_problem("--count", 5))
        self.assertIsNone(main.positive_problem("--count", None))
        self.assertIsNotNone(main.positive_problem("--count", 0))
        self.assertIsNotNone(main.positive_problem("--watch", -1))

    def test_effective_max_uses_config_then_flag(self):
        cfg = {"max_seconds": 10}
        self.assertEqual(main.effective_max_seconds(cfg, None), 10)
        self.assertEqual(main.effective_max_seconds(cfg, 5), 5)
        self.assertIsNone(main.effective_max_seconds({"max_seconds": 0}, None))

    def test_media_host_prefers_config(self):
        self.assertEqual(main.media_host({"media_host": "https://open.larksuite.com/"}), "https://open.larksuite.com")
        self.assertEqual(main.media_host({"media_host": ""}), media.DEFAULT_HOST)


class InitValidationTests(unittest.TestCase):
    FIELDS = [
        {"field_name": "视频附件", "type": 17},
        {"field_name": "标注员", "type": 11},
        {"field_name": "标注时间", "type": 5},
        {"field_name": "标注状态", "type": 3},
    ]

    def run_init(self, fields, extra=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        argv = ["init", "--url", "https://x.feishu.cn/base/bascnT?table=tblT", "--name", "测试"]
        argv += extra or []
        args = main.build_parser().parse_args(argv)
        with mock.patch.object(config, "APP_DIR", Path(tmp.name)), mock.patch.object(
            lark, "list_fields", return_value=fields
        ):
            code = main.cmd_init(args)
        saved = Path(tmp.name) / "config.json"
        return code, (json.loads(saved.read_text(encoding="utf-8")) if saved.exists() else None)

    def test_missing_id_field_only_warns(self):
        # 表里没有「文本」列也要能保存，任务标识列只影响显示
        code, cfg = self.run_init(self.FIELDS)
        self.assertEqual(code, 0)
        self.assertEqual(cfg["claim_name"], "测试")

    def test_missing_video_field_blocks(self):
        code, cfg = self.run_init([item for item in self.FIELDS if item["field_name"] != "视频附件"])
        self.assertEqual(code, 1)
        # 阻塞时不写用户填的内容（模板里是空值）
        self.assertFalse((cfg or {}).get("claim_name"))


class ApplyClaimsTests(unittest.TestCase):
    CFG = {
        "base_token": "b",
        "table_id": "t",
        "field_annotator": "标注员",
        "field_time": "标注时间",
        "field_status": "标注状态",
        "claim_name": "我",
    }
    ROW = [{"record_id": "r1", "label": "L1", "duration": 1.0}]

    def run_apply(self, reads):
        seq = iter(reads)

        def fake_get(*_args, **_kwargs):
            return next(seq)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            config, "APP_DIR", Path(tmp)
        ), mock.patch.object(lark, "get_records", side_effect=fake_get), mock.patch.object(
            lark, "update_records", return_value=None
        ) as updater:
            result = main.apply_claims(self.CFG, self.ROW, "ou_me")
        return result, updater

    def test_conflict_is_classified(self):
        # 写前为空，写后回读变成别人 → 撞车
        result, _ = self.run_apply([{"r1": {}}, {"r1": {"标注员": [{"id": "ou_other", "name": "同事"}]}}])
        self.assertEqual(result["ok"], 0)
        self.assertEqual(result["failed"][0]["kind"], "conflict")
        self.assertEqual(result["failed"][0]["current"], "同事")

    def test_written_list_on_success(self):
        # 写入成功时要把成功的行单独列出，便于与“没写进去”对照
        result, _ = self.run_apply([{"r1": {}}, {"r1": {"标注员": [{"id": "ou_me"}]}}])
        self.assertEqual(result["ok"], 1)
        self.assertEqual([row["record_id"] for row in result["written"]], ["r1"])

    def test_occupied_before_write_is_skipped(self):
        # 写前就已被别人填了 → 跳过，且不发写入请求
        result, updater = self.run_apply([{"r1": {"标注员": [{"id": "ou_other"}]}}])
        self.assertEqual(result["skipped"][0]["kind"], "occupied")
        updater.assert_not_called()


class CandidateFilterTests(unittest.TestCase):
    """行区间的本地筛选必须与 apply_claims 的占用口径一致。"""

    CFG = {
        "base_token": "b",
        "table_id": "t",
        "field_video": "视频附件",
        "field_annotator": "标注员",
        "field_time": "标注时间",
        "field_status": "标注状态",
        "field_id": "文本",
    }

    ROWS = [
        # 人员字段只有 id、没有名字：cell_text 为空，但确实已被占用
        {
            "record_id": "r1",
            "fields": {
                "视频附件": [{"file_token": "f1", "name": "a.mp4", "size": 1024}],
                "标注员": [{"id": "ou_other"}],
            },
        },
        # 真正的空行
        {
            "record_id": "r2",
            "fields": {
                "视频附件": [{"file_token": "f2", "name": "b.mp4", "size": 1024}],
                "标注员": [],
                "文本": "任务2",
            },
        },
    ]

    def test_row_range_filters_id_only_annotator(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            config, "APP_DIR", Path(tmp)
        ), mock.patch.object(lark, "list_records", return_value=self.ROWS), mock.patch.object(
            main, "measure_items", lambda *a, **k: None
        ):
            candidates, _ = main.load_candidates(self.CFG, row_start=1, row_end=10)
        self.assertEqual([c["record_id"] for c in candidates], ["r2"])



class GetRecordsTests(unittest.TestCase):
    def test_reads_back_by_id(self):
        fake = FakeCli(pages=[[rec("r1"), rec("r2")]], manifest=lambda i: "{}")
        with mock.patch.object(lark, "run", fake):
            got = lark.get_records("base", "tbl", ["r1", "r2"], ["标注者"])
        self.assertEqual(sorted(got), ["r1", "r2"])
        args = fake.calls[0]
        self.assertEqual(args.count("--record-id"), 2)
        self.assertFalse(Path(fake.workdirs[0]).exists())

    def test_empty_input_makes_no_call(self):
        fake = FakeCli(pages=[[]], manifest=lambda i: "{}")
        with mock.patch.object(lark, "run", fake):
            self.assertEqual(lark.get_records("base", "tbl", [], ["标注者"]), {})
        self.assertEqual(fake.calls, [])


class MvhdParseTests(unittest.TestCase):
    """Range 方案的核心：只靠一段字节算出时长。"""

    def test_v0_from_raw_bytes(self):
        # 头部 8 字节盒头 + 4 字节版本/标志 + 8 字节时间字段 + timescale + duration
        blob = b"\x00\x00\x00\x6c" + b"mvhd" + bytes([0, 0, 0, 0]) + b"\x00" * 8
        blob += struct.pack(">I", 1000) + struct.pack(">I", 3440) + b"\x00" * 80
        self.assertEqual(media.parse_mvhd(blob), (1000, 3440))

    def test_v1_from_raw_bytes(self):
        blob = b"\x00\x00\x00\x78" + b"mvhd" + bytes([1, 0, 0, 0]) + b"\x00" * 16
        blob += struct.pack(">I", 90000) + struct.pack(">Q", 2250000) + b"\x00" * 80
        self.assertEqual(media.parse_mvhd(blob), (90000, 2250000))

    def test_no_mvhd(self):
        self.assertIsNone(media.parse_mvhd(b"ftypisom" + b"\x00" * 200))

    def test_zero_timescale_is_skipped(self):
        blob = b"mvhd" + bytes([0, 0, 0, 0]) + b"\x00" * 8 + struct.pack(">I", 0) + struct.pack(">I", 100)
        blob += struct.pack(">I", 1000) + struct.pack(">I", 5000)
        blob += b"mvhd" + bytes([0, 0, 0, 0]) + b"\x00" * 8 + struct.pack(">I", 1000) + struct.pack(">I", 5000)
        self.assertEqual(media.parse_mvhd(blob), (1000, 5000))

    def test_implausible_duration_is_skipped(self):
        # mdat 里偶然出现的 "mvhd" 会算出荒谬时长，应继续往后找真正的 mvhd
        garbage = b"mvhd" + bytes([0, 0, 0, 0]) + b"\x00" * 8 + struct.pack(">I", 1) + struct.pack(">I", 0xFFFFFFF0)
        real = b"mvhd" + bytes([0, 0, 0, 0]) + b"\x00" * 8 + struct.pack(">I", 1000) + struct.pack(">I", 5000)
        self.assertEqual(media.parse_mvhd(garbage + real), (1000, 5000))

    def test_missing_token_is_explicit(self):
        with mock.patch.dict("os.environ", {"LARKSUITE_CLI_USER_ACCESS_TOKEN": ""}):
            with self.assertRaises(media.TokenMissing):
                media.access_token()

    def test_rejects_plain_200_response(self):
        """服务端忽略 Range 时必须报错，不能把整片读进内存。"""
        response = FakeResponse(status=200)
        with mock.patch.dict("os.environ", {"LARKSUITE_CLI_USER_ACCESS_TOKEN": "tok"}):
            with mock.patch.object(media.urllib.request, "urlopen", return_value=response):
                with self.assertRaises(media.MediaError):
                    media.partial_read("ftok", "tbl", 0, 1023)
        self.assertEqual(response.reads, 0)

    def test_accepts_partial_content(self):
        response = FakeResponse(status=206, body=b"abc")
        with mock.patch.dict("os.environ", {"LARKSUITE_CLI_USER_ACCESS_TOKEN": "tok"}):
            with mock.patch.object(media.urllib.request, "urlopen", return_value=response):
                self.assertEqual(media.partial_read("ftok", "tbl", 0, 2), b"abc")


class FakeResponse:
    def __init__(self, status, body=b""):
        self.status = status
        self.body = body
        self.reads = 0

    def getcode(self):
        return self.status

    def read(self):
        self.reads += 1
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class CellValueTests(unittest.TestCase):
    def test_cell_text_shapes(self):
        self.assertEqual(lark.cell_text(None), "")
        self.assertEqual(lark.cell_text("  张三 "), "张三")
        self.assertEqual(lark.cell_text([{"text": "张三"}]), "张三")
        self.assertEqual(lark.cell_text([{"name": "李四"}, " 王五 "]), "李四 王五")

    def test_attachments(self):
        files = lark.attachments([{"file_token": "tok1", "name": "a.mp4", "size": 2048}, {"name": "no token"}])
        self.assertEqual(files, [{"file_token": "tok1", "name": "a.mp4", "size": 2048}])
        self.assertEqual(lark.attachments(None), [])


if __name__ == "__main__":
    unittest.main()
