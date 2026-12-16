"""本地测试：只依赖标准库，不需要飞书授权。

运行：python -m unittest discover -s tests -v
"""

import io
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

    def test_negative_max_is_an_error_not_unlimited(self):
        # 负数不能静默当成「不限」，只有 0 才是
        self.assertIsNone(main.max_seconds_problem(0))
        self.assertIsNone(main.max_seconds_problem(None))
        self.assertIn("不能为负", main.max_seconds_problem(-1) or "")

    def test_nan_and_inf_are_rejected(self):
        # argparse 的 float 会放过 nan/inf，写进配置就变成非标准 Infinity
        for value in (float("nan"), float("inf"), float("-inf")):
            self.assertIsNotNone(main.max_seconds_problem(value), value)
        self.assertIn("不是有效数字", main.max_seconds_problem(float("inf")) or "")

    def test_claim_count_is_capped_by_config(self):
        cfg = {"max_claims_per_run": 3}
        self.assertEqual(main.effective_claim_count(cfg, 10), (3, True))
        self.assertEqual(main.effective_claim_count(cfg, 2), (2, False))
        self.assertEqual(main.effective_claim_count(cfg, None), (3, False))

    def test_effective_max_uses_config_then_flag(self):
        cfg = {"max_seconds": 10}
        self.assertEqual(main.effective_max_seconds(cfg, None), 10)
        self.assertEqual(main.effective_max_seconds(cfg, 5), 5)
        self.assertIsNone(main.effective_max_seconds({"max_seconds": 0}, None))

    def test_media_host_prefers_config(self):
        self.assertEqual(main.media_host({"media_host": "https://open.larksuite.com/"}), "https://open.larksuite.com")
        self.assertEqual(main.media_host({"media_host": ""}), media.DEFAULT_HOST)


class ConfigNormalizeTests(unittest.TestCase):
    """第 4 项：配置值的类型校验与强制转换。"""

    def test_numeric_strings_are_coerced(self):
        cfg = config.normalize({"max_claims_per_run": "10", "max_seconds": "12.5"})
        self.assertEqual(cfg["max_claims_per_run"], 10)
        self.assertIsInstance(cfg["max_claims_per_run"], int)
        self.assertEqual(cfg["max_seconds"], 12.5)

    def test_bad_number_falls_back_with_warning(self):
        notes = []
        cfg = config.normalize({"max_claims_per_run": "abc"}, notes)
        self.assertEqual(cfg["max_claims_per_run"], config.DEFAULT_CONFIG["max_claims_per_run"])
        self.assertEqual(len(notes), 1)
        self.assertIn("max_claims_per_run", notes[0])

    def test_non_positive_limit_falls_back(self):
        cfg = config.normalize({"max_claims_per_run": 0})
        self.assertEqual(cfg["max_claims_per_run"], config.DEFAULT_CONFIG["max_claims_per_run"])

    def test_negative_seconds_clamped_to_zero(self):
        notes = []
        cfg = config.normalize({"max_seconds": -5}, notes)
        self.assertEqual(cfg["max_seconds"], 0)
        self.assertTrue(notes)

    def test_text_values_are_stripped(self):
        cfg = config.normalize({"claim_name": "  张三 ", "base_token": " bascnX "})
        self.assertEqual(cfg["claim_name"], "张三")
        self.assertEqual(cfg["base_token"], "bascnX")

    def test_missing_and_unknown_keys(self):
        cfg = config.normalize({"my_note": "x"})
        self.assertEqual(cfg["my_note"], "x")
        self.assertEqual(cfg["field_annotator"], config.DEFAULT_CONFIG["field_annotator"])

    def test_non_object_config_is_replaced(self):
        notes = []
        cfg = config.normalize(["not", "a", "dict"], notes)
        self.assertEqual(cfg["max_claims_per_run"], config.DEFAULT_CONFIG["max_claims_per_run"])
        self.assertTrue(notes)


