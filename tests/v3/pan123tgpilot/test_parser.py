import sys
from pathlib import Path
import unittest

plugins_v3_dir = Path(__file__).resolve().parents[3] / "plugins.v3"
if str(plugins_v3_dir) not in sys.path:
    sys.path.insert(0, str(plugins_v3_dir))

from pan123tgpilot.parser import TgMessageParser


class TestTgMessageParser(unittest.TestCase):
    def setUp(self):
        self.parser = TgMessageParser()

    def test_parse_example_1_tv_share(self):
        msg = """
🎬 斗破苍穹 (2017)
🎭 类型：剧集
⭐ TMDB评分：8.0/10
🍅 豆瓣评分：5.5
🖥 画质：
📹 视频：
💬 字幕：简中（内嵌）
📦 大小：1.20GB
👤 分享：匿名
S05E217 4K WEB-DL H.265 10bit 25fps [国语][内嵌简中字幕]
🔗 链接：[123网盘](https://www.123pan.com/s/7Tx1jv-8e4tv?pwd=xoxo#)
📖 简介：
萧炎曾是家族里公认的斗气天才，年仅11岁便已经抵达了常人穷尽一生都无法修炼到的境界。
        """
        parsed = self.parser.parse(msg)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["title"], "斗破苍穹")
        self.assertEqual(parsed["year"], "2017")
        self.assertEqual(parsed["media_type"], "tv")
        self.assertEqual(parsed["season"], 5)
        self.assertEqual(parsed["episode"], 217)
        self.assertEqual(parsed["ep_tag"], "S05E217")
        self.assertEqual(parsed["resolution"], "2160p")
        self.assertEqual(parsed["codec"], "H.265")
        self.assertEqual(parsed["share_key"], "7Tx1jv-8e4tv")
        self.assertEqual(parsed["share_pwd"], "xoxo")
        self.assertAlmostEqual(parsed["file_size"] / (1024 ** 3), 1.20, delta=0.1)

    def test_parse_example_2_movie_fslink(self):
        msg = """
八仙！ (2026)
🏷️标签 : #八仙 #喜剧 #动画 #奇幻 #冒险
📺类型 : 国漫
📅首播 : 2026-07-10
⭐评分 : TMDB: [8.0](https://www.themoviedb.org/movie/1633056) | 豆瓣: [8.2](https://movie.douban.com/subject/36882191/)
🆔TMDB : [1633056](https://www.themoviedb.org/movie/1633056)
📝简介 : “八仙”在成仙和成功之间选择了“成团”，在搞钱和搞事业之间选择了“搞事情”？！
🖼️版本 : 2160p.WEB-DL.H.265.DoVi.10bit.60fps.DTS 5.1
💾体积 : 30.60 GB
🔗分享链接 : 123FSLinkV2$82467be2147f26532298438bf7015238#32855978205#八仙！ (2026) - 2160p.WEB-DL.DoVi.H.265.10-bit.60fps.HQ.DTS 5.1 {tmdb-1633056}.mkv
        """
        parsed = self.parser.parse(msg)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["title"], "八仙！")
        self.assertEqual(parsed["year"], "2026")
        self.assertEqual(parsed["tmdb_id"], "1633056")
        self.assertEqual(parsed["media_type"], "movie")
        self.assertEqual(parsed["resolution"], "2160p")
        self.assertEqual(parsed["codec"], "H.265")
        self.assertEqual(parsed["dovi_hdr"], "DoVi")
        self.assertIn("123FSLinkV2", parsed["fslink"])
        self.assertEqual(parsed["fs_etag"], "82467be2147f26532298438bf7015238")
        self.assertEqual(parsed["fs_size"], 32855978205)
        self.assertEqual(parsed["fs_filename"], "八仙！ (2026) - 2160p.WEB-DL.DoVi.H.265.10-bit.60fps.HQ.DTS 5.1 {tmdb-1633056}.mkv")
        self.assertTrue(parsed["fs_filename"].endswith(".mkv"))
        self.assertEqual(parsed["media_key"], "movie_八仙_2026")

    def test_parse_fslink_with_trailing_punctuation(self):
        msg = "🔗分享链接 : 123FSLinkV2$82467be2147f26532298438bf7015238#32855978205#八仙！ (2026) - 2160p.WEB-DL.DoVi.H.265.10-bit.60fps.HQ.DTS 5.1 {tmdb-1633056}.mkv。"
        parsed = self.parser.parse(msg)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["fs_filename"], "八仙！ (2026) - 2160p.WEB-DL.DoVi.H.265.10-bit.60fps.HQ.DTS 5.1 {tmdb-1633056}.mkv")
        self.assertTrue(parsed["fs_filename"].endswith(".mkv"))

    def test_parse_movie_without_link_returns_none(self):
        msg = "这是一个普通文本通知，没有 123 分享或秒传链接。"
        parsed = self.parser.parse(msg)
        self.assertIsNone(parsed)

    def test_parse_alternate_123pan_share_domains_and_title_prefix(self):
        """验证 @regeng123 / @yun123pan 常用的 123865.com / 123912.com / 123952.com 等分流域名与「名称：」标题前缀"""
        for domain in ("www.123865.com", "www.123912.com", "www.123952.com", "www.123592.com", "123685.com"):
            msg = f"""
名称：《仙逆》 (2023) 更新至第82集
类型：剧集 / 动画
画质：4K 2160p H.265 DoVi
链接：https://{domain}/s/AbCdEf-1234?pwd=abcd
            """
            parsed = self.parser.parse(msg, msg_id="88", channel="@regeng123")
            self.assertIsNotNone(parsed, f"Failed to parse domain {domain}")
            self.assertEqual(parsed["title"], "仙逆")
            self.assertEqual(parsed["year"], "2023")
            self.assertEqual(parsed["media_type"], "tv")
            self.assertEqual(parsed["share_key"], "AbCdEf-1234")
            self.assertEqual(parsed["share_pwd"], "abcd")

    def test_parse_regeng123_guyu_and_zheyueliang(self):
        """验证 @regeng123 频道格式：📺 剧集：谷雨 (2026) S01E06 及无括号年份但含 📅 播出日期 的剧集：折月亮"""
        msg_guyu = """📺 剧集：谷雨 (2026) S01E06
📝 简介：
鹏州市一著名集团公司的财务人员，在电梯井“意外”坠亡了。她生前的最后联人——服装企业老板闫平安对此感到了极度恐慌。刑警出身的闫平安凭借直觉和经验，认定这场意外是该集团总裁何东平，对其二人展开灭口的信号……面对如困兽般的绝境，闫平安九死一生地逃到北京，寻找时任国税总局稽查处处长的旧识欧阳旭，希望...
⭐️ TMDB评分：[9.0/10](https://www.themoviedb.org/tv/279155)
📅 播出日期：2026-11-06
🗂 分类：国产剧集
🏷 类型：#谷雨 #剧情
🎞 版本：2160p Dolby Vision HQ WEB-DL H.265 AAC
💾 体积：5.29 GB
🔗 链接：[点击保存到123云盘](https://www.123865.com/s/Oqtgvd-d5i3h?pwd=YSRG)"""

        parsed = self.parser.parse(msg_guyu, msg_id="101", channel="@regeng123")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["title"], "谷雨")
        self.assertEqual(parsed["year"], "2026")
        self.assertEqual(parsed["tmdb_id"], "279155")
        self.assertEqual(parsed["media_type"], "tv")
        self.assertEqual(parsed["season"], 1)
        self.assertEqual(parsed["episode"], 6)
        self.assertEqual(parsed["ep_tag"], "S01E06")
        self.assertEqual(parsed["display_title"], "谷雨 S01E06")
        self.assertEqual(parsed["media_title"], "谷雨 S01E06")
        self.assertEqual(parsed["resolution"], "2160p")
        self.assertEqual(parsed["dovi_hdr"], "DoVi")
        self.assertEqual(parsed["codec"], "H.265")
        self.assertEqual(parsed["share_key"], "Oqtgvd-d5i3h")
        self.assertEqual(parsed["share_pwd"], "YSRG")

        # 测试首行无括号年份（📺 剧集：折月亮），通过 📅 播出日期：2026-11-06 提取年份并剥离「剧集：」前缀
        msg_zheyueliang = """📺 剧集：折月亮
📅 播出日期：2026-11-06
🗂 分类：国产剧集
🎞 版本：2160p WEB-DL H.265
🔗 链接：[点击保存到123云盘](https://www.123865.com/s/Oqtgvd-f2n3h?pwd=YSRG)"""
        parsed2 = self.parser.parse(msg_zheyueliang, msg_id="102", channel="@regeng123")
        self.assertIsNotNone(parsed2)
        self.assertEqual(parsed2["title"], "折月亮")
        self.assertEqual(parsed2["display_title"], "折月亮 S01")
        self.assertEqual(parsed2["year"], "2026")
        self.assertEqual(parsed2["media_type"], "tv")
        self.assertEqual(parsed2["share_key"], "Oqtgvd-f2n3h")

    def test_parse_yun123pan_share_domain_and_episode_range(self):
        """验证 @yun123pan 频道的 *.share.123pan.cn/123pan/<key> 链接格式与 📼 集数：E01-E04 集数范围"""
        msg_yun = """🎬 名称：玫瑰战争 (2026)
📁 类型：国产剧集
🖥️ 画质：2160p
🎥 视频：WEB-DL.HDR.H.265
🔊 音频：DDP 5.1
📦 大小：18.3 GB
📼 集数：E01-E04
🔄 状态：更新中

🔗 链接：
https://1840976528.share.123pan.cn/123pan/cHCOTd-RLSP"""
        parsed = self.parser.parse(msg_yun, msg_id="201", channel="@yun123pan")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["title"], "玫瑰战争")
        self.assertEqual(parsed["display_title"], "玫瑰战争 S01E01-E04")
        self.assertEqual(parsed["media_title"], "玫瑰战争 S01E01-E04")
        self.assertEqual(parsed["year"], "2026")
        self.assertEqual(parsed["media_type"], "tv")
        self.assertEqual(parsed["season"], 1)
        self.assertEqual(parsed["episode"], 4)
        self.assertEqual(parsed["ep_tag"], "S01E01-E04")
        self.assertEqual(parsed["media_key"], "tv_玫瑰战争_S01E01-E04")
        self.assertEqual(parsed["resolution"], "2160p")
        self.assertEqual(parsed["codec"], "H.265")
        self.assertEqual(parsed["dovi_hdr"], "HDR")
        self.assertEqual(parsed["share_key"], "cHCOTd-RLSP")
        self.assertEqual(parsed["share_url"], "https://1840976528.share.123pan.cn/123pan/cHCOTd-RLSP")

    def test_parse_odyssey_movie_never_recognized_as_tv(self):
        """
        验证电影《奥德赛 (2026)》具备 TMDB movie 与「📺类型 : 欧美电影」特征，
        100% 判定为 movie，绝不误带 S01E05 等季集标识。
        """
        msg_odyssey = """奥德赛 (2026)
🏷️标签 : #奥德赛 #冒险 #动作 #奇幻
📺类型 : 欧美电影
📅首播 : 2026-07-15
⭐评分 : TMDB: [8.0](https://www.themoviedb.org/movie/1368337) | 豆瓣: [8.6](https://movie.douban.com/subject/36808876/)
🆔TMDB : [1368337](https://www.themoviedb.org/movie/1368337)
📝简介 : 改编自荷马史诗《奥德赛》。特洛伊战争结束后，伊萨卡国王奥德修斯历经艰险、踏上漫长归乡之旅。
🖼️版本 : 2160p.Blu-ray.H.265.HDR10.10bit.24fps.DTS-HD MA 5.1
💾体积 : 82.19 GB
🔗分享链接 : 123FSLinkV2$8cea83224545651bb8ad54ea015c0801#88246460648#奥德赛 (2026) - 2160p.Ultra HD BluRay.Remux.HDR10.H.265.10-bit.24fps.DTS-HD MA 5.1 {tmdb-1368337}.mkv"""
        parsed = self.parser.parse(msg_odyssey, msg_id="301", channel="@regeng123")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["title"], "奥德赛")
        self.assertEqual(parsed["display_title"], "奥德赛")
        self.assertEqual(parsed["media_title"], "奥德赛")
        self.assertEqual(parsed["media_type"], "movie")
        self.assertEqual(parsed["ep_tag"], "")
        self.assertIsNone(parsed["season"])
        self.assertIsNone(parsed["episode"])
        self.assertEqual(parsed["media_key"], "movie_奥德赛_2026")
        self.assertEqual(parsed["resolution"], "2160p")
        self.assertEqual(parsed["dovi_hdr"], "HDR")

    def test_movie_with_polluted_reply_text_remains_movie(self):
        """验证即使用户消息中混入了历史回复引用或弱匹配数字 (如提及第5部、或带 S01E05 字符串)，只要明确为电影即锁定 movie"""
        polluted_msg = """奥德赛 (2026)
📺类型 : 欧美电影
⭐评分 : TMDB: [8.0](https://www.themoviedb.org/movie/1368337)
📝简介 : 这是第5部史诗大作，前篇曾有 S01E05 特别记录。
🔗分享链接 : 123FSLinkV2$8cea83224545651bb8ad54ea015c0801#88246460648#奥德赛.mkv"""
        parsed = self.parser.parse(polluted_msg)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["media_type"], "movie")
        self.assertEqual(parsed["display_title"], "奥德赛")
        self.assertEqual(parsed["ep_tag"], "")

    def test_parse_ep_range_variants_and_boundaries(self):
        """验证 SXXEXX-EXX 各种格式、ep_start/ep_end 计算及异常区间边界校验"""
        # 1. 用户真实反馈样本：今天是太阳雨 E01-E20
        msg_sun = """🎬 名称：今天是太阳雨 (2026)
📁 类型：国产剧集
🖥️ 画质：2160p
🎥 视频：WEB-DL.H.264
🔊 音频：AAC
📦 大小：95.8 GB
📼 集数：E01-E20
🔄 状态：更新中

🔗 链接：
https://1840976528.share.123pan.cn/123pan/cHCOTd-jKjP"""
        p1 = self.parser.parse(msg_sun, msg_id="401", channel="@yun123pan")
        self.assertIsNotNone(p1)
        self.assertEqual(p1["media_type"], "tv")
        self.assertEqual(p1["display_title"], "今天是太阳雨 S01E01-E20")
        self.assertEqual(p1["season"], 1)
        self.assertEqual(p1["ep_start"], 1)
        self.assertEqual(p1["ep_end"], 20)
        self.assertEqual(p1["episode"], 20)
        self.assertTrue(p1["is_ep_range"])
        self.assertEqual(p1["ep_tag"], "S01E01-E20")

        # 2. 多种 SXXEXX-EXX 格式 (S02E01-S02E12 / S01E01-20 / 1-20集)
        for ep_str, exp_tag, exp_s, exp_e2 in [
            ("S02E01-S02E12", "S02E01-E12", 2, 12),
            ("S01E01-20", "S01E01-E20", 1, 20),
            ("S03 E05 - E18", "S03E05-E18", 3, 18),
            ("1-20集", "S01E01-E20", 1, 20),
        ]:
            m = f"名称：测试剧集 (2026)\n类型：剧集\n{ep_str}\n链接：https://www.123pan.com/s/AbCd-1234"
            res = self.parser.parse(m)
            self.assertEqual(res["ep_tag"], exp_tag, ep_str)
            self.assertEqual(res["season"], exp_s, ep_str)
            self.assertEqual(res["ep_end"], exp_e2, ep_str)

        # 3. 跨季 S01E01-S02E10 不应被错误合并为 S01E01-E10
        m_cross = "名称：跨季剧 (2026)\n类型：剧集\nS01E01-S02E10\n链接：https://www.123pan.com/s/AbCd-1235"
        res_cross = self.parser.parse(m_cross)
        self.assertEqual(res_cross["ep_tag"], "S01E01")

        # 4. parse_ep_range 辅助函数校验
        self.assertEqual(self.parser.parse_ep_range("今天是太阳雨 S01E01-E17"), (1, 1, 17, True))
        self.assertEqual(self.parser.parse_ep_range("S01E05"), (1, 5, 5, False))
        self.assertEqual(self.parser.parse_ep_range("S02"), (2, None, None, False))
        self.assertEqual(self.parser.parse_ep_range("S01-S06"), (1, None, None, True))

    def test_parse_beijing_women_channel_style(self):
        """验证新版频道格式（🎭 类型 / ⭐ 评分 / 🖥 画质 / 📹 视频 / 📦 大小 / 多行简介 / Markdown链接）解析准确"""
        msg = """🎬 北京女子图鉴 (2018)
🎭 类型：剧集
⭐ TMDB评分：5.5/10
🍅 豆瓣评分：6.2
🖥 画质：2160p
📹 视频：WEB-DL.H.265
💬 字幕：简中（内嵌）
📦 大小：92.89GB
👤 分享：匿名
S01 4K WEB-DL [国语][内嵌简中字幕]
🔗 链接：[123网盘](https://www.123pan.com/s/kyeA-kBV7v?pwd=t00N#)
📖 简介：
讲述了在北京打拼的职业女性的故事。她们被现实包裹，被压力、责任所困扰，她们也不断用青春的激情、倔强的个性、不屈的进取心去努力营造、交织出一片励志的天空。这是一本实用的现代都市女子的最新解读手册。
🏷 标签：#北京女子图鉴 #剧情"""
        parsed = self.parser.parse(msg)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["title"], "北京女子图鉴")
        self.assertEqual(parsed["year"], "2018")
        self.assertEqual(parsed["media_type"], "tv")
        self.assertEqual(parsed["season"], 1)
        self.assertEqual(parsed["ep_tag"], "S01")
        self.assertEqual(parsed["resolution"], "2160p")
        self.assertEqual(parsed["codec"], "H.265")
        self.assertEqual(parsed["share_key"], "kyeA-kBV7v")
        self.assertEqual(parsed["share_pwd"], "t00N")
        self.assertGreater(parsed["file_size"], 90 * (1024 ** 3))
        self.assertGreaterEqual(parsed["quality_score"], 130)

    def test_noise_isolation_ignores_synopsis_and_url_digits(self):
        """验证简介正文或链接参数中的 Sxx/Exx/第X季/第X集 噪声不会污染媒体类型和季集判定"""
        movie_msg = """🎬 测试电影 (2025)
🎭 类型：电影
🖥 画质：2160p
📹 视频：WEB-DL.H.265
📦 大小：15.5GB
🔗 链接：[123网盘](https://www.123pan.com/s/test-S02E08?pwd=E09A#)
📖 简介：
该片讲述了第2季第3集提到的历史档案，主人公曾在 S02E05 行动中获救，并非 720p 电视剪辑版。
🏷 标签：#测试电影 #悬疑"""
        p_movie = self.parser.parse(movie_msg)
        self.assertIsNotNone(p_movie)
        self.assertEqual(p_movie["media_type"], "movie")
        self.assertEqual(p_movie["ep_tag"], "")
        self.assertEqual(p_movie["resolution"], "2160p")

        tv_msg = """🎬 迷雾追踪 (2024)
🎭 类型：剧集
📦 大小：20.0GB
S01 1080p WEB-DL H.265
🔗 链接：https://www.123pan.com/s/test-E08S03?pwd=E02B
📖 简介：故事延续了第3季第12集以及 S04E01 的悬念设定。"""
        p_tv = self.parser.parse(tv_msg)
        self.assertIsNotNone(p_tv)
        self.assertEqual(p_tv["media_type"], "tv")
        self.assertEqual(p_tv["season"], 1)
        self.assertIsNone(p_tv["episode"])
        self.assertEqual(p_tv["ep_tag"], "S01")

    def test_parse_multi_season_range(self):
        """验证多季合并分享 (S1-S6 / 第1-6季) 标准化为 S01-S06"""
        msg1 = """📺 爸爸去哪儿 (2013)
🎭 类型：剧集
S1-S6 1080p H.265
🔗 https://www.123865.com/s/h0CtTd-OPZgv"""
        p1 = self.parser.parse(msg1)
        self.assertIsNotNone(p1)
        self.assertEqual(p1["media_type"], "tv")
        self.assertEqual(p1["ep_tag"], "S01-S06")
        self.assertEqual(p1["season"], 1)
        self.assertEqual(self.parser.parse_ep_range(p1["ep_tag"]), (1, None, None, True))

        msg2 = """📺 爸爸去哪儿全集 (2013)
第1-6季 1080p
🔗 https://www.123865.com/s/AbCdEf-12345"""
        p2 = self.parser.parse(msg2)
        self.assertIsNotNone(p2)
        self.assertEqual(p2["media_type"], "tv")
        self.assertEqual(p2["ep_tag"], "S01-S06")

    def test_percent_encoded_utf8_never_matches_episode(self):
        """验证原始 Markdown/文本中出现 UTF-8 百分号编码 %E4/%E5/%E6 时不会误判为 E04/E05/E06"""
        for label, ch_url in [
            ("北京女子图鉴", "?q=%23%E5%8C%97%E4%BA%AC%E5%A5%B3%E5%AD%90%E5%9B%BE%E9%89%B4"),
            ("暴风眼", "?q=%23%E6%9A%B4%E9%A3%8E%E7%9C%BC"),
            ("伴君如伴舞", "?q=%23%E4%BC%B4%E5%90%9B%E5%A6%82%E4%BC%B4%E8%88%9E"),
        ]:
            msg = f"""🎬 [#{label}]({ch_url}) (2025)
🎭 类型：剧集
S01 2160p H.265
🔗 链接：[123网盘](https://www.123pan.com/s/test-1111?pwd=abcd#)"""
            parsed = self.parser.parse(msg)
            self.assertIsNotNone(parsed, label)
            self.assertEqual(parsed["title"], label)
            self.assertEqual(parsed["ep_tag"], "S01", label)
            self.assertIsNone(parsed["episode"], label)

    def test_title_containing_meta_words_and_never_picks_tmdb_line(self):
        """验证片名包含「大小/密码/状态」等字段词时不会被误跳过，且 🆔TMDB 行永远不会沦为主标题"""
        msg = """弱气MAX的大小姐、居然接受了铁腕未婚夫的赌约 (2026) S01 E07
🏷️标签 : #弱气MAX的大小姐居然接受了铁腕未婚夫的赌约 #动画 #喜剧 #Sci-Fi & Fantasy
📺类型 : 日漫
📅首播 : 2026-10-04
⭐评分 : 暂无评分
🆔TMDB : [303060](https://www.themoviedb.org/tv/303060)
📝简介 : 一个平凡的研究生，转生成了乙女游戏里的路人恶役千金——皮娅。
🖼️版本 : 1080p.Baha.WEB-DL.H.264.SDR.8bit.24fps.AAC 2.0
💾体积 : 0.33 GB
🔗分享链接 : 123FSLinkV2$7d64ef2e8ce2ce83d36d027231eb2d0a#353215672#弱气MAX的大小姐、居然接受了铁腕未婚夫的赌约.2026.S01E07.第7集.1080p.Baha.WEB-DL.SDR.H.264.8-bit.24fps.AAC 2.0 {tmdb-303060}.mp4"""
        parsed = self.parser.parse(msg, msg_id="501", channel="@Pan123Movie")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["title"], "弱气MAX的大小姐、居然接受了铁腕未婚夫的赌约")
        self.assertEqual(parsed["year"], "2026")
        self.assertEqual(parsed["media_type"], "tv")
        self.assertEqual(parsed["ep_tag"], "S01E07")
        self.assertEqual(parsed["display_title"], "弱气MAX的大小姐、居然接受了铁腕未婚夫的赌约 S01E07")
        self.assertEqual(parsed["tmdb_id"], "303060")

        # 含 "密码"、"状态" 字样片名验证
        for kw_title, yr in [("达芬奇密码", "2006"), ("无敌状态", "2025")]:
            p_kw = self.parser.parse(f"{kw_title} ({yr})\n🎭 类型：电影\n🔗 https://www.123pan.com/s/test-kw01")
            self.assertIsNotNone(p_kw)
            self.assertEqual(p_kw["title"], kw_title)
            self.assertEqual(p_kw["year"], yr)

        # 无标题行仅有 TMDB 行 + 点分隔秒传文件名：必须走 fallback_filename，绝不采纳 🆔TMDB 行
        msg_no_title = """🆔TMDB : [303060](https://www.themoviedb.org/tv/303060)
🔗分享链接 : 123FSLinkV2$7d64ef2e8ce2ce83d36d027231eb2d0a#353215672#弱气MAX的大小姐.2026.S01E07.1080p.mp4"""
        p_fb = self.parser.parse(msg_no_title)
        self.assertIsNotNone(p_fb)
        self.assertEqual(p_fb["title"], "弱气MAX的大小姐")
        self.assertEqual(p_fb["year"], "2026")

    def test_split_manual_inputs_and_subscribe_rules(self):
        """验证手动粘贴内容智能拆分（完整文案/多行裸链接+提取码/秒传码）及片名订阅规则解析与精确匹配"""
        full_post = """🎬 八仙！ (2026)
🎭 类型：电影
🔗 https://www.123pan.com/s/bx01-1111"""
        self.assertEqual(self.parser.split_manual_inputs(full_post), [full_post])

        batch_text = """https://www.123pan.com/s/a111-1111
提取码：abcd
123FSLinkV2$82467be2147f26532298438bf7015238#32855978205#流浪地球3 (2027).mkv
https://www.123865.com/s/b222-2222?pwd=efgh"""
        parts = self.parser.split_manual_inputs(batch_text)
        self.assertEqual(len(parts), 3)
        self.assertIn("提取码：abcd", parts[0])
        self.assertTrue(parts[1].startswith("123FSLinkV2$"))
        self.assertIn("b222-2222", parts[2])

        # 订阅规则解析
        r1 = self.parser.parse_subscribe_rule("谷雨")
        self.assertEqual(r1["keyword"], "谷雨")
        self.assertIsNone(r1["season"])
        r2 = self.parser.parse_subscribe_rule("庆余年 S02")
        self.assertEqual(r2["keyword"], "庆余年")
        self.assertEqual(r2["season"], 2)
        r3 = self.parser.parse_subscribe_rule("折月亮 S01E03-E08")
        self.assertEqual(r3["keyword"], "折月亮")
        self.assertEqual((r3["season"], r3["ep_start"], r3["ep_end"]), (1, 3, 8))

        # 精准匹配验证：拒绝简介顺带提及，只匹配真实片名 + 季集区间
        p_guyu_e03 = self.parser.parse("📺 剧集：谷雨 (2026) S01E03\n🔗 https://www.123pan.com/s/gy03-1111")
        p_other = self.parser.parse(
            "🎬 路人电影 (2026)\n🎭 类型：电影\n📖 简介：主角在谷雨时节出发\n🔗 https://www.123pan.com/s/ot01-1111"
        )
        self.assertTrue(self.parser.matches_subscribe_rule(p_guyu_e03, r1))
        self.assertFalse(self.parser.matches_subscribe_rule(p_other, r1))

        p_zyl_e05 = self.parser.parse("📺 折月亮 (2026) S01E05\n🔗 https://www.123pan.com/s/zyl5-1111")
        p_zyl_e10 = self.parser.parse("📺 折月亮 (2026) S01E10\n🔗 https://www.123pan.com/s/zyl10-1111")
        self.assertTrue(self.parser.matches_subscribe_rule(p_zyl_e05, r3))
        self.assertFalse(self.parser.matches_subscribe_rule(p_zyl_e10, r3))

    def test_build_subscribe_search_queries_and_extract_covered_episodes(self):
        """验证多级订阅检索词构造（带季数优先、单集精准、纯片名兜底）及集数提取"""
        r_season = self.parser.parse_subscribe_rule("后会友期 S01")
        self.assertEqual(
            self.parser.build_subscribe_search_queries(r_season),
            ["后会友期 S01", "后会友期"],
        )
        r_ep = self.parser.parse_subscribe_rule("后会友期 S01E03")
        self.assertEqual(
            self.parser.build_subscribe_search_queries(r_ep),
            ["后会友期 S01 E03", "后会友期 S01E03", "后会友期 S01", "后会友期"],
        )
        r_plain = self.parser.parse_subscribe_rule("谷雨")
        self.assertEqual(self.parser.build_subscribe_search_queries(r_plain), ["谷雨"])

        # 单集、区间集、DB 记录兜底与季数过滤
        self.assertEqual(
            self.parser.extract_covered_episodes({"season": 1, "episode": 7}, target_season=1),
            {7},
        )
        self.assertEqual(
            self.parser.extract_covered_episodes({"season": 1, "ep_start": 1, "ep_end": 4}, target_season=1),
            {1, 2, 3, 4},
        )
        self.assertEqual(
            self.parser.extract_covered_episodes({"media_title": "后会友期 S01E09-E10"}, target_season=1),
            {9, 10},
        )
        self.assertEqual(
            self.parser.extract_covered_episodes({"season": 0, "episode": 5}, target_season=1),
            set(),
        )
        # 3 位数长剧集号支持（>500 集）与格式构造
        self.assertEqual(
            self.parser.extract_covered_episodes({"media_title": "海贼王 S01E100-E120"}, target_season=1),
            set(range(100, 121)),
        )
        self.assertEqual(
            self.parser.extract_covered_episodes({"season": 1, "episode": 850}, target_season=1),
            {850},
        )
        self.assertEqual(
            self.parser.format_episode_queries("后会友期", 1, 5),
            ["后会友期 S01 E05", "后会友期 S01E05"],
        )
        self.assertEqual(
            self.parser.format_episode_queries("海贼王", 1, 120),
            ["海贼王 S01 E120", "海贼王 S01E120", "海贼王 第120集"],
        )


if __name__ == "__main__":
    unittest.main()
