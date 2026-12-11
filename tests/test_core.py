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

SCRIPTS = Path(__file__).resolve().parent.parent / "skills" / "feishu-video-claim" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from lib import config, duration, lark, media  # noqa: E402


def box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload) + 8) + kind + payload


def make_mp4(timescale: int, ticks: int, version: int = 0) -> bytes:
    """构造只含 ftyp + moov/mvhd 的最小 mp4，时长 = ticks / timescale 秒。"""
    if version == 1:
        # version(1) + flags(3) + creation(8) + modification(8) + timescale(4) + duration(8)
        head = bytes([1, 0, 0, 0]) + struct.pack(">QQIQ", 0, 0, timescale, ticks)
    else:
        head = bytes([0, 0, 0, 0]) + struct.pack(">IIII", 0, 0, timescale, ticks)
    return box(b"ftyp", b"isom" + struct.pack(">I", 512) + b"isomiso2mp41") + box(
        b"moov", box(b"mvhd", head + b"\x00" * 80)
    )


class DurationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def write(self, name: str, data: bytes) -> Path:
        path = self.dir / name
        path.write_bytes(data)
        return path

    def test_mvhd_v0(self):
        self.assertAlmostEqual(duration.probe_duration(self.write("a.mp4", make_mp4(1000, 8260))), 8.26)

    def test_mvhd_v1(self):
        self.assertAlmostEqual(duration.probe_duration(self.write("b.mp4", make_mp4(1000, 12500, 1))), 12.5)

    def test_odd_timescale(self):
        self.assertAlmostEqual(duration.probe_duration(self.write("c.mp4", make_mp4(25000, 126000))), 5.04)

    def test_broken_file_is_unknown(self):
        self.assertIsNone(duration.probe_duration(self.write("d.mp4", b"not a real mp4")))

    def test_missing_file_is_unknown(self):
        self.assertIsNone(duration.probe_duration(self.dir / "nope.mp4"))

    def test_unknown_duration_is_not_guessed(self):
        self.assertIsNone(duration.probe_duration(self.write("e.mp4", make_mp4(1000, 0))))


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

    def test_short_page_beats_stale_manifest(self):
        # 清单说还有，但本页没取满：以条数为准，避免多发一次请求
        fake = FakeCli(pages=[[rec("r1")]], manifest=lambda i: {"has_more": True})
        rows = self.run_list(fake, limit=3)
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(fake.calls), 1)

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

    def test_missing_token_is_explicit(self):
        with mock.patch.dict("os.environ", {"LARKSUITE_CLI_USER_ACCESS_TOKEN": ""}):
            with self.assertRaises(media.TokenMissing):
                media.access_token()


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
