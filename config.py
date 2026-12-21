"""扫码登录辅助插件的配置定义。

配置项会通过 ``StringConfig`` 注册进 GsCore 的配置中心，
在 GsCore 管理控制台（/app）的插件详情页里可以直接修改。
"""

from typing import Dict

from gsuid_core.data_store import get_res_path
from gsuid_core.utils.plugins_config.models import (
    GSC,
    GsDivider,
    GsIntConfig,
    GsStrConfig,
    GsBoolConfig,
    GsFloatConfig,
    GsButtonConfig,
    ButtonState,
    ButtonStatusField,
)
from gsuid_core.utils.plugins_config.gs_config import StringConfig

PLUGIN_NAME = "WzryScanLogin"

CONFIG_PATH = get_res_path(PLUGIN_NAME) / "config.json"

CONFIG_DEFAULT: Dict[str, GSC] = {
    # ---------------- 基础 ----------------
    "divider_basic": GsDivider(
        "基础设置",
        "扫码登录的通用参数",
    ),
    "default_platform": GsStrConfig(
        "默认扫码方式",
        "发送「王者扫码登录」时默认使用哪种方式；也可以发送「王者微信扫码登录」或「王者QQ扫码登录」临时指定",
        "wx",
        options=["wx", "qq"],
    ),
    "enable_wx": GsBoolConfig(
        "启用微信扫码",
        "关闭后「王者微信扫码登录」会提示未启用",
        True,
    ),
    "enable_qq": GsBoolConfig(
        "启用QQ扫码",
        "关闭后「王者QQ扫码登录」会提示未启用。QQ 扫码需要本机安装 Chrome / Edge 浏览器",
        True,
    ),
    "allow_group": GsBoolConfig(
        "允许群聊发起",
        "关闭时只允许私聊发起扫码登录，避免登录二维码被群里其他人扫走。默认关闭",
        False,
    ),
    "login_timeout": GsIntConfig(
        "二维码有效期",
        "等待扫码/确认的最长秒数，超时后本次登录结束",
        180,
        max_value=600,
        options=[120, 180, 240, 300, 600],
    ),
    "recall_delay": GsIntConfig(
        "扫码消息撤回",
        "二维码和全部扫码提示（含已扫码、登录成功结果）在各自发送后多少秒自动撤回；0 表示不撤回",
        90,
        max_value=600,
        options=[0, 30, 60, 90, 120, 180, 300],
    ),
    "poll_interval": GsFloatConfig(
        "轮询间隔",
        "查询扫码状态的间隔（秒），网络较差时可适当调大",
        1.5,
        min_value=1.0,
        max_value=5.0,
    ),
    # ---------------- 保存 ----------------
    "divider_save": GsDivider(
        "保存设置",
        "登录成功后如何写入 WzryUID 的账号池",
    ),
    "auto_save_ck": GsBoolConfig(
        "自动保存CK",
        "登录成功后自动把营地 UID 和 token 写入 WzryUID 的 WzryUser 表（即「王者添加CK」保存的位置）",
        True,
    ),
    "auto_bind_uid": GsBoolConfig(
        "自动绑定UID",
        "登录成功后自动把营地 UID 绑定到发起人的 WzryUID 账号上，之后可直接查战绩/皮肤",
        True,
    ),
    "auto_switch_uid": GsBoolConfig(
        "自动切换UID",
        "如果发起人之前绑定过别的 UID，登录成功后把新 UID 切换为当前 UID",
        True,
    ),
    "verify_before_save": GsBoolConfig(
        "保存前校验CK",
        "保存前调用一次营地接口确认 token 有效；明确失效时不写入账号池",
        True,
    ),
    "sync_auth_pool": GsBoolConfig(
        "同步到共享账号池",
        "扫码成功后把登录态写入 WzryUID 自己的 AuthPool.json（data/WzryUID 下）；"
        "WzryUID 查询需要这份新版登录态，关闭后扫码登录将无法用于查询。默认开启",
        True,
    ),
    "auth_pool_global": GsBoolConfig(
        "登记为全局账号",
        "写入共享账号池时是否标记为全局账号（英雄榜等全局接口需要）。默认开启",
        True,
    ),
    # ---------------- QQ ----------------
    "divider_qq": GsDivider(
        "QQ 扫码设置",
        "QQ 扫码优先纯 HTTP 出码（无需浏览器）；下列浏览器选项仅在出码失败回退时生效",
    ),
    "qq_browser": GsStrConfig(
        "QQ登录浏览器",
        "auto 会依次尝试 Chrome、Edge、Playwright 自带 Chromium；也可以固定一种",
        "auto",
        options=["auto", "chrome", "msedge", "chromium"],
    ),
    "qq_headless": GsBoolConfig(
        "QQ无头模式",
        "开启后浏览器在后台运行。若二维码截取失败可尝试关闭",
        True,
    ),
    "qq_page_timeout": GsIntConfig(
        "QQ页面加载超时",
        "打开 QQ 授权页的最长等待秒数",
        90,
        max_value=180,
        options=[60, 90, 120, 180],
    ),
    # ---------------- 检查 ----------------
    "divider_check": GsDivider(
        "CK 状态检查",
        "检查 WzryUID 账号池里的营地 CK 是否仍然有效：在聊天中发送「王者检查营地CK」（管理员）即可执行",
    ),
    "check_concurrency": GsIntConfig(
        "检查并发数",
        "发送「王者检查营地CK」时同时校验多少个 CK；过大可能被营地限流",
        3,
        max_value=10,
        options=[1, 2, 3, 5, 10],
    ),
    # ---------------- 从 Yunzai 迁移 ----------------
    "divider_migrate": GsDivider(
        "从 Yunzai 迁移用户数据",
        "读取 GloryOfKings-Plugin 的绑定/登录数据，复用到 WzryUID，省去重复扫码绑定",
    ),
    "migrate_plugin_dir": GsStrConfig(
        "GloryOfKings-Plugin 文件夹路径",
        "只需填 Yunzai 的 GloryOfKings-Plugin 文件夹本身"
        "（例如 .../plugins/GloryOfKings-Plugin），插件会自动读取其 data 目录下"
        "的 UserData.yaml 和 AuthPool.json。支持 ~ 展开；两个旧版精确路径可留空。",
        "",
    ),
    "migrate_user_data_path": GsStrConfig(
        "UserData.yaml 路径（兼容旧配置）",
        "旧版精确路径，一般留空。只有上方文件夹路径留空时才使用；"
        "两个都填时以文件夹路径为准。",
        "",
    ),
    "migrate_auth_pool_path": GsStrConfig(
        "AuthPool.json 路径（兼容旧配置）",
        "旧版精确路径，一般留空。只有上方文件夹路径留空时才使用；"
        "两个都填时以文件夹路径为准。",
        "",
    ),
    "migrate_bot_id": GsStrConfig(
        "迁移使用的 bot_id",
        "gsuid_core 事件里的 bot_id，不是机器人 QQ 号；onebot 适配器通常为 onebot。"
        "需与扫码登录/WzryUID 查询时使用的 bot_id 一致。",
        "onebot",
    ),
    "migrate_write_ck": GsBoolConfig(
        "迁移写入CK",
        "有有效登录态时把 UID + token 写入 WzryUID 数据库；"
        "仅绑定、未登录过的用户只写绑定，查询时走公共 CK",
        True,
    ),
    "migrate_bind_uid": GsBoolConfig(
        "迁移绑定UID",
        "把源数据的 QQ → 当前营地UID 绑定写入 WzryUID 数据库",
        True,
    ),
    "migrate_switch_uid": GsBoolConfig(
        "迁移切换当前UID",
        "迁移时把源数据的当前 UID 设为 WzryUID 的默认查询 UID",
        True,
    ),
    "migrate_preview": GsBoolConfig(
        "迁移先预览",
        "默认关闭，按钮一次迁移全部账户。开启后只统计不写入，仅在需要核对范围时临时打开。",
        False,
    ),
    # ---------------- 账号保活 ----------------
    "divider_keepalive": GsDivider(
        "账号保活",
        "每天自动刷新全局扫码账号的登录态，避免过期后必须重新扫码",
    ),
    "keepalive_enable": GsBoolConfig(
        "启用账号保活",
        "开启后每天自动维护标记为全局账号的扫码登录态；App 共存账号与未知来源账号不会被改动。默认开启",
        True,
    ),
    "keepalive_notify": GsBoolConfig(
        "保活异常提醒",
        "登录态失效或维护失败时提醒机器人主人；默认开启",
        True,
    ),
    "migrate_button": GsButtonConfig(
        "执行数据迁移",
        "按上方 GloryOfKings-Plugin 文件夹路径读取并迁移全部绑定，默认直接写入。",
        data=ButtonState(),
        endpoint="/api/wzry_scanlogin_migrate",
        label="立即迁移用户数据",
        level="primary",
        confirm="确认按当前配置执行迁移？将迁移全部绑定（仅绑定用户走公共 CK），只读源文件。",
        status_fields=[
            ButtonStatusField(key="summary", label="迁移统计"),
            ButtonStatusField(key="detail", label="当前进度"),
        ],
        show_progress=True,
        poll_ms=800,
    ),
}

CONFIG = StringConfig(PLUGIN_NAME, CONFIG_PATH, CONFIG_DEFAULT)


def get_cfg(key: str):
    """读取配置项的当前值。"""
    return CONFIG.get_config(key).data