class ConfigFileTests(unittest.TestCase):
    """第 4 项：损坏配置给可读提示，配置文件原子写。"""

    def test_corrupt_config_raises_readable_error(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(config, "APP_DIR", Path(tmp)):
            (Path(tmp) / "config.json").write_text("{oops", encoding="utf-8")
            with self.assertRaises(config.ConfigError) as ctx:
                config.load()
        message = str(ctx.exception)
        self.assertIn("config.json", message)
        self.assertIn("init", message)

    def test_load_coerces_saved_values(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(config, "APP_DIR", Path(tmp)):
            (Path(tmp) / "config.json").write_text(
                json.dumps({"base_token": "b", "max_claims_per_run": "7"}), encoding="utf-8"
            )
            cfg = config.load()
        self.assertEqual(cfg["max_claims_per_run"], 7)

    def test_save_leaves_no_temp_file(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(config, "APP_DIR", Path(tmp)):
            path = config.save({"base_token": "b", "max_claims_per_run": 3})
            saved = json.loads(path.read_text(encoding="utf-8"))
            leftovers = [
                item.name
                for item in Path(tmp).iterdir()
                if item.is_file() and item.name != "config.json"
            ]
        self.assertEqual(saved["max_claims_per_run"], 3)
        self.assertEqual(leftovers, [])


class BlankRuleTests(unittest.TestCase):
    """第 6 项：is_blank / guard_fields_for 是唯一的判空口径。"""

    def test_is_blank(self):
        self.assertTrue(main.is_blank(None))
        self.assertTrue(main.is_blank(""))
        self.assertTrue(main.is_blank("   "))
        self.assertTrue(main.is_blank([]))
        self.assertFalse(main.is_blank("张三"))
        # 人员字段只回 id 时 cell_text 为空串，但确实已被占用
        self.assertFalse(main.is_blank([{"id": "ou_other"}]))

    def test_guard_fields(self):
        cfg = {"field_annotator": "标注员", "field_time": "标注时间", "field_status": "标注状态"}
        self.assertEqual(main.guard_fields_for(cfg), ["标注员", "标注时间", "标注状态"])
        self.assertEqual(main.guard_fields_for(cfg, any_state=True), ["标注员"])
        self.assertEqual(
            main.guard_fields_for(
                {"field_annotator": "标注员", "field_time": None, "field_status": ""}
            ),
            ["标注员"],
        )


class IdentityTests(unittest.TestCase):
    """第 2 项：open_id 每次与当前账号比对，姓名只做提示性校验。"""

    def test_open_id_refreshed_when_account_changed(self):
        cfg = {"open_id": "ou_old", "claim_name": "我"}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(config, "APP_DIR", Path(tmp)):
            state = main.sync_open_id(cfg, {"open_id": "ou_new", "name": "我"})
            saved = json.loads((Path(tmp) / "config.json").read_text(encoding="utf-8"))
        self.assertTrue(state["changed"])
        self.assertEqual(state["open_id"], "ou_new")
        self.assertEqual(saved["open_id"], "ou_new")

    def test_open_id_kept_when_same(self):
        state = main.sync_open_id({"open_id": "ou_me"}, {"open_id": "ou_me", "name": "我"})
        self.assertFalse(state["changed"])

    def test_missing_fetch_keeps_cached(self):
        state = main.sync_open_id({"open_id": "ou_me"}, {})
        self.assertEqual(state["open_id"], "ou_me")
        self.assertFalse(state["changed"])

    def test_claim_name_mismatch_is_only_a_note(self):
        self.assertIsNotNone(main.claim_name_note({"claim_name": "小明"}, "李四"))
        self.assertIsNone(main.claim_name_note({"claim_name": "李四"}, "李四"))
        self.assertIsNone(main.claim_name_note({"claim_name": ""}, "李四"))

    def test_lark_failure_falls_back_to_cached(self):
        # 接口临时取不到账号时沿用配置里的 open_id，不能因此让 claim 直接失败
        out = io.StringIO()
        with mock.patch.object(
            lark, "current_user", side_effect=lark.LarkError("boom")
        ), mock.patch("sys.stdout", out):
            open_id = main.resolve_open_id({"open_id": "ou_cached"})
        self.assertEqual(open_id, "ou_cached")
        self.assertIn("沿用", out.getvalue())


class ProbeIdentityTests(unittest.TestCase):
    """probe 要区分「首次记录 open_id」和「换了账号」。"""

    CFG = {
        "base_token": "b",
        "table_id": "t",
        "field_video": "视频附件",
        "field_annotator": "标注员",
        "field_time": "标注时间",
        "field_status": "标注状态",
        "field_id": "文本",
        "claim_name": "我",
        "open_id": "",
        "media_host": "",
        "max_seconds": 60,
        "max_claims_per_run": 10,
    }
    FIELDS = [
        {"field_name": "视频附件", "type": 17},
        {"field_name": "标注员", "type": 11},
        {"field_name": "标注时间", "type": 5},
        {"field_name": "标注状态", "type": 3},
        {"field_name": "文本", "type": 1},
    ]

    def run_probe(self, cached_open_id):
        cfg = dict(self.CFG, open_id=cached_open_id)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = io.StringIO()
        args = main.build_parser().parse_args(["probe"])
        with mock.patch.object(config, "APP_DIR", Path(tmp.name)), mock.patch.object(
            config, "load", return_value=cfg
        ), mock.patch.object(
            main.shutil, "which", return_value="/usr/bin/lark-cli"
        ), mock.patch.object(
            lark, "auth_status", return_value={"ok": True}
        ), mock.patch.object(
            lark, "list_fields", return_value=self.FIELDS
        ), mock.patch.object(
            lark, "list_records", return_value=[]
        ), mock.patch.object(
            lark, "current_user", return_value={"open_id": "ou_me", "name": "我"}
        ), mock.patch("sys.stdout", out):
            code = main.cmd_probe(args)
        return code, out.getvalue()

    def test_first_record_message(self):
        code, text = self.run_probe("")
        self.assertEqual(code, 0)
        self.assertIn("首次记录", text)
        self.assertNotIn("不一致", text)

    def test_account_switch_message(self):
        code, text = self.run_probe("ou_old")
        self.assertEqual(code, 0)
        self.assertIn("不一致", text)
        self.assertNotIn("首次记录", text)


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

    def test_not_effective_when_readback_stays_empty(self):
        # 写入成功但回读一直为空（异步没生效或写入被拒）→ not_effective，不是成功
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            config, "APP_DIR", Path(tmp)
        ), mock.patch.object(
            lark, "get_records", return_value={"r1": {}}
        ), mock.patch.object(
            lark, "update_records", return_value=None
        ), mock.patch.object(
            main.time, "sleep"
        ):
            result = main.apply_claims(self.CFG, self.ROW, "ou_me")
        self.assertEqual(result["ok"], 0)
        self.assertEqual(result["failed"][0]["kind"], "not_effective")


class WriteFailureTests(unittest.TestCase):
    """第 3 项：批量写入失败后补一次只读回读，区分已写入 / 未确认。"""

    CFG = ApplyClaimsTests.CFG
    ROWS = [
        {"record_id": "r1", "label": "L1", "duration": 1.0},
        {"record_id": "r2", "label": "L2", "duration": 2.0},
    ]

    def run_failure(self, after):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            config, "APP_DIR", Path(tmp)
        ), mock.patch.object(
            lark, "get_records", side_effect=[{"r1": {}, "r2": {}}, after]
        ), mock.patch.object(
            lark, "update_records", side_effect=lark.LarkError("boom")
        ):
            return main.apply_claims(self.CFG, self.ROWS, "ou_me")

    def test_confirmed_and_unconfirmed_are_separated(self):
        result = self.run_failure({"r1": {"标注员": [{"id": "ou_me"}]}, "r2": {}})
        self.assertEqual(result["ok"], 1)
        self.assertEqual([row["record_id"] for row in result["written"]], ["r1"])
        self.assertEqual([row["record_id"] for row in result["failed"]], ["r2"])
        self.assertEqual(result["failed"][0]["kind"], "unconfirmed")
        self.assertTrue(result["batch_error"])

    def test_all_unconfirmed_when_readback_empty(self):
        result = self.run_failure({})
        self.assertEqual(result["ok"], 0)
        self.assertEqual(len(result["failed"]), 2)
        self.assertTrue(all(row["kind"] == "unconfirmed" for row in result["failed"]))

    def test_apply_batch_error_readback_failure_unconfirmed(self):
        # 批量写入报错 + 回读也报错：不能向外抛，全部记为未确认
        def fake_get(*_args, **_kwargs):
            if not fake_get.first:
                fake_get.first = True
                return {"r1": {}, "r2": {}}
            raise lark.LarkError("读取超时")

        fake_get.first = False
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            config, "APP_DIR", Path(tmp)
        ), mock.patch.object(
            lark, "get_records", side_effect=fake_get
        ), mock.patch.object(
            lark, "update_records", side_effect=lark.LarkError("boom")
        ):
            result = main.apply_claims(self.CFG, self.ROWS, "ou_me")
        self.assertEqual(result["ok"], 0)
        self.assertEqual(
            [row["record_id"] for row in result["failed"]], ["r1", "r2"]
        )
        self.assertTrue(all(row["kind"] == "unconfirmed" for row in result["failed"]))
        self.assertEqual(result["written"], [])


