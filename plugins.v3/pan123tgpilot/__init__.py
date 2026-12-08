"""
123云盘TG转存助手 (Pan123TgPilot) - MoviePilot V3 插件入口
支持 Telegram 影视频道消息自动监听、电影与剧集智能分流转存、123秒传/分享链接适配与画质洗版升级
"""

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Optional

try:
    from app.sdk.plugin import _PluginBase
except ImportError:
    class _PluginBase:
        def __init__(self):
            pass

try:
    from app.sdk.logging import logger
except ImportError:
    class DummyLogger:
        def info(self, *args, **kwargs): pass
        def warning(self, *args, **kwargs): pass
        def error(self, *args, **kwargs): pass
        def debug(self, *args, **kwargs): pass
    logger = DummyLogger()  # type: ignore

try:
    from app.schemas.types import EventType
except ImportError:
    try:
        from app.sdk.events import EventType  # type: ignore
    except ImportError:
        class EventType:  # type: ignore
            PluginAction = "PluginAction"

try:
    from app.sdk.events import Event, eventmanager
except ImportError:
    try:
        from app.sdk.events import Event, event_manager as eventmanager  # type: ignore
    except ImportError:
        class EventManagerFallback:
            def register(self, *args, **kwargs):
                def decorator(func):
                    return func
                return decorator
        eventmanager = EventManagerFallback()  # type: ignore

try:
    from apscheduler.triggers.interval import IntervalTrigger
    from apscheduler.triggers.cron import CronTrigger
except ImportError:
    IntervalTrigger = None
    CronTrigger = None

from .client import Pan123TgClient
from .forum_watcher import XiunoForumWatcher
from .models import Pan123TgDatabase
from .parser import TgMessageParser
from .ranker import calculate_quality_score, evaluate_upgrade
from .tg_watcher import TgChannelWatcher

_plugin_instance: Optional["Pan123TgPilot"] = None


