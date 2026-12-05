"""从 Trss-Yunzai 的 GloryOfKings-Plugin 迁移用户数据到 WzryUID。

数据源（路径都由控制台配置，插件内不写死任何绝对路径）：
    - 推荐只填 migrate_plugin_dir（GloryOfKings-Plugin 文件夹），
      插件自动拼接 data/UserData.yaml 与 data/AuthPool.json
    - 旧版两个精确路径仅在文件夹路径留空时作为兼容回退
    - UserData.yaml : QQ 号 -> 营地 UID 列表，current 指向当前选中的 UID
    - AuthPool.json : 营地 UID -> 登录态(token / userKey / encodeRes 等)

迁移目标（复用本插件已有的写入逻辑，与扫码登录完全一致）：
    - wzryuser 表 : uid + cookie(token)
    - wzrybind 表 : QQ 号 -> 当前选中的营地 UID
    - WzryUID 的 AuthPool.json : 新版签名所需的登录态

设计约束：
    1. 绑定关系全量迁移：只要 UserData.yaml 里有 UID 就写入 wzrybind，
       即使该 UID 在 AuthPool.json 里没有登录态（这类用户走公共 Cookie 查询）。
    2. 登录态只收录有效项（authInvalid 为假，且 token/userKey 齐全），避免把
       失效 token 当成可用登录态写进账号池；仅绑定用户不写 wzryuser 的 CK。
    3. 不删除、不修改 Yunzai 侧的任何文件——本模块只读。
    4. 每个用户独立处理，单个失败不影响其它用户。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Awaitable

import yaml

from gsuid_core.logger import logger

from .login import Account
from .store import save_account
from .auth_pool import (
    AUTH_POOL_PATH,
    _WRITE_LOCK,
    _atomic_write,
    _read_pool,
    is_usable_auth,
)
from .config import get_cfg

# bot_id 是 gsuid_core 事件里的适配器标识，不是机器人 QQ 号。
# onebot 适配器下通常是 'onebot'；必须和扫码登录/WzryUID 查询时的 bot_id 一致。
DEFAULT_MIGRATE_BOT_ID = "onebot"

# 源插件文件夹下固定这两个数据文件；不要求用户逐个填文件路径。
SOURCE_SUBDIR = "data"
USER_DATA_FILENAME = "UserData.yaml"
AUTH_POOL_FILENAME = "AuthPool.json"


@dataclass
class BindRecord:
    """UserData.yaml 里的一条 QQ -> 多营地 UID 绑定。"""
    qq_id: str
    uids: List[str] = field(default_factory=list)
    current: int = 0

    @property
    def current_uid(self) -> str:
        if not self.uids:
            return ""
        index = self.current if 0 <= self.current < len(self.uids) else 0
        return self.uids[index]


@dataclass
class MigrateResult:
    total_binds: int = 0        # UserData.yaml 里有有效 UID 的 QQ 账号数
    migrated: int = 0           # 成功写入绑定（含仅绑定）的人数
    skipped: int = 0            # 没有可用 UID 的异常数据人数
    failed: int = 0             # 写入过程出错的人数
    pool_written: int = 0       # 实际写入账号池的登录态数
    bind_only: int = 0          # 仅迁移绑定、无个人登录态（走公共 Cookie）的人数
    notes: List[str] = field(default_factory=list)

    def summary(self) -> str:
        text = (
            f"绑定 {self.total_binds} / 迁移 {self.migrated} / "
            f"仅绑定 {self.bind_only} / 失败 {self.failed} / "
            f"登录态 {self.pool_written}"
        )
        if self.skipped:
            text += f" / 跳过 {self.skipped}"
        return text


ProgressCb = Callable[[int, int, str], Awaitable[None]]


def _read_user_data(path: Path) -> List[BindRecord]:
    """读 UserData.yaml。结构为 {QQ: {ids: [营地UID...], current: 序号}}。"""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError("UserData.yaml 顶层不是对象")

    records: List[BindRecord] = []
    for qq, info in raw.items():
        if not isinstance(info, dict):
            continue
        ids = info.get("ids") or []
        if not isinstance(ids, list):
            continue
        uids = [str(item).strip() for item in ids if str(item or "").strip()]
        if not uids:
            continue
        try:
            current = int(info.get("current") or 0)
        except (ValueError, TypeError):
            current = 0
        records.append(
            BindRecord(qq_id=str(qq).strip(), uids=uids, current=current)
        )
    return records


def _read_auth_pool(path: Path) -> Dict[str, Dict[str, Any]]:
    """读 AuthPool.json，返回 {营地UID: 账号对象}。"""
    pool = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(pool, dict):
        raise ValueError("AuthPool.json 顶层不是对象")
    accounts = pool.get("accounts") or {}
    if not isinstance(accounts, dict):
        return {}
    return {str(k): v for k, v in accounts.items() if isinstance(v, dict)}


def _is_valid_auth(entry: Dict[str, Any]) -> bool:
    """迁移口径：未标记失效，且登录态三要素齐全。"""
    if entry.get("authInvalid") is True:
        return False
    raw = dict(entry)
    # userKey 可能只存在于 encodeRes 里，这里用现成判定函数判断可用性
    return is_usable_auth(raw)


def _account_from_auth(entry: Dict[str, Any], platform_hint: str) -> Account:
    """把 AuthPool 账号对象转成扫码路径使用的 Account。"""
    platform = str(entry.get("loginPlatform") or platform_hint or "").lower()
    if platform.startswith("qq"):
        platform = "qq"
    else:
        platform = "wx"
    return Account(
        platform=platform,
        user_id=str(entry.get("userId") or ""),
        token=str(entry.get("token") or ""),
        user_key=str(entry.get("userKey") or ""),
        nickname=str(entry.get("nickname") or entry.get("userName") or ""),
        avatar=str(entry.get("avatar") or ""),
        raw={
            "encodeRes": entry.get("encodeRes", ""),
            "accessToken": entry.get("accessToken", ""),
            "refreshToken": entry.get("refreshToken", ""),
            "appOpenid": entry.get("appOpenid", ""),
            "userSig": entry.get("userSig", ""),
            "openId": entry.get("openId", ""),
            "bigAvatar": entry.get("bigAvatar", ""),
            "icon": entry.get("icon", ""),
            "snsnickname": entry.get("snsnickname", ""),
            "userName": entry.get("userName", ""),
            "sex": entry.get("sex", ""),
            "expires": entry.get("expires", ""),
            "uin": entry.get("uin", ""),
            "realRegisterTime": entry.get("realRegisterTime", ""),
            # 迁移时保留原始失效状态与全局标记，不重置
            "isGlobalDefault": bool(entry.get("isGlobalDefault")),
            "authInvalid": bool(entry.get("authInvalid")),
        },
    )


def _resolve_path(value: str) -> Path:
    """配置里的路径支持 ~ 展开；相对路径以 gsuid_core 工作目录为基准。"""
    text = str(value or "").strip().strip('"').strip("'")
    if not text:
        raise ValueError("路径为空")
    return Path(text).expanduser()


def _paths_from_plugin_dir(value: str) -> tuple[Path, Path]:
    """按插件文件夹路径拼出 data/UserData.yaml 与 data/AuthPool.json。

    兼容用户直接填到 data 子目录的情况；找不到 data 子目录时就在给定目录下找文件。
    """
    base = _resolve_path(value)
    if not base.exists():
        raise ValueError(f"插件文件夹不存在：{base}")
    if not base.is_dir():
        raise ValueError(f"插件路径不是文件夹：{base}")

    data_dir = base
    if (base / SOURCE_SUBDIR).is_dir():
        data_dir = base / SOURCE_SUBDIR
    return (
        data_dir / USER_DATA_FILENAME,
        data_dir / AUTH_POOL_FILENAME,
    )


async def migrate_from_yunzai(
    *,
    user_data_path: Optional[str] = None,
    auth_pool_path: Optional[str] = None,
    bot_id: Optional[str] = None,
    dry_run: bool = False,
    on_progress: Optional[ProgressCb] = None,
) -> MigrateResult:
    """执行迁移。路径不传时从控制台配置读取。"""
    result = MigrateResult()

    bot_id = str(bot_id or get_cfg("migrate_bot_id") or DEFAULT_MIGRATE_BOT_ID)

    # 优先级：函数显式传参 > 插件文件夹路径 > 旧版两个精确路径。
    # 控制台只需填文件夹，旧字段保留给已有配置兼容。
    raw_ud = str(user_data_path or "").strip()
    raw_ap = str(auth_pool_path or "").strip()
    plugin_dir = str(get_cfg("migrate_plugin_dir") or "").strip()

    try:
        if raw_ud and raw_ap:
            ud_file = _resolve_path(raw_ud)
            ap_file = _resolve_path(raw_ap)
        elif plugin_dir:
            ud_file, ap_file = _paths_from_plugin_dir(plugin_dir)
        else:
            raw_ud = raw_ud or str(get_cfg("migrate_user_data_path") or "")
            raw_ap = raw_ap or str(get_cfg("migrate_auth_pool_path") or "")
            if not raw_ud or not raw_ap:
                result.notes.append(
                    "未配置数据源路径，请在 /app 插件配置中填写 "
                    "GloryOfKings-Plugin 文件夹路径"
                )
                return result
            ud_file = _resolve_path(raw_ud)
            ap_file = _resolve_path(raw_ap)
    except Exception as exc:  # noqa: BLE001
        result.notes.append(f"路径解析失败：{exc}")
        return result

    if not ud_file.is_file():
        result.notes.append(f"UserData.yaml 不存在：{ud_file}")
        return result
    if not ap_file.is_file():
        result.notes.append(f"AuthPool.json 不存在：{ap_file}")
        return result

    try:
        binds = _read_user_data(ud_file)
        auths = _read_auth_pool(ap_file)
    except Exception as exc:  # noqa: BLE001
        logger.exception(f"[王者迁移] 读取数据源失败：{exc}")
        result.notes.append(f"读取数据源失败：{exc}")
        return result

    result.total_binds = len(binds)
    total = max(1, len(binds))

    for index, bind in enumerate(binds, start=1):
        uid = bind.current_uid
        if not uid:
            result.skipped += 1
            if on_progress:
                await on_progress(index, total, f"跳过 QQ {bind.qq_id}：无可用 UID")
            continue

        entry = auths.get(uid)
        has_valid_auth = bool(entry and _is_valid_auth(entry))
        # 该用户绑定的所有有效登录态：数据库绑定只用 current，账号池则全部收录，
        # 避免英雄榜等全局接口因缺账号而失效。
        valid_entries: List[tuple[str, Dict[str, Any]]] = [
            (candidate, auths[candidate])
            for candidate in bind.uids
            if candidate in auths and _is_valid_auth(auths[candidate])
        ]

        if dry_run:
            result.migrated += 1
            if not has_valid_auth:
                result.bind_only += 1
            result.pool_written += len(valid_entries)
            if on_progress:
                mode_note = "含登录态" if has_valid_auth else "仅绑定，走公共CK"
                await on_progress(
                    index, total,
                    f"[预览] 将迁移 QQ {bind.qq_id} -> UID {uid}（{mode_note}）",
                )
            continue

        try:
            # 仅绑定用户：只写绑定，不写 CK/账号池；查询时由 WzryUID 回退公共登录态。
            if has_valid_auth:
                account = _account_from_auth(
                    entry, str(entry.get("loginPlatform") or "")
                )
                auto_save = bool(get_cfg("migrate_write_ck"))
            else:
                account = Account(
                    platform="wx", user_id=uid, token="", user_key=""
                )
                auto_save = False

            # 1) 数据库 CK + UID 绑定（复用扫码路径，保证两处口径一致）
            outcome = await save_account(
                bind.qq_id,
                bot_id,
                account,
                auto_save=auto_save,
                auto_bind=bool(get_cfg("migrate_bind_uid")),
                auto_switch=bool(get_cfg("migrate_switch_uid")),
                sync_pool=False,  # 账号池单独写，避免重置 authInvalid
            )

            # 2) 账号池：收录该用户所有有效登录态，保留原始失效/全局标记
            pool_ok = False
            if has_valid_auth:
                for auth_uid, auth_entry in valid_entries:
                    written = await _write_auth_entry(
                        auth_entry,
                        bind.qq_id,
                        is_global=bool(auth_entry.get("isGlobalDefault")),
                    )
                    pool_ok = pool_ok or written
                    if written:
                        result.pool_written += 1

            # bound == -2 表示之前已绑定过，重复迁移也算成功（幂等）
            if outcome.ck_saved or outcome.bound in (0, -2) or pool_ok:
                result.migrated += 1
                if not has_valid_auth:
                    result.bind_only += 1
                ck_flag = '是' if outcome.ck_saved else '否'
                bind_flag = '是' if outcome.bound in (0, -2) else '否'
                pool_flag = '是' if pool_ok else '否'
                detail = (
                    f"QQ {bind.qq_id} -> UID {uid}"
                    f"（CK={ck_flag}, 绑定={bind_flag}, 登录态={pool_flag}）"
                )
                if on_progress:
                    await on_progress(index, total, detail)
            else:
                result.failed += 1
                if on_progress:
                    await on_progress(
                        index, total, f"失败 QQ {bind.qq_id}：数据库与账号池均未写入"
                    )
        except Exception as exc:  # noqa: BLE001
            result.failed += 1
            logger.exception(f"[王者迁移] QQ {bind.qq_id} 迁移异常：{exc}")
            if on_progress:
                await on_progress(index, total, f"失败 QQ {bind.qq_id}：{exc}")

    return result


async def _write_auth_entry(
    entry: Dict[str, Any],
    owner_bot_user_id: str,
    *,
    is_global: bool,
    target_path: Optional[Path] = None,
) -> bool:
    """把 Yunzai 的登录态原样写进 WzryUID 账号池，保留失效标记。

    不复用 sync_scan_account：那个函数会把 authInvalid 重置为 False，
    迁移场景下必须忠实反映源数据的有效性。
    """
    uid = str(entry.get("userId") or "")
    if not uid or not _is_valid_auth(entry):
        return False

    target = Path(target_path) if target_path else AUTH_POOL_PATH
    async with _WRITE_LOCK:
        try:
            pool = await asyncio.to_thread(_read_pool, target)
            accounts = pool["accounts"]
            existing = accounts.get(uid)
            old = existing if isinstance(existing, dict) else {}
            merged = {**old, **entry}
            # 归属人改成迁移目标 QQ；失效状态沿用源数据
            merged["ownerBotUserId"] = str(owner_bot_user_id or "")
            merged["isGlobalDefault"] = bool(is_global)
            accounts[uid] = merged
            await asyncio.to_thread(_atomic_write, target, pool)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.exception(f"[王者迁移] 写入登录态失败 uid={uid}: {exc}")
            return False
