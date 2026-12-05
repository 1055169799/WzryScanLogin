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

from . import commands  # noqa: F401  # 注册 SV 指令
from .config import CONFIG, CONFIG_PATH  # noqa: F401
from .migrate_button import register_migrate_button

logger.info(f"[王者扫码] 插件已加载，配置文件：{CONFIG_PATH}")

# 注册 WebConsole「立即迁移用户数据」按钮回调（POST/GET 由框架挂载到 /app）
try:
    register_migrate_button()
except Exception as _exc:  # noqa: BLE001
    # 重复注册（热重载）等情况不应导致插件加载失败
    logger.warning(f"[王者扫码] 迁移按钮注册跳过：{_exc}")
