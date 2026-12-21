"""WzryScanLogin —— 王者营地 / WzryUID 扫码登录辅助插件。

独立于 WzryUID 存放，不修改 WzryUID 的任何文件；
扫码成功后写入 WzryUID 使用的 wzryuser / wzrybind 表。

指令：
- 王者扫码登录（默认方式）
- 王者微信扫码登录 / 王者wx扫码登录
- 王者QQ扫码登录 / 王者qq扫码登录
- 王者扫码状态 / 王者取消扫码登录 / 王者扫码帮助
- 王者预览迁移Yunzai数据 / 王者迁移Yunzai数据（从 Yunzai 迁移绑定与登录态）

配置：GsCore 管理控制台 /app -> 插件 -> WzryScanLogin
（含「立即迁移用户数据」按钮与数据源路径配置）
"""

from gsuid_core.logger import logger
from gsuid_core.aps import scheduler

from . import commands  # noqa: F401  # 注册 SV 指令
from .config import CONFIG, CONFIG_PATH, get_cfg  # noqa: F401
from .migrate_button import register_migrate_button
from .camp_keepalive import KeepAliveManager

logger.info(f"[王者扫码] 插件已加载，配置文件：{CONFIG_PATH}")


async def _run_keepalive() -> None:
    """每日维护全局扫码账号的登录态（失败分类与退避由 KeepAliveManager 负责）。"""
    try:
        if not get_cfg('keepalive_enable'):
            return

        notify_enabled = bool(get_cfg('keepalive_notify'))

        async def _notify(message: str) -> bool:
            """没有可靠的主动推送通道时写日志；状态已持久化，下轮仍会重试提醒。"""
            if notify_enabled:
                for line in message.splitlines():
                    logger.warning(line)
            return bool(notify_enabled)

        manager = KeepAliveManager(notify=_notify)
        result = await manager.run()
        renewed = sum(
            1 for item in result.get('results', [])
            if item.get('status') == 'ok' and not item.get('skipped')
        )
        partial = sum(
            1 for item in result.get('results', [])
            if item.get('status') == 'partial' and not item.get('skipped')
        )
        if renewed:
            logger.info(f'[营地保活] 已维护 {renewed} 个全局账号')
        if partial:
            logger.warning(f'[营地保活] {partial} 个账号已完成营地续期，平台票据暂未更新')
    except Exception as _exc:  # noqa: BLE001
        logger.warning(f'[营地保活] 本轮未完成（{type(_exc).__name__}），稍后重试')


@scheduler.scheduled_job('cron', minute=0)
async def keepalive_hourly() -> None:
    """每小时检查到期表；状态机保证每个账号每天只维护一次，失败下一小时重试。"""
    await _run_keepalive()

# 注册 WebConsole「立即迁移用户数据」按钮回调（POST/GET 由框架挂载到 /app）
try:
    register_migrate_button()
except Exception as _exc:  # noqa: BLE001
    # 重复注册（热重载）等情况不应导致插件加载失败
    logger.warning(f"[王者扫码] 迁移按钮注册跳过：{_exc}")
