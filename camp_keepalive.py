"""王者营地全局账号保活（移植自 GloryOfKings-Plugin 的 campKeepAlive 系列模块）。

职责：对账号池中标记为 isGlobalDefault 的扫码账号，每天刷新一次平台票据
并调用营地 /sso/applogin 自动续期，避免登录态过期后必须人工重扫。

设计约束（与上游一致）：
    - 只维护 isGlobalDefault 且 loginPlatform 为 qq/wechat 的账号；App 共存账号不碰
    - 维护状态文件不含 token / Cookie / 刷新凭据，避免泄露
    - 票据轮换立即落盘，再发 autoLogin；失败分类明确，不误报成功
    - 凭据版本校验：并发扫码改过凭据时拒绝旧结果覆盖

本模块独立于扫码登录与查询流程，不共享 GloryOfKings-Plugin 的任何运行时文件。
"""
from __future__ import annotations

import os
import json
import time
import asyncio
import hashlib
import random
import uuid
from pathlib import Path
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Callable

import aiohttp

from gsuid_core.data_store import get_res_path
from gsuid_core.logger import logger

from .auth_pool import AUTH_POOL_PATH, _atomic_write, _read_pool, ACCOUNT_FIELDS
from .login import build_special_encode_param, decode_encode_res, _session_timeout, _ssl_connector, COMMON_HEADERS

STATE_PATH = get_res_path('WzryScanLogin') / 'CampKeepAlive.json'

KEEP_ALIVE_DAY_MS = 24 * 60 * 60 * 1000
KEEP_ALIVE_RETRY_MS = 60 * 60 * 1000

MAIN = 'https://kohcamp.qq.com'
LEGACY = 'https://ssl.kohsocialapp.qq.com:10001'
MAX_BYTES = 1024 * 1024

# 维护状态禁止写入的字段（与上游一致：状态文件不含任何凭据）
_STATE_SECRET_FIELDS = frozenset(
    {'token', 'accessToken', 'refreshToken', 'userKey', 'encodeRes', 'payToken', 'pfKey', 'pf'}
)

# 允许写回账号池的续期字段白名单
_SAVE_FIELDS = frozenset(
    {
        'token', 'userKey', 'encodeRes', 'accessToken', 'refreshToken',
        'appOpenid', 'avatar', 'bigAvatar', 'icon', 'nickname', 'payToken',
        'pfKey', 'snsnickname', 'uin', 'userName', 'userSig', 'pf',
    }
)

# 永久失败：需要重新扫码，不再自动重试
_PERMANENT_KINDS = frozenset({'auth_expired', 'ticket_missing', 'ticket_invalid', 'identity'})

_ERROR_MESSAGES = {
    'auth_expired': '营地登录态已失效，需要重新扫码',
    'ticket_missing': '缺少刷新凭据，需要重新扫码',
    'ticket_invalid': '刷新凭据不可用，需要重新扫码',
    'ticket_unavailable': '平台票据暂未更新，保留原凭据',
    'rate_limited': '营地请求受限，稍后重试',
    'network': '营地连接失败，稍后重试',
    'protocol': '营地续期响应异常，稍后重试',
    'identity': '营地续期身份不一致，已停止写入',
    'protected': '共存或未知来源账号不自动续期',
}


class CampSessionError(Exception):
    """营地续期异常，kind 用于状态机分类。"""

    def __init__(self, kind: str, code: str = ''):
        super().__init__(_ERROR_MESSAGES.get(kind, '营地续期暂未完成'))
        self.kind = kind
        self.code = str(code)


# ---------------------------------------------------------------- protobuf


def _varint(value: int) -> bytes:
    n = int(value)
    if n < 0:
        raise CampSessionError('protocol')
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        if n:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def encode_session_fields(fields: List[list]) -> bytes:
    """等价于上游 encodeSessionFields：数字为变长整型，其余为 length-delimited 字符串。"""
    parts = []
    for key, value in fields:
        if isinstance(value, (int,)) and not isinstance(value, bool):
            parts.append(_varint(key * 8))
            parts.append(_varint(value))
        else:
            raw = value if isinstance(value, bytes) else str(value or '').encode('utf-8')
            parts.append(_varint(key * 8 + 2))
            parts.append(_varint(len(raw)))
            parts.append(raw)
    return b''.join(parts)