class RollbackTests(unittest.TestCase):
    """第 5 项：--record 粒度选择 + 预演逐条列出 record_id。"""

    LOG = (
        '{"action": "claim", "record_id": "r1", "label": "任务1", "duration": 3.0}\n'
        '{"action": "claim", "record_id": "r2", "label": "任务2", "duration": 4.0}\n'
    )

    def run_rollback(self, extra=None, records=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "config.json").write_text(
            json.dumps(
                {
                    "base_token": "b",
                    "table_id": "t",
                    "field_annotator": "标注员",
                    "claim_name": "我",
                }
            ),
            encoding="utf-8",
        )
        log = root / "claim_20260101.log"
        log.write_text(self.LOG, encoding="utf-8")
        args = main.build_parser().parse_args(["rollback", "--log", str(log)] + (extra or []))
        records = records if records is not None else {
            "r1": {"标注员": [{"id": "ou_me"}]},
            "r2": {"标注员": [{"id": "ou_me"}]},
        }
        out = io.StringIO()
        with mock.patch.object(config, "APP_DIR", root), mock.patch.object(
            lark, "current_user", return_value={"open_id": "ou_me", "name": "我"}
        ), mock.patch.object(lark, "get_records", return_value=records) as reader, mock.patch(
            "sys.stdout", out
        ):
            code = main.cmd_rollback(args)
        return code, reader, out.getvalue()

    def test_preview_lists_record_ids(self):
        code, _, text = self.run_rollback()
        self.assertEqual(code, 0)
        self.assertIn("r1", text)
        self.assertIn("r2", text)

    def test_record_flag_narrows_scope(self):
        code, reader, text = self.run_rollback(extra=["--record", "r1"])
        self.assertEqual(code, 0)
        self.assertEqual(reader.call_args[0][2], ["r1"])
        self.assertIn("r1", text)
        self.assertNotIn("r2", text)

    def test_unknown_record_reports_and_stops(self):
        code, reader, text = self.run_rollback(extra=["--record", "r9"])
        self.assertEqual(code, 1)
        reader.assert_not_called()
        self.assertIn("r9", text)

    def test_partial_missing_record_returns_nonzero(self):
        # 部分 record_id 不在日志：能撤的照常撤，但退出码非 0 且列出缺失项
        code, reader, text = self.run_rollback(
            extra=["--record", "r1", "--record", "r9"]
        )
        self.assertEqual(code, 1)
        self.assertEqual(reader.call_args[0][2], ["r1"])
        self.assertIn("r9", text)
        self.assertIn("r1", text)

    def test_yes_verifies_readback(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "config.json").write_text(
            json.dumps(
                {
                    "base_token": "b",
                    "table_id": "t",
                    "field_annotator": "标注员",
                    "claim_name": "我",
                }
            ),
            encoding="utf-8",
        )
        log = root / "claim_20260101.log"
        log.write_text(
            '{"action": "claim", "record_id": "r1", "label": "任务1", "duration": 3.0}\n',
            encoding="utf-8",
        )
        args = main.build_parser().parse_args(["rollback", "--log", str(log), "--yes"])
        reads = iter([{"r1": {"标注员": [{"id": "ou_me"}]}}, {"r1": {"标注员": []}}])
        with mock.patch.object(config, "APP_DIR", root), mock.patch.object(
            lark, "current_user", return_value={"open_id": "ou_me", "name": "我"}
        ), mock.patch.object(
            lark, "get_records", side_effect=lambda *a, **k: next(reads)
        ), mock.patch.object(
            lark, "update_records", return_value=None
        ) as updater, mock.patch("sys.stdout", io.StringIO()):
            code = main.cmd_rollback(args)

        rollbacks = []
        for item in (root / "data" / "logs").glob("claim_*.log"):
            for line in item.read_text(encoding="utf-8").splitlines():
                entry = json.loads(line)
                if entry.get("action") == "rollback":
                    rollbacks.append(entry)
        self.assertEqual(code, 0)
        updater.assert_called_once()
        self.assertEqual([entry["record_id"] for entry in rollbacks], ["r1"])
        self.assertTrue(rollbacks[0]["verified"])

    def run_rollback_yes(self, reads):
        """用 --yes 跑一次单条撤回，返回 (code, 输出, rollback 日志列表)。"""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "config.json").write_text(
            json.dumps(
                {
                    "base_token": "b",
                    "table_id": "t",
                    "field_annotator": "标注员",
                    "claim_name": "我",
                }
            ),
            encoding="utf-8",
        )
        log = root / "claim_20260101.log"
        log.write_text(
            '{"action": "claim", "record_id": "r1", "label": "任务1", "duration": 3.0}\n',
            encoding="utf-8",
        )
        args = main.build_parser().parse_args(["rollback", "--log", str(log), "--yes"])
        out = io.StringIO()
        with mock.patch.object(config, "APP_DIR", root), mock.patch.object(
            lark, "current_user", return_value={"open_id": "ou_me", "name": "我"}
        ), mock.patch.object(
            lark, "get_records", side_effect=reads
        ), mock.patch.object(
            lark, "update_records", return_value=None
        ), mock.patch.object(
            main.time, "sleep"
        ), mock.patch("sys.stdout", out):
            code = main.cmd_rollback(args)
        rollbacks = []
        for item in (root / "data" / "logs").glob("claim_*.log"):
            for line in item.read_text(encoding="utf-8").splitlines():
                entry = json.loads(line)
                if entry.get("action") == "rollback":
                    rollbacks.append(entry)
        return code, out.getvalue(), rollbacks

    def test_readback_failure_still_reports_unconfirmed(self):
        # 撤回请求已发出、回读却报错：不能整条报「调用飞书接口失败」，要记未确认并写日志
        def fake_get(*_args, **_kwargs):
            if not fake_get.first:
                fake_get.first = True
                return {"r1": {"标注员": [{"id": "ou_me"}]}}
            raise lark.LarkError("读取超时")

        fake_get.first = False
        code, text, rollbacks = self.run_rollback_yes(fake_get)
        self.assertEqual(code, 0)
        self.assertIn("撤回请求已发出", text)
        self.assertIn("确认失败", text)
        self.assertEqual(len(rollbacks), 1)
        self.assertFalse(rollbacks[0]["verified"])
        self.assertIn("回读确认失败", rollbacks[0]["reason"])

    def test_unconfirmed_when_readback_not_empty(self):
        # 回读一直不是空（还没生效）：保留在未确认里，日志 verified=false
        def fake_get(*_args, **_kwargs):
            if not fake_get.first:
                fake_get.first = True
                return {"r1": {"标注员": [{"id": "ou_me"}]}}
            return {"r1": {"标注员": [{"id": "ou_other", "name": "同事"}]}}

        fake_get.first = False
        code, text, rollbacks = self.run_rollback_yes(fake_get)
        self.assertEqual(code, 0)
        self.assertIn("回读仍不是空", text)
        self.assertEqual(len(rollbacks), 1)
        self.assertFalse(rollbacks[0]["verified"])

    def test_keeps_id_only_other_person(self):
        # 人员字段只回 id（cell_text 为空）也要认出不是本人，不能当成空去撤回
        code, reader, text = self.run_rollback(
            records={
                "r1": {"标注员": [{"id": "ou_other"}]},
                "r2": {"标注员": [{"id": "ou_other"}]},
            }
        )
        self.assertEqual(code, 0)
        reader.assert_called_once()
        self.assertIn("保留", text)
        self.assertIn("不是你的账号", text)