class Pan123TgPilot(_PluginBase):
    """
    123云盘TG转存助手
    """
    # 插件元信息
    plugin_name = "123云盘TG转存助手"
    plugin_desc = "MoviePilot V3 的 123 云盘 Telegram 频道智能转存与画质洗版助手。"
    plugin_version = "1.6.2"
    plugin_author = "lxj12328"

    # 详情页最多加载的最近记录条数 (客户端分页/排序)
    PAGE_FETCH_LIMIT = 500
    # 详情页默认每页展示条数
    PAGE_SIZE = 20

    def __init__(self):
        super().__init__()
        self._enabled: bool = False
        self._auth_token: str = ""
        self._movie_target_dir_id: int = 0
        self._tv_target_dir_id: int = 0
        self._tg_channels: list[str] = []
        self._tg_channels_raw: str = ""
        self._tg_proxy: str = ""
        self._tg_bot_token: str = ""
        self._tg_max_pages_per_run: int = 5
        self._tg_channel_cursors: dict[str, int] = {}
        self._check_interval: int = 10
        self._auto_upgrade: bool = True
        self._auto_delete_old_version: bool = True
        self._share_file_inspect: bool = True
        self._notify_enabled: bool = False
        self._retention_days: int = 0
        # 并发配置：消息级并发转存数与单个分享内文件级并发秒传数 (1 = 串行)
        self._msg_concurrency: int = 3
        self._file_concurrency: int = 4
        self._stop_event = threading.Event()
        self._stats_lock = threading.Lock()
        self._db_lock = threading.Lock()

        # 详情页交互式分页与筛选视图状态
        self._ui_page: int = 1
        self._ui_page_size: int = self.PAGE_SIZE
        self._ui_media_type: str = "all"
        self._ui_status: str = "ALL"

        self._client: Optional[Pan123TgClient] = None
        self._watcher: Optional[TgChannelWatcher] = None
        self._forum_watcher: Optional[XiunoForumWatcher] = None
        self._db: Optional[Pan123TgDatabase] = None

        # pan1.me (Xiuno BBS) 论坛资源与每日签到配置
        self._pan1me_enabled: bool = False
        self._pan1me_url: str = "https://pan1.me"
        self._pan1me_username: str = ""
        self._pan1me_password: str = ""
        self._pan1me_cookie: str = ""
        self._pan1me_forum_ids: str = "2,48,37,52"
        self._pan1me_auto_reply: bool = True
        self._pan1me_max_reply: int = 3
        self._pan1me_daily_reply_limit: int = 10
        self._pan1me_auto_checkin: bool = True
        self._pan1me_keywords: str = ""
        self._pan1me_last_checkin_date: str = ""
        self._pan1me_last_checkin_msg: str = "未执行"

        # 影视名称订阅与历史补缺配置
        self._subscribe_keywords_raw: str = ""
        self._subscribe_rules: list[dict[str, Any]] = []
        self._sync_mp_subscribes: bool = False
        self._subscribe_search_max_pages: int = 3
        self._subscribe_search_interval_hours: int = 0
        self._subscribe_chase_limit: int = 15
        self._subscribe_miss_cache: dict[str, float] = {}
        self._last_config: dict[str, Any] = {}

        self._lock = threading.Lock()
        self._is_checking: bool = False
        self._last_check_time: Optional[datetime] = None
        self._check_stats: dict[str, int] = {
            "total_checked": 0,
            "transferred_count": 0,
            "upgraded_count": 0,
            "skipped_count": 0,
            "failed_count": 0,
        }

    def notify(self, title: str, text: str) -> None:
        """安全发送 MoviePilot 系统通知"""
        if not self._notify_enabled:
            return
        try:
            if hasattr(self, "post_message"):
                self.post_message(title=title, text=text)
        except TypeError:
            try:
                self.post_message(text=f"【{title}】\n{text}")
            except Exception as e:
                logger.error(f"Pan123TgPilot 发送通知失败: {e}")
        except Exception as e:
            logger.error(f"Pan123TgPilot 发送通知失败: {e}")

    def _reply_message(self, title: str, text: str, channel: Any = None, userid: Any = None) -> None:
        """向发起远程命令的用户/渠道直接发送交互回执（不受 notify_enabled 静默开关限制）"""
        if not hasattr(self, "post_message"):
            return
        kwargs: dict[str, Any] = {"title": title, "text": text}
        if channel is not None:
            kwargs["channel"] = channel
        if userid is not None:
            kwargs["userid"] = userid
        try:
            self.post_message(**kwargs)
        except TypeError:
            try:
                self.post_message(title=title, text=text)
            except TypeError:
                try:
                    self.post_message(text=f"【{title}】\n{text}")
                except Exception as e:
                    logger.error(f"Pan123TgPilot 发送命令回执失败: {e}")
            except Exception as e:
                logger.error(f"Pan123TgPilot 发送命令回执失败: {e}")
        except Exception as e:
            logger.error(f"Pan123TgPilot 发送命令回执失败: {e}")

    def init_plugin(self, config: dict | None = None) -> None:
        """读取配置并初始化插件运行时状态，必须支持重复调用"""
        config = config or {}
        self._last_config = dict(config)
        self._enabled = bool(config.get("enabled"))
        self._auth_token = str(config.get("pan123_token") or "").strip()

        try:
            self._movie_target_dir_id = int(config.get("movie_target_dir_id") or 0)
        except (ValueError, TypeError):
            self._movie_target_dir_id = 0

        try:
            self._tv_target_dir_id = int(config.get("tv_target_dir_id") or 0)
        except (ValueError, TypeError):
            self._tv_target_dir_id = 0

        self._tg_channels_raw = str(config.get("tg_channels") or "").strip()
        channels = []
        for ch in self._tg_channels_raw.replace("，", ",").replace("\n", ",").split(","):
            c = ch.strip()
            if c:
                channels.append(c)
        self._tg_channels = channels

        # 代理自动探测逻辑：优先读取插件配置，若留空自动继承 MoviePilot 全局代理或系统环境变量
        self._tg_proxy = str(config.get("tg_proxy") or "").strip()
        if not self._tg_proxy:
            try:
                from app.core.config import settings
                sys_p = getattr(settings, "PROXY", None)
                if sys_p:
                    self._tg_proxy = str(sys_p).strip()
            except Exception:
                try:
                    from app.sdk.config import settings
                    sys_p = getattr(settings, "PROXY", None)
                    if sys_p:
                        self._tg_proxy = str(sys_p).strip()
                except Exception:
                    pass

        if not self._tg_proxy:
            import os
            for env_k in ("ALL_PROXY", "HTTPS_PROXY", "HTTP_PROXY", "all_proxy", "https_proxy", "http_proxy"):
                val = os.environ.get(env_k)
                if val:
                    self._tg_proxy = val.strip()
                    break

        self._tg_bot_token = str(config.get("tg_bot_token") or "").strip()
        try:
            mp = int(config.get("tg_max_pages_per_run") if config.get("tg_max_pages_per_run") is not None else 5)
            self._tg_max_pages_per_run = max(1, min(20, mp))
        except (ValueError, TypeError):
            self._tg_max_pages_per_run = 5

        self._subscribe_keywords_raw = str(config.get("subscribe_keywords") or "").strip()
        self._subscribe_rules = []
        for raw_sub_line in self._subscribe_keywords_raw.splitlines():
            parsed_rule = TgMessageParser.parse_subscribe_rule(raw_sub_line)
            if parsed_rule:
                self._subscribe_rules.append(parsed_rule)
        self._sync_mp_subscribes = bool(config.get("sync_mp_subscribes", False))
        try:
            smp = int(config.get("subscribe_search_max_pages") if config.get("subscribe_search_max_pages") is not None else 3)
            self._subscribe_search_max_pages = max(1, min(10, smp))
        except (ValueError, TypeError):
            self._subscribe_search_max_pages = 3
        try:
            sih = int(config.get("subscribe_search_interval_hours") if config.get("subscribe_search_interval_hours") is not None else 0)
            self._subscribe_search_interval_hours = max(0, min(168, sih))
        except (ValueError, TypeError):
            self._subscribe_search_interval_hours = 0
        try:
            scl = int(config.get("subscribe_chase_limit") if config.get("subscribe_chase_limit") is not None else 15)
            self._subscribe_chase_limit = max(0, min(100, scl))
        except (ValueError, TypeError):
            self._subscribe_chase_limit = 15

        self._subscribe_miss_cache = {}
        if hasattr(self, "get_data"):
            try:
                raw_mc = self.get_data("subscribe_ep_miss_cache")
                if isinstance(raw_mc, dict):
                    now_ts = time.time()
                    self._subscribe_miss_cache = {
                        str(k): float(v)
                        for k, v in raw_mc.items()
                        if isinstance(v, (int, float)) and (now_ts - float(v)) < 86400
                    }
            except Exception:
                pass

        try:
            self._check_interval = max(1, int(config.get("check_interval") or 10))
        except (ValueError, TypeError):
            self._check_interval = 10

        self._auto_upgrade = bool(config.get("auto_upgrade", True))
        self._auto_delete_old_version = bool(config.get("auto_delete_old_version", True))
        self._share_file_inspect = bool(config.get("share_file_inspect", True))
        self._notify_enabled = bool(config.get("notify_enabled", False))
        try:
            self._retention_days = max(0, int(config.get("retention_days") or 0))
        except (ValueError, TypeError):
            self._retention_days = 0

        # 并发参数 (范围 1~8，非法值或 <=0 回退默认；1 表示串行)
        try:
            mc = int(config.get("msg_concurrency") or 3)
            self._msg_concurrency = 3 if mc <= 0 else min(8, mc)
        except (ValueError, TypeError):
            self._msg_concurrency = 3
        try:
            fc = int(config.get("file_concurrency") or 4)
            self._file_concurrency = 4 if fc <= 0 else min(8, fc)
        except (ValueError, TypeError):
            self._file_concurrency = 4
        self._stop_event.clear()

        # 初始化数据库 (ensure_table 内含可重复执行的结构迁移与空记录清理)
        if not self._db:
            self._db = Pan123TgDatabase()
        self._db.ensure_table()

        # 初始化 123 客户端
        if self._auth_token:
            self._client = Pan123TgClient(token=self._auth_token, file_concurrency=self._file_concurrency)
        else:
            self._client = None

        # 初始化 TG 监听器与游标状态
        self._watcher = TgChannelWatcher(
            proxy=self._tg_proxy if self._tg_proxy else "",
            bot_token=self._tg_bot_token if self._tg_bot_token else "",
        )
        self._load_tg_cursors()

        # 初始化 pan1.me (Xiuno BBS) 论坛监听器与签到器
        self._pan1me_enabled = bool(config.get("pan1me_enabled", False))
        self._pan1me_url = str(config.get("pan1me_url") or "https://pan1.me").strip()
        self._pan1me_username = str(config.get("pan1me_username") or "").strip()
        self._pan1me_password = str(config.get("pan1me_password") or "")
        self._pan1me_cookie = str(config.get("pan1me_cookie") or "").strip()
        self._pan1me_forum_ids = str(config.get("pan1me_forum_ids") or "2,48,37,52").strip()
        self._pan1me_auto_reply = bool(config.get("pan1me_auto_reply", True))
        try:
            mr = int(config.get("pan1me_max_reply_per_run") if config.get("pan1me_max_reply_per_run") is not None else 3)
            self._pan1me_max_reply = max(0, min(20, mr))
        except (ValueError, TypeError):
            self._pan1me_max_reply = 3
        try:
            dl = int(config.get("pan1me_daily_reply_limit") if config.get("pan1me_daily_reply_limit") is not None else 10)
            self._pan1me_daily_reply_limit = max(0, min(100, dl))
        except (ValueError, TypeError):
            self._pan1me_daily_reply_limit = 10
        self._pan1me_auto_checkin = bool(config.get("pan1me_auto_checkin", True))
        self._pan1me_keywords = str(config.get("pan1me_keywords") or "").strip()

        if hasattr(self, "get_data"):
            try:
                ck_state = self.get_data("pan1me_checkin_state")
                if isinstance(ck_state, dict):
                    self._pan1me_last_checkin_date = str(ck_state.get("date") or "")
                    self._pan1me_last_checkin_msg = str(ck_state.get("msg") or "未执行")
            except Exception:
                pass

        if self._pan1me_enabled:
            self._forum_watcher = XiunoForumWatcher(
                base_url=self._pan1me_url,
                username=self._pan1me_username,
                password=self._pan1me_password,
                cookie=self._pan1me_cookie,
                auto_reply=self._pan1me_auto_reply,
                max_reply_per_run=self._pan1me_max_reply,
                daily_reply_limit=self._pan1me_daily_reply_limit,
                keywords=self._pan1me_keywords,
            )
            if hasattr(self, "get_data"):
                try:
                    rp_state = self.get_data("pan1me_reply_state")
                    if isinstance(rp_state, dict):
                        self._forum_watcher.load_reply_quota_state(rp_state)
                except Exception:
                    pass
        else:
            self._forum_watcher = None

        global _plugin_instance
        _plugin_instance = self
        proxy_display = f"已配置 ({self._tg_proxy})" if self._tg_proxy else "未配置 (直连模式)"
        logger.info(
            f"Pan123TgPilot 初始化完成: 启用={self._enabled}, "
            f"监控频道={len(self._tg_channels)}个, "
            f"代理={proxy_display}, "
            f"电影目录ID={self._movie_target_dir_id}, 剧集目录ID={self._tv_target_dir_id}, "
            f"智能洗版={self._auto_upgrade}"
        )

        # 一次性清理指定频道或全部历史记录逻辑：执行后自动清空输入框并立即后台重扫
        clear_target = str(config.get("clear_records_target") or "").strip()
        if clear_target:
            config["clear_records_target"] = ""
            if hasattr(self, "update_config"):
                try:
                    self.update_config(dict(config))
                except Exception as e:
                    logger.warning(f"Pan123TgPilot 自动清空 clear_records_target 异常: {e}")
            is_all = clear_target.upper() in ("ALL", "全部", "*")
            deleted_cnt = self._clear_records_internal(
                clear_all=is_all,
                channel="" if is_all else clear_target,
            )
            self._ui_page = 1
            self._save_ui_view_state()
            logger.info(
                f"Pan123TgPilot 已按配置清理转存记录 ({'全部记录' if is_all else clear_target}): "
                f"共清理 {deleted_cnt} 条 (123 云盘文件不受影响)"
            )
            if self._enabled and not config.get("run_now_on_save") and not config.get("backfill_on_save"):
                threading.Thread(target=self._service_check_channels, daemon=True).start()

        # 保存后立即执行一次历史回溯补漏：自动复位开关并忽略游标向后翻 N 页补抓旧遗漏
        started_backfill = False
        if config.get("backfill_on_save"):
            config["backfill_on_save"] = False
            if config.get("run_now_on_save"):
                config["run_now_on_save"] = False
            if hasattr(self, "update_config"):
                try:
                    self.update_config(dict(config))
                except Exception as e:
                    logger.warning(f"Pan123TgPilot 自动复位 backfill_on_save 开关异常: {e}")
            if self._enabled:
                started_backfill = True
                logger.info(
                    f"Pan123TgPilot 检测到勾选「保存后立即回溯补漏」，已自动复位开关并在后台启动历史回溯（每频道 {self._tg_max_pages_per_run} 页）..."
                )
                threading.Thread(
                    target=self._service_check_channels,
                    kwargs={"backfill_pages": self._tg_max_pages_per_run},
                    daemon=True,
                ).start()

        # 立即运行一次触发逻辑：触发后立即自动将「保存后立即运行一次」开关复位为关闭状态，无需人工再手动关一次
        if config.get("run_now_on_save"):
            config["run_now_on_save"] = False
            if hasattr(self, "update_config"):
                try:
                    self.update_config(dict(config))
                except Exception as e:
                    logger.warning(f"Pan123TgPilot 自动复位 run_now_on_save 开关异常: {e}")
            if self._enabled and not started_backfill:
                logger.info("Pan123TgPilot 检测到勾选「保存后立即运行一次」，已自动复位开关并在后台启动全量巡检...")
                threading.Thread(target=self._service_check_channels, daemon=True).start()

        # 手动识别与转存一次性表单触发逻辑：执行后自动清空输入框与覆盖选项
        manual_raw = str(config.get("manual_transfer_input") or "").strip()
        if manual_raw:
            manual_mtype = str(config.get("manual_transfer_media_type") or "auto").strip().lower()
            manual_dir = str(config.get("manual_transfer_dir_id") or "").strip()
            manual_force = bool(config.get("manual_transfer_force", False))
            config["manual_transfer_input"] = ""
            config["manual_transfer_media_type"] = "auto"
            config["manual_transfer_dir_id"] = ""
            config["manual_transfer_force"] = False
            if hasattr(self, "update_config"):
                try:
                    self.update_config(dict(config))
                except Exception as e:
                    logger.warning(f"Pan123TgPilot 自动复位手动转存表单异常: {e}")
            if self._client:
                logger.info("Pan123TgPilot 收到配置页手动识别与转存任务，已在后台启动执行...")
                threading.Thread(
                    target=self._manual_transfer_items,
                    kwargs={
                        "raw_text": manual_raw,
                        "media_type_override": manual_mtype,
                        "target_dir_id": manual_dir,
                        "force": manual_force,
                    },
                    daemon=True,
                ).start()
            else:
                logger.warning("Pan123TgPilot 未配置 123 云盘 Web Token，无法执行手动转存")

        # 保存后立即执行一次订阅历史检索补缺：自动复位开关
        if config.get("search_subscribes_on_save"):
            config["search_subscribes_on_save"] = False
            if hasattr(self, "update_config"):
                try:
                    self.update_config(dict(config))
                except Exception as e:
                    logger.warning(f"Pan123TgPilot 自动复位 search_subscribes_on_save 开关异常: {e}")
            if self._enabled:
                logger.info("Pan123TgPilot 检测到勾选「保存后立即检索订阅并补缺」，已自动复位开关并在后台启动检索...")
                threading.Thread(target=self._service_search_subscribes, daemon=True).start()

    @staticmethod
    def get_command() -> list[dict]:
        """注册插件远程命令"""
        return [
            {
                "cmd": "/pan123_tg_run",
                "event": EventType.PluginAction,
                "desc": "立即运行一次 123云盘TG转存巡检",
                "category": "插件命令",
                "data": {"action": "pan123_tg_run"},
            },
            {
                "cmd": "/pan123_sub",
                "event": EventType.PluginAction,
                "desc": "添加影视订阅并立即后台检索补缺 (例: /pan123_sub 片名 S01)",
                "category": "插件命令",
                "data": {"action": "pan123_tg_sub"},
            },
            {
                "cmd": "/pan123_sub_del",
                "event": EventType.PluginAction,
                "desc": "移除指定影视订阅名称 (例: /pan123_sub_del 片名)",
                "category": "插件命令",
                "data": {"action": "pan123_tg_sub_del"},
            },
            {
                "cmd": "/pan123_sub_run",
                "event": EventType.PluginAction,
                "desc": "立即后台检索全部订阅并补全缺失集数",
                "category": "插件命令",
                "data": {"action": "pan123_tg_sub_run"},
            },
        ]

    def _persist_subscribe_keywords(self) -> None:
        """将内存中的订阅规则回写持久化到插件配置 subscribe_keywords"""
        self._subscribe_keywords_raw = "\n".join(
            str(r.get("raw") or "").strip() for r in (self._subscribe_rules or []) if str(r.get("raw") or "").strip()
        )
        cfg: dict[str, Any] = {}
        if self._last_config:
            cfg = dict(self._last_config)
        elif hasattr(self, "get_config"):
            try:
                got = self.get_config()
                if isinstance(got, dict):
                    cfg = dict(got)
            except Exception:
                cfg = {}
        cfg["subscribe_keywords"] = self._subscribe_keywords_raw
        self._last_config = cfg
        if hasattr(self, "update_config"):
            try:
                self.update_config(dict(cfg))
            except Exception as e:
                logger.warning(f"Pan123TgPilot 持久化订阅列表异常: {e}")

    def run_action(self, action: str, event_data: Optional[dict[str, Any]] = None) -> None:
        """处理插件远程命令动作"""
        data = event_data or {}
        channel = data.get("channel")
        userid = data.get("userid")
        arg_str = str(data.get("arg_str") or data.get("args") or "").strip()

        if action == "pan123_tg_run":
            logger.info("Pan123TgPilot 收到远程命令 pan123_tg_run，立即在后台启动全量巡检...")
            threading.Thread(target=self._service_check_channels, daemon=True).start()
            return

        if action == "pan123_tg_sub":
            if not arg_str:
                cur_lines = [f"• {r.get('raw')}" for r in (self._subscribe_rules or []) if r.get("raw")]
                list_text = "\n".join(cur_lines) if cur_lines else "（当前暂无自定义订阅名称）"
                self._reply_message(
                    "📌 123云盘TG订阅补缺列表",
                    f"{list_text}\n\n"
                    f"用法示例：\n"
                    f"/pan123_sub 后会友期 S01\n"
                    f"/pan123_sub 凡人修仙传 S01E01-E50\n"
                    f"/pan123_sub_del 片名\n"
                    f"/pan123_sub_run (立即检索全部订阅)",
                    channel=channel,
                    userid=userid,
                )
                return

            parsed_rules: list[dict[str, Any]] = []
            for seg in re.split(r"[\r\n,，]+", arg_str):
                r = TgMessageParser.parse_subscribe_rule(seg.strip())
                if r:
                    parsed_rules.append(r)

            if not parsed_rules:
                self._reply_message(
                    "⚠️ 订阅格式无效",
                    "请传入有效的片名或季集规则，例如：/pan123_sub 后会友期 S01",
                    channel=channel,
                    userid=userid,
                )
                return

            existing_keys = {
                (r.get("norm_keyword"), r.get("season"), r.get("ep_start"), r.get("ep_end"))
                for r in (self._subscribe_rules or [])
            }
            added_names: list[str] = []
            for r in parsed_rules:
                r_key = (r.get("norm_keyword"), r.get("season"), r.get("ep_start"), r.get("ep_end"))
                if r_key not in existing_keys:
                    self._subscribe_rules.append(r)
                    existing_keys.add(r_key)
                    added_names.append(r["raw"])
            if added_names:
                self._persist_subscribe_keywords()

            target_desc = "、".join(r["raw"] for r in parsed_rules)
            status_note = f"已新增订阅：{', '.join(added_names)}" if added_names else f"订阅已存在，直接触发补缺：{target_desc}"
            self._reply_message(
                "✅ 已接收订阅补缺任务",
                f"{status_note}\n正在后台检索已监控频道并补全缺失集数，完成后将发送结果回执...",
                channel=channel,
                userid=userid,
            )
            logger.info(f"Pan123TgPilot 收到 TG 命令 /pan123_sub [{target_desc}]，后台定向启动补缺...")
            threading.Thread(
                target=self._service_search_subscribes,
                kwargs={
                    "target_rules": parsed_rules,
                    "reply_channel": channel,
                    "reply_userid": userid,
                },
                daemon=True,
            ).start()
            return

        if action == "pan123_tg_sub_del":
            if not arg_str:
                self._reply_message(
                    "ℹ️ 用法提示",
                    "请指定要移除的订阅片名，例如：/pan123_sub_del 后会友期",
                    channel=channel,
                    userid=userid,
                )
                return
            norm_target = re.sub(r"[^\w\u4e00-\u9fa5]", "", arg_str).lower()
            kept: list[dict[str, Any]] = []
            removed: list[str] = []
            for r in (self._subscribe_rules or []):
                raw_val = str(r.get("raw") or "")
                raw_norm = re.sub(r"[^\w\u4e00-\u9fa5]", "", raw_val).lower()
                if (
                    raw_val.strip().lower() == arg_str.lower()
                    or str(r.get("norm_keyword") or "") == norm_target
                    or raw_norm == norm_target
                ):
                    removed.append(raw_val)
                else:
                    kept.append(r)
            if removed:
                self._subscribe_rules = kept
                self._persist_subscribe_keywords()
                self._reply_message(
                    "🗑 已移除订阅",
                    f"已移除：{', '.join(removed)}\n当前剩余订阅 {len(kept)} 条。",
                    channel=channel,
                    userid=userid,
                )
            else:
                self._reply_message(
                    "ℹ️ 未找到匹配订阅",
                    f"当前订阅列表中未找到「{arg_str}」。发送 /pan123_sub 可查看当前清单。",
                    channel=channel,
                    userid=userid,
                )
            return

        if action == "pan123_tg_sub_run":
            self._reply_message(
                "🔍 已启动全部订阅补缺",
                "正在后台检索全部影视订阅并补全缺失集数，完成后将发送结果回执...",
                channel=channel,
                userid=userid,
            )
            logger.info("Pan123TgPilot 收到 TG 命令 /pan123_sub_run，后台启动全量订阅检索...")
            threading.Thread(
                target=self._service_search_subscribes,
                kwargs={"reply_channel": channel, "reply_userid": userid},
                daemon=True,
            ).start()

    def get_state(self) -> bool:
        """返回插件是否启用"""
        return self._enabled

    def stop_service(self) -> None:
        """停止后台服务 (通知并发转存任务不再启动新的任务)"""
        self._stop_event.set()
        logger.info("Pan123TgPilot 服务已停止")

    def get_service(self) -> list[dict[str, Any]]:
        """注册周期性定时监听任务"""
        if not self._enabled:
            return []

        interval_min = max(1, int(self._check_interval or 10))
        if IntervalTrigger:
            trigger = IntervalTrigger(minutes=interval_min)
        elif CronTrigger:
            trigger = CronTrigger.from_crontab(f"*/{min(interval_min, 59)} * * * *")
        else:
            trigger = "interval"

        services = [
            {
                "id": "pan123_tg_check_job",
                "name": "123云盘TG频道定时转存与洗版",
                "trigger": trigger,
                "func": self._service_check_channels,
                "kwargs": {},
            }
        ]
        if self._retention_days > 0 and CronTrigger:
            services.append(
                {
                    "id": "pan123_tg_purge_job",
                    "name": "123云盘TG转存记录过期清理",
                    "trigger": CronTrigger.from_crontab("0 3 * * *"),
                    "func": self._service_purge_records,
                    "kwargs": {},
                }
            )
        if self._subscribe_search_interval_hours > 0:
            sub_hours = max(1, min(168, int(self._subscribe_search_interval_hours)))
            if IntervalTrigger:
                sub_trigger = IntervalTrigger(hours=sub_hours)
            elif CronTrigger and sub_hours <= 23:
                sub_trigger = CronTrigger.from_crontab(f"0 */{sub_hours} * * *")
            else:
                sub_trigger = "interval"
            services.append(
                {
                    "id": "pan123_tg_subscribe_search_job",
                    "name": "123云盘TG片名订阅检索与缺失集数补全",
                    "trigger": sub_trigger,
                    "func": self._service_search_subscribes,
                    "kwargs": {},
                }
            )
        return services

    def _service_purge_records(self) -> int:
        """按保留天数清理过期转存记录 (0 表示永久保留，不清理)"""
        if not self._db or self._retention_days <= 0:
            return 0
        try:
            n = self._db.purge_expired(days=self._retention_days)
            logger.info(f"Pan123TgPilot 记录保留清理完成: 保留 {self._retention_days} 天，清除过期记录 {n} 条")
            return int(n or 0)
        except Exception as e:
            logger.error(f"Pan123TgPilot 清理过期记录异常: {e}")
            return 0

    def _service_check_channels(self, backfill_pages: int = 0) -> None:
        """周期执行 TG 频道抓取与转存调度"""
        if not self._enabled:
            return

        if not self._lock.acquire(blocking=False):
            logger.warning("Pan123TgPilot 上一次检查任务仍在进行中，跳过本次调度")
            return

        try:
            self._is_checking = True
            bp = max(0, min(20, int(backfill_pages or 0)))
            if bp > 0:
                self.execute_check_all_channels(backfill_pages=bp)
            else:
                self.execute_check_all_channels()
        except Exception as e:
            logger.error(f"Pan123TgPilot 检查频道过程发生异常: {e}", exc_info=True)
        finally:
            self._is_checking = False
            self._last_check_time = datetime.now()
            self._lock.release()

    def _maybe_run_pan1me_checkin(self, force: bool = False) -> tuple[bool, str]:
        """如启用 pan1.me 自动签到且今日尚未签到，执行每日签到并持久化日期"""
        if not self._pan1me_enabled or not self._forum_watcher:
            return False, "论坛数据源未启用"
        if not force and not self._pan1me_auto_checkin:
            return False, "每日自动签到已关闭"

        today_str = datetime.now().strftime("%Y-%m-%d")
        if not force and self._pan1me_last_checkin_date == today_str:
            return True, self._pan1me_last_checkin_msg or "今日已签到"

        ok, msg = self._forum_watcher.daily_checkin()
        self._pan1me_last_checkin_msg = msg
        if ok:
            self._pan1me_last_checkin_date = today_str
            logger.info(f"Pan123TgPilot pan1.me 每日签到结果: {msg}")
            if hasattr(self, "save_data"):
                try:
                    self.save_data("pan1me_checkin_state", {"date": today_str, "msg": msg})
                except Exception:
                    pass
        else:
            logger.warning(f"Pan123TgPilot pan1.me 每日签到未成功: {msg}")
        return ok, msg

    @staticmethod
    def _normalize_channel_key(channel: Any) -> str:
        """规范化 TG 频道标识符为游标键 (去除 @ 并转小写)"""
        return str(channel or "").strip().lstrip("@").strip().lower()

    def _load_tg_cursors(self) -> None:
        """从插件持久化存储恢复各 TG 频道最后已安全处理的最大 msg_id 游标"""
        if not hasattr(self, "get_data"):
            return
        try:
            saved = self.get_data("tg_channel_cursors")
            if isinstance(saved, dict):
                cleaned: dict[str, int] = {}
                for k, v in saved.items():
                    ch_k = self._normalize_channel_key(k)
                    if not ch_k:
                        continue
                    try:
                        vid = int(v or 0)
                    except (ValueError, TypeError):
                        vid = 0
                    if vid > 0:
                        cleaned[ch_k] = vid
                self._tg_channel_cursors = cleaned
        except Exception:
            pass

    def _save_tg_cursors(self) -> None:
        """持久化各 TG 频道最新安全游标"""
        if not hasattr(self, "save_data"):
            return
        try:
            self.save_data("tg_channel_cursors", dict(self._tg_channel_cursors))
        except Exception:
            pass

    def _reset_tg_cursors(self, channel: str = "", clear_all: bool = False) -> None:
        """重置全部或指定 TG 频道的消息游标，确保清理记录后重扫不被旧游标跳过"""
        changed = False
        if clear_all:
            if self._tg_channel_cursors:
                self._tg_channel_cursors.clear()
                changed = True
            else:
                changed = True  # 确保底层持久化的游标也被同步清空
        elif channel:
            for part in re.split(r"[,，\s\n]+", str(channel)):
                ch_k = self._normalize_channel_key(part)
                if ch_k and ch_k in self._tg_channel_cursors:
                    self._tg_channel_cursors.pop(ch_k, None)
                    changed = True
                elif ch_k:
                    changed = True
        if changed:
            self._save_tg_cursors()

    def execute_check_all_channels(self, backfill_pages: int = 0) -> dict[str, Any]:
        """执行全量监控频道 (含 pan1.me 论坛板块与每日签到) 扫描与转存"""
        if not self._client or not self._watcher or not self._db:
            return {"success": False, "msg": "插件未完成初始化或缺少配置"}

        forum_enabled = bool(self._pan1me_enabled and self._forum_watcher and self._pan1me_forum_ids)
        if not self._tg_channels and not forum_enabled:
            logger.info("Pan123TgPilot 未配置任何 TG 频道或论坛板块，无需执行抓取")
            return {"success": True, "msg": "未配置监控频道"}

        self._load_tg_cursors()
        tg_channel_keys = {
            self._normalize_channel_key(c)
            for c in (self._tg_channels or [])
            if self._normalize_channel_key(c)
        }

        do_backfill = int(backfill_pages or 0) > 0
        run_max_pages = (
            max(1, min(20, int(backfill_pages)))
            if do_backfill
            else max(1, min(20, int(getattr(self, "_tg_max_pages_per_run", 5) or 5)))
        )

        if self._tg_channels:
            if do_backfill:
                logger.info(
                    f"Pan123TgPilot 开始历史回溯补漏 {len(self._tg_channels)} 个 TG 频道 (每频道最多向后翻 {run_max_pages} 页)..."
                )
            else:
                logger.info(f"Pan123TgPilot 开始巡检 {len(self._tg_channels)} 个 TG 频道...")
        stats = {
            "channels_checked": 0,
            "messages_checked": 0,
            "transferred": 0,
            "upgraded": 0,
            "skipped": 0,
            "failed": 0,
        }

        # 阶段 0：并发抓取各 TG 频道新消息 (携带持久化游标与 ?before= 自动向后翻页补漏，或历史回溯 N 页)
        def _fetch(ch: str) -> tuple[str, Optional[list]]:
            try:
                ch_k = self._normalize_channel_key(ch)
                since_id = int(self._tg_channel_cursors.get(ch_k, 0) or 0)
                try:
                    if do_backfill:
                        msgs = self._watcher.fetch_channel_messages(
                            ch,
                            limit=run_max_pages * 25,
                            since_msg_id=0,
                            max_pages=run_max_pages,
                            stop_event=self._stop_event,
                            force_backfill=True,
                        )
                    else:
                        msgs = self._watcher.fetch_channel_messages(
                            ch,
                            limit=30,
                            since_msg_id=since_id,
                            max_pages=run_max_pages,
                            stop_event=self._stop_event,
                        )
                except TypeError:
                    msgs = self._watcher.fetch_channel_messages(ch, limit=30)
                if do_backfill:
                    mode_note = f" (历史回溯 {run_max_pages} 页)"
                elif since_id > 0:
                    mode_note = f" (游标 since>{since_id})"
                else:
                    mode_note = " (首次基线抓取)"
                logger.info(
                    f"Pan123TgPilot 成功获取频道 {ch} 的 {len(msgs)} 条新消息{mode_note}"
                )
                return ch, msgs
            except Exception as e:
                logger.error(f"Pan123TgPilot 抓取频道 {ch} 消息失败: {e}")
                return ch, None

        fetch_results: list[tuple[str, Optional[list]]] = []
        if self._tg_channels:
            fetch_workers = max(1, min(4, len(self._tg_channels)))
            if fetch_workers > 1:
                with ThreadPoolExecutor(max_workers=fetch_workers, thread_name_prefix="pan123tg-fetch") as pool:
                    fetch_results = list(pool.map(_fetch, self._tg_channels))
            else:
                fetch_results = [_fetch(c) for c in self._tg_channels]

        # 阶段 0.5：若启用了 pan1.me 论坛源，顺带执行每日签到并抓取各板块新帖
        if forum_enabled and self._forum_watcher:
            self._maybe_run_pan1me_checkin(force=False)

            def _skip_processed_tid(msg_id_key: str) -> bool:
                if self._db and hasattr(self._db, "has_msg_id_processed"):
                    try:
                        res_chk = self._db.has_msg_id_processed(msg_id=msg_id_key)
                        return isinstance(res_chk, bool) and res_chk
                    except Exception:
                        return False
                return False

            try:
                forum_posts = self._forum_watcher.fetch_forum_messages(
                    forum_ids_raw=self._pan1me_forum_ids,
                    limit_per_forum=20,
                    skip_tid_fn=_skip_processed_tid,
                    stop_event=self._stop_event,
                )
                grouped_forum: dict[str, list[tuple[str, str]]] = {}
                for f_label, m_id, f_text in forum_posts:
                    grouped_forum.setdefault(f_label, []).append((m_id, f_text))
                for f_label, items in grouped_forum.items():
                    fetch_results.append((f_label, items))
                if hasattr(self, "save_data") and hasattr(self._forum_watcher, "get_reply_quota_state"):
                    try:
                        q_state = self._forum_watcher.get_reply_quota_state()
                        if isinstance(q_state, dict):
                            self.save_data("pan1me_reply_state", q_state)
                    except Exception:
                        pass
            except Exception as e:
                logger.error(f"Pan123TgPilot 抓取 pan1.me 论坛资源异常: {e}")

        # 阶段 A：串行完成解析、链接去重与洗版判定 (纯本地、毫秒级)，收集待转存任务
        batch_links: set = set()
        jobs: list[dict] = []
        ch_seen_max_id: dict[str, int] = {}
        ch_failed_min_id: dict[str, int] = {}

        def _mark_ch_failed(ch_str: str, raw_mid: Any) -> None:
            ck = self._normalize_channel_key(ch_str)
            mid_s = str(raw_mid or "").strip()
            if ck in tg_channel_keys and mid_s.isdigit():
                mid_i = int(mid_s)
                if mid_i > 0:
                    cur_f = ch_failed_min_id.get(ck)
                    ch_failed_min_id[ck] = mid_i if cur_f is None else min(cur_f, mid_i)

        for channel, messages in fetch_results:
            stats["channels_checked"] += 1
            if messages is None:
                continue

            ch_key = self._normalize_channel_key(channel)
            is_tg_ch = ch_key in tg_channel_keys
            ch_valid = 0
            ch_no_link = 0
            for msg_item in messages:
                # msg_item 为 (msg_id, text) 元组
                if isinstance(msg_item, (tuple, list)) and len(msg_item) >= 2:
                    m_id, m_text = str(msg_item[0]), str(msg_item[1])
                elif isinstance(msg_item, dict):
                    m_id, m_text = str(msg_item.get("post_id", "")), str(msg_item.get("text", ""))
                else:
                    continue

                if is_tg_ch and m_id.isdigit():
                    m_int = int(m_id)
                    if m_int > 0 and m_int > ch_seen_max_id.get(ch_key, 0):
                        ch_seen_max_id[ch_key] = m_int

                stats["messages_checked"] += 1
                with self._stats_lock:
                    self._check_stats["total_checked"] += 1
                try:
                    status, job = self._prepare_message(
                        channel=channel, msg_id=m_id, raw_text=m_text
                    )
                except Exception as e:
                    logger.error(f"Pan123TgPilot 处理消息异常 ({channel}): {e}")
                    _mark_ch_failed(channel, m_id)
                    stats["failed"] += 1
                    with self._stats_lock:
                        self._check_stats["failed_count"] += 1
                    continue

                if status == "no_link":
                    ch_no_link += 1
                    stats["skipped"] += 1
                    with self._stats_lock:
                        self._check_stats["skipped_count"] += 1
                elif job is not None:
                    ch_valid += 1
                    jobs.append(job)
                else:
                    ch_valid += 1
                    stats["skipped"] += 1
                    with self._stats_lock:
                        self._check_stats["skipped_count"] += 1

            if messages and ch_valid == 0:
                logger.info(
                    f"Pan123TgPilot 频道 {channel} 本次检查的 {len(messages)} 条消息中未包含有效 123 云盘分享链接或秒传码 (普通非资源消息 {ch_no_link} 条)"
                )
            elif ch_no_link > 0:
                logger.info(
                    f"Pan123TgPilot 频道 {channel} 解析完成: 有效 123 资源消息 {ch_valid} 条, 普通无链接消息 {ch_no_link} 条"
                )

        # 批内合并：同一资源 (或同一剧集同季的追更合集/同一分享链接) 只保留集数最全且评分最高的一条
        def _batch_merge_key(job: dict, idx: int) -> str:
            res = job.get("resource") or {}
            if res.get("media_type") == "tv" and res.get("is_ep_range") and res.get("season"):
                norm_title = re.sub(r"[^\w\u4e00-\u9fa5]", "", str(job.get("title") or "")).lower()
                if norm_title:
                    return f"tv_{norm_title}_S{int(res['season']):02d}_range"
            return job.get("media_key") or f"__job_{idx}"

        def _is_better_batch_job(new_job: dict, cur_job: dict) -> bool:
            new_res = new_job.get("resource") or {}
            cur_res = cur_job.get("resource") or {}
            new_ep_end = new_res.get("ep_end") or 0
            cur_ep_end = cur_res.get("ep_end") or 0
            if new_res.get("media_type") == "tv" and cur_res.get("media_type") == "tv":
                if new_ep_end != cur_ep_end:
                    return new_ep_end > cur_ep_end
            new_score = new_res.get("quality_score") or 0
            cur_score = cur_res.get("quality_score") or 0
            if new_score != cur_score:
                return new_score > cur_score
            return (new_res.get("file_size") or 0) > (cur_res.get("file_size") or 0)

        best_jobs: dict[str, dict] = {}
        job_order: list[str] = []
        merged_skipped = 0
        for idx, job in enumerate(jobs):
            key = _batch_merge_key(job, idx)
            cur = best_jobs.get(key)
            if cur is None:
                best_jobs[key] = job
                job_order.append(key)
                continue
            merged_skipped += 1
            if _is_better_batch_job(job, cur):
                best_jobs[key] = job

        # 二次按相同分享链接/秒传哈希去重 (避免同一永久链接在本轮内被重复提交多次)
        dedup_jobs: list[dict] = []
        link_best: dict[str, int] = {}
        for job in (best_jobs[k] for k in job_order):
            res = job.get("resource") or {}
            lt = str(res.get("share_key") or res.get("fs_etag") or "").strip()
            if not lt:
                dedup_jobs.append(job)
                continue
            pos = link_best.get(lt)
            if pos is None:
                link_best[lt] = len(dedup_jobs)
                dedup_jobs.append(job)
            else:
                merged_skipped += 1
                if _is_better_batch_job(job, dedup_jobs[pos]):
                    dedup_jobs[pos] = job

        merged_jobs = dedup_jobs
        if merged_skipped:
            stats["skipped"] += merged_skipped
            with self._stats_lock:
                self._check_stats["skipped_count"] += merged_skipped
            logger.info(f"Pan123TgPilot 批内合并同一资源的多条消息，仅保留集数最全/评分最高者，合并跳过 {merged_skipped} 条")

        # 阶段 B：线程池并发执行转存 (失败的任务不写入记录，下一轮巡检自动重试)
        def _run(job: dict) -> tuple[dict, str]:
            if self._stop_event.is_set():
                return job, "cancelled"
            try:
                return job, self._execute_transfer(job)
            except Exception as e:
                logger.error(f"Pan123TgPilot 执行转存任务异常 (【{job.get('display_title')}】): {e}")
                return job, "failed"

        if merged_jobs:
            workers = max(1, min(8, int(self._msg_concurrency or 1)))
            workers = min(workers, len(merged_jobs))
            logger.info(
                f"Pan123TgPilot 共 {len(merged_jobs)} 部资源待转存，消息并发数 {workers}，单分享文件并发数 {self._file_concurrency}"
            )
            if workers <= 1:
                run_results = [_run(j) for j in merged_jobs]
            else:
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="pan123tg-msg") as pool:
                    run_results = list(pool.map(_run, merged_jobs))

            for _job, res in run_results:
                with self._stats_lock:
                    if res == "transferred":
                        stats["transferred"] += 1
                        self._check_stats["transferred_count"] += 1
                    elif res == "upgraded":
                        stats["upgraded"] += 1
                        self._check_stats["upgraded_count"] += 1
                    elif res in ("cancelled", "skipped"):
                        stats["skipped"] += 1
                        self._check_stats["skipped_count"] += 1
                        if res == "cancelled":
                            _mark_ch_failed(_job.get("channel", ""), _job.get("msg_id"))
                    else:
                        stats["failed"] += 1
                        self._check_stats["failed_count"] += 1
                        _mark_ch_failed(_job.get("channel", ""), _job.get("msg_id"))

        # 安全推进 TG 频道持久化游标：若某频道存在转存失败/取消任务，则游标停在 (最小失败ID - 1)，下轮自动补抓重试
        cursors_changed = False
        for ch_k, max_seen in ch_seen_max_id.items():
            prev_cursor = int(self._tg_channel_cursors.get(ch_k, 0) or 0)
            if ch_k in ch_failed_min_id:
                safe_cursor = ch_failed_min_id[ch_k] - 1
            else:
                safe_cursor = max_seen
            if safe_cursor > prev_cursor:
                self._tg_channel_cursors[ch_k] = safe_cursor
                cursors_changed = True
        if cursors_changed:
            self._save_tg_cursors()

        logger.info(
            f"Pan123TgPilot 频道巡检结束: 检查消息 {stats['messages_checked']} 条, "
            f"新转存 {stats['transferred']} 部, 洗版升级 {stats['upgraded']} 部, "
            f"跳过 {stats['skipped']} 部, 失败 {stats['failed']} 部"
        )
        return {"success": True, "stats": stats}

    @staticmethod
    def _evaluate_ep_expansion(old_rec: dict, resource: dict) -> tuple[bool, bool, str]:
        """
        对比已有记录与当前资源的集数范围，返回 (is_expansion, is_subset_or_older, note)。
        仅对剧集合集区间 (如 S01E01-E17 -> S01E01-E20) 生效。
        """
        if resource.get("media_type") != "tv":
            return False, False, ""
        new_season, _, new_ep_end, new_is_range = TgMessageParser.parse_ep_range(resource.get("ep_tag", ""))
        if new_ep_end is None or not new_is_range:
            return False, False, ""
        old_title_or_key = str(old_rec.get("media_title") or old_rec.get("media_key") or "")
        old_season, _, old_ep_end, _ = TgMessageParser.parse_ep_range(old_title_or_key)
        if old_ep_end is None and old_rec.get("episode"):
            try:
                old_ep_end = int(old_rec["episode"])
            except (ValueError, TypeError):
                old_ep_end = None
        if old_season is not None and new_season is not None and old_season != new_season:
            return False, False, ""
        if old_ep_end is not None:
            if new_ep_end > old_ep_end:
                old_tag = f"S{old_season or new_season or 1:02d}E01-E{old_ep_end:02d}"
                return True, False, f"剧集追更补全 ({old_tag} -> {resource.get('ep_tag')})"
            if new_ep_end < old_ep_end:
                return False, True, f"本地已包含更多集数 (至第 {old_ep_end} 集 >= 新 {new_ep_end} 集)"
        return False, False, ""

    def _decide_against_existing(
        self,
        existing_record: dict,
        resource: dict,
        already_expansion: bool = False,
        expansion_note: str = "",
    ) -> tuple[bool, bool, bool, str]:
        """
        针对已有同媒体记录判定去重、追更扩充或画质洗版，
        返回 (should_proceed, is_upgrade, is_episode_expansion, reason)。
        """
        is_episode_expansion = already_expansion
        decision_reason = expansion_note

        if not is_episode_expansion:
            exp_ok, is_older_subset, exp_note = self._evaluate_ep_expansion(existing_record, resource)
            if exp_ok:
                is_episode_expansion = True
                decision_reason = exp_note
            elif is_older_subset:
                return False, False, False, exp_note

        should_up, up_reason = evaluate_upgrade(existing_record, resource)
        if is_episode_expansion:
            if should_up:
                return True, True, True, f"{decision_reason}; {up_reason}"
            return True, False, True, decision_reason

        if not self._auto_upgrade:
            return False, False, False, "未开启自动洗版"
        if not should_up:
            return (
                False,
                False,
                False,
                f"已有同质或更优资源 (当前得分: {existing_record.get('quality_score', 0)} >= 新资源: {resource.get('quality_score', 0)})",
            )
        return True, True, False, up_reason

    def _prepare_message(
        self, channel: str, msg_id: str, raw_text: str, batch_links: Optional[set] = None
    ) -> tuple[str, Optional[dict]]:
        """
        阶段 A (纯本地、快速)：解析消息并完成链接去重与洗版决策，不执行任何网络转存。
        返回 (状态, 转存任务)：状态为 "no_link" | "skipped" | "pending"，仅 "pending" 时任务非空。
        """
        if not raw_text:
            return "skipped", None

        resource = TgMessageParser.parse_message(text=raw_text, msg_id=msg_id, channel=channel)
        if not resource:
            # 该消息非影视资源或无法识别 123 链接
            return "no_link", None

        # 判断转存目录 ID
        is_tv = (resource.get("media_type") == "tv")
        target_dir_id = self._tv_target_dir_id if is_tv else self._movie_target_dir_id
        media_type_cn = "剧集" if is_tv else "电影"
        title = resource.get("title", "未知影视")
        display_title = str(resource.get("display_title") or resource.get("media_title") or title).strip()

        # 1. 链接级去重与剧集追更扩充识别
        share_url = resource.get("share_url") or ""
        fslink = resource.get("fslink") or ""
        existing_record = None
        is_episode_expansion = False
        expansion_note = ""

        if self._db:
            rec_by_link = None
            if hasattr(self._db, "get_record_by_link"):
                cand = self._db.get_record_by_link(share_url=share_url, fslink=fslink)
                if isinstance(cand, dict):
                    rec_by_link = cand
            if rec_by_link:
                exp_ok, _, exp_note = self._evaluate_ep_expansion(rec_by_link, resource)
                if exp_ok:
                    is_episode_expansion = True
                    existing_record = rec_by_link
                    expansion_note = exp_note
                    logger.info(f"Pan123TgPilot 检测到永久分享链接追更扩充，放行增量补全: 【{display_title}】 ({exp_note})")
                else:
                    logger.info(f"Pan123TgPilot 检测到资源链接/秒传码已在本地库中转存过，直接跳过: 【{display_title}】")
                    return "skipped", None
            elif self._db.has_link_processed(share_url=share_url, fslink=fslink):
                logger.info(f"Pan123TgPilot 检测到资源链接/秒传码已在本地库中转存过，直接跳过: 【{display_title}】")
                return "skipped", None

        # 同一批次内相同分享链接/秒传码去重 (保留调用方显式传入 batch_links 的兼容)
        link_token = str(resource.get("share_key") or resource.get("fs_etag") or "")
        if batch_links is not None and link_token and link_token in batch_links and not is_episode_expansion:
            return "skipped", None

        # 2. 媒体级去重与智能洗版对比 (剧集严格限定同剧名 + 同季集 ep_tag 对比；合集区间支持追更升级)
        media_key = resource.get("media_key", "")
        if self._db and existing_record is None:
            cand_media = self._db.get_record_by_media_key(
                media_key=media_key,
                title=title,
                year=resource.get("year", ""),
                tmdb_id=resource.get("tmdb_id"),
                media_type=resource.get("media_type", "movie"),
                ep_tag=resource.get("ep_tag", ""),
            )
            if isinstance(cand_media, dict):
                existing_record = cand_media

        is_upgrade = False
        decision_reason = expansion_note
        if existing_record:
            should_go, is_upgrade, is_episode_expansion, decision_reason = self._decide_against_existing(
                existing_record,
                resource,
                already_expansion=is_episode_expansion,
                expansion_note=expansion_note,
            )
            if not should_go:
                logger.info(f"Pan123TgPilot 【{display_title}】{decision_reason}，跳过转存")
                return "skipped", None
            if is_episode_expansion and not is_upgrade:
                logger.info(f"Pan123TgPilot 检测到剧集合集追更扩充: 【{display_title}】 ({decision_reason})")
            elif is_upgrade:
                logger.info(
                    f"Pan123TgPilot 发现更高画质资源【{display_title}】: {decision_reason}，准备洗版转存"
                )

        if batch_links is not None and link_token:
            batch_links.add(link_token)

        job = {
            "channel": channel,
            "msg_id": msg_id,
            "resource": resource,
            "title": title,
            "display_title": display_title,
            "target_dir_id": target_dir_id,
            "media_type_cn": media_type_cn,
            "media_key": media_key,
            "existing_record": existing_record,
            "is_upgrade": is_upgrade,
            "is_episode_expansion": is_episode_expansion,
            "decision_reason": decision_reason,
        }
        return "pending", job

    def _process_single_message(self, channel: str, msg_id: str, raw_text: str) -> str:
        """
        处理单条消息的转存决策与执行 (串行便捷入口：先判定再转存)
        返回值: "transferred" | "upgraded" | "skipped" | "failed" | "no_link"
        """
        status, job = self._prepare_message(channel, msg_id, raw_text)
        if job is None:
            return status
        return self._execute_transfer(job)

    def _execute_transfer(self, job: dict) -> str:
        """
        阶段 B (网络 I/O，可并发)：对已通过判定的任务执行分享文件树校准、转存、旧版清理、记录落库与通知。
        返回值: "transferred" | "upgraded" | "skipped" | "failed"
        """
        channel = job["channel"]
        msg_id = job["msg_id"]
        resource = job["resource"]
        title = job["title"]
        display_title = job["display_title"]
        target_dir_id = job["target_dir_id"]
        media_type_cn = job["media_type_cn"]
        media_key = job["media_key"]
        existing_record = job["existing_record"]
        is_upgrade = job["is_upgrade"]
        is_episode_expansion = bool(job.get("is_episode_expansion"))
        decision_reason = job["decision_reason"]

        # 执行转存
        save_success = False
        saved_file_id: Optional[int] = None
        error_msg = ""

        # 构建统一的媒体文件夹名称 (例如: "八仙！ (2026)" 或 "玫瑰战争 (2026)")，同剧集各集统一归集在剧名总文件夹下
        year_str = str(resource.get("year") or "").strip()
        folder_display_name = f"{title} ({year_str})" if year_str else title

        try:
            # 1. 优先使用标准分享链接转存：可完整转存该分享下的整个文件夹与全部伴生文件（视频、字幕、nfo、海报等）
            if resource.get("share_key"):
                share_key = resource["share_key"]
                share_pwd = resource.get("share_pwd", "")
                prefetched_tree: Optional[dict] = None

                # Tier 2: 转存前只读窥探 123 分享文件树，反推真实季集 (如 S01 -> S01E01-E20)、正片体积及缺失规格，并在转存时直接复用目录树
                if self._share_file_inspect and hasattr(self._client, "inspect_share_tree"):
                    try:
                        raw_inspect = self._client.inspect_share_tree(
                            share_key=share_key,
                            share_pwd=share_pwd,
                        )
                    except Exception as ex_ins:
                        logger.debug(f"Pan123TgPilot 预读取分享目录树异常 (降级直接转存): {ex_ins}")
                        raw_inspect = None
                    if isinstance(raw_inspect, tuple) and len(raw_inspect) == 3:
                        ok_ins, tree_data, _ = raw_inspect
                        if ok_ins and isinstance(tree_data, dict):
                            prefetched_tree = tree_data
                            tree_files = tree_data.get("files")
                            if isinstance(tree_files, list) and tree_files:
                                orig_media_type = str(resource.get("media_type") or "movie")
                                orig_display_title = display_title
                                resource = TgMessageParser.calibrate_resource_from_files(resource, tree_files)
                                title = resource.get("title", title)
                                display_title = str(resource.get("display_title") or resource.get("media_title") or title).strip()
                                media_key = resource.get("media_key", media_key)
                                is_tv_cal = (resource.get("media_type") == "tv")
                                if resource.get("media_type") != orig_media_type:
                                    target_dir_id = self._tv_target_dir_id if is_tv_cal else self._movie_target_dir_id
                                    media_type_cn = "剧集" if is_tv_cal else "电影"
                                if display_title != orig_display_title or resource.get("tree_calibrated"):
                                    logger.info(
                                        f"Pan123TgPilot 分享文件树校准完成: 【{orig_display_title}】 -> 【{display_title}】 "
                                        f"(正片 {resource.get('video_count', 0)} 个, key={media_key})"
                                    )

                                # 校准后再次核对数据库去重与洗版 (避免仅标注 S01 的同资源跨频道重复转存)
                                if self._db:
                                    with self._db_lock:
                                        cand_cal = self._db.get_record_by_media_key(
                                            media_key=media_key,
                                            title=title,
                                            year=resource.get("year", ""),
                                            tmdb_id=resource.get("tmdb_id"),
                                            media_type=resource.get("media_type", "movie"),
                                            ep_tag=resource.get("ep_tag", ""),
                                        )
                                    if isinstance(cand_cal, dict):
                                        same_existing = bool(
                                            is_episode_expansion
                                            and existing_record
                                            and cand_cal.get("id") == existing_record.get("id")
                                        )
                                        should_go, new_up, new_exp, new_reason = self._decide_against_existing(
                                            cand_cal,
                                            resource,
                                            already_expansion=same_existing,
                                            expansion_note=decision_reason if same_existing else "",
                                        )
                                        if not should_go:
                                            logger.info(
                                                f"Pan123TgPilot 文件树校准后命中已有库记录，跳过转存: 【{display_title}】 ({new_reason})"
                                            )
                                            return "skipped"
                                        existing_record = cand_cal
                                        is_upgrade = new_up
                                        is_episode_expansion = new_exp
                                        decision_reason = new_reason

                logger.info(
                    f"Pan123TgPilot 发起 123 分享转存 (完整转存文件夹及字幕/nfo刮削伴生文件): 【{display_title}】 "
                    f"(Key: {share_key}) -> 目标目录ID: {target_dir_id}"
                )
                save_kwargs = {
                    "share_key": share_key,
                    "share_pwd": share_pwd,
                    "target_parent_id": target_dir_id,
                    "folder_name": folder_display_name,
                }
                if prefetched_tree is not None:
                    save_kwargs["prefetched_tree"] = prefetched_tree
                success, file_id, msg = self._client.save_share_link(**save_kwargs)
                if success:
                    save_success = True
                    try:
                        saved_file_id = int(file_id) if file_id else None
                    except (ValueError, TypeError):
                        saved_file_id = None
                else:
                    error_msg = msg
            elif resource.get("fslink"):
                # 2. 仅当没有分享链接时，执行单文件秒传码转存 (自动归集至同名文件夹)
                fslink = resource["fslink"]
                logger.info(
                    f"Pan123TgPilot 发起 123 秒传转存: 【{resource.get('fs_filename') or display_title}】 -> "
                    f"目标目录ID: {target_dir_id} (归集文件夹: {folder_display_name})"
                )
                success, file_id, msg = self._client.save_fslink(
                    fslink=fslink,
                    parent_file_id=target_dir_id,
                    folder_name=folder_display_name,
                )
                if success:
                    save_success = True
                    try:
                        saved_file_id = int(file_id) if file_id else None
                    except (ValueError, TypeError):
                        saved_file_id = None
                else:
                    error_msg = msg
        except Exception as e:
            error_msg = str(e)
            logger.error(f"Pan123TgPilot 执行转存接口异常: {e}")

        if not save_success:
            logger.warning(
                f"Pan123TgPilot 转存【{display_title}】失败: {error_msg} (频道: {channel})"
            )
            return "failed"

        # 若是纯画质洗版升级且开启了旧版本自动删除 (追更补全集数时保留已有旧集，不删旧文件)
        old_file_deleted = False
        if (
            is_upgrade
            and not is_episode_expansion
            and self._auto_delete_old_version
            and existing_record
            and existing_record.get("pan_file_id")
        ):
            try:
                old_fid = int(existing_record["pan_file_id"])
                logger.info(
                    f"Pan123TgPilot 洗版成功，正在自动清理旧版低画质文件 (FileID: {old_fid})..."
                )
                del_ok, del_msg = self._client.trash_files([old_fid])
                if del_ok:
                    old_file_deleted = True
                    logger.info(f"Pan123TgPilot 旧版文件 {old_fid} 已成功移入回收站")
                else:
                    logger.warning(f"Pan123TgPilot 旧版文件清理未成功: {del_msg}")
            except Exception as e:
                logger.warning(f"Pan123TgPilot 清理旧版文件异常: {e}")

        # 持久化转存记录 (media_title 保存含 SxxExx 的 display_title，便于清单直观展示季集)
        record_data = {
            "media_key": media_key,
            "channel": channel,
            "channel_name": channel,
            "msg_id": msg_id,
            "media_title": display_title,
            "title": display_title,
            "year": resource.get("year", ""),
            "media_type": resource.get("media_type", "movie"),
            "season": resource.get("season"),
            "episode": resource.get("episode"),
            "resolution": resource.get("resolution", ""),
            "dovi_hdr": resource.get("dovi_hdr", ""),
            "codec": resource.get("codec", ""),
            "file_size": resource.get("file_size", 0),
            "quality_score": resource.get("quality_score", 0),
            "share_url": resource.get("share_url", ""),
            "fslink": resource.get("fslink", ""),
            "target_dir_id": target_dir_id,
            "pan_dir_id": target_dir_id,
            "cloud_file_id": str(saved_file_id) if saved_file_id else None,
            "pan_file_id": saved_file_id,
            "status": "upgraded" if is_upgrade else "saved",
            "error_msg": decision_reason if (is_upgrade or is_episode_expansion) else "首发转存",
            "remark": decision_reason if (is_upgrade or is_episode_expansion) else "首发转存",
        }
        if is_episode_expansion and existing_record and existing_record.get("id"):
            record_data["replace_record_id"] = existing_record["id"]
        if self._db:
            with self._db_lock:
                self._db.save_or_update_record(**record_data)

        # 发送 MoviePilot 系统通知
        action_title = (
            "123云盘画质洗版成功"
            if is_upgrade
            else ("123云盘剧集追更成功" if is_episode_expansion else "123云盘TG转存成功")
        )
        size_gb = (resource.get("file_size") or 0) / (1024.0 ** 3)
        size_str = f"{size_gb:.2f} GB" if size_gb > 0 else "未知"
        notify_content = (
            f"媒体类型: {media_type_cn}\n"
            f"影视名称: {display_title}" + (f" ({resource.get('year')})" if resource.get('year') else "") + "\n"
            f"画质规格: {resource.get('resolution') or '未知'} | {resource.get('codec') or '未知'} | {resource.get('dovi_hdr') or 'SDR'}\n"
            f"文件大小: {size_str}\n"
            f"来源频道: {channel}\n"
            f"目标目录ID: {target_dir_id}\n"
        )
        if is_upgrade:
            notify_content += f"洗版策略: 质量评分升级为 {resource.get('quality_score')} 分 (旧版已{'移至回收站' if old_file_deleted else '保留'})\n"
        elif is_episode_expansion and decision_reason:
            notify_content += f"追更进度: {decision_reason}\n"

        self.notify(action_title, notify_content)
        result_label = "洗版升级" if is_upgrade else ("追更补全" if is_episode_expansion else "首次转存")
        logger.info(f"Pan123TgPilot 【{display_title}】转存完成 ({result_label})")

        return "upgraded" if is_upgrade else "transferred"

    # ------------------------------------------------------------------ 手动识别转存 & 订阅历史检索补缺
    def _manual_parse_items(
        self,
        raw_text: str,
        media_type_override: str = "auto",
        target_dir_id: Any = None,
        inspect_tree: bool = True,
    ) -> list[dict[str, Any]]:
        """解析手动粘贴的一条或多条 123 分享链接 / 秒传码 / 完整文案，可选预扫分享目录树反推片名与季集"""
        blocks = TgMessageParser.split_manual_inputs(raw_text)
        mtype_ov = str(media_type_override or "auto").strip().lower()
        custom_dir: Optional[int] = None
        if target_dir_id is not None and str(target_dir_id).strip().isdigit():
            custom_dir = int(str(target_dir_id).strip())

        parsed_items: list[dict[str, Any]] = []
        for idx, blk in enumerate(blocks, start=1):
            resource = TgMessageParser.parse_message(text=blk, msg_id=f"manual_{idx}", channel="手动转存")
            if not resource:
                parsed_items.append(
                    {
                        "ok": False,
                        "index": idx,
                        "raw": blk[:120],
                        "message": "未识别到有效的 123 分享链接或秒传码",
                    }
                )
                continue

            prefetched_tree: Optional[dict] = None
            if (
                inspect_tree
                and resource.get("share_key")
                and self._client
                and hasattr(self._client, "inspect_share_tree")
            ):
                try:
                    raw_inspect = self._client.inspect_share_tree(
                        share_key=resource["share_key"],
                        share_pwd=resource.get("share_pwd", ""),
                    )
                except Exception as ex_ins:
                    logger.debug(f"Pan123TgPilot 手动识别预读取分享目录树异常: {ex_ins}")
                    raw_inspect = None
                if isinstance(raw_inspect, tuple) and len(raw_inspect) == 3:
                    ok_ins, tree_data, _ = raw_inspect
                    if ok_ins and isinstance(tree_data, dict):
                        prefetched_tree = tree_data
                        tree_files = tree_data.get("files")
                        if isinstance(tree_files, list) and tree_files:
                            resource = TgMessageParser.calibrate_resource_from_files(resource, tree_files)

            if mtype_ov in ("movie", "tv") and resource.get("media_type") != mtype_ov:
                title = str(resource.get("title") or "未知影视")
                year = str(resource.get("year") or "")
                tmdb_id = resource.get("tmdb_id")
                resource["media_type"] = mtype_ov
                if mtype_ov == "movie":
                    resource["season"] = None
                    resource["episode"] = None
                    resource["ep_start"] = None
                    resource["ep_end"] = None
                    resource["is_ep_range"] = False
                    resource["ep_tag"] = ""
                    resource["display_title"] = title
                    resource["media_title"] = title
                else:
                    s_num = int(resource.get("season") or 1)
                    ep_tag = str(resource.get("ep_tag") or f"S{s_num:02d}")
                    resource["season"] = s_num
                    resource["ep_tag"] = ep_tag
                    disp = f"{title} {ep_tag}" if ep_tag.upper() not in title.upper() else title
                    resource["display_title"] = disp
                    resource["media_title"] = disp
                resource["media_key"] = TgMessageParser._build_media_key(
                    title, year, tmdb_id, mtype_ov, str(resource.get("ep_tag") or "")
                )

            is_tv = resource.get("media_type") == "tv"
            resolved_dir = (
                custom_dir
                if custom_dir is not None
                else (self._tv_target_dir_id if is_tv else self._movie_target_dir_id)
            )
            parsed_items.append(
                {
                    "ok": True,
                    "index": idx,
                    "title": resource.get("title", "未知影视"),
                    "display_title": resource.get("display_title") or resource.get("title", "未知影视"),
                    "year": resource.get("year", ""),
                    "media_type": resource.get("media_type", "movie"),
                    "ep_tag": resource.get("ep_tag", ""),
                    "resolution": resource.get("resolution", ""),
                    "codec": resource.get("codec", ""),
                    "dovi_hdr": resource.get("dovi_hdr", ""),
                    "file_size": int(resource.get("file_size") or 0),
                    "quality_score": int(resource.get("quality_score") or 0),
                    "link_type": "share" if resource.get("share_key") else "fslink",
                    "target_dir_id": resolved_dir,
                    "video_count": int(resource.get("video_count") or (1 if resource.get("fslink") else 0)),
                    "resource": resource,
                    "_prefetched_tree": prefetched_tree,
                }
            )
        return parsed_items

    def _manual_transfer_items(
        self,
        raw_text: str,
        media_type_override: str = "auto",
        target_dir_id: Any = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """执行手动识别与转存，并保存最近执行回执供详情页展示"""
        if not self._client:
            return {
                "success": False,
                "message": "123 云盘 Web Token 未配置",
                "transferred": 0,
                "upgraded": 0,
                "skipped": 0,
                "failed": 0,
                "items": [],
            }

        parsed_items = self._manual_parse_items(
            raw_text=raw_text,
            media_type_override=media_type_override,
            target_dir_id=target_dir_id,
            inspect_tree=self._share_file_inspect,
        )
        counts = {"transferred": 0, "upgraded": 0, "skipped": 0, "failed": 0}
        receipt_items: list[dict[str, Any]] = []

        for item in parsed_items:
            if not item.get("ok"):
                counts["failed"] += 1
                receipt_items.append(
                    {
                        "title": item.get("raw", "无效内容"),
                        "status": "failed",
                        "message": item.get("message", "解析失败"),
                    }
                )
                continue

            resource = item["resource"]
            resolved_dir = int(item["target_dir_id"] or 0)
            title = str(resource.get("title") or "未知影视")
            display_title = str(resource.get("display_title") or title).strip()
            media_type_cn = "剧集" if resource.get("media_type") == "tv" else "电影"
            media_key = str(resource.get("media_key") or "")
            share_url = resource.get("share_url") or ""
            fslink = resource.get("fslink") or ""

            existing_record = None
            is_upgrade = False
            is_episode_expansion = False
            decision_reason = "手动转存"

            if not force and self._db:
                with self._db_lock:
                    cand_link = (
                        self._db.get_record_by_link(share_url=share_url, fslink=fslink)
                        if hasattr(self._db, "get_record_by_link")
                        else None
                    )
                    if isinstance(cand_link, dict):
                        exp_ok, _, exp_note = self._evaluate_ep_expansion(cand_link, resource)
                        if exp_ok:
                            is_episode_expansion = True
                            existing_record = cand_link
                            decision_reason = f"手动追更补全 ({exp_note})"
                        else:
                            counts["skipped"] += 1
                            receipt_items.append(
                                {
                                    "title": display_title,
                                    "media_type": resource.get("media_type"),
                                    "ep_tag": resource.get("ep_tag", ""),
                                    "status": "skipped",
                                    "message": "链接/秒传码已在库中",
                                }
                            )
                            continue
                    elif self._db.has_link_processed(share_url=share_url, fslink=fslink):
                        counts["skipped"] += 1
                        receipt_items.append(
                            {
                                "title": display_title,
                                "media_type": resource.get("media_type"),
                                "ep_tag": resource.get("ep_tag", ""),
                                "status": "skipped",
                                "message": "链接/秒传码已在库中",
                            }
                        )
                        continue

                    if existing_record is None:
                        cand_media = self._db.get_record_by_media_key(
                            media_key=media_key,
                            title=title,
                            year=resource.get("year", ""),
                            tmdb_id=resource.get("tmdb_id"),
                            media_type=resource.get("media_type", "movie"),
                            ep_tag=resource.get("ep_tag", ""),
                        )
                        if isinstance(cand_media, dict):
                            existing_record = cand_media

                if existing_record:
                    should_go, is_upgrade, is_episode_expansion, dec_reason = self._decide_against_existing(
                        existing_record,
                        resource,
                        already_expansion=is_episode_expansion,
                        expansion_note=decision_reason if is_episode_expansion else "",
                    )
                    if not should_go:
                        counts["skipped"] += 1
                        receipt_items.append(
                            {
                                "title": display_title,
                                "media_type": resource.get("media_type"),
                                "ep_tag": resource.get("ep_tag", ""),
                                "status": "skipped",
                                "message": dec_reason,
                            }
                        )
                        continue
                    decision_reason = dec_reason

            year_str = str(resource.get("year") or "").strip()
            folder_display_name = f"{title} ({year_str})" if year_str else title
            save_ok = False
            saved_file_id: Optional[int] = None
            err_msg = ""
            try:
                if resource.get("share_key"):
                    save_kwargs: dict[str, Any] = {
                        "share_key": resource["share_key"],
                        "share_pwd": resource.get("share_pwd", ""),
                        "target_parent_id": resolved_dir,
                        "folder_name": folder_display_name,
                    }
                    if item.get("_prefetched_tree") is not None:
                        save_kwargs["prefetched_tree"] = item["_prefetched_tree"]
                    ok_s, fid_s, msg_s = self._client.save_share_link(**save_kwargs)
                else:
                    ok_s, fid_s, msg_s = self._client.save_fslink(
                        fslink=fslink,
                        parent_file_id=resolved_dir,
                        folder_name=folder_display_name,
                    )
                save_ok = bool(ok_s)
                if save_ok:
                    try:
                        saved_file_id = int(fid_s) if fid_s else None
                    except (ValueError, TypeError):
                        saved_file_id = None
                else:
                    err_msg = str(msg_s or "转存失败")
            except Exception as ex_mt:
                err_msg = str(ex_mt)

            if not save_ok:
                counts["failed"] += 1
                logger.warning(f"Pan123TgPilot 手动转存【{display_title}】失败: {err_msg}")
                receipt_items.append(
                    {
                        "title": display_title,
                        "media_type": resource.get("media_type"),
                        "ep_tag": resource.get("ep_tag", ""),
                        "status": "failed",
                        "message": err_msg,
                    }
                )
                continue

            rec_status = "upgraded" if is_upgrade else "saved"
            counts["upgraded" if is_upgrade else "transferred"] += 1
            record_data = {
                "media_key": media_key,
                "channel": "手动转存",
                "channel_name": "手动转存",
                "msg_id": resource.get("msg_id") or "manual",
                "media_title": display_title,
                "title": display_title,
                "year": year_str,
                "media_type": resource.get("media_type", "movie"),
                "season": resource.get("season"),
                "episode": resource.get("episode"),
                "resolution": resource.get("resolution", ""),
                "dovi_hdr": resource.get("dovi_hdr", ""),
                "codec": resource.get("codec", ""),
                "file_size": resource.get("file_size", 0),
                "quality_score": resource.get("quality_score", 0),
                "share_url": share_url,
                "fslink": fslink,
                "target_dir_id": resolved_dir,
                "pan_dir_id": resolved_dir,
                "cloud_file_id": str(saved_file_id) if saved_file_id else None,
                "pan_file_id": saved_file_id,
                "status": rec_status,
                "error_msg": decision_reason,
                "remark": decision_reason,
            }
            if is_episode_expansion and existing_record and existing_record.get("id"):
                record_data["replace_record_id"] = existing_record["id"]
            if self._db:
                with self._db_lock:
                    self._db.save_or_update_record(**record_data)

            self.notify(
                "123云盘手动转存成功",
                f"类型: {media_type_cn}\n名称: {display_title}\n目标目录ID: {resolved_dir}",
            )
            logger.info(f"Pan123TgPilot 手动转存完成: 【{display_title}】 -> 目录ID {resolved_dir}")
            receipt_items.append(
                {
                    "title": display_title,
                    "media_type": resource.get("media_type"),
                    "ep_tag": resource.get("ep_tag", ""),
                    "status": "upgraded" if is_upgrade else "transferred",
                    "message": "转存成功",
                }
            )

        summary_text = (
            f"手动识别转存完成：共 {len(parsed_items)} 条，"
            f"转存 {counts['transferred']}，洗版 {counts['upgraded']}，"
            f"跳过 {counts['skipped']}，失败 {counts['failed']}"
        )
        if hasattr(self, "save_data"):
            try:
                self.save_data(
                    "manual_transfer_last_result",
                    {
                        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "summary": summary_text,
                        "items": receipt_items[:20],
                    },
                )
            except Exception:
                pass

        return {
            "success": counts["failed"] == 0 or (counts["transferred"] + counts["upgraded"]) > 0,
            "message": summary_text,
            "transferred": counts["transferred"],
            "upgraded": counts["upgraded"],
            "skipped": counts["skipped"],
            "failed": counts["failed"],
            "items": receipt_items,
        }

    def _collect_active_subscribe_rules(self) -> list[dict[str, Any]]:
        """汇总手动配置的片名订阅规则及可选的 MoviePilot 宿主订阅列表"""
        rules = list(getattr(self, "_subscribe_rules", []) or [])
        if getattr(self, "_sync_mp_subscribes", False):
            try:
                from app.db.oper.subscribe import SubscribeOper

                sub_list = SubscribeOper().list() or []
                for sub in sub_list:
                    if isinstance(sub, dict):
                        s_name = str(sub.get("name") or "").strip()
                        s_season = sub.get("season")
                    else:
                        s_name = str(getattr(sub, "name", "") or "").strip()
                        s_season = getattr(sub, "season", None)
                    if not s_name:
                        continue
                    rule_txt = f"{s_name} S{int(s_season):02d}" if s_season else s_name
                    parsed = TgMessageParser.parse_subscribe_rule(rule_txt)
                    if parsed:
                        rules.append(parsed)
            except Exception as e:
                logger.debug(f"Pan123TgPilot 同步 MoviePilot 宿主订阅异常: {e}")

        deduped: list[dict[str, Any]] = []
        seen: set[tuple] = set()
        for r in rules:
            key = (r.get("norm_keyword"), r.get("season"), r.get("ep_start"), r.get("ep_end"))
            if key not in seen:
                seen.add(key)
                deduped.append(r)
        return deduped

    def _service_search_subscribes(
        self,
        target_rules: Optional[list[dict[str, Any]]] = None,
        reply_channel: Any = None,
        reply_userid: Any = None,
    ) -> None:
        """定时或后台执行片名订阅检索与缺失集数补全"""
        if not self._enabled:
            return
        if not self._lock.acquire(blocking=False):
            logger.warning("Pan123TgPilot 上一次巡检或补缺任务仍在进行中，跳过本次订阅检索")
            if reply_channel is not None or reply_userid is not None:
                self._reply_message(
                    "⏳ 订阅补缺排队提示",
                    "当前已有巡检或补缺任务正在执行中，请稍后再试。",
                    channel=reply_channel,
                    userid=reply_userid,
                )
            return
        try:
            self._is_checking = True
            res = self.execute_search_subscribes(target_rules=target_rules)
            if reply_channel is not None or reply_userid is not None:
                self._reply_message(
                    "📌 123云盘订阅补缺结果",
                    str(res.get("msg") or "执行完成"),
                    channel=reply_channel,
                    userid=reply_userid,
                )
        except Exception as e:
            logger.error(f"Pan123TgPilot 订阅检索调度异常: {e}")
            if reply_channel is not None or reply_userid is not None:
                self._reply_message(
                    "❌ 订阅补缺异常",
                    f"执行出错：{e}",
                    channel=reply_channel,
                    userid=reply_userid,
                )
        finally:
            self._is_checking = False
            self._lock.release()

    def _get_saved_episodes_for_rule(self, rule: dict[str, Any]) -> dict[int, set[int]]:
        """汇总本地库中已转存的该订阅剧集按季分组的集数集合（忽略失败记录）"""
        saved_by_season: dict[int, set[int]] = {}
        if not self._db or not rule:
            return saved_by_season
        norm_kw = str(rule.get("norm_keyword") or "")
        kw = str(rule.get("keyword") or "").strip()
        if not norm_kw or not kw:
            return saved_by_season

        try:
            records = self._db.list_records(limit=200, keyword=kw, media_type="tv") or []
        except Exception as e:
            logger.debug(f"Pan123TgPilot 查询订阅已存剧集记录异常 ({kw}): {e}")
            return saved_by_season

        if not isinstance(records, list):
            return saved_by_season

        for rec in records:
            if not isinstance(rec, dict):
                continue
            if str(rec.get("status") or "").strip().lower() == "failed":
                continue
            raw_title = str(rec.get("media_title") or rec.get("title") or "")
            norm_title = re.sub(r"[^\w\u4e00-\u9fa5]", "", raw_title).lower()
            if not norm_title or norm_kw not in norm_title:
                continue

            rec_season: Optional[int] = None
            raw_s = rec.get("season")
            if raw_s is not None:
                try:
                    rec_season = int(raw_s)
                except (ValueError, TypeError):
                    rec_season = None
            if rec_season is None:
                s_src = f"{raw_title} {rec.get('media_key') or ''}"
                m_s = re.search(r"S(\d{1,2})", s_src, re.IGNORECASE)
                if m_s:
                    rec_season = int(m_s.group(1))
            if rec_season is None:
                continue

            eps = TgMessageParser.extract_covered_episodes(rec, target_season=rec_season)
            if eps:
                saved_by_season.setdefault(rec_season, set()).update(eps)

        return saved_by_season

    def execute_search_subscribes(self, target_rules: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
        """检索所有已配置 TG 频道的历史消息，按片名订阅规则精准补全缺失电影/剧集集数"""
        if not self._client or not self._watcher or not self._db:
            return {"success": False, "msg": "插件未完成初始化或缺少配置"}
        if not self._tg_channels:
            return {"success": True, "msg": "未配置监控 TG 频道", "stats": {}}

        rules = list(target_rules) if target_rules else self._collect_active_subscribe_rules()
        if not rules:
            return {"success": True, "msg": "未配置任何影视订阅名称", "stats": {}}

        stats = {
            "rules_checked": len(rules),
            "messages_matched": 0,
            "transferred": 0,
            "upgraded": 0,
            "skipped": 0,
            "failed": 0,
        }
        max_pages = max(1, min(10, int(getattr(self, "_subscribe_search_max_pages", 3) or 3)))
        logger.info(
            f"Pan123TgPilot 开始订阅检索补缺: {len(rules)} 条订阅 × {len(self._tg_channels)} 个频道 (每频道最多翻 {max_pages} 页)..."
        )

        jobs: list[dict[str, Any]] = []
        seen_msg_keys: set[tuple[str, str]] = set()
        for rule in rules:
            kw = rule["keyword"]
            queries = TgMessageParser.build_subscribe_search_queries(rule)
            saved_by_season = self._get_saved_episodes_for_rule(rule)

            for ch in self._tg_channels:
                if self._stop_event.is_set():
                    break

                chan_hits: dict[str, str] = {}
                hit_cap_reached = False
                for q in queries:
                    if self._stop_event.is_set():
                        break
                    try:
                        hits = self._watcher.search_channel_messages(
                            ch,
                            q,
                            max_pages=max_pages,
                            stop_event=self._stop_event,
                        )
                    except Exception as e:
                        logger.warning(f"Pan123TgPilot 检索频道 {ch} 关键词「{q}」异常: {e}")
                        continue
                    if len(hits) >= 20:
                        hit_cap_reached = True
                    for m_id, m_text in hits:
                        mid_str = str(m_id)
                        if mid_str not in chan_hits:
                            chan_hits[mid_str] = m_text

                found_by_season: dict[int, set[int]] = {}

                def _process_channel_hits(hit_pairs: list[tuple[str, str]]) -> None:
                    sorted_pairs = sorted(
                        hit_pairs,
                        key=lambda pair: (0, int(pair[0])) if str(pair[0]).isdigit() else (1, str(pair[0])),
                    )
                    for m_id, m_text in sorted_pairs:
                        msg_uid = (self._normalize_channel_key(ch), str(m_id))
                        if msg_uid in seen_msg_keys:
                            continue
                        parsed = TgMessageParser.parse_message(text=m_text, msg_id=str(m_id), channel=ch)
                        if not parsed or not TgMessageParser.matches_subscribe_rule(parsed, rule):
                            continue
                        seen_msg_keys.add(msg_uid)
                        stats["messages_matched"] += 1

                        if parsed.get("media_type") == "tv":
                            p_season = parsed.get("season")
                            if p_season is not None:
                                try:
                                    s_int = int(p_season)
                                    eps = TgMessageParser.extract_covered_episodes(parsed, target_season=s_int)
                                    if eps:
                                        found_by_season.setdefault(s_int, set()).update(eps)
                                except (ValueError, TypeError):
                                    pass

                        try:
                            status, job = self._prepare_message(channel=ch, msg_id=str(m_id), raw_text=m_text)
                        except Exception as e:
                            logger.error(f"Pan123TgPilot 订阅预处理消息异常 ({ch}/{m_id}): {e}")
                            stats["failed"] += 1
                            continue
                        if job is not None:
                            jobs.append(job)
                        elif status == "skipped":
                            stats["skipped"] += 1

                _process_channel_hits(list(chan_hits.items()))

                # 若触及 Telegram t.me/s 单词 22 条硬上限，先追搜「全集 / 合集」打包帖以一次性覆盖长剧
                if hit_cap_reached and not self._stop_event.is_set():
                    for pack_suffix in ("全集", "合集"):
                        if self._stop_event.is_set():
                            break
                        q_pack = f"{kw} {pack_suffix}"
                        try:
                            hits_pack = self._watcher.search_channel_messages(
                                ch,
                                q_pack,
                                max_pages=1,
                                stop_event=self._stop_event,
                            )
                            _process_channel_hits(hits_pack)
                        except Exception as e:
                            logger.warning(f"Pan123TgPilot 检索合集打包帖异常 ({ch}/{q_pack}): {e}")

                has_explicit_ep_range = rule.get("ep_start") is not None and rule.get("ep_end") is not None
                chase_limit = max(0, min(100, int(getattr(self, "_subscribe_chase_limit", 15))))
                if chase_limit > 0 and not self._stop_event.is_set() and (hit_cap_reached or has_explicit_ep_range):
                    target_season: Optional[int] = None
                    if rule.get("season") is not None:
                        target_season = int(rule["season"])
                    elif 1 in found_by_season or 1 in saved_by_season:
                        target_season = 1
                    else:
                        target_season = next(
                            (s for s in sorted(set(found_by_season) | set(saved_by_season)) if s > 0),
                            None,
                        )

                    if target_season is not None and target_season > 0:
                        known_eps = set(saved_by_season.get(target_season, set())) | set(
                            found_by_season.get(target_season, set())
                        )
                        if rule.get("ep_start") is not None:
                            w1 = int(rule["ep_start"])
                            w2 = int(rule.get("ep_end") or w1)
                            missing_eps = [ep for ep in range(min(w1, w2), max(w1, w2) + 1) if ep not in known_eps]
                        elif known_eps:
                            max_ep = max(known_eps)
                            missing_eps = [ep for ep in range(1, max_ep) if ep not in known_eps]
                        else:
                            missing_eps = []

                        ch_key = self._normalize_channel_key(ch)
                        now_ts = time.time()
                        filtered_missing: list[int] = []
                        for ep in missing_eps:
                            miss_key = f"{ch_key}|{rule['norm_keyword']}|S{target_season:02d}E{ep}"
                            cached_ts = self._subscribe_miss_cache.get(miss_key)
                            if not has_explicit_ep_range and cached_ts is not None and (now_ts - float(cached_ts)) < 86400:
                                continue
                            filtered_missing.append(ep)

                        if filtered_missing:
                            chase_eps = filtered_missing[:chase_limit]
                            logger.info(
                                f"Pan123TgPilot 频道 {ch}「{kw} S{target_season:02d}」触及搜索上限或指定缺集，"
                                f"启动缺失单集精准追搜 ({len(chase_eps)}/{len(filtered_missing)} 集): {chase_eps}"
                            )
                            for ep in chase_eps:
                                if self._stop_event.is_set():
                                    break
                                for q_ep in TgMessageParser.format_episode_queries(kw, target_season, ep):
                                    if self._stop_event.is_set():
                                        break
                                    try:
                                        hits_ep = self._watcher.search_channel_messages(
                                            ch,
                                            q_ep,
                                            max_pages=1,
                                            stop_event=self._stop_event,
                                        )
                                        _process_channel_hits(hits_ep)
                                    except Exception as e:
                                        logger.warning(f"Pan123TgPilot 追搜缺集异常 ({ch}/{q_ep}): {e}")
                                    if ep in found_by_season.get(target_season, set()):
                                        break

                                miss_key = f"{ch_key}|{rule['norm_keyword']}|S{target_season:02d}E{ep}"
                                if ep not in found_by_season.get(target_season, set()):
                                    self._subscribe_miss_cache[miss_key] = time.time()
                                else:
                                    self._subscribe_miss_cache.pop(miss_key, None)

        # 批内去重，避免多频道/多条同资源重复转存
        best_jobs: dict[str, dict] = {}
        order_keys: list[str] = []
        for idx, job in enumerate(jobs):
            key = str(job.get("media_key") or f"__sub_{idx}")
            if key not in best_jobs:
                best_jobs[key] = job
                order_keys.append(key)
            else:
                stats["skipped"] += 1
                new_score = (job.get("resource") or {}).get("quality_score", 0)
                cur_score = (best_jobs[key].get("resource") or {}).get("quality_score", 0)
                if new_score > cur_score:
                    best_jobs[key] = job

        for key in order_keys:
            if self._stop_event.is_set():
                break
            job = best_jobs[key]
            try:
                res = self._execute_transfer(job)
            except Exception as e:
                logger.error(f"Pan123TgPilot 订阅补缺转存异常: {e}")
                res = "failed"
            if res == "transferred":
                stats["transferred"] += 1
            elif res == "upgraded":
                stats["upgraded"] += 1
            elif res in ("skipped", "cancelled"):
                stats["skipped"] += 1
            else:
                stats["failed"] += 1

        summary_text = (
            f"订阅检索补缺完成：{stats['rules_checked']} 条规则命中 {stats['messages_matched']} 条，"
            f"补全转存 {stats['transferred']}，洗版 {stats['upgraded']}，"
            f"已存跳过 {stats['skipped']}，失败 {stats['failed']}"
        )
        logger.info(f"Pan123TgPilot {summary_text}")
        if hasattr(self, "save_data"):
            try:
                now_ts = time.time()
                pruned_miss = {
                    k: v
                    for k, v in (self._subscribe_miss_cache or {}).items()
                    if isinstance(v, (int, float)) and (now_ts - float(v)) < 86400
                }
                self._subscribe_miss_cache = pruned_miss
                self.save_data("subscribe_ep_miss_cache", pruned_miss)
            except Exception:
                pass
            try:
                self.save_data(
                    "subscribe_search_last_result",
                    {"time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "summary": summary_text},
                )
            except Exception:
                pass
        return {"success": True, "msg": summary_text, "stats": stats}

    # ------------------------------------------------------------------ 表单构造辅助 (移动端自适应)
    @staticmethod
    def _col(content: list[dict], md: int = 6) -> dict:
        """统一栏位：手机 (cols=12) 单列堆叠，平板/桌面 (md) 才并排"""
        return {"component": "VCol", "props": {"cols": 12, "md": md}, "content": content}

    @staticmethod
    def _switch(model: str, label: str, hint: str = "") -> dict:
        props: dict[str, Any] = {"model": model, "label": label, "color": "primary", "density": "comfortable"}
        if hint:
            props.update({"hint": hint, "persistent-hint": True})
        return {"component": "VSwitch", "props": props}

    @staticmethod
    def _field(model: str, label: str, hint: str = "", **extra: Any) -> dict:
        props: dict[str, Any] = {"model": model, "label": label, "variant": "outlined", "density": "comfortable"}
        if hint:
            props.update({"hint": hint, "persistent-hint": True})
        props.update(extra)
        return {"component": "VTextField", "props": props}

    @staticmethod
    def _section(title: str, icon: str, rows: list[dict]) -> dict:
        """配置分组卡片：标题 + 若干行"""
        return {
            "component": "VCard",
            "props": {"variant": "tonal", "class": "mb-3"},
            "content": [
                {"component": "VCardTitle", "props": {"class": "text-subtitle-1"}, "text": f"{title}"},
                {"component": "VCardText", "content": rows},
            ],
        }

    def get_form(self) -> tuple[list[dict], dict[str, Any]]:
        """定义 MoviePilot V3 后台插件配置表单 (分组卡片 + 手机单列自适应)"""
        col, sw, fld = self._col, self._switch, self._field

        manual_card = self._section("⚡ 手动识别与转存 (123 分享链接 / 秒传码)", "mdi-link-plus", [
            {"component": "VRow", "content": [
                col([{
                    "component": "VTextarea",
                    "props": {
                        "model": "manual_transfer_input",
                        "label": "粘贴 123 分享链接 / 提取码 / 123FSLinkV2 秒传码",
                        "variant": "outlined",
                        "rows": 3,
                        "auto-grow": True,
                        "placeholder": "支持单条或批量粘贴：\nhttps://www.123pan.com/s/xxxx?pwd=1234\n123FSLinkV2$md5#size#片名.2026.mkv",
                        "hint": "填入后点击底部「保存」即刻识别并转存，执行后自动清空本输入框防重复触发；裸分享链接会自动扫描目录树反推片名与季集",
                        "persistent-hint": True,
                    },
                }], md=12),
                col([{
                    "component": "VSelect",
                    "props": {
                        "model": "manual_transfer_media_type",
                        "label": "分类覆盖",
                        "variant": "outlined",
                        "density": "comfortable",
                        "items": [
                            {"title": "自动识别 (默认)", "value": "auto"},
                            {"title": "强制归类为电影", "value": "movie"},
                            {"title": "强制归类为剧集", "value": "tv"},
                        ],
                    },
                }], md=4),
                col([fld(
                    "manual_transfer_dir_id",
                    "指定目标目录 ID (可选)",
                    "留空则自动按电影/剧集分流到默认目录",
                    placeholder="留空自动分流",
                )], md=4),
                col([sw(
                    "manual_transfer_force",
                    "忽略去重强制转存",
                    "开启后跳过历史记录去重对比，强制重新转存一次",
                )], md=4),
            ]},
        ])

        basic = self._section("基础设置", "mdi-cog", [
            {"component": "VRow", "content": [
                col([sw("enabled", "启用插件")], md=4),
                col([sw("notify_enabled", "发送转存成功通知")], md=4),
                col([sw("run_now_on_save", "保存后立即运行一次", "保存后自动触发一次巡检并自动恢复为关闭状态")], md=4),
            ]},
        ])

        pan = self._section("123 云盘", "mdi-cloud", [
            {"component": "VRow", "content": [
                col([fld(
                    "pan123_token", "123 云盘 Web Token", "网页登录后 F12 复制请求头 Authorization (可不带 Bearer)",
                    type="password", placeholder="Authorization / Token",
                )], md=12),
                col([fld(
                    "movie_target_dir_id", "电影目录 ID", "网盘文件夹 URL 末尾的数字，0 为根目录",
                    placeholder="例如 17439195",
                )]),
                col([fld(
                    "tv_target_dir_id", "剧集目录 ID", "识别到剧集 (SxxExx) 时转存至此",
                    placeholder="例如 17439196",
                )]),
            ]},
        ])

        tg = self._section("Telegram 监控", "mdi-send", [
            {"component": "VRow", "content": [
                col([{
                    "component": "VTextarea",
                    "props": {
                        "model": "tg_channels", "label": "监控频道", "variant": "outlined",
                        "rows": 3, "auto-grow": True, "placeholder": "@Pan123Movie, @regeng123, @yun123pan",
                        "hint": "多个频道用逗号或换行分隔", "persistent-hint": True,
                    },
                }], md=12),
                col([fld("check_interval", "检查周期 (分钟)", "默认 10 分钟", type="number", placeholder="10")]),
                col([fld(
                    "tg_max_pages_per_run",
                    "单轮最大补漏翻页数",
                    "每页约 20 条消息，默认 5 页 (单轮最多无缝补齐约 100 条爆发消息，范围 1-20)；填 1 仅抓首页",
                    type="number",
                    placeholder="5",
                )]),
                col([fld(
                    "tg_proxy", "Telegram 代理 (可选)",
                    "留空则继承 MoviePilot 全局代理；Docker 内请勿填 127.0.0.1",
                    placeholder="http://192.168.1.100:7890",
                )]),
                col([fld(
                    "tg_bot_token", "Bot Token (可选)", "留空使用 t.me/s/ 公开预览，无需 Bot",
                    type="password", placeholder="123456789:ABCdef...",
                )], md=12),
                col([sw(
                    "backfill_on_save",
                    "保存后立即回溯补漏",
                    "临时忽略游标向后翻满「单轮最大补漏翻页数」补抓遗漏的历史消息（已转存自动跳过），触发后自动复位关闭",
                )], md=12),
            ]},
        ])

        subscribe = self._section("📌 影视订阅与缺失集数补全", "mdi-bookmark-plus", [
            {"component": "VRow", "content": [
                col([{
                    "component": "VTextarea",
                    "props": {
                        "model": "subscribe_keywords",
                        "label": "订阅影视名称列表 (每行一条)",
                        "variant": "outlined",
                        "rows": 3,
                        "auto-grow": True,
                        "placeholder": "谷雨\n庆余年 S02\n折月亮 S01E03-E08",
                        "hint": "支持纯片名（全量检索补缺）或附带季/集数范围（如 S02 / S01E03-E08），精准检索已监控 TG 频道历史消息并自动跳过已有集数",
                        "persistent-hint": True,
                    },
                }], md=12),
                col([sw(
                    "sync_mp_subscribes",
                    "同步 MoviePilot 宿主订阅列表",
                    "开启后自动合并 MoviePilot「订阅」中的电影/剧集名称一起检索补缺",
                )], md=6),
                col([sw(
                    "search_subscribes_on_save",
                    "保存后立即检索订阅并补缺",
                    "保存配置后立即后台检索一遍订阅并自动复位关闭开关",
                )], md=6),
                col([fld(
                    "subscribe_search_max_pages",
                    "单频道检索翻页上限",
                    "每个订阅词在单频道内最多向后检索页数 (1-10，默认 3 页 ≈ 60 条历史命中)",
                    type="number",
                    placeholder="3",
                )], md=4),
                col([fld(
                    "subscribe_chase_limit",
                    "单轮缺失单集追搜上限",
                    "触及 TG 22 条上限时每轮自动追搜缺集数 (0-100，默认 15；百集长剧可分轮续追并带 24h 空结果负缓存；亦可在 TG 发 /pan123_sub 片名 直接触发)",
                    type="number",
                    placeholder="15",
                )], md=4),
                col([fld(
                    "subscribe_search_interval_hours",
                    "定时自动检索周期 (小时)",
                    "0 = 仅手动触发（默认）；填 N (如 6 或 12) 则每 N 小时自动检索补缺一次",
                    type="number",
                    placeholder="0",
                )], md=4),
            ]},
        ])

        forum = self._section("论坛资源 (pan1.me)", "mdi-forum", [
            {"component": "VRow", "content": [
                col([sw("pan1me_enabled", "启用 pan1.me 监控", "同步抓取 pan1.me 影视板块的 123 分享链接")], md=4),
                col([sw("pan1me_auto_checkin", "每日自动签到", "每天首次巡检自动完成论坛签到赚取积分/金币")], md=4),
                col([sw("pan1me_auto_reply", "自动回复解锁隐藏贴", "遇到回复可见的未转存新帖时自动礼貌回复解锁 (按轮限流防封)")], md=4),
                col([fld(
                    "pan1me_url", "论坛地址", "默认 https://pan1.me",
                    placeholder="https://pan1.me",
                )]),
                col([fld(
                    "pan1me_forum_ids", "监控板块 ID / 链接",
                    "支持填数字 ID 或完整版块 URL，默认 2(电影),48(电视剧),37(动漫),52(综艺)",
                    placeholder="2,48,37,52",
                )]),
                col([fld(
                    "pan1me_username", "论坛账号 / 邮箱", "用于自动登录、签到及回复解锁",
                    placeholder="用户名或邮箱",
                )]),
                col([fld(
                    "pan1me_password", "论坛密码", "留空或触发验证码时可改填下方 Cookie",
                    type="password", placeholder="论坛登录密码",
                )]),
                col([fld(
                    "pan1me_cookie", "备用登录 Cookie (可选)",
                    "当论坛开启验证码无法自动登录时，可从浏览器 F12 复制 Cookie 填入",
                    type="password", placeholder="bbs_sid=...; bbs_token=...",
                )], md=12),
                col([fld(
                    "pan1me_max_reply_per_run", "单轮最多自动回复贴数",
                    "限制单次巡检最多回复多少贴 (范围 0-20，默认 3)",
                    type="number", placeholder="3",
                )]),
                col([fld(
                    "pan1me_daily_reply_limit", "每日最多自动回复贴数",
                    "防止触及账号每日回帖封顶 (范围 0-100，默认 10；0 为不另设上限；若站方提示已达上限也会当日自动熔断并在次日恢复)",
                    type="number", placeholder="10",
                )]),
                col([{
                    "component": "VTextarea",
                    "props": {
                        "model": "pan1me_keywords", "label": "关键词过滤 (可选)", "variant": "outlined",
                        "rows": 2, "auto-grow": True,
                        "placeholder": "留空则抓取所选板块全部新帖；填写关键词 (逗号分隔) 则仅处理命中片名",
                        "hint": "如只想自动解锁/转存特定剧集可在此填写，降低回帖频次", "persistent-hint": True,
                    },
                }], md=12),
            ]},
        ])

        upgrade = self._section("洗版与数据", "mdi-database", [
            {"component": "VRow", "content": [
                col([sw("auto_upgrade", "智能画质洗版", "同一影视出现更高评分版本时自动转存")]),
                col([sw("auto_delete_old_version", "洗版后清理旧版本", "旧版文件移入网盘回收站")]),
                col([sw("share_file_inspect", "分享文件树精准校准", "转存前预先解析分享目录内的视频文件，自动校准 SxxExx 季集与真实体积并避免重复转存")]),
                col([fld(
                    "msg_concurrency", "消息并发转存数", "同时转存的资源数 (1-8，默认 3)；调高可提速，但过高可能触发 123 风控，1 为串行",
                    type="number", placeholder="3",
                )]),
                col([fld(
                    "file_concurrency", "单分享文件并发数", "单个分享内同时秒传的文件数 (1-8，默认 4)；剧集集数多时提速明显，1 为串行",
                    type="number", placeholder="4",
                )]),
                col([fld(
                    "retention_days", "记录保留天数", "0 = 永久保留；填 N 则每天 03:00 清理 N 天前的记录 (清理后同资源可能被重新转存)",
                    type="number", placeholder="0",
                )], md=12),
                col([fld(
                    "clear_records_target",
                    "清理指定频道记录并重扫 (一次性)",
                    "填入要清理的频道名 (如 @xx123pan，多频道用逗号分隔) 或填 ALL 清空全部记录；仅删插件记录、不删 123 云盘文件，保存执行后自动清空输入框并立即重扫",
                    placeholder="例如: @xx123pan 或 ALL",
                )], md=12),
            ]},
        ])

        form = [
            {
                "component": "VAlert",
                "props": {
                    "type": "info", "variant": "tonal", "density": "compact", "class": "mb-3",
                    "text": "实时监控 Telegram 频道及 pan1.me 论坛板块，按画质评分自动转存/洗版到 123 云盘，支持每日签到、分享链接与 123FSLinkV2 秒传码。",
                },
            },
            manual_card, basic, pan, tg, subscribe, forum, upgrade,
        ]

        model = {
            "enabled": False,
            "run_now_on_save": False,
            "manual_transfer_input": "",
            "manual_transfer_media_type": "auto",
            "manual_transfer_dir_id": "",
            "manual_transfer_force": False,
            "pan123_token": "",
            "movie_target_dir_id": "",
            "tv_target_dir_id": "",
            "tg_channels": "@Pan123Movie, @regeng123, @yun123pan",
            "check_interval": 10,
            "tg_max_pages_per_run": 5,
            "backfill_on_save": False,
            "tg_proxy": "",
            "tg_bot_token": "",
            "subscribe_keywords": "",
            "sync_mp_subscribes": False,
            "search_subscribes_on_save": False,
            "subscribe_search_max_pages": 3,
            "subscribe_chase_limit": 15,
            "subscribe_search_interval_hours": 0,
            "pan1me_enabled": False,
            "pan1me_url": "https://pan1.me",
            "pan1me_username": "",
            "pan1me_password": "",
            "pan1me_cookie": "",
            "pan1me_forum_ids": "2,48,37,52",
            "pan1me_auto_reply": True,
            "pan1me_max_reply_per_run": 3,
            "pan1me_daily_reply_limit": 10,
            "pan1me_auto_checkin": True,
            "pan1me_keywords": "",
            "auto_upgrade": True,
            "auto_delete_old_version": True,
            "share_file_inspect": True,
            "notify_enabled": False,
            "retention_days": 0,
            "clear_records_target": "",
            "msg_concurrency": 3,
            "file_concurrency": 4,
        }
        return form, model

    # ------------------------------------------------------------------ 详情页
    @staticmethod
    def _stat_card(color: str, label: str, value: Any) -> dict:
        return {
            "component": "VCol",
            "props": {"cols": 6, "md": 3},
            "content": [{
                "component": "VCard",
                "props": {"color": color, "variant": "tonal"},
                "content": [{
                    "component": "VCardItem",
                    "content": [
                        {"component": "VCardSubtitle", "text": label},
                        {"component": "VCardTitle", "text": str(value)},
                    ],
                }],
            }],
        }

    @staticmethod
    def _record_to_row(r: dict) -> dict:
        """把数据库记录转成数据表行（剧集自动保障携带 SxxExx 标识）"""
        size_bytes = r.get("file_size") or 0
        size_str = f"{size_bytes / (1024.0 ** 3):.2f} GB" if size_bytes > 0 else "-"
        spec = " / ".join([x for x in (r.get("resolution"), r.get("codec"), r.get("dovi_hdr")) if x]) or "-"
        status = str(r.get("status") or "").lower()
        status_text = {"saved": "首发转存", "upgraded": "洗版升级", "ignored": "已跳过"}.get(
            status, "首发转存" if "save" in status else (status.upper() or "已转存")
        )
        title_text = str(r.get("media_title") or r.get("title") or "").strip()
        if not title_text and r.get("fslink"):
            m_fn = re.search(r"#([^#]+\.(?:mkv|mp4|ts|avi|mov|iso|rmvb|flv))", r["fslink"], re.IGNORECASE)
            if m_fn:
                title_text = m_fn.group(1)

        # 若为剧集记录且标题尚未标注 SxxExx，自动从 media_key 或 fslink 补齐
        m_type = str(r.get("media_type") or "").lower()
        m_key = str(r.get("media_key") or "")
        if title_text and (m_type == "tv" or m_key.startswith("tv_")):
            if not re.search(r"\bS\d{1,3}(?:-S\d{1,3}|E\d{1,4})?", title_text, re.IGNORECASE):
                m_ep = re.search(r"_(S\d{1,3}(?:-S\d{1,3}|E\d{1,4}(?:-E?\d{1,4})?)?)$", m_key, re.IGNORECASE)
                if not m_ep and r.get("fslink"):
                    m_ep = re.search(r"\b(S\d{1,3}E\d{1,4}(?:-E?\d{1,4})?)\b", str(r.get("fslink")), re.IGNORECASE)
                if m_ep:
                    title_text = f"{title_text} {m_ep.group(1).upper()}"

        return {
            "id": r.get("id"),
            "title": title_text or "-",
            "spec": spec,
            "size": size_str,
            "score": int(r.get("quality_score") or 0),
            "channel": r.get("channel") or "-",
            "status": status_text,
            "time": str(r.get("updated_at") or r.get("created_at") or "-")[:19],
        }

    @staticmethod
    def _records_table(rows_data: list[dict], plugin_id: str = "Pan123TgPilot") -> dict:
        """用 VTable 逐行渲染一页记录 (移动端可横向滚动，支持单条清理操作)"""
        heads = ["影视名称", "画质 (分辨率/编码/HDR)", "大小", "评分", "来源频道", "类型", "转存时间", "操作"]
        keys = ["title", "spec", "size", "score", "channel", "status", "time"]
        if rows_data:
            trs = []
            for row in rows_data:
                tds = [{"component": "td", "text": str(row[k])} for k in keys]
                rec_id = row.get("id")
                if rec_id is not None:
                    tds.append(
                        {
                            "component": "td",
                            "text": "",
                            "content": [
                                {
                                    "component": "VBtn",
                                    "props": {
                                        "size": "x-small",
                                        "variant": "text",
                                        "color": "error",
                                        "text": "删除",
                                    },
                                    "text": "删除",
                                    "events": {
                                        "click": {
                                            "api": f"plugin/{plugin_id}/clear_records",
                                            "method": "get",
                                            "params": {"record_id": rec_id},
                                        }
                                    },
                                }
                            ],
                        }
                    )
                else:
                    tds.append({"component": "td", "text": "-"})
                trs.append({"component": "tr", "content": tds})
        else:
            trs = [{"component": "tr", "content": [{
                "component": "td", "props": {"colspan": len(heads), "class": "text-center text-grey py-4"},
                "text": "暂无转存记录，抓取并转存资源后将在此展示",
            }]}]
        return {
            "component": "VTable",
            "props": {"density": "compact", "hover": True, "class": "text-no-wrap"},
            "content": [
                {"component": "thead", "content": [
                    {"component": "tr", "content": [{"component": "th", "text": h} for h in heads]}
                ]},
                {"component": "tbody", "content": trs},
            ],
        }

    def _load_ui_view_state(self) -> None:
        """从插件持久化存储恢复详情页视图状态（页码、每页条数、媒体类型、状态过滤）"""
        if not hasattr(self, "get_data"):
            return
        try:
            saved = self.get_data("ui_view_state")
            if isinstance(saved, dict):
                if "page" in saved:
                    self._ui_page = max(1, int(saved["page"] or 1))
                if "page_size" in saved:
                    self._ui_page_size = min(100, max(5, int(saved["page_size"] or self.PAGE_SIZE)))
                if "media_type" in saved and str(saved["media_type"]).lower() in ("all", "movie", "tv"):
                    self._ui_media_type = str(saved["media_type"]).lower()
                if "status" in saved and saved["status"]:
                    self._ui_status = str(saved["status"]).upper()
        except Exception:
            pass

    def _save_ui_view_state(self) -> None:
        """将详情页当前视图状态持久化保存，防止多 Worker 或重载丢失状态"""
        if not hasattr(self, "save_data"):
            return
        try:
            self.save_data(
                "ui_view_state",
                {
                    "page": self._ui_page,
                    "page_size": self._ui_page_size,
                    "media_type": self._ui_media_type,
                    "status": self._ui_status,
                },
            )
        except Exception:
            pass

    def _build_ui_page_btn(
        self,
        text: str,
        *,
        page: Optional[int] = None,
        page_size: Optional[int] = None,
        media_type: Optional[str] = None,
        status: Optional[str] = None,
        color: str = "default",
        variant: str = "outlined",
        size: str = "small",
        disabled: bool = False,
        min_width: Optional[str] = None,
    ) -> dict:
        """构建绑定 /ui_page 事件的交互按钮，点击后自动更新视图状态并触发详情页重绘"""
        plugin_id = self.__class__.__name__
        params: dict[str, Any] = {}
        if page is not None:
            params["page"] = int(page)
        if page_size is not None:
            params["page_size"] = int(page_size)
        if media_type is not None:
            params["media_type"] = str(media_type)
        if status is not None:
            params["status"] = str(status)

        props: dict[str, Any] = {
            "size": size,
            "variant": variant,
            "color": color,
            "disabled": disabled,
            "class": "ma-1",
            "text": text,
        }
        if min_width:
            props["style"] = f"min-width: {min_width};"

        btn: dict[str, Any] = {
            "component": "VBtn",
            "props": props,
            "text": text,
        }
        if not disabled:
            btn["events"] = {
                "click": {
                    "api": f"plugin/{plugin_id}/ui_page",
                    "method": "get",
                    "params": params,
                }
            }
        return btn

    def get_page(self) -> list[dict]:
        """插件详情页：状态统计看板 + 分类/状态筛选工具栏 + 交互式分页数据表 (与 Pan123Pilot v1.5.3 同款分页体验)"""
        self._load_ui_view_state()

        status_text = "运行中" if self._enabled else "未启用"
        channels_str = ", ".join(self._tg_channels) if self._tg_channels else "未配置"
        last_check = self._last_check_time.strftime("%Y-%m-%d %H:%M:%S") if self._last_check_time else "尚未执行"
        retention = f"{self._retention_days} 天" if self._retention_days > 0 else "永久"

        cur_media_type = str(getattr(self, "_ui_media_type", "all") or "all").lower()
        cur_status = str(getattr(self, "_ui_status", "ALL") or "ALL").upper()
        page_size = max(5, int(getattr(self, "_ui_page_size", self.PAGE_SIZE) or self.PAGE_SIZE))

        status_card = {
            "component": "VCard",
            "props": {"class": "mb-4", "variant": "outlined"},
            "content": [
                {"component": "VCardItem", "content": [
                    {"component": "VCardTitle", "text": "123云盘TG转存助手"},
                    {"component": "VCardSubtitle",
                     "text": f"{status_text} · 每 {self._check_interval} 分钟 · 上次巡检 {last_check}"},
                ]},
                {"component": "VCardText", "content": [
                    {"component": "VRow", "content": [
                        self._stat_card("primary", "累计检查消息", self._check_stats["total_checked"]),
                        self._stat_card("success", "成功转存", self._check_stats["transferred_count"]),
                        self._stat_card("info", "洗版升级", self._check_stats["upgraded_count"]),
                        self._stat_card("warning", "监控频道", len(self._tg_channels)),
                    ]},
                    {"component": "p", "props": {"class": "text-caption text-grey mt-2"},
                     "text": f"频道: {channels_str}"},
                    {"component": "p", "props": {"class": "text-caption text-grey"},
                     "text": (
                         f"pan1.me 论坛: {'已启用 (板块 ' + (self._pan1me_forum_ids or '-') + ')' if self._pan1me_enabled else '未启用'}"
                         + (f" · 今日签到 ({self._pan1me_last_checkin_date}): {self._pan1me_last_checkin_msg}"
                            if self._pan1me_enabled and self._pan1me_last_checkin_date else "")
                         + (
                             " · 今日回帖: "
                             + ("已达上限 (次日恢复)" if self._forum_watcher.is_daily_reply_exhausted() else (
                                 f"{self._forum_watcher.get_reply_quota_state().get('count', 0)}"
                                 + (f"/{self._pan1me_daily_reply_limit}" if self._pan1me_daily_reply_limit > 0 else "")
                             ))
                             if self._pan1me_enabled and self._forum_watcher else ""
                         )
                     )},
                    {"component": "p", "props": {"class": "text-caption text-grey"},
                     "text": (f"电影目录ID {self._movie_target_dir_id} · 剧集目录ID {self._tv_target_dir_id} · "
                              f"洗版 {'开' if self._auto_upgrade else '关'} · "
                              f"清理旧版 {'开' if self._auto_delete_old_version else '关'} · 记录保留 {retention}")},
                ]},
            ],
        }

        plugin_id = self.__class__.__name__
        if hasattr(self, "get_data"):
            receipt_lines: list[str] = []
            try:
                mt_last = self.get_data("manual_transfer_last_result")
                if isinstance(mt_last, dict) and mt_last.get("summary"):
                    receipt_lines.append(f"[{mt_last.get('time', '')}] {mt_last['summary']}")
            except Exception:
                pass
            try:
                sb_last = self.get_data("subscribe_search_last_result")
                if isinstance(sb_last, dict) and sb_last.get("summary"):
                    receipt_lines.append(f"[{sb_last.get('time', '')}] {sb_last['summary']}")
            except Exception:
                pass
            if receipt_lines:
                status_card["content"][1]["content"].append(
                    {
                        "component": "VAlert",
                        "props": {"type": "info", "variant": "tonal", "density": "compact", "class": "mt-2"},
                        "content": [
                            {
                                "component": "div",
                                "props": {"class": "d-flex flex-wrap align-center justify-space-between"},
                                "content": [
                                    {
                                        "component": "span",
                                        "props": {"class": "text-caption"},
                                        "text": " | ".join(receipt_lines),
                                    },
                                    {
                                        "component": "VBtn",
                                        "props": {
                                            "size": "x-small",
                                            "variant": "text",
                                            "color": "primary",
                                            "text": "关闭提示",
                                        },
                                        "text": "关闭提示",
                                        "events": {
                                            "click": {
                                                "api": f"plugin/{plugin_id}/clear_manual_result",
                                                "method": "get",
                                                "params": {},
                                            }
                                        },
                                    },
                                ],
                            }
                        ],
                    }
                )

        status_counts: dict[str, int] = {}
        if self._db and hasattr(self._db, "get_status_counts"):
            try:
                sc = self._db.get_status_counts(media_type=cur_media_type)
                if isinstance(sc, dict):
                    status_counts = sc
            except Exception:
                status_counts = {}

        filtered_total = 0
        if self._db:
            try:
                cnt_val = self._db.count_records(
                    status=None if cur_status == "ALL" else cur_status.lower(),
                    media_type=None if cur_media_type == "all" else cur_media_type,
                )
                if isinstance(cnt_val, int):
                    filtered_total = cnt_val
            except TypeError:
                try:
                    cnt_val = self._db.count_records()
                    if isinstance(cnt_val, int):
                        filtered_total = cnt_val
                except Exception:
                    pass
            except Exception as e:
                logger.error(f"Pan123TgPilot 统计转存记录失败: {e}")

        type_total = int(status_counts.get("TOTAL", filtered_total) or filtered_total)
        all_files_total = int(status_counts.get("ALL_TOTAL", type_total) or type_total)
        movie_total = int(status_counts.get("MOVIE_TOTAL", 0) or 0)
        tv_total = int(status_counts.get("TV_TOTAL", 0) or 0)
        saved_count = int(status_counts.get("SAVED", 0) or 0)
        upgraded_count = int(status_counts.get("UPGRADED", 0) or 0)

        total_pages_est = max(1, (max(filtered_total, 1) + page_size - 1) // page_size)
        cur_page = min(max(1, int(getattr(self, "_ui_page", 1) or 1)), total_pages_est)
        offset = (cur_page - 1) * page_size

        raw_records: list[dict] = []
        if self._db:
            try:
                raw_records = self._db.list_records(
                    limit=page_size,
                    offset=offset,
                    status=None if cur_status == "ALL" else cur_status.lower(),
                    media_type=None if cur_media_type == "all" else cur_media_type,
                )
            except TypeError:
                try:
                    raw_records = self._db.list_records(limit=page_size, offset=offset)
                except Exception as e:
                    logger.error(f"Pan123TgPilot 读取转存记录失败: {e}")
            except Exception as e:
                logger.error(f"Pan123TgPilot 读取转存记录失败: {e}")

        if filtered_total <= 0 and raw_records:
            filtered_total = len(raw_records)

        total_pages = max(1, (filtered_total + page_size - 1) // page_size)
        if cur_page > total_pages:
            cur_page = total_pages
            offset = (cur_page - 1) * page_size

        # 兼容单测中 mock 一次性返回超过 page_size 条记录的情况
        if len(raw_records) > page_size:
            page_records = raw_records[offset:offset + page_size]
        else:
            page_records = raw_records

        page_rows = [self._record_to_row(r) for r in page_records]

        # 1. 顶部媒体类型、每页条数与状态筛选工具栏
        type_filter_buttons = [
            self._build_ui_page_btn(
                f"🗂 全部媒体 ({all_files_total})",
                media_type="all",
                color="primary" if cur_media_type == "all" else "default",
                variant="flat" if cur_media_type == "all" else "tonal",
            ),
            self._build_ui_page_btn(
                f"🎬 电影 ({movie_total})",
                media_type="movie",
                color="secondary" if cur_media_type == "movie" else "default",
                variant="flat" if cur_media_type == "movie" else "tonal",
            ),
            self._build_ui_page_btn(
                f"📺 剧集 ({tv_total})",
                media_type="tv",
                color="purple" if cur_media_type == "tv" else "default",
                variant="flat" if cur_media_type == "tv" else "tonal",
            ),
        ]

        status_filter_buttons = [
            self._build_ui_page_btn(
                f"全部状态 ({type_total})",
                status="ALL",
                color="primary" if cur_status == "ALL" else "default",
                variant="flat" if cur_status == "ALL" else "outlined",
                size="x-small",
            ),
            self._build_ui_page_btn(
                f"✅ 首发转存 ({saved_count})",
                status="SAVED",
                color="success" if cur_status == "SAVED" else "default",
                variant="flat" if cur_status == "SAVED" else "outlined",
                size="x-small",
            ),
            self._build_ui_page_btn(
                f"🚀 洗版升级 ({upgraded_count})",
                status="UPGRADED",
                color="info" if cur_status == "UPGRADED" else "default",
                variant="flat" if cur_status == "UPGRADED" else "outlined",
                size="x-small",
            ),
        ]

        page_size_buttons = [
            self._build_ui_page_btn(
                f"{ps}条/页",
                page_size=ps,
                color="primary" if page_size == ps else "default",
                variant="tonal" if page_size == ps else "text",
                size="x-small",
            )
            for ps in (15, 20, 50)
        ]

        plugin_id = self.__class__.__name__
        known_channels: list[str] = []
        if self._db and hasattr(self._db, "list_channels"):
            try:
                ch_res = self._db.list_channels()
                if isinstance(ch_res, list):
                    known_channels = [str(c).strip() for c in ch_res if str(c or "").strip()]
            except Exception:
                known_channels = []
        if not known_channels and raw_records:
            seen_ch: list[str] = []
            for rec in raw_records:
                ch_val = str(rec.get("channel") or "").strip()
                if ch_val and ch_val != "-" and ch_val not in seen_ch:
                    seen_ch.append(ch_val)
            known_channels = seen_ch
        known_channels = known_channels[:6]

        cleanup_buttons: list[dict] = [
            {
                "component": "span",
                "props": {"class": "text-caption text-medium-emphasis mr-1"},
                "text": "数据维护：",
            }
        ]
        for ch in known_channels:
            cleanup_buttons.append(
                {
                    "component": "VBtn",
                    "props": {
                        "size": "x-small",
                        "variant": "outlined",
                        "color": "warning",
                        "class": "ma-1",
                        "text": f"🗑 清理 {ch}",
                    },
                    "text": f"🗑 清理 {ch}",
                    "events": {
                        "click": {
                            "api": f"plugin/{plugin_id}/clear_records",
                            "method": "get",
                            "params": {"channel": ch},
                        }
                    },
                }
            )
        clear_all_disabled = (all_files_total <= 0 and not page_rows)
        clear_all_btn: dict[str, Any] = {
            "component": "VBtn",
            "props": {
                "size": "x-small",
                "variant": "tonal",
                "color": "error",
                "disabled": clear_all_disabled,
                "class": "ma-1",
                "text": "🗑 清空全部记录",
            },
            "text": "🗑 清空全部记录",
        }
        if not clear_all_disabled:
            clear_all_btn["events"] = {
                "click": {
                    "api": f"plugin/{plugin_id}/clear_records",
                    "method": "get",
                    "params": {"clear_all": "true"},
                }
            }
        cleanup_buttons.append(clear_all_btn)
        cleanup_buttons.append(
            {
                "component": "VBtn",
                "props": {
                    "size": "x-small",
                    "variant": "tonal",
                    "color": "primary",
                    "class": "ma-1",
                    "text": "🔄 立即巡检重扫",
                },
                "text": "🔄 立即巡检重扫",
                "events": {
                    "click": {
                        "api": f"plugin/{plugin_id}/manual_check",
                        "method": "get",
                        "params": {},
                    }
                },
            }
        )
        max_bf_pages = max(1, min(20, int(getattr(self, "_tg_max_pages_per_run", 5) or 5)))
        cleanup_buttons.append(
            {
                "component": "VBtn",
                "props": {
                    "size": "x-small",
                    "variant": "tonal",
                    "color": "secondary",
                    "class": "ma-1",
                    "text": f"⏪ 回溯补抓最近 {max_bf_pages} 页",
                },
                "text": f"⏪ 回溯补抓最近 {max_bf_pages} 页",
                "events": {
                    "click": {
                        "api": f"plugin/{plugin_id}/manual_check",
                        "method": "get",
                        "params": {"backfill_pages": max_bf_pages},
                    }
                },
            }
        )
        cleanup_buttons.append(
            {
                "component": "VBtn",
                "props": {
                    "size": "x-small",
                    "variant": "tonal",
                    "color": "info",
                    "class": "ma-1",
                    "text": "🔍 检索订阅并补缺",
                },
                "text": "🔍 检索订阅并补缺",
                "events": {
                    "click": {
                        "api": f"plugin/{plugin_id}/search_subscribes",
                        "method": "get",
                        "params": {},
                    }
                },
            }
        )

        filter_toolbar = {
            "component": "div",
            "props": {"class": "px-4 py-2 bg-surface-light"},
            "content": [
                {
                    "component": "div",
                    "props": {"class": "d-flex flex-wrap align-center justify-space-between mb-1"},
                    "content": [
                        {
                            "component": "div",
                            "props": {"class": "d-flex flex-wrap align-center"},
                            "content": type_filter_buttons,
                        },
                        {
                            "component": "div",
                            "props": {"class": "d-flex flex-wrap align-center"},
                            "content": page_size_buttons,
                        },
                    ],
                },
                {
                    "component": "div",
                    "props": {"class": "d-flex flex-wrap align-center"},
                    "content": status_filter_buttons,
                },
                {
                    "component": "div",
                    "props": {"class": "d-flex flex-wrap align-center mt-1"},
                    "content": cleanup_buttons,
                },
            ],
        }

        # 2. 底部现代化分页导航栏（首页 / -5页 / 上一页 / 页码滑动窗口 / 下一页 / +5页 / 末页）
        start_num = offset + 1 if page_rows else 0
        end_num = offset + len(page_rows)

        nav_buttons: list[dict] = [
            self._build_ui_page_btn(
                "⏮ 首页",
                page=1,
                disabled=(cur_page <= 1),
                variant="tonal",
            ),
        ]
        if total_pages > 5:
            nav_buttons.append(
                self._build_ui_page_btn(
                    "-5页",
                    page=max(1, cur_page - 5),
                    disabled=(cur_page <= 1),
                    variant="outlined",
                )
            )
        nav_buttons.append(
            self._build_ui_page_btn(
                "◀ 上一页",
                page=max(1, cur_page - 1),
                disabled=(cur_page <= 1),
                variant="tonal",
                color="primary" if cur_page > 1 else "default",
            )
        )

        win_radius = 2
        p_start = max(1, cur_page - win_radius)
        p_end = min(total_pages, cur_page + win_radius)
        if p_end - p_start < win_radius * 2:
            if p_start == 1:
                p_end = min(total_pages, p_start + win_radius * 2)
            elif p_end == total_pages:
                p_start = max(1, p_end - win_radius * 2)

        if p_start > 1:
            nav_buttons.append(
                self._build_ui_page_btn("1", page=1, variant="outlined", min_width="36px")
            )
            if p_start > 2:
                nav_buttons.append(
                    {
                        "component": "span",
                        "props": {"class": "px-1 text-caption text-medium-emphasis"},
                        "text": "...",
                    }
                )

        for p_num in range(p_start, p_end + 1):
            is_cur = p_num == cur_page
            nav_buttons.append(
                self._build_ui_page_btn(
                    str(p_num),
                    page=p_num,
                    color="primary" if is_cur else "default",
                    variant="flat" if is_cur else "outlined",
                    min_width="36px",
                )
            )

        if p_end < total_pages:
            if p_end < total_pages - 1:
                nav_buttons.append(
                    {
                        "component": "span",
                        "props": {"class": "px-1 text-caption text-medium-emphasis"},
                        "text": "...",
                    }
                )
            nav_buttons.append(
                self._build_ui_page_btn(str(total_pages), page=total_pages, variant="outlined", min_width="36px")
            )

        nav_buttons.append(
            self._build_ui_page_btn(
                "下一页 ▶",
                page=min(total_pages, cur_page + 1),
                disabled=(cur_page >= total_pages),
                variant="tonal",
                color="primary" if cur_page < total_pages else "default",
            )
        )
        if total_pages > 5:
            nav_buttons.append(
                self._build_ui_page_btn(
                    "+5页",
                    page=min(total_pages, cur_page + 5),
                    disabled=(cur_page >= total_pages),
                    variant="outlined",
                )
            )
        nav_buttons.append(
            self._build_ui_page_btn(
                "末页 ⏭",
                page=total_pages,
                disabled=(cur_page >= total_pages),
                variant="tonal",
            )
        )

        pagination_footer = {
            "component": "div",
            "props": {"class": "d-flex flex-wrap align-center justify-space-between px-4 py-3"},
            "content": [
                {
                    "component": "div",
                    "props": {"class": "text-caption text-medium-emphasis my-1"},
                    "text": f"显示第 {start_num} - {end_num} 条 / 共 {filtered_total} 条记录 · 当前第 {cur_page} / {total_pages} 页",
                },
                {
                    "component": "div",
                    "props": {"class": "d-flex flex-wrap align-center"},
                    "content": nav_buttons,
                },
            ],
        }

        body: list[dict] = [
            {
                "component": "VCardItem",
                "content": [
                    {"component": "VCardTitle", "text": f"已转存资源清单 (共 {filtered_total} 条)"},
                    {
                        "component": "VCardSubtitle",
                        "text": (
                            f"按时间倒序展示，剧集自动标注 SxxExx 季集信息；"
                            f"当前第 {cur_page} / {total_pages} 页，每页 {page_size} 条"
                        ),
                    },
                ],
            },
            filter_toolbar,
            {"component": "VDivider"},
            self._records_table(page_rows, plugin_id=plugin_id),
            {"component": "VDivider"},
            pagination_footer,
        ]

        table_card = {"component": "VCard", "props": {"variant": "outlined"}, "content": body}
        return [status_card, table_card]

    def get_api(self) -> list[dict[str, Any]]:
        """注册插件专用 API 路由"""
        return [
            {
                "path": "/manual_check",
                "endpoint": self._api_manual_check,
                "methods": ["POST", "GET"],
                "auth": "bear",
                "summary": "立即执行一次 TG 频道抓取与转存巡检",
                "description": "手动触发对所有配置频道的抓取、解析与转存升级流程",
            },
            {
                "path": "/clear_records",
                "endpoint": self._api_clear_records,
                "methods": ["POST", "GET"],
                "auth": "bear",
                "summary": "清理历史转存记录（支持单条/按频道/按关键词/清空全部）",
                "description": "仅清理插件本地记录表，不删除 123 云盘文件；可选 rerun=true 清理后立即重扫",
            },
            {
                "path": "/records",
                "endpoint": self._api_get_records,
                "methods": ["GET"],
                "summary": "分页查询转存与洗版记录",
                "description": "参数: keyword 关键字, status(saved/upgraded), page 页码(从1起), page_size 每页条数",
            },
            {
                "path": "/ui_page",
                "endpoint": self._api_ui_page,
                "methods": ["GET", "POST"],
                "auth": "bear",
                "summary": "切换插件详情页分页页码、每页条数与分类/状态筛选条件",
            },
            {
                "path": "/purge",
                "endpoint": self._api_purge,
                "methods": ["POST", "GET"],
                "summary": "按保留天数立即清理过期记录",
                "description": "保留天数为 0 (永久) 时不会删除任何记录",
            },
            {
                "path": "/test_tg",
                "endpoint": self._api_test_tg,
                "methods": ["POST", "GET"],
                "summary": "测试 Telegram 网络连通性",
                "description": "测试当前代理或直连环境下能否正常获取指定频道预览",
            },
            {
                "path": "/pan1me_checkin",
                "endpoint": self._api_pan1me_checkin,
                "methods": ["POST", "GET"],
                "summary": "立即执行一次 pan1.me 论坛每日签到",
                "description": "使用已配置的账号密码或 Cookie 立即请求论坛签到并返回结果",
            },
            {
                "path": "/manual_parse",
                "endpoint": self._api_manual_parse,
                "methods": ["POST", "GET"],
                "auth": "bear",
                "summary": "手动识别 123 分享链接与秒传码（仅预览不转存）",
            },
            {
                "path": "/manual_transfer",
                "endpoint": self._api_manual_transfer,
                "methods": ["POST", "GET"],
                "auth": "bear",
                "summary": "手动识别并转存 123 分享链接与秒传码",
            },
            {
                "path": "/clear_manual_result",
                "endpoint": self._api_clear_manual_result,
                "methods": ["POST", "GET"],
                "auth": "bear",
                "summary": "清空详情页最近手动转存/订阅补缺提示卡片",
            },
            {
                "path": "/search_subscribes",
                "endpoint": self._api_search_subscribes,
                "methods": ["POST", "GET"],
                "auth": "bear",
                "summary": "按订阅片名检索已监控 TG 频道并补全缺失集数",
            },
        ]

    def _api_ui_page(
        self,
        page: Optional[int] = None,
        page_size: Optional[int] = None,
        media_type: Optional[str] = None,
        status: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        响应详情页分页器与筛选栏点击事件，更新视图状态并触发前端自动重绘。
        严格返回 MoviePilot V3 要求的三段式 JSON 信封 {"success": bool, "message": str, "data": ...}。
        """
        self._load_ui_view_state()
        reset_to_first = False

        if media_type is not None:
            mt = str(media_type).strip().lower()
            if mt in ("all", "movie", "tv") and mt != self._ui_media_type:
                self._ui_media_type = mt
                reset_to_first = True

        if status is not None:
            st = str(status).strip().upper()
            if st != self._ui_status:
                self._ui_status = st
                reset_to_first = True

        if page_size is not None:
            try:
                ps = min(100, max(5, int(page_size)))
                if ps != self._ui_page_size:
                    self._ui_page_size = ps
                    reset_to_first = True
            except (ValueError, TypeError):
                pass

        if page is not None and not reset_to_first:
            try:
                self._ui_page = max(1, int(page))
            except (ValueError, TypeError):
                self._ui_page = 1
        elif reset_to_first:
            self._ui_page = 1

        self._save_ui_view_state()

        return {
            "success": True,
            "message": "",
            "data": {
                "code": 0,
                "page": self._ui_page,
                "page_size": self._ui_page_size,
                "media_type": self._ui_media_type,
                "status": self._ui_status,
            },
        }

    @staticmethod
    def _is_truthy(val: Any) -> bool:
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return val != 0
        return str(val or "").strip().lower() in ("true", "1", "yes", "on")

    def _clear_records_internal(
        self,
        record_id: Any = None,
        channel: str = "",
        keyword: str = "",
        clear_all: bool = False,
    ) -> int:
        """线程安全地从本地数据库清理指定条件的历史记录（绝不影响 123 云盘文件）"""
        if not self._db or not hasattr(self._db, "delete_records"):
            return 0
        try:
            with self._db_lock:
                deleted = self._db.delete_records(
                    record_id=record_id,
                    channel=channel,
                    keyword=keyword,
                    clear_all=clear_all,
                )
            deleted_int = int(deleted or 0)
            if deleted_int > 0 or clear_all or channel or record_id is not None or keyword:
                if clear_all:
                    self._reset_tg_cursors(clear_all=True)
                elif channel:
                    self._reset_tg_cursors(channel=channel)
                elif record_id is not None or keyword:
                    self._reset_tg_cursors(clear_all=True)
            return deleted_int
        except Exception as e:
            logger.error(f"Pan123TgPilot 清理记录异常: {e}")
            return 0

    def _api_manual_check(self, backfill_pages: Optional[int] = None) -> dict[str, Any]:
        """API: 手动触发频道巡检或历史回溯补漏（遵循 MoviePilot V3 三段式信封格式）"""
        bp = 0
        if backfill_pages is not None and str(backfill_pages).strip() != "":
            raw_bp = str(backfill_pages).strip().lower()
            if raw_bp == "true":
                bp = max(1, min(20, int(getattr(self, "_tg_max_pages_per_run", 5) or 5)))
            else:
                try:
                    bp = max(0, min(20, int(backfill_pages)))
                except (ValueError, TypeError):
                    bp = 0

        if bp > 0:
            threading.Thread(
                target=self._service_check_channels,
                kwargs={"backfill_pages": bp},
                daemon=True,
            ).start()
            msg = f"已在后台启动历史回溯补漏巡检（每频道向后翻 {bp} 页，已存资源自动跳过）"
        else:
            threading.Thread(target=self._service_check_channels, daemon=True).start()
            msg = "已在后台启动 TG 频道巡检与转存任务"

        return {
            "success": True,
            "message": msg,
            "data": {"triggered": True, "backfill_pages": bp},
        }

    def _api_clear_records(
        self,
        record_id: Optional[int] = None,
        channel: str = "",
        keyword: str = "",
        clear_all: bool = False,
        rerun: bool = False,
    ) -> dict[str, Any]:
        """API: 网页端单条删除 / 按频道批量清理 / 清空全部历史转存记录（仅清库，不删网盘文件）"""
        ch_clean = str(channel or "").strip()
        kw_clean = str(keyword or "").strip()
        do_clear_all = self._is_truthy(clear_all)
        do_rerun = self._is_truthy(rerun)
        has_id = record_id is not None and str(record_id).strip() != ""

        if not self._db:
            return {"success": False, "message": "数据库未就绪", "data": {"deleted": 0}}

        if not (has_id or ch_clean or kw_clean or do_clear_all):
            return {
                "success": False,
                "message": "请至少指定 record_id、channel、keyword 或 clear_all=true",
                "data": {"deleted": 0},
            }

        deleted = self._clear_records_internal(
            record_id=record_id if has_id else None,
            channel=ch_clean,
            keyword=kw_clean,
            clear_all=do_clear_all,
        )
        if do_clear_all or ch_clean or kw_clean:
            self._ui_page = 1
            self._save_ui_view_state()

        if do_rerun:
            threading.Thread(target=self._service_check_channels, daemon=True).start()

        return {
            "success": True,
            "message": (
                f"已清理 {deleted} 条记录（123 云盘文件不受影响）"
                + ("，已在后台启动重新巡检" if do_rerun else "")
            ),
            "data": {"deleted": deleted, "rerun": do_rerun},
        }

    def _api_get_records(
        self, keyword: str = "", status: str = "", page: int = 1, page_size: int = 20
    ) -> dict[str, Any]:
        """API: 分页获取转存记录，支持关键字与状态检索"""
        if not self._db:
            return {"success": False, "code": 500, "message": "数据库未就绪", "data": []}
        try:
            page = max(1, int(page or 1))
            page_size = min(200, max(1, int(page_size or 20)))
        except (ValueError, TypeError):
            page, page_size = 1, 20
        total = self._db.count_records(keyword=keyword or "", status=status or "")
        records = self._db.list_records(
            limit=page_size, offset=(page - 1) * page_size, keyword=keyword or "", status=status or ""
        )
        return {
            "success": True,
            "code": 200,
            "message": "success",
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": (total + page_size - 1) // page_size,
            "data": records,
        }

    def _api_purge(self) -> dict[str, Any]:
        """API: 立即按保留天数清理过期记录"""
        if self._retention_days <= 0:
            return {"success": True, "code": 200, "message": "记录保留天数为 0 (永久保留)，未执行清理", "deleted": 0, "data": {"deleted": 0}}
        n = self._service_purge_records()
        return {"success": True, "code": 200, "message": f"已清理 {n} 条过期记录", "deleted": n, "data": {"deleted": n}}

    def _api_test_tg(self) -> dict[str, Any]:
        """API: 测试 TG 连通性"""
        if not self._watcher:
            return {"success": False, "code": 500, "message": "监听器未初始化", "data": None}
        test_ch = self._tg_channels[0] if self._tg_channels else "Pan123Movie"
        try:
            msgs = self._watcher.fetch_channel_messages(test_ch, limit=5)
            return {
                "success": True,
                "code": 200,
                "message": f"成功连通 Telegram 并获取频道 {test_ch} 的 {len(msgs)} 条消息预览",
                "sample_messages": [m[1][:100] for m in msgs[:2]] if msgs else [],
                "data": {"sample_messages": [m[1][:100] for m in msgs[:2]] if msgs else []},
            }
        except Exception as e:
            return {"success": False, "code": 500, "message": f"连接 Telegram 失败: {e}", "data": None}

    def _api_pan1me_checkin(self) -> dict[str, Any]:
        """API: 立即执行一次 pan1.me 论坛每日签到"""
        if not self._pan1me_enabled or not self._forum_watcher:
            return {"success": False, "code": 400, "message": "请先在配置中启用 pan1.me 论坛并填入账号或 Cookie", "data": None}
        ok, msg = self._maybe_run_pan1me_checkin(force=True)
        return {"success": ok, "code": 200 if ok else 500, "message": msg, "data": {"date": self._pan1me_last_checkin_date, "msg": msg}}

    def _api_manual_parse(
        self,
        text: str = "",
        media_type: str = "auto",
        target_dir_id: str = "",
    ) -> dict[str, Any]:
        """API: 手动识别 123 分享链接 / 秒传码（仅预览识别结果，不执行转存）"""
        raw = str(text or "").strip()
        if not raw:
            return {"success": False, "message": "请输入 123 分享链接、秒传码或资源文案", "data": {"items": []}}
        items = self._manual_parse_items(
            raw_text=raw,
            media_type_override=media_type,
            target_dir_id=target_dir_id,
            inspect_tree=self._share_file_inspect,
        )
        safe_items = [
            {k: v for k, v in it.items() if k not in ("resource", "_prefetched_tree")}
            for it in items
        ]
        ok_cnt = sum(1 for it in safe_items if it.get("ok"))
        return {
            "success": ok_cnt > 0,
            "message": f"识别完成：共 {len(safe_items)} 条，有效 {ok_cnt} 条",
            "data": {"items": safe_items},
        }

    def _api_manual_transfer(
        self,
        text: str = "",
        media_type: str = "auto",
        target_dir_id: str = "",
        force: bool = False,
    ) -> dict[str, Any]:
        """API: 手动识别并转存 123 分享链接 / 秒传码（严格三段式信封响应）"""
        raw = str(text or "").strip()
        if not raw:
            return {"success": False, "message": "请输入 123 分享链接、秒传码或资源文案", "data": {"items": []}}
        res = self._manual_transfer_items(
            raw_text=raw,
            media_type_override=media_type,
            target_dir_id=target_dir_id,
            force=self._is_truthy(force),
        )
        return {
            "success": bool(res.get("success")),
            "message": str(res.get("message") or ""),
            "data": {
                "transferred": res.get("transferred", 0),
                "upgraded": res.get("upgraded", 0),
                "skipped": res.get("skipped", 0),
                "failed": res.get("failed", 0),
                "items": res.get("items", []),
            },
        }

    def _api_clear_manual_result(self) -> dict[str, Any]:
        """API: 清除详情页展示的最近手动转存/订阅补缺结果提示"""
        if hasattr(self, "save_data"):
            try:
                self.save_data("manual_transfer_last_result", {})
                self.save_data("subscribe_search_last_result", {})
            except Exception:
                pass
        return {"success": True, "message": "已关闭提示", "data": {"cleared": True}}

    def _api_search_subscribes(self) -> dict[str, Any]:
        """API: 立即执行片名订阅检索与缺失集数补全"""
        if not self._client or not self._watcher or not self._db:
            return {"success": False, "message": "插件未完成初始化或未配置 123 Token", "data": None}
        rules = self._collect_active_subscribe_rules()
        if not rules:
            return {"success": False, "message": "请先在配置中添加订阅影视名称或开启同步宿主订阅", "data": None}
        threading.Thread(target=self._service_search_subscribes, daemon=True).start()
        return {
            "success": True,
            "message": f"已在后台启动订阅检索补缺（共 {len(rules)} 条订阅规则）",
            "data": {"triggered": True, "rules_count": len(rules)},
        }


@eventmanager.register(EventType.PluginAction)
def pan123_tg_on_action(event: Event) -> None:
    """MoviePilot 插件远程命令事件监听器"""
    if not _plugin_instance or not _plugin_instance.get_state():
        return
    event_data = getattr(event, "event_data", None) or {}
    action = event_data.get("action")
    if action == "pan123_tg_run":
        _plugin_instance.run_action(action)
    elif action in ("pan123_tg_sub", "pan123_tg_sub_del", "pan123_tg_sub_run"):
        _plugin_instance.run_action(action, event_data)