def decode_session_fields(data: bytes) -> Dict[int, Any]:
    """等价于上游 decodeSessionFields：返回 {字段号: int 或 bytes}。"""
    if not data or len(data) > MAX_BYTES:
        raise CampSessionError('protocol')
    offset = 0

    def read_varint() -> int:
        nonlocal offset
        result = 0
        for shift in range(0, 70, 7):
            if offset >= len(data):
                raise CampSessionError('protocol')
            byte = data[offset]
            offset += 1
            result |= (byte & 0x7F) << shift
            if not byte & 0x80:
                return result
        raise CampSessionError('protocol')

    result: Dict[int, Any] = {}
    count = 0
    while offset < len(data):
        count += 1
        if count > 512:
            raise CampSessionError('protocol')
        tag = read_varint()
        key, wire = tag >> 3, tag & 7
        if not key or key > 536870911:
            raise CampSessionError('protocol')
        if wire == 0:
            result[key] = read_varint()
        else:
            size = read_varint() if wire == 2 else (8 if wire == 1 else 4 if wire == 5 else -1)
            if size < 0 or offset + size > len(data):
                raise CampSessionError('protocol')
            result[key] = data[offset : offset + size]
            offset += size
    return result


def _int32(value: Optional[int]) -> int:
    """按有符号 32 位解释业务码，兼容 uint64 里塞负数的情况。"""
    if value is None:
        return 0
    v = value & 0xFFFFFFFF
    return v - 0x100000000 if v >= 0x80000000 else v


def _text_field(fields: Dict[int, Any], key: int) -> str:
    value = fields.get(key)
    return value.decode('utf-8', 'replace') if isinstance(value, bytes) else ''


def _check_code(code: Any, ticket: bool = False) -> None:
    try:
        number = int(code)
    except (TypeError, ValueError):
        raise CampSessionError('protocol')
    if number == 0:
        return
    if number == -30003:
        raise CampSessionError('auth_expired', number)
    if number in (-30107, -32002, 429):
        raise CampSessionError('rate_limited', number)
    if ticket and number in (40030, 42002):
        raise CampSessionError('ticket_invalid', number)
    raise CampSessionError('protocol', number)


def _check_account(account: Dict[str, Any]) -> None:
    if account.get('loginPlatform') not in ('qq', 'wechat'):
        raise CampSessionError('protected')
    if not str(account.get('userId') or '').isdigit() or not account.get('token'):
        raise CampSessionError('auth_expired')


# ---------------------------------------------------------------- 协议客户端


def _common_headers(account: Dict[str, Any]) -> Dict[str, str]:
    now_ms = int(time.time() * 1000)
    return {
        **COMMON_HEADERS,
        'Content-Encrypt': '',
        'Accept-Encrypt': '',
        'NOENCRYPT': '1',
        'User-Agent': 'okhttp/4.9.1',
        'X-Client-Proto': 'https',
        'cchannelid': '10003391',
        'cclientversioncode': '2057971306',
        'cclientversionname': '10.114.0826',
        'ccurrentgameid': '20001',
        'cgameid': '20001',
        'cgzip': '1',
        'cisarm64': 'true',
        'crand': str(now_ms),
        'csupportarm64': 'true',
        'csystem': 'android',
        'csystemversioncode': '35',
        'csystemversionname': '15',
        'cpuhardware': 'qcom',
        'gameid': '20001',
        'tinkerid': '2057971306_64_0',
        'userid': str(account.get('userId') or ''),
        'token': str(account.get('token') or ''),
        'x-log-uid': str(account.get('xLogUid') or uuid.uuid4()),
        'specialEncodeParam': build_special_encode_param(),
    }