class ClaimCapTests(unittest.TestCase):
    """--count 超过 max_claims_per_run 时，必须在调用 apply_claims 前就截断。"""

    CFG = {
        "base_token": "b",
        "table_id": "t",
        "field_video": "视频附件",
        "field_annotator": "标注员",
        "field_time": "标注时间",
        "field_status": "标注状态",
        "claim_name": "我",
        "max_claims_per_run": 3,
        "max_seconds": 0,
    }

    def test_count_is_capped_before_apply(self):
        candidates = [
            {
                "record_id": f"r{index}",
                "label": f"L{index}",
                "duration": float(index),
                "size_mb": 1.0,
            }
            for index in range(1, 6)
        ]
        applied = {}

        def fake_apply(cfg, chosen, open_id, any_state=False):
            applied["ids"] = [row["record_id"] for row in chosen]
            return {
                "ok": 0,
                "written": [],
                "skipped": [],
                "failed": [],
                "log": Path("/tmp/claim.log"),
            }

        args = main.build_parser().parse_args(["claim", "--count", "10", "--yes"])
        with mock.patch.object(config, "load", return_value=dict(self.CFG)), mock.patch.object(
            main, "load_candidates", return_value=(candidates, [])
        ), mock.patch.object(
            main, "resolve_open_id", return_value="ou_me"
        ), mock.patch.object(
            main, "apply_claims", side_effect=fake_apply
        ), mock.patch("sys.stdout", io.StringIO()):
            code = main.cmd_claim(args)
        self.assertEqual(code, 0)
        self.assertEqual(applied["ids"], ["r1", "r2", "r3"])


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

    def test_row_range_uses_same_guard_fields_as_claim(self):
        # 标注员为空但标注时间已填：默认口径要跳过，--any-state 才放宽
        rows = [
            {
                "record_id": "r3",
                "fields": {
                    "视频附件": [{"file_token": "f3", "name": "c.mp4", "size": 1024}],
                    "标注员": [],
                    "标注时间": "2026-12-01",
                },
            }
        ]

        def run(any_state):
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
                config, "APP_DIR", Path(tmp)
            ), mock.patch.object(lark, "list_records", return_value=rows), mock.patch.object(
                main, "measure_items", lambda *a, **k: None
            ):
                candidates, _ = main.load_candidates(
                    self.CFG, any_state=any_state, row_start=1, row_end=10
                )
            return [c["record_id"] for c in candidates]

        self.assertEqual(run(False), [])
        self.assertEqual(run(True), ["r3"])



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
