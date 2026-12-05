"""WebConsole「立即迁移用户数据」按钮回调。

按钮在 config.py 里以 GsButtonConfig 声明，框架会自动把 POST/GET 挂到
endpoint 上（需管理员登录）。这里只负责注册真正的执行逻辑。
"""
from __future__ import annotations

from gsuid_core.logger import logger
from gsuid_core.utils.plugins_config.button_action import (
    ButtonHandler,
    ButtonReport,
    register_config_button,
)

from .config import get_cfg
from .migrate import migrate_from_yunzai

MIGRATE_ENDPOINT = "/api/wzry_scanlogin_migrate"


async def _migrate_handler(report: ButtonReport) -> None:
    """按钮点击后的实际迁移逻辑，通过 report 回写进度到配置页。"""
    dry_run = bool(get_cfg("migrate_preview"))

    if dry_run:
        report.update(
            phase="running",
            progress=5,
            message="预览模式：仅统计，不写入任何数据",
        )
    else:
        report.update(phase="running", progress=5, message="开始迁移，正在读取数据源…")

    async def progress(done: int, total: int, message: str) -> None:
        percent = 5 + int(90 * done / max(1, total))
        report.update(
            phase="running",
            progress=percent,
            message=message,
            fields={"detail": f"{done}/{total}"},
        )

    try:
        result = await migrate_from_yunzai(
            dry_run=dry_run, on_progress=progress
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception(f"[王者迁移] 按钮回调异常：{exc}")
        report.update(phase="error", progress=100, message=f"迁移异常：{exc}")
        return

    summary = result.summary()
    if result.notes:
        message = f"{'预览' if dry_run else '迁移'}结束；{result.notes[0]}"
    elif dry_run:
        message = f"预览完成（未写入）：{summary}"
    else:
        message = f"迁移完成：{summary}"

    report.update(
        phase="success" if not result.failed and not result.notes else "error",
        progress=100,
        message=message,
        fields={
            "summary": summary,
            "detail": "预览模式" if dry_run else "已写入数据库与账号池",
        },
    )
    logger.info(f"[王者迁移] {'预览' if dry_run else '迁移'}按钮执行完成：{summary}")


def register_migrate_button() -> None:
    """在插件加载时调用，把回调挂到 WebConsole 按钮 endpoint。"""
    handler: ButtonHandler = _migrate_handler
    register_config_button(MIGRATE_ENDPOINT, handler)