def _native_account_snapshot(account: Dict[str, Any]) -> Dict[str, Any]:
    """把账号池条目摊平成协议需要的字段（只取本地已有的）。"""
    return {
        'userId': str(account.get('userId') or ''),
        'token': str(account.get('token') or ''),
        'loginPlatform': str(account.get('loginPlatform') or ''),
        'accessToken': str(account.get('accessToken') or ''),
        'refreshToken': str(account.get('refreshToken') or ''),
        'openId': str(account.get('openId') or ''),
        'appOpenid': str(account.get('appOpenid') or ''),
        'payToken': str(account.get('payToken') or ''),
        'pf': str(account.get('pf') or ''),
        'pfKey': str(account.get('pfKey') or ''),
        'xLogUid': str(account.get('xLogUid') or ''),
        'encodeRes': str(account.get('encodeRes') or ''),
    }


async def _request(
    url: str,
    headers: Dict[str, str],
    body: bytes,
    *,
    protobuf_response: bool,
    ticket: bool = False,
) -> Dict[int, Any]:
    timeout = aiohttp.ClientTimeout(total=None, sock_read=15)
    connector = _ssl_connector()
    try:
        async with aiohttp.ClientSession(timeout=timeout, connector=connector) as client:
            async with client.post(url, headers=headers, data=body) as resp:
                raw = await resp.read()
    except CampSessionError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise CampSessionError('network') from exc

    if len(raw) > MAX_BYTES:
        raise CampSessionError('protocol')
    header_code = resp.headers.get('returncode')
    if header_code not in (None, ''):
        _check_code(header_code, ticket)
    if not resp.ok:
        raise CampSessionError('rate_limited' if resp.status == 429 else 'network', resp.status)

    if not protobuf_response:
        try:
            data = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CampSessionError('protocol') from exc
        if not isinstance(data, dict) or 'returnCode' not in data:
            raise CampSessionError('protocol')
        _check_code(data.get('returnCode'), ticket)
        # 微信老网关返回 JSON 映射，直接转成字段号 1 承载原始映射
        return {1: data.get('data')}

    if ticket and not raw:
        raise CampSessionError('ticket_unavailable')
    content_type = resp.headers.get('Content-Type', '')
    if not _is_proto_content_type(content_type):
        raise CampSessionError('protocol')
    decoded = decode_session_fields(raw)
    if 1 in decoded and not isinstance(decoded[1], int):
        raise CampSessionError('protocol')
    _check_code(_int32(decoded.get(1)), ticket)
    payload = decoded.get(3)
    if not isinstance(payload, bytes) or not payload:
        raise CampSessionError('ticket_unavailable' if ticket else 'protocol')
    return decode_session_fields(payload)


def _is_proto_content_type(value: str) -> bool:
    lowered = value.lower()
    return 'application/proto' in lowered or 'application/x-proto' in lowered


async def refresh_ticket(account: Dict[str, Any]) -> Dict[str, Any]:
    """刷新平台票据。QQ 走新 protobuf 接口；微信走老网关 JSON 接口。"""
    _check_account(account)
    refresh_token = str(account.get('refreshToken') or '')
    if not refresh_token:
        raise CampSessionError('ticket_missing')

    if account['loginPlatform'] == 'qq':
        headers = {**_common_headers(account), 'istrpcrequest': 'true', 'Content-Type': 'application/proto; charset=UTF-8'}
        body = encode_session_fields([[1, refresh_token]])
        data = await _request(MAIN + '/sso/qqrefreshtoken', headers, body, protobuf_response=True, ticket=True)
        access = _text_field(data, 1)
        if not access:
            raise CampSessionError('protocol')
        expires = int(data.get(2) or 0)
        if not (0 < expires <= 10 * 365 * 86400):
            expires = 0
        return {
            'accessToken': access,
            'refreshToken': _text_field(data, 3) or refresh_token,
            'expiresIn': expires,
        }

    # 微信老网关：只能取自己 refreshToken 对应的条目，禁止拿第一个账号
    fields = {
        'cChannelId': '10003391',
        'cClientVersionCode': '2057971306',
        'cClientVersionName': '10.114.0826',
        'cCurrentGameId': '20001',
        'cGameId': '20001',
        'cGzip': '1',
        'cSystem': 'android',
        'cSystemVersionCode': '35',
        'cSystemVersionName': '15',
        'cRand': str(int(time.time() * 1000)),
        'userId': str(account.get('userId') or ''),
        'token': str(account.get('token') or ''),
        'refreshToken': refresh_token,
    }
    headers = {**_common_headers(account), 'Content-Type': 'application/x-www-form-urlencoded'}
    body = '&'.join(f'{key}={aiohttp.helpers.quote_plus(str(value))}' for key, value in fields.items()).encode('utf-8')
    data = await _request(LEGACY + '/user/refreshweixintoken', headers, body, protobuf_response=False, ticket=True)
    mapping = data.get(1)
    own = mapping.get(refresh_token) if isinstance(mapping, dict) else None
    if not isinstance(own, dict) or not isinstance(own.get('accessToken'), str) or not own['accessToken']:
        raise CampSessionError('protocol')
    return {
        'accessToken': own['accessToken'],
        'refreshToken': own.get('refreshToken') or refresh_token,
        'expiresIn': 0,
    }


