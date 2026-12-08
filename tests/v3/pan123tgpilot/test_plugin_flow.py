import sys
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

plugins_v3_dir = Path(__file__).resolve().parents[3] / "plugins.v3"
if str(plugins_v3_dir) not in sys.path:
    sys.path.insert(0, str(plugins_v3_dir))

from pan123tgpilot import Pan123TgPilot
from pan123tgpilot.models import Pan123TgDatabase


class TestPan123TgPilotPlugin(unittest.TestCase):
    def setUp(self):
        self.plugin = Pan123TgPilot()

    def test_init_and_form(self):
        config = {
            "enabled": True,
            "pan123_token": "token_abc123",
            "movie_target_dir_id": "1001",
            "tv_target_dir_id": "1002",
            "tg_channels": "@Pan123Movie, @regeng123",
            "check_interval": "15",
            "auto_upgrade": True,
            "auto_delete_old_version": True,
            "notify_enabled": False,
        }
        self.plugin.init_plugin(config)
        self.assertTrue(self.plugin.get_state())
        self.assertEqual(self.plugin._movie_target_dir_id, 1001)
        self.assertEqual(self.plugin._tv_target_dir_id, 1002)
        self.assertEqual(len(self.plugin._tg_channels), 2)
        self.assertEqual(self.plugin._check_interval, 15)

        form, model = self.plugin.get_form()
        self.assertIsInstance(form, list)
        self.assertIsInstance(model, dict)
        self.assertIn("enabled", model)
        self.assertIn("run_now_on_save", model)
        self.assertIn("pan123_token", model)

        page = self.plugin.get_page()
        self.assertIsInstance(page, list)

        services = self.plugin.get_service()
        self.assertEqual(len(services), 1)
        self.assertEqual(services[0]["id"], "pan123_tg_check_job")

        commands = self.plugin.get_command()
        self.assertEqual(len(commands), 4)
        self.assertEqual(commands[0]["cmd"], "/pan123_tg_run")

        apis = self.plugin.get_api()
        self.assertEqual(len(apis), 11)
        api_paths = [a["path"] for a in apis]
        self.assertIn("/pan1me_checkin", api_paths)
        self.assertIn("/clear_records", api_paths)
        self.assertIn("/manual_parse", api_paths)
        self.assertIn("/manual_transfer", api_paths)
        self.assertIn("/clear_manual_result", api_paths)
        self.assertIn("/search_subscribes", api_paths)

    @patch("threading.Thread")
    def test_run_now_on_save(self, mock_thread):
        self.plugin.update_config = MagicMock()
        config = {
            "enabled": True,
            "run_now_on_save": True,
            "pan123_token": "token_test",
        }
        self.plugin.init_plugin(config)
        mock_thread.assert_called()
        # 验证保存后立即自动将 run_now_on_save 开关复位为 False 并调用 update_config 持久化
        self.assertFalse(config["run_now_on_save"])
        self.plugin.update_config.assert_called_once()
        saved_cfg = self.plugin.update_config.call_args[0][0]
        self.assertFalse(saved_cfg["run_now_on_save"])

    @patch("threading.Thread")
    def test_run_action(self, mock_thread):
        self.plugin.run_action("pan123_tg_run")
        mock_thread.assert_called()

    def test_database_save_or_update_flexibility(self):
        db = Pan123TgDatabase()
        mock_session = MagicMock()
        mock_session.execute.return_value.scalar_one_or_none.return_value = None

        record_data = {
            "media_key": "movie_12345",
            "channel_name": "@Pan123Movie",
            "msg_id": "100",
            "title": "测试电影",
            "resolution": "1080p",
            "codec": "H.265",
            "dovi_hdr": "",
            "quality_score": 80,
            "file_size": 1024,
            "pan_dir_id": 42149741,
            "pan_file_id": 998877,
        }
        # 测试直接传单一 dict 且不传 db 关键字时的兼容性
        res_id = db.save_or_update_record(record_data, db=mock_session)
        mock_session.add.assert_called()
        mock_session.flush.assert_called()

        # 测试通过 **record_data 关键字参数持久化
        res_id2 = db.save_or_update_record(db=mock_session, **record_data)
        self.assertIsNotNone(res_id2)

        # 测试无效空记录拒绝入库
        empty_id = db.save_or_update_record(db=mock_session, title="", media_key="")
        self.assertEqual(empty_id, 0)

    def test_process_message_transfer_and_upgrade(self):
        self.plugin.init_plugin({
            "enabled": True,
            "pan123_token": "token_abc",
            "movie_target_dir_id": "1001",
            "tv_target_dir_id": "1002",
            "auto_upgrade": True,
            "auto_delete_old_version": True,
        })
        # Mock client & db
        self.plugin._client = MagicMock()
        self.plugin._client.save_fslink.return_value = (True, "99999", "success")
        self.plugin._client.trash_files.return_value = (True, "success")

        self.plugin._db = MagicMock()
        self.plugin._db.has_link_processed.return_value = False
        # 第一次无记录
        self.plugin._db.get_record_by_media_key.return_value = None

        sample_msg = """
八仙！ (2026)
🏷️标签 : #八仙 #动画
⭐评分 : TMDB: 8.0
🆔TMDB : 1633056
🖼️版本 : 1080p.WEB-DL.H.264
💾体积 : 5.00 GB
🔗分享链接 : 123FSLinkV2$82467be2147f26532298438bf7015238#5368709120#八仙1080p.mkv
        """
        res1 = self.plugin._process_single_message(channel="Pan123Movie", msg_id="1", raw_text=sample_msg)
        self.assertEqual(res1, "transferred")
        self.plugin._client.save_fslink.assert_called()

        # 第二次推送 4K DoVi 资源，模拟数据库已有记录且旧得分为 75
        mock_rec = {
            "media_key": "movie_1633056",
            "quality_score": 75,
            "pan_file_id": 99999,
            "resolution": "1080p",
            "codec": "H.264",
            "dovi_hdr": "",
        }
        self.plugin._db.get_record_by_media_key.return_value = mock_rec

        sample_msg_4k = """
八仙！ (2026)
🏷️标签 : #八仙 #动画
⭐评分 : TMDB: 8.0
🆔TMDB : 1633056
🖼️版本 : 2160p.WEB-DL.H.265.DoVi.10bit
💾体积 : 30.60 GB
🔗分享链接 : 123FSLinkV2$abcdefabcdefabcdefabcdefabcdef12#32855978205#八仙4K.mkv
        """
        res2 = self.plugin._process_single_message(channel="Pan123Movie", msg_id="2", raw_text=sample_msg_4k)
        self.assertEqual(res2, "upgraded")
        # 验证旧版本被自动删除
        self.plugin._client.trash_files.assert_called_with([99999])

    def test_share_link_priority_over_fslink(self):
        self.plugin.init_plugin({
            "enabled": True,
            "pan123_token": "token_abc",
            "movie_target_dir_id": "1001",
            "tv_target_dir_id": "1002",
        })
        self.plugin._client = MagicMock()
        self.plugin._client.save_share_link.return_value = (True, "88888", "success")
        self.plugin._db = MagicMock()
        self.plugin._db.has_link_processed.return_value = False
        self.plugin._db.get_record_by_media_key.return_value = None

        # 同时含有分享链接与秒传链接的消息，必须优先转存分享链接的完整文件夹与伴生文件
        msg = """
🎬 斗破苍穹 (2017)
🎭 类型：剧集
S05E217 4K WEB-DL H.265
🔗 链接：[123网盘](https://www.123pan.com/s/7Tx1jv-8e4tv?pwd=xoxo#)
🔗 秒传：123FSLinkV2$82467be2147f26532298438bf7015238#1234567#斗破S05E217.mkv
        """
        res = self.plugin._process_single_message(channel="Pan123Movie", msg_id="10", raw_text=msg)
        self.assertEqual(res, "transferred")
        self.plugin._client.save_share_link.assert_called_once()
        self.plugin._client.save_fslink.assert_not_called()

    def test_link_level_deduplication_skips(self):
        self.plugin.init_plugin({
            "enabled": True,
            "pan123_token": "token_abc",
            "movie_target_dir_id": "1001",
            "tv_target_dir_id": "1002",
        })
        self.plugin._client = MagicMock()
        self.plugin._db = MagicMock()
        # 链接级别去重命中
        self.plugin._db.has_link_processed.return_value = True

        msg = "🔗分享链接 : 123FSLinkV2$82467be2147f26532298438bf7015238#32855978205#八仙.mkv"
        res = self.plugin._process_single_message(channel="channel_a", msg_id="1", raw_text=msg)
        self.assertEqual(res, "skipped")
        self.plugin._client.save_fslink.assert_not_called()

    def test_get_page_returns_status_and_table(self):
        self.plugin.init_plugin({
            "enabled": True,
            "pan123_token": "token_abc",
            "movie_target_dir_id": "1001",
            "tv_target_dir_id": "1002",
        })
        self.plugin._db = MagicMock()
        self.plugin._db.count_records.return_value = 1
        self.plugin._db.list_records.return_value = [
            {
                "id": 1,
                "media_title": "八仙！ (2026)",
                "resolution": "2160p",
                "codec": "H.265",
                "dovi_hdr": "DoVi",
                "file_size": 32855978205,
                "quality_score": 120,
                "channel": "@Pan123Movie",
                "status": "saved",
                "created_at": "2026-11-06 20:00:00",
            }
        ]
        page = self.plugin.get_page()
        self.assertEqual(len(page), 2)
        self.assertEqual(page[0]["component"], "VCard")
        table_card = page[1]
        self.assertIn("共 1 条", table_card["content"][0]["content"][0]["text"])
        # content: [0]=VCardItem, [1]=filter_toolbar, [2]=VDivider, [3]=_records_table
        table = table_card["content"][3]
        self.assertEqual(table["component"], "VTable")
        rows = table["content"][1]["content"]
        self.assertEqual(len(rows), 1)
        cells = [c["text"] for c in rows[0]["content"]]
        self.assertEqual(cells[0], "八仙！ (2026)")
        self.assertEqual(cells[1], "2160p / H.265 / DoVi")
        self.assertEqual(cells[3], "120")
        self.assertEqual(cells[5], "首发转存")

    def test_get_page_groups_rows_into_pages(self):
        self.plugin.init_plugin({"enabled": True})
        self.plugin._db = MagicMock()
        self.plugin._db.count_records.return_value = 45
        self.plugin._db.list_records.return_value = [
            {"media_title": f"片{i}", "status": "saved", "updated_at": "2026-11-06 20:00:00"} for i in range(45)
        ]
        card = self.plugin.get_page()[1]
        # 验证卡片结构: [0]=VCardItem标题, [1]=filter_toolbar(置顶), [2]=VDivider, [3]=_records_table, [4]=VDivider, [5]=pagination_footer
        self.assertEqual(card["content"][1]["props"]["class"], "px-4 py-2 bg-surface-light")
        table = card["content"][3]
        self.assertEqual(len(table["content"][1]["content"]), self.plugin.PAGE_SIZE)
        footer = card["content"][5]
        self.assertIn("当前第 1 / 3 页", footer["content"][0]["text"])

    def test_ui_page_switching_and_tv_ep_display(self):
        self.plugin.init_plugin({"enabled": True})
        self.plugin._db = MagicMock()
        self.plugin._db.count_records.return_value = 45
        self.plugin._db.list_records.return_value = [
            {
                "media_title": "谷雨",
                "media_key": "tv_谷雨_S01E06",
                "media_type": "tv",
                "status": "saved",
                "updated_at": "2026-11-07 10:15:10",
            }
        ]
        # 切换至第 2 页
        res = self.plugin._api_ui_page(page=2, page_size=20)
        self.assertTrue(res["success"])
        self.assertEqual(res["data"]["page"], 2)
        # 切换分类自动重置为第 1 页
        res2 = self.plugin._api_ui_page(media_type="tv", status="SAVED")
        self.assertEqual(res2["data"]["page"], 1)
        self.assertEqual(res2["data"]["media_type"], "tv")
        self.assertEqual(res2["data"]["status"], "SAVED")

        # 验证历史剧集记录缺少 SxxExx 时在表格渲染自动补齐为 "谷雨 S01E06"
        row = self.plugin._record_to_row(self.plugin._db.list_records.return_value[0])
        self.assertEqual(row["title"], "谷雨 S01E06")

    def test_api_records_pagination(self):
        self.plugin.init_plugin({"enabled": True})
        self.plugin._db = MagicMock()
        self.plugin._db.count_records.return_value = 45
        self.plugin._db.list_records.return_value = [{"title": "八仙"}]
        res = self.plugin._api_get_records(keyword="八仙", status="saved", page=3, page_size=20)
        self.assertEqual(res["code"], 200)
        self.assertEqual(res["total"], 45)
        self.assertEqual(res["pages"], 3)
        self.plugin._db.list_records.assert_called_with(limit=20, offset=40, keyword="八仙", status="saved")

    def test_api_records_bad_params_fallback(self):
        self.plugin.init_plugin({"enabled": True})
        self.plugin._db = MagicMock()
        self.plugin._db.count_records.return_value = 0
        self.plugin._db.list_records.return_value = []
        res = self.plugin._api_get_records(page="x", page_size="y")
        self.assertEqual((res["page"], res["page_size"]), (1, 20))

    def test_form_is_mobile_friendly(self):
        form, model = self.plugin.get_form()
        self.assertIn("retention_days", model)
        self.assertEqual(model["retention_days"], 0)

        def walk(node):
            if isinstance(node, dict):
                yield node
                for v in node.values():
                    yield from walk(v)
            elif isinstance(node, list):
                for v in node:
                    yield from walk(v)

        cols = [n for n in walk(form) if n.get("component") == "VCol"]
        self.assertTrue(cols)
        # 手机端 (cols=12) 一律单列堆叠
        self.assertTrue(all(c["props"].get("cols") == 12 for c in cols))
        # 所有表单 model 都有默认值
        models = {n["props"]["model"] for n in walk(form) if isinstance(n.get("props"), dict) and "model" in n["props"]}
        self.assertTrue(models.issubset(model.keys()))

    def test_retention_service_and_purge(self):
        self.plugin.init_plugin({"enabled": True, "retention_days": "30"})
        self.assertEqual(self.plugin._retention_days, 30)
        self.plugin._db = MagicMock()
        self.plugin._db.purge_expired.return_value = 3
        self.assertEqual(self.plugin._api_purge()["deleted"], 3)
        self.plugin._db.purge_expired.assert_called_with(days=30)
        ids = [s["id"] for s in self.plugin.get_service()]
        if "pan123_tg_purge_job" not in ids:  # 无 apscheduler 的最小环境允许缺省
            self.assertEqual(ids, ["pan123_tg_check_job"])

    def test_retention_zero_means_forever(self):
        self.plugin.init_plugin({"enabled": True, "retention_days": 0})
        self.plugin._db = MagicMock()
        self.assertEqual(self.plugin._api_purge()["deleted"], 0)
        self.plugin._db.purge_expired.assert_not_called()
        self.assertEqual([s["id"] for s in self.plugin.get_service()], ["pan123_tg_check_job"])

    def test_retention_invalid_value_falls_back(self):
        self.plugin.init_plugin({"enabled": True, "retention_days": "abc"})
        self.assertEqual(self.plugin._retention_days, 0)
        self.plugin.init_plugin({"enabled": True, "retention_days": -5})
        self.assertEqual(self.plugin._retention_days, 0)

    def test_episode_range_expansion_with_same_share_link(self):
        """
        验证同一剧集使用同一永久分享链接追更 (S01E01-E17 -> S01E01-E19 -> S01E01-E20) 时：
        1. 若同批次拉取到多个版本，批内合并保留集数最全的 S01E01-E20，不提前被旧消息阻断；
        2. 若本地库已存至 S01E01-E17，同链接更新到 S01E01-E20 时放行增量补全，不删旧集并刷新记录；
        3. 若本地库已存至 S01E01-E20，再次遇到 S01E01-E17 或 S01E01-E20 时正常跳过。
        """
        def _mk_msg(ep_range: str) -> str:
            return (
                f"🎬 名称：今天是太阳雨 (2026)\n"
                f"📁 类型：国产剧集\n"
                f"🖥️ 画质：2160p\n"
                f"🎥 视频：WEB-DL.H.264\n"
                f"📦 大小：95.8 GB\n"
                f"📼 集数：{ep_range}\n"
                f"🔗 链接：\n"
                f"https://1840976528.share.123pan.cn/123pan/cHCOTd-jKjP"
            )

        self.plugin.init_plugin({
            "enabled": True,
            "pan123_token": "token_abc",
            "movie_target_dir_id": "1001",
            "tv_target_dir_id": "1002",
            "tg_channels": "@yun123pan",
        })
        self.plugin._client = MagicMock()
        self.plugin._client.save_share_link.return_value = (True, "88888", "ok")
        self.plugin._db = MagicMock()
        self.plugin._watcher = MagicMock()

        # 场景 A：本地库已有 S01E01-E17 (同分享链接)，同批次同时出现 E01-E19 和 E01-E20
        self.plugin._db.get_record_by_link.return_value = {
            "id": 77,
            "media_key": "tv_今天是太阳雨_S01E01-E17",
            "media_title": "今天是太阳雨 S01E01-E17",
            "media_type": "tv",
            "quality_score": 120,
            "pan_file_id": "66666",
        }
        self.plugin._db.get_record_by_media_key.return_value = None
        self.plugin._db.has_link_processed.return_value = True

        self.plugin._watcher.fetch_channel_messages.return_value = [
            ("101", _mk_msg("E01-E17")),
            ("102", _mk_msg("E01-E19")),
            ("103", _mk_msg("E01-E20")),
        ]
        res = self.plugin.execute_check_all_channels()
        self.assertTrue(res["success"])
        self.assertEqual(res["stats"]["transferred"], 1)
        # 仅保留并转存了最全的 S01E01-E20，且不触发 trash_files 删除旧集
        self.plugin._client.save_share_link.assert_called_once()
        self.plugin._client.trash_files.assert_not_called()
        saved_kwargs = self.plugin._client.save_share_link.call_args.kwargs
        self.assertEqual(saved_kwargs["share_key"], "cHCOTd-jKjP")
        db_kwargs = self.plugin._db.save_or_update_record.call_args.kwargs
        self.assertEqual(db_kwargs["media_key"], "tv_今天是太阳雨_S01E01-E20")
        self.assertEqual(db_kwargs["media_title"], "今天是太阳雨 S01E01-E20")
        self.assertEqual(db_kwargs["replace_record_id"], 77)

        # 场景 B：本地库已存至 S01E01-E20，再遇到 E01-E17 或 E01-E20 应正常跳过
        self.plugin._client.save_share_link.reset_mock()
        self.plugin._db.get_record_by_link.return_value = {
            "id": 77,
            "media_key": "tv_今天是太阳雨_S01E01-E20",
            "media_title": "今天是太阳雨 S01E01-E20",
            "media_type": "tv",
            "quality_score": 120,
            "pan_file_id": "88888",
        }
        self.plugin._watcher.fetch_channel_messages.return_value = [
            ("101", _mk_msg("E01-E17")),
            ("103", _mk_msg("E01-E20")),
        ]
        res2 = self.plugin.execute_check_all_channels()
        self.assertEqual(res2["stats"]["transferred"], 0)
        self.assertEqual(res2["stats"]["skipped"], 2)
        self.plugin._client.save_share_link.assert_not_called()

    def test_api_clear_records_and_web_ui_cleanup_buttons(self):
        """验证网页端单行删除/按频道清理/清空全部/重扫按钮渲染与 /clear_records 三段式 API 契约"""
        self.plugin.init_plugin({"enabled": True, "pan123_token": "tok"})
        self.plugin._db = MagicMock()
        self.plugin._db.count_records.return_value = 2
        self.plugin._db.list_channels.return_value = ["@xx123pan", "@Pan123Movie"]
        self.plugin._db.list_records.return_value = [
            {
                "id": 101,
                "media_title": "北京女子图鉴 S01E05",
                "resolution": "2160p",
                "codec": "H.265",
                "quality_score": 130,
                "channel": "@xx123pan",
                "status": "saved",
                "updated_at": "2026-11-19 08:40:36",
            }
        ]
        self.plugin._db.delete_records.return_value = 18

        # 1. 验证详情页包含按频道清理、清空全部、立即重扫与单行删除按钮
        page = self.plugin.get_page()
        page_json = str(page)
        self.assertIn("plugin/Pan123TgPilot/clear_records", page_json)
        self.assertIn("plugin/Pan123TgPilot/manual_check", page_json)
        self.assertIn("🗑 清理 @xx123pan", page_json)
        self.assertIn("🗑 清空全部记录", page_json)
        self.assertIn("🔄 立即巡检重扫", page_json)

        table = page[1]["content"][3]
        heads = [th["text"] for th in table["content"][0]["content"][0]["content"]]
        self.assertEqual(heads[-1], "操作")
        action_td = table["content"][1]["content"][0]["content"][-1]
        self.assertEqual(action_td["content"][0]["text"], "删除")
        self.assertEqual(action_td["content"][0]["events"]["click"]["params"], {"record_id": 101})

        # 2. 验证 /clear_records 空条件拒绝及各参数组合，且返回严格 3 键信封
        bad_res = self.plugin._api_clear_records()
        self.assertFalse(bad_res["success"])
        self.assertEqual(set(bad_res.keys()), {"success", "message", "data"})

        with patch("pan123tgpilot.threading.Thread") as mock_thread:
            mock_inst = MagicMock()
            mock_thread.return_value = mock_inst

            res_id = self.plugin._api_clear_records(record_id=101)
            self.assertTrue(res_id["success"])
            self.assertEqual(set(res_id.keys()), {"success", "message", "data"})
            self.plugin._db.delete_records.assert_called_with(
                record_id=101, channel="", keyword="", clear_all=False
            )

            res_ch = self.plugin._api_clear_records(channel="@xx123pan", rerun="true")
            self.assertTrue(res_ch["success"])
            self.assertEqual(set(res_ch.keys()), {"success", "message", "data"})
            self.assertEqual(res_ch["data"]["deleted"], 18)
            self.assertTrue(res_ch["data"]["rerun"])
            mock_inst.start.assert_called()

            res_all = self.plugin._api_clear_records(clear_all="true")
            self.assertTrue(res_all["success"])
            self.assertEqual(set(res_all.keys()), {"success", "message", "data"})

            res_manual = self.plugin._api_manual_check()
            self.assertTrue(res_manual["success"])
            self.assertEqual(set(res_manual.keys()), {"success", "message", "data"})

    def test_clear_records_target_auto_resets_and_reruns(self):
        """验证配置项 clear_records_target 保存触发按频道清理后自动置空防重删并启动后台重扫"""
        self.plugin.update_config = MagicMock()
        self.plugin._db = MagicMock()
        self.plugin._db.delete_records.return_value = 18

        cfg = {
            "enabled": True,
            "pan123_token": "tok",
            "clear_records_target": "@xx123pan",
        }
        with patch("pan123tgpilot.threading.Thread") as mock_thread:
            mock_inst = MagicMock()
            mock_thread.return_value = mock_inst
            self.plugin.init_plugin(cfg)

            self.plugin._db.delete_records.assert_called_once_with(
                record_id=None, channel="@xx123pan", keyword="", clear_all=False
            )
            self.plugin.update_config.assert_called_once()
            saved_cfg = self.plugin.update_config.call_args[0][0]
            self.assertEqual(saved_cfg["clear_records_target"], "")
            mock_inst.start.assert_called_once()

    def test_tg_cursor_advances_on_success_holds_on_failure_and_resets_on_clear(self):
        """验证 TG 持久化游标：首次建立基线、部分失败停在最小失败前一位、补抓成功后推进，且清理频道时同步清空游标"""
        kv_store: dict = {}
        self.plugin.get_data = lambda k: kv_store.get(k)
        self.plugin.save_data = lambda k, v: kv_store.__setitem__(k, v)

        self.plugin.init_plugin(
            {
                "enabled": True,
                "pan123_token": "tok",
                "tg_channels": "@BurstChan",
                "movie_target_dir_id": "200",
                "tv_target_dir_id": "100",
                "tg_max_pages_per_run": "5",
            }
        )
        self.assertEqual(self.plugin._tg_max_pages_per_run, 5)

        saved_urls: set[str] = set()

        fake_db = MagicMock()
        fake_db.get_record_by_link.return_value = None
        fake_db.has_link_processed.side_effect = lambda share_url="", fslink="": share_url in saved_urls
        fake_db.get_record_by_media_key.return_value = None
        fake_db.delete_records.return_value = 3

        def _record_save(**kwargs):
            if kwargs.get("share_url"):
                saved_urls.add(kwargs["share_url"])
            return 1

        fake_db.save_or_update_record.side_effect = _record_save
        self.plugin._db = fake_db
        self.plugin._watcher = MagicMock()
        self.plugin._client = MagicMock()

        def _mk_movie(name: str, key: str) -> str:
            return f"🎬 {name} (2025)\n🎭 类型：电影\n🔗 https://www.123pan.com/s/{key}"

        # 1. 首轮建立游标 1000
        self.plugin._client.save_share_link.return_value = (True, "1", "ok")
        self.plugin._watcher.fetch_channel_messages.return_value = [
            ("1000", _mk_movie("MovieZero", "key-000"))
        ]
        res1 = self.plugin.execute_check_all_channels()
        self.assertEqual(res1["stats"]["transferred"], 1)
        self.assertEqual(kv_store["tg_channel_cursors"]["burstchan"], 1000)

        # 2. 二轮遇到爆发新消息 1001(成功), 1002(转存失败), 1003(成功) -> 游标必须停在 1001 (1002-1)
        def _fail_key2(share_key, **kwargs):
            if share_key == "key-002":
                return False, None, "123 temp error"
            return True, f"fid_{share_key}", "ok"

        self.plugin._client.save_share_link.side_effect = _fail_key2
        self.plugin._watcher.fetch_channel_messages.return_value = [
            ("1001", _mk_movie("MovieOne", "key-001")),
            ("1002", _mk_movie("MovieTwo", "key-002")),
            ("1003", _mk_movie("MovieThree", "key-003")),
        ]
        res2 = self.plugin.execute_check_all_channels()
        self.assertEqual(self.plugin._watcher.fetch_channel_messages.call_args.kwargs["since_msg_id"], 1000)
        self.assertEqual(self.plugin._watcher.fetch_channel_messages.call_args.kwargs["max_pages"], 5)
        self.assertEqual(res2["stats"]["transferred"], 2)
        self.assertEqual(res2["stats"]["failed"], 1)
        self.assertEqual(kv_store["tg_channel_cursors"]["burstchan"], 1001)

        # 3. 三轮补抓：1002 恢复成功、1003 已被 link_hash 跳过 -> 游标顺畅推进到 1003
        self.plugin._client.save_share_link.side_effect = None
        self.plugin._client.save_share_link.return_value = (True, "99", "ok")
        self.plugin._watcher.fetch_channel_messages.return_value = [
            ("1002", _mk_movie("MovieTwo", "key-002")),
            ("1003", _mk_movie("MovieThree", "key-003")),
        ]
        res3 = self.plugin.execute_check_all_channels()
        self.assertEqual(self.plugin._watcher.fetch_channel_messages.call_args.kwargs["since_msg_id"], 1001)
        self.assertEqual(res3["stats"]["transferred"], 1)
        self.assertEqual(res3["stats"]["skipped"], 1)
        self.assertEqual(kv_store["tg_channel_cursors"]["burstchan"], 1003)

        # 4. 清理该频道记录时同步清除游标，确保重扫从 since_msg_id=0 重新拉取
        self.plugin._api_clear_records(channel="@BurstChan")
        self.assertNotIn("burstchan", kv_store["tg_channel_cursors"])
        self.plugin._watcher.fetch_channel_messages.return_value = []
        self.plugin.execute_check_all_channels()
        self.assertEqual(self.plugin._watcher.fetch_channel_messages.call_args.kwargs["since_msg_id"], 0)

    def test_manual_check_backfill_and_web_ui_backfill_button(self):
        """验证网页端历史回溯补漏按钮、/manual_check?backfill_pages=N 及 backfill_on_save 自动复位"""
        self.plugin.init_plugin(
            {
                "enabled": True,
                "pan123_token": "tok",
                "tg_channels": "@xx123pan",
                "tg_max_pages_per_run": 5,
            }
        )
        self.plugin._db = MagicMock()
        self.plugin._db.count_records.return_value = 0
        self.plugin._db.list_records.return_value = []
        self.plugin._db.list_channels.return_value = ["@xx123pan"]

        # 1. 验证详情页包含 ⏪ 回溯补抓最近 5 页 按钮及 manual_check backfill_pages=5 事件
        page = self.plugin.get_page()
        page_str = str(page)
        self.assertIn("⏪ 回溯补抓最近 5 页", page_str)
        self.assertIn("'backfill_pages': 5", page_str)

        # 2. 验证 _api_manual_check(backfill_pages=5) 严格返回 3 键信封且传入 kwargs
        with patch("pan123tgpilot.threading.Thread") as mock_thread:
            mock_inst = MagicMock()
            mock_thread.return_value = mock_inst
            res = self.plugin._api_manual_check(backfill_pages=5)
            self.assertTrue(res["success"])
            self.assertEqual(set(res.keys()), {"success", "message", "data"})
            self.assertEqual(res["data"]["backfill_pages"], 5)
            mock_thread.assert_called_once()
            self.assertEqual(mock_thread.call_args.kwargs["kwargs"], {"backfill_pages": 5})
            mock_inst.start.assert_called_once()

        # 3. 验证 execute_check_all_channels(backfill_pages=4) 调用 force_backfill=True, max_pages=4, since_msg_id=0
        self.plugin._watcher = MagicMock()
        self.plugin._watcher.fetch_channel_messages.return_value = []
        self.plugin._client = MagicMock()
        self.plugin.execute_check_all_channels(backfill_pages=4)
        self.plugin._watcher.fetch_channel_messages.assert_called_once_with(
            "@xx123pan",
            limit=100,
            since_msg_id=0,
            max_pages=4,
            stop_event=self.plugin._stop_event,
            force_backfill=True,
        )

        # 4. 验证 backfill_on_save=True 保存触发后自动复位为 False 并启动回溯线程
        self.plugin.update_config = MagicMock()
        with patch("pan123tgpilot.threading.Thread") as mock_thread2:
            mock_inst2 = MagicMock()
            mock_thread2.return_value = mock_inst2
            cfg = {
                "enabled": True,
                "pan123_token": "tok",
                "tg_max_pages_per_run": 6,
                "backfill_on_save": True,
            }
            self.plugin.init_plugin(cfg)
            self.assertFalse(cfg["backfill_on_save"])
            self.plugin.update_config.assert_called_once()
            self.assertEqual(mock_thread2.call_args.kwargs["kwargs"], {"backfill_pages": 6})
            mock_inst2.start.assert_called_once()

    def test_manual_parse_and_transfer_api_and_form_auto_reset(self):
        """验证手动粘贴分享链接与秒传码的 /manual_parse、/manual_transfer、详情页回执卡片及表单自动复位"""
        kv_store: dict = {}
        self.plugin.get_data = lambda k: kv_store.get(k)
        self.plugin.save_data = lambda k, v: kv_store.__setitem__(k, v)

        self.plugin.init_plugin(
            {
                "enabled": True,
                "pan123_token": "tok",
                "movie_target_dir_id": "1001",
                "tv_target_dir_id": "1002",
            }
        )
        self.plugin._client = MagicMock()
        self.plugin._client.inspect_share_tree.return_value = (
            True,
            {
                "host": "https://www.123pan.com",
                "share_key": "bare-key1",
                "share_pwd": "abcd",
                "root_items": [{"FileId": 1, "FileName": "测试剧 (2026)", "Type": 1}],
                "files": [
                    {
                        "rel_path": "测试剧 (2026)/S01E01.2160p.H265.mp4",
                        "name": "S01E01.2160p.H265.mp4",
                        "size": 3 * (1024 ** 3),
                        "etag": "e1",
                    },
                    {
                        "rel_path": "测试剧 (2026)/S01E02.2160p.H265.mp4",
                        "name": "S01E02.2160p.H265.mp4",
                        "size": 3 * (1024 ** 3),
                        "etag": "e2",
                    },
                ],
            },
            "",
        )
        self.plugin._client.save_share_link.return_value = (True, "5001", "ok")
        self.plugin._client.save_fslink.return_value = (True, "5002", "ok")
        self.plugin._db = MagicMock()
        self.plugin._db.get_record_by_link.return_value = None
        self.plugin._db.has_link_processed.return_value = False
        self.plugin._db.get_record_by_media_key.return_value = None
        self.plugin._db.count_records.return_value = 0
        self.plugin._db.list_records.return_value = []
        self.plugin._db.list_channels.return_value = []

        raw_batch = (
            "https://www.123pan.com/s/bare-key1?pwd=abcd\n"
            "123FSLinkV2$82467be2147f26532298438bf7015238#32855978205#流浪地球3 (2027).mkv"
        )

        # 1. /manual_parse 预览识别
        p_res = self.plugin._api_manual_parse(text=raw_batch)
        self.assertTrue(p_res["success"])
        self.assertEqual(set(p_res.keys()), {"success", "message", "data"})
        self.assertEqual(len(p_res["data"]["items"]), 2)
        self.assertEqual(p_res["data"]["items"][0]["title"], "测试剧")
        self.assertEqual(p_res["data"]["items"][0]["ep_tag"], "S01E01-E02")
        self.assertEqual(p_res["data"]["items"][0]["target_dir_id"], 1002)
        self.assertEqual(p_res["data"]["items"][1]["title"], "流浪地球3")
        self.assertEqual(p_res["data"]["items"][1]["target_dir_id"], 1001)

        # 2. /manual_transfer 正式转存 + 复用预取树 + 详情页回执展示
        t_res = self.plugin._api_manual_transfer(text=raw_batch)
        self.assertTrue(t_res["success"])
        self.assertEqual(set(t_res.keys()), {"success", "message", "data"})
        self.assertEqual(t_res["data"]["transferred"], 2)
        self.assertIn("prefetched_tree", self.plugin._client.save_share_link.call_args.kwargs)
        self.plugin._client.save_fslink.assert_called_once()

        page = self.plugin.get_page()
        self.assertEqual(len(page), 2)
        self.assertIn("手动识别转存完成", str(page[0]))
        self.plugin._api_clear_manual_result()
        self.assertEqual(kv_store.get("manual_transfer_last_result"), {})

        # 3. 配置表单一次性字段保存触发并自动复位
        self.plugin.update_config = MagicMock()
        with patch("pan123tgpilot.threading.Thread") as mock_thread:
            mock_inst = MagicMock()
            mock_thread.return_value = mock_inst
            cfg = {
                "enabled": True,
                "pan123_token": "tok",
                "manual_transfer_input": "https://www.123pan.com/s/bare-key1?pwd=abcd",
                "manual_transfer_media_type": "movie",
                "manual_transfer_dir_id": "9999",
                "manual_transfer_force": True,
            }
            self.plugin.init_plugin(cfg)
            self.assertEqual(cfg["manual_transfer_input"], "")
            self.assertEqual(cfg["manual_transfer_media_type"], "auto")
            self.assertEqual(cfg["manual_transfer_dir_id"], "")
            self.assertFalse(cfg["manual_transfer_force"])
            self.plugin.update_config.assert_called_once()
            mock_inst.start.assert_called_once()

    def test_subscribe_search_missing_episode_backfill_and_api(self):
        """验证订阅片名去已监控频道历史检索并精准补全缺失集数（如已有 E01/E02/E04、补齐 E03）"""
        kv_store: dict = {}
        self.plugin.get_data = lambda k: kv_store.get(k)
        self.plugin.save_data = lambda k, v: kv_store.__setitem__(k, v)

        self.plugin.init_plugin(
            {
                "enabled": True,
                "pan123_token": "tok",
                "tg_channels": "@regeng123",
                "tv_target_dir_id": "2002",
                "movie_target_dir_id": "2001",
                "subscribe_keywords": "谷雨",
                "subscribe_search_max_pages": 3,
            }
        )
        saved_keys = {"tv_谷雨_S01E01", "tv_谷雨_S01E02", "tv_谷雨_S01E04"}
        saved_urls = {"https://www.123pan.com/s/gy01-1111"}

        self.plugin._db = MagicMock()
        self.plugin._db.get_record_by_link.return_value = None
        self.plugin._db.has_link_processed.side_effect = lambda share_url="", fslink="": share_url in saved_urls
        self.plugin._db.get_record_by_media_key.side_effect = (
            lambda media_key="", **kw: {"id": 1, "media_key": media_key, "quality_score": 130}
            if media_key in saved_keys
            else None
        )
        self.plugin._db.count_records.return_value = 3
        self.plugin._db.list_records.return_value = []
        self.plugin._db.list_channels.return_value = ["@regeng123"]

        self.plugin._client = MagicMock()
        self.plugin._client.inspect_share_tree.return_value = (False, None, "skip")
        self.plugin._client.save_share_link.return_value = (True, "8003", "ok")

        self.plugin._watcher = MagicMock()
        self.plugin._watcher.search_channel_messages.return_value = [
            ("101", "📺 剧集：谷雨 (2026) S01E01\n🔗 https://www.123pan.com/s/gy01-1111"),
            ("103", "📺 剧集：谷雨 (2026) S01E03\n🔗 https://www.123pan.com/s/gy03-3333"),
            ("109", "🎬 路人电影 (2026)\n🎭 类型：电影\n📖 简介：提及谷雨\n🔗 https://www.123pan.com/s/other-9999"),
        ]

        res = self.plugin.execute_search_subscribes()
        self.assertTrue(res["success"])
        self.assertEqual(res["stats"]["transferred"], 1)
        self.assertEqual(res["stats"]["skipped"], 1)
        # 仅补全缺失的 E03，绝不误转存路人电影或重复转存 E01
        self.plugin._client.save_share_link.assert_called_once()
        self.assertEqual(self.plugin._client.save_share_link.call_args.kwargs["share_key"], "gy03-3333")

        # 验证 /search_subscribes API 与详情页按钮
        page = self.plugin.get_page()
        self.assertIn("🔍 检索订阅并补缺", str(page))
        with patch("pan123tgpilot.threading.Thread") as mock_thread:
            mock_inst = MagicMock()
            mock_thread.return_value = mock_inst
            api_res = self.plugin._api_search_subscribes()
            self.assertTrue(api_res["success"])
            self.assertEqual(set(api_res.keys()), {"success", "message", "data"})
            mock_inst.start.assert_called_once()

    def test_subscribe_search_season_query_and_22_cap_missing_episode_chase(self):
        """验证带季数规则优先携带 S01 检索，且命中 t.me/s 22 条上限截断时自动追搜缺失单集"""
        kv_store: dict = {}
        self.plugin.get_data = lambda k: kv_store.get(k)
        self.plugin.save_data = lambda k, v: kv_store.__setitem__(k, v)

        self.plugin.init_plugin(
            {
                "enabled": True,
                "pan123_token": "tok",
                "tg_channels": "@Pan123Movie",
                "tv_target_dir_id": "2002",
                "movie_target_dir_id": "2001",
                "subscribe_keywords": "后会友期 S01",
                "subscribe_search_max_pages": 5,
            }
        )
        saved_keys = {f"tv_后会友期_S01E{ep:02d}" for ep in range(7, 15)}
        saved_records = [
            {"media_title": f"后会友期 S01E{ep:02d}", "season": 1, "episode": ep, "status": "saved"}
            for ep in range(7, 15)
        ]

        self.plugin._db = MagicMock()
        self.plugin._db.get_record_by_link.return_value = None
        self.plugin._db.has_link_processed.return_value = False
        self.plugin._db.get_record_by_media_key.side_effect = (
            lambda media_key="", **kw: {"id": 1, "media_key": media_key, "quality_score": 130}
            if media_key in saved_keys
            else None
        )
        self.plugin._db.count_records.return_value = len(saved_records)
        self.plugin._db.list_records.return_value = saved_records
        self.plugin._db.list_channels.return_value = ["@Pan123Movie"]

        self.plugin._client = MagicMock()
        self.plugin._client.inspect_share_tree.return_value = (False, None, "skip")
        self.plugin._client.save_share_link.return_value = (True, "9001", "ok")

        # 模拟 t.me/s 单次搜索触及 20+ 条上限（仅返回 S01E07..E14 + 填充消息，漏掉 E01..E06）
        season_hits = [
            (str(2000 + ep), f"后会友期 (2026) S01 E{ep:02d}\n🔗 https://www.123pan.com/s/hhyq{ep:02d}-1111")
            for ep in range(7, 15)
        ] + [
            (str(3000 + i), f"路人剧{i} (2026) S01E01\n📖 简介：提及后会友期\n🔗 https://www.123pan.com/s/ns{i}-1111")
            for i in range(12)
        ]
        plain_hits = [
            (str(1000 + ep), f"后会友期 (2026) S00 E{ep:02d}\n🔗 https://www.123pan.com/s/s00e{ep:02d}-1111")
            for ep in range(1, 13)
        ] + season_hits[:10]

        queried_keywords: list[str] = []

        def fake_search(channel, keyword, max_pages=3, stop_event=None, page_delay=0.6):
            queried_keywords.append(keyword)
            if keyword == "后会友期 S01":
                return season_hits
            if keyword == "后会友期":
                return plain_hits
            if keyword == "后会友期 S01 E01":
                return [("169974", "后会友期 (2026) S01 E01\n🔗 https://www.123pan.com/s/key1-1111")]
            if keyword == "后会友期 S01 E02":
                return [("169975", "后会友期 (2026) S01 E02\n🔗 https://www.123pan.com/s/key2-1111")]
            return []

        self.plugin._watcher = MagicMock()
        self.plugin._watcher.search_channel_messages.side_effect = fake_search

        res = self.plugin.execute_search_subscribes()
        self.assertTrue(res["success"])
        self.assertEqual(queried_keywords[0], "后会友期 S01")
        self.assertIn("后会友期 S01 E01", queried_keywords)
        self.assertIn("后会友期 S01 E02", queried_keywords)
        self.assertEqual(res["stats"]["transferred"], 2)
        saved_keys_called = [
            call.kwargs["share_key"] for call in self.plugin._client.save_share_link.call_args_list
        ]
        self.assertEqual(saved_keys_called, ["key1-1111", "key2-1111"])

    def test_tg_remote_commands_sub_del_run(self):
        """验证 TG 远程命令 /pan123_sub、/pan123_sub_del、/pan123_sub_run 持久化和后台定向触发"""
        cmds = {c["cmd"]: c for c in self.plugin.get_command()}
        self.assertIn("/pan123_sub", cmds)
        self.assertIn("/pan123_sub_del", cmds)
        self.assertIn("/pan123_sub_run", cmds)

        self.plugin.init_plugin({"enabled": True, "pan123_token": "tok", "tg_channels": "@Pan123Movie"})
        self.plugin.update_config = MagicMock()
        self.plugin.post_message = MagicMock()

        # 1. /pan123_sub 添加订阅并后台定向补缺
        with patch("pan123tgpilot.threading.Thread") as mock_thread:
            mock_inst = MagicMock()
            mock_thread.return_value = mock_inst
            self.plugin.run_action(
                "pan123_tg_sub",
                {"arg_str": "后会友期 S01", "channel": "Telegram", "userid": "10086"},
            )
            self.plugin.update_config.assert_called_once()
            saved_cfg = self.plugin.update_config.call_args.args[0]
            self.assertIn("后会友期 S01", saved_cfg["subscribe_keywords"])
            self.plugin.post_message.assert_called()
            self.assertEqual(self.plugin.post_message.call_args.kwargs.get("userid"), "10086")
            mock_inst.start.assert_called_once()
            kwargs_t = mock_thread.call_args.kwargs["kwargs"]
            self.assertEqual(len(kwargs_t["target_rules"]), 1)
            self.assertEqual(kwargs_t["target_rules"][0]["keyword"], "后会友期")
            self.assertEqual(kwargs_t["reply_userid"], "10086")

        # 2. /pan123_sub 无参展示当前清单
        self.plugin.post_message.reset_mock()
        self.plugin.run_action("pan123_tg_sub", {"arg_str": "", "channel": "Telegram", "userid": "10086"})
        self.assertIn("后会友期 S01", self.plugin.post_message.call_args.kwargs.get("text", ""))

        # 3. /pan123_sub_del 移除订阅并持久化
        self.plugin.update_config.reset_mock()
        self.plugin.post_message.reset_mock()
        self.plugin.run_action("pan123_tg_sub_del", {"arg_str": "后会友期", "channel": "Telegram", "userid": "10086"})
        self.plugin.update_config.assert_called_once()
        self.assertEqual(self.plugin.update_config.call_args.args[0]["subscribe_keywords"], "")
        self.assertIn("已移除", self.plugin.post_message.call_args.kwargs.get("text", ""))

        # 4. /pan123_sub_run 触发全量订阅检索
        self.plugin.post_message.reset_mock()
        with patch("pan123tgpilot.threading.Thread") as mock_thread:
            mock_inst = MagicMock()
            mock_thread.return_value = mock_inst
            self.plugin.run_action("pan123_tg_sub_run", {"channel": "Telegram", "userid": "10086"})
            mock_inst.start.assert_called_once()
            self.assertEqual(mock_thread.call_args.kwargs["kwargs"]["reply_channel"], "Telegram")

    def test_long_drama_collection_priority_and_negative_cache(self):
        """验证触及 22 条上限时优先检索全集/合集打包帖，且空结果集数写入 24h 负缓存不重复请求"""
        kv_store: dict = {}
        self.plugin.get_data = lambda k: kv_store.get(k)
        self.plugin.save_data = lambda k, v: kv_store.__setitem__(k, v)

        self.plugin.init_plugin(
            {
                "enabled": True,
                "pan123_token": "tok",
                "tg_channels": "@Pan123Movie",
                "tv_target_dir_id": "2002",
                "movie_target_dir_id": "2001",
                "subscribe_keywords": "长剧测试 S01",
                "subscribe_chase_limit": 5,
            }
        )
        saved_keys = {"tv_长剧测试_S01E05"}
        saved_records = [{"media_title": "长剧测试 S01E05", "season": 1, "episode": 5, "status": "saved"}]

        self.plugin._db = MagicMock()
        self.plugin._db.get_record_by_link.return_value = None
        self.plugin._db.has_link_processed.return_value = False
        self.plugin._db.get_record_by_media_key.side_effect = (
            lambda media_key="", **kw: {"id": 1, "media_key": media_key, "quality_score": 130}
            if media_key in saved_keys
            else None
        )
        self.plugin._db.count_records.return_value = 1
        self.plugin._db.list_records.return_value = saved_records
        self.plugin._db.list_channels.return_value = ["@Pan123Movie"]

        self.plugin._client = MagicMock()
        self.plugin._client.inspect_share_tree.return_value = (False, None, "skip")
        self.plugin._client.save_share_link.return_value = (True, "9500", "ok")

        # 20 条上限结果仅包含 E05；全集帖覆盖 E01-E03；E04 频道内不存在（触发 24h 负缓存）
        cap_hits = [
            ("5001", "长剧测试 (2026) S01 E05\n🔗 https://www.123pan.com/s/cj05-1111")
        ] + [
            (str(5100 + i), f"无关剧{i} (2026) S01E01\n📖 简介：提及长剧测试\n🔗 https://www.123pan.com/s/x{i}-1111")
            for i in range(19)
        ]

        queried: list[str] = []

        def fake_search(channel, keyword, max_pages=3, stop_event=None, page_delay=0.6):
            queried.append(keyword)
            if keyword in ("长剧测试 S01", "长剧测试"):
                return cap_hits
            if keyword == "长剧测试 全集":
                return [("6001", "长剧测试 (2026) S01E01-E03\n🔗 https://www.123pan.com/s/cjpack-1111")]
            return []

        self.plugin._watcher = MagicMock()
        self.plugin._watcher.search_channel_messages.side_effect = fake_search

        res1 = self.plugin.execute_search_subscribes()
        self.assertTrue(res1["success"])
        self.assertEqual(res1["stats"]["transferred"], 1)
        self.assertIn("长剧测试 全集", queried)
        # E01-E03 已被全集帖覆盖，不应再单独追搜 E01/E02/E03，仅追搜未命中的 E04
        self.assertNotIn("长剧测试 S01 E01", queried)
        self.assertIn("长剧测试 S01 E04", queried)

        # 第二轮执行：E04 已在 24h 负缓存中，不应再次追搜 E04
        queried.clear()
        self.plugin.execute_search_subscribes()
        self.assertNotIn("长剧测试 S01 E04", queried)


if __name__ == "__main__":
    unittest.main()