async def renew_session(account: Dict[str, Any]) -> Dict[str, Any]:
    """营地 App 自动续期，返回需要写回账号池的字段补丁。"""
    _check_account(account)
    user_id = str(account.get('userId') or '')
    fields: List[list] = [
        [1, int(user_id)],
        [2, str(account.get('token') or '')],
        [3, 'qq' if account['loginPlatform'] == 'qq' else 'wx'],
        [7, 1],
        [10, 0],
        [11, 0],
        [17, str(account.get('xLogUid') or uuid.uuid4())],
    ]
    for key, field_no in (
        ('accessToken', 6), ('openId', 12), ('appOpenid', 12), ('payToken', 19),
        ('pf', 20), ('pfKey', 21), ('refreshToken', 22),
    ):
        value = account.get(key)
        if value:
            fields.append([field_no, str(value)])

    headers = {**_common_headers(account), 'istrpcrequest': 'true', 'Content-Type': 'application/proto; charset=UTF-8'}
    body = encode_session_fields(fields)
    data = await _request(MAIN + '/sso/applogin', headers, body, protobuf_response=True)

    identity = data.get(1)
    if not isinstance(identity, int) or str(identity) != user_id:
        raise CampSessionError('identity')
    token = _text_field(data, 2)
    if not token:
        raise CampSessionError('protocol')

    patch: Dict[str, Any] = {'token': token}
    strings = {
        3: 'accessToken', 4: 'appOpenid', 5: 'avatar', 6: 'bigAvatar',
        9: 'encodeRes', 17: 'icon', 18: 'nickname', 19: 'payToken',
        20: 'pfKey', 24: 'refreshToken', 27: 'snsnickname', 31: 'uin',
        33: 'userName', 35: 'userSig', 37: 'pf',
    }
    for field_no, key in strings.items():
        value = _text_field(data, field_no)
        if value:
            patch[key] = value

    if patch.get('encodeRes'):
        try:
            decoded = decode_encode_res(patch['encodeRes'])
        except Exception as exc:  # noqa: BLE001
            raise CampSessionError('protocol') from exc
        user_key = str(decoded.get('userKey') or '')
        if not user_key:
            raise CampSessionError('protocol')
        patch['userKey'] = user_key
    return patch


# ---------------------------------------------------------------- 状态存储


def credential_version(account: Dict[str, Any]) -> str:
    """凭据指纹：只含决定登录态的字段，用于检测并发扫码后的凭据变更。"""
    values = [
        str(account.get(key) or '')
        for key in ('userId', 'loginPlatform', 'token', 'accessToken', 'refreshToken', 'userKey', 'encodeRes')
    ]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode('utf-8')).hexdigest()


def _now_iso(ms: Optional[int] = None) -> str:
    moment = datetime.fromtimestamp((ms or int(time.time() * 1000)) / 1000, timezone.utc)
    return moment.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _parse_iso(value: str) -> int:
    try:
        return int(datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp() * 1000)
    except (TypeError, ValueError):
        return 0


def _load_state(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {'version': 1, 'accounts': {}}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except Exception as exc:  # noqa: BLE001
        quarantine = path.with_name(f'{path.name}.corrupt.{int(time.time())}')
        try:
            path.replace(quarantine)
            logger.warning(f'[营地保活] 状态文件解析失败，已隔离到 {quarantine.name}: {exc}')
        except Exception as move_exc:  # noqa: BLE001
            raise RuntimeError(f'状态文件损坏且无法隔离: {exc}; {move_exc}') from move_exc
        return {'version': 1, 'accounts': {}}
    if (
        not isinstance(data, dict)
        or data.get('version') != 1
        or not isinstance(data.get('accounts'), dict)
    ):
        raise ValueError('invalid maintenance state')
    return data


def _save_state(path: Path, state: Dict[str, Any]) -> None:
    # 防御：状态文件绝不写入凭据
    safe = {
        'version': 1,
        'accounts': {
            str(uid): {
                key: value
                for key, value in entry.items()
                if key not in _STATE_SECRET_FIELDS
            }
            for uid, entry in state.get('accounts', {}).items()
            if isinstance(entry, dict)
        },
    }
    _atomic_write(path, safe)


def save_session_credentials(
    uid: str,
    expected: Dict[str, Any],
    patch: Dict[str, Any],
    *,
    pool_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """凭据版本一致才写回，避免并发扫码 results 覆盖新登录态。"""
    target = Path(pool_path) if pool_path else AUTH_POOL_PATH
    pool = _read_pool(target)
    current = pool['accounts'].get(str(uid))
    if not isinstance(current, dict) or credential_version(current) != credential_version(expected):
        return None
    next_account = dict(current)
    for key, value in patch.items():
        if key == 'resetAuthState':
            continue
        if key in _SAVE_FIELDS:
            next_account[key] = value
    next_account['authInvalid'] = False
    next_account['authErrorCount'] = 0
    next_account['lastAuthErrorAt'] = ''
    next_account['lastAuthErrorMessage'] = ''
    next_account['updatedAt'] = _now_iso()
    # 保持字段表顺序，未登记字段放最后
    ordered = {key: next_account[key] for key in ACCOUNT_FIELDS if key in next_account}
    ordered.update({key: value for key, value in next_account.items() if key not in ordered})
    pool['accounts'][str(uid)] = ordered
    _atomic_write(target, pool)
    return ordered


def mark_auth_invalid(uid: str, message: str, *, pool_path: Optional[Path] = None) -> bool:
    """仅在鉴权失效时调用，标记账号需要重新扫码。"""
    target = Path(pool_path) if pool_path else AUTH_POOL_PATH
    pool = _read_pool(target)
    account = pool['accounts'].get(str(uid))
    if not isinstance(account, dict):
        return False
    account['authInvalid'] = True
    account['lastAuthErrorAt'] = _now_iso()
    account['lastAuthErrorMessage'] = message
    account['updatedAt'] = _now_iso()
    _atomic_write(target, pool)
    return True


# ---------------------------------------------------------------- 编排


class KeepAliveManager:
    """与上游 createCampKeepAlive 等价的状态机，依赖注入便于隔离测试。"""

    def __init__(
        self,
        *,
        pool_path: Optional[Path] = None,
        state_path: Optional[Path] = None,
        refresh: Optional[Callable] = None,
        renew: Optional[Callable] = None,
        save_credentials: Optional[Callable] = None,
        mark_invalid: Optional[Callable] = None,
        notify: Optional[Callable] = None,
        now: Optional[Callable[[], int]] = None,
        pause: Optional[Callable] = None,
        gap_ms: int = 1500,
    ):
        self.pool_path = Path(pool_path) if pool_path else AUTH_POOL_PATH
        self.state_path = Path(state_path) if state_path else STATE_PATH
        self.refresh = refresh or refresh_ticket
        self.renew = renew or renew_session
        self.save_credentials = save_credentials or (
            lambda uid, expected, patch: save_session_credentials(uid, expected, patch, pool_path=self.pool_path)
        )
        self.mark_invalid = mark_invalid or (
            lambda uid, message: mark_auth_invalid(uid, message, pool_path=self.pool_path)
        )
        self.notify = notify
        self.now = now or (lambda: int(time.time() * 1000))
        self.pause = pause or (lambda ms: asyncio.sleep(ms / 1000))
        self.gap_ms = gap_ms
        self.running = False

    def _accounts(self) -> Dict[str, Dict[str, Any]]:
        pool = _read_pool(self.pool_path)
        return {str(uid): acc for uid, acc in pool['accounts'].items() if isinstance(acc, dict)}

    async def run(self, *, send_notice: bool = True) -> Dict[str, Any]:
        if self.running:
            return {'busy': True, 'results': []}
        self.running = True
        saved_state: Optional[Dict[str, Any]] = None
        try:
            state = _load_state(self.state_path)
            state.setdefault('accounts', {})
            saved_state = state
            accounts = self._accounts()
            results: List[Dict[str, Any]] = []
            notices: List[Dict[str, Any]] = []

            for uid, snapshot in accounts.items():
                if snapshot.get('isGlobalDefault') is not True:
                    continue
                version = credential_version(snapshot)
                current = accounts.get(uid)
                if not current or credential_version(current) != version:
                    continue

                old = state['accounts'].get(uid) or {}
                entry = dict(old) if old.get('version') == version else {'version': version}
                at = self.now()

                def commit() -> None:
                    state['accounts'][uid] = entry
                    _save_state(self.state_path, state)

                def notice() -> None:
                    if entry.get('status') in ('ok', 'protected', 'unsupported'):
                        return
                    key = 'partial:ticket_unavailable' if entry.get('status') == 'partial' else (
                        f"{entry.get('version')}:{entry.get('status')}:{entry.get('reason', '')}:{entry.get('code', '')}"
                    )
                    if entry.get('noticeKey') != key:
                        notices.append({'id': uid, 'key': key, 'reason': entry.get('reason', ''), 'status': entry.get('status', '')})

                platform = str(current.get('loginPlatform') or '')
                if platform == 'app' or platform not in ('qq', 'wechat'):
                    status = 'protected' if platform == 'app' else 'unsupported'
                    if entry.get('status') != status:
                        entry.update({'status': status, 'checkedAt': _now_iso(at)})
                        commit()
                    results.append({'id': uid, 'status': status})
                    continue

                if current.get('authInvalid'):
                    if entry.get('status') != 'needs_login':
                        entry.update({'status': 'needs_login', 'reason': 'auth_expired', 'checkedAt': _now_iso(at)})
                        commit()
                    notice()
                    results.append({'id': uid, 'status': entry['status']})
                    continue

                due = _parse_iso(str(entry.get('nextAttemptAt') or ''))
                if entry.get('status') == 'needs_login' or due > at:
                    notice()
                    results.append({'id': uid, 'status': entry.get('status', 'skipped'), 'skipped': True})
                    continue

                entry['lastAttemptAt'] = _now_iso(at)
                entry['nextAttemptAt'] = _now_iso(at + KEEP_ALIVE_RETRY_MS)
                commit()

                try:
                    ticket_unavailable = False
                    ticket_refreshed = _parse_iso(str(entry.get('ticketRefreshedAt') or ''))
                    ticket_age = (at - ticket_refreshed) if ticket_refreshed else KEEP_ALIVE_DAY_MS
                    if ticket_age < 0 or ticket_age >= KEEP_ALIVE_DAY_MS:
                        try:
                            ticket = await self.refresh(_native_account_snapshot(current))
                        except CampSessionError as exc:
                            if current.get('loginPlatform') == 'qq' and exc.kind == 'ticket_unavailable':
                                ticket_unavailable = True
                            else:
                                raise
                        if not ticket_unavailable and ticket:
                            next_account = self.save_credentials(
                                uid, current,
                                {'accessToken': ticket.get('accessToken', ''), 'refreshToken': ticket.get('refreshToken', '')},
                            )
                            if not next_account:
                                raise CampSessionError('conflict', 'credential changed')
                            current = next_account
                            entry['version'] = credential_version(current)
                            entry['ticketRefreshedAt'] = _now_iso(self.now())
                            expires = int(ticket.get('expiresIn') or 0)
                            if expires > 0:
                                entry['oauthExpiresAt'] = _now_iso(self.now() + expires * 1000)
                            commit()

                    if current.get('isGlobalDefault') is not True or current.get('loginPlatform') not in ('qq', 'wechat'):
                        raise CampSessionError('conflict', 'account changed')
                    patch = await self.renew(_native_account_snapshot(current))
                    renewed = self.save_credentials(uid, current, {**patch, 'resetAuthState': True})
                    if not renewed:
                        raise CampSessionError('conflict', 'credential changed')

                    last_success = entry.get('lastSuccessAt') if ticket_unavailable else _now_iso(self.now())
                    entry.update({
                        'version': credential_version(renewed),
                        'status': 'partial' if ticket_unavailable else 'ok',
                        'reason': 'ticket_unavailable' if ticket_unavailable else '',
                        'code': '',
                        'sessionRefreshedAt': _now_iso(self.now()),
                        'lastSuccessAt': last_success,
                        'nextAttemptAt': _now_iso(self.now() + KEEP_ALIVE_DAY_MS),
                    })
                    if not ticket_unavailable and entry.get('noticeKey') == 'partial:ticket_unavailable':
                        entry['noticeKey'] = ''
                    commit()
                    if ticket_unavailable:
                        notice()
                    results.append({'id': uid, 'status': entry['status'], 'reason': entry['reason']})

                except CampSessionError as exc:
                    kind = exc.kind if exc.kind in (
                        'auth_expired', 'ticket_missing', 'ticket_invalid', 'rate_limited',
                        'network', 'protocol', 'identity', 'conflict', 'ticket_unavailable',
                    ) else 'storage'
                    if kind == 'auth_expired':
                        self.mark_invalid(uid, '营地保活确认登录态已失效')
                    current_after = self._accounts().get(uid) or current
                    entry['version'] = credential_version(current_after)
                    entry['status'] = 'needs_login' if kind in _PERMANENT_KINDS else 'retry'
                    entry['reason'] = kind
                    entry['code'] = exc.code if str(exc.code).lstrip('-').isdigit() and len(str(exc.code)) <= 12 else ''
                    entry['nextAttemptAt'] = _now_iso(self.now() + KEEP_ALIVE_RETRY_MS)
                    commit()
                    notice()
                    results.append({'id': uid, 'status': entry['status'], 'reason': kind})
                except Exception as exc:  # noqa: BLE001
                    # 不把异常文本写进状态文件（可能含敏感值）
                    current_after = self._accounts().get(uid) or current
                    entry['version'] = credential_version(current_after)
                    entry.update({
                        'status': 'retry', 'reason': 'storage', 'code': '',
                        'nextAttemptAt': _now_iso(self.now() + KEEP_ALIVE_RETRY_MS),
                    })
                    commit()
                    notice()
                    results.append({'id': uid, 'status': 'retry', 'reason': 'storage'})
                    logger.warning(f'[营地保活] uid={uid} 本轮未完成（{type(exc).__name__}）')

                if self.gap_ms:
                    await self.pause(self.gap_ms)

            if send_notice and notices and self.notify:
                message = '\n'.join(
                    ['王者全局账号保活提醒']
                    + [
                        f"• 营地 {item['id']}："
                        + (
                            '现有凭据无法续期，请重新扫码登录'
                            if item['status'] == 'needs_login'
                            else '营地自动续期已完成，平台票据暂未更新，保留原凭据后续重试'
                            if item['status'] == 'partial'
                            else '本次维护未完成，稍后自动重试'
                        )
                        for item in notices
                    ]
                )
                sent = await self.notify(message)
                if sent:
                    for item in notices:
                        if item['id'] in state['accounts']:
                            state['accounts'][item['id']]['noticeKey'] = item['key']
                    saved_state = state
                    _save_state(self.state_path, state)

            return {'busy': False, 'results': results}
        finally:
            self.running = False
