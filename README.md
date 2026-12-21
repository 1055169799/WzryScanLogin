# WzryScanLogin —— 王者营地扫码登录辅助插件

独立插件，放在 `gsuid_core/plugins/WzryScanLogin`，**不修改 WzryUID 的任何源码文件**，
WzryUID 更新时不会因为本插件而报错。
（由于原版WzryUID的更新比较佛系，所以本插件新改动的部分功能可能在原版WzryUID上会有部分不兼容？ 可以选择使用本插件最初的版本最初版本是专为原版WzryUID写的，或者使用我修改过的WzryUID https://github.com/1055169799/WzryUID ）

作用：通过微信 / QQ 扫码登录王者营地，一次性完成三件事：
1. 把 **UID 绑定**写入 gsuid_core 数据库（`wzrybind`）；
2. 把 **CK** 写入 gsuid_core 数据库（`wzryuser`）；
3. 把新版协议所需的**登录态密钥**（`token` / `userKey` / `encodeRes` 等）同步到
   **WzryUID 自己的账号池** `data/WzryUID/AuthPool.json`，让 WzryUID 的新版查询能直接用。

所有参数都能在 **GsCore 管理控制台（http://localhost:8765/app）→ 插件 → WzryScanLogin** 里调整。

---

## 1. 它和 WzryUID 的数据是怎么对上的

WzryUID 新版查询走**营地新版协议**（`encodeParam` 签名 + 响应体 XXTEA 加解密），
因此登录态的来源分成了两部分，本插件都会写好：

| 数据 | 存储位置 | 用途 | 本插件扫码后写入的值 |
| --- | --- | --- | --- |
| UID 绑定关系 | gsuid_core 数据库 `wzrybind` 表 | 决定「查谁」（`get_uid()` 读取） | 默认自动绑定扫码账号的营地 UID |
| CK / 账号 | gsuid_core 数据库 `wzryuser` 表 | 兼容旧的添加/删除 CK 命令、扫码状态展示 | `/user/login` 返回的 `token` |
| 新版签名密钥 | WzryUID 账号池 `data/WzryUID/AuthPool.json` | 新版查询接口签名与解密（真正供查询使用） | `token` / `userKey` / `encodeRes` / `accessToken` / `refreshToken` 等 |

补充说明：

- `encodeRes` 解密后能得到 `userKey`，**新版查询必须用它生成 `encodeParam` 签名并解密响应**，
  本插件会解析并保留，写入账号池。
- 账号池文件路径由 `get_res_path('WzryUID')` 动态解析，**不含任何写死的绝对路径**，
  换电脑或换部署目录都能用；文件在 `data/` 下，被 `.gitignore` 排除，不会泄露凭据。
- 账号池写入采用「临时文件 + `os.replace`」原子替换，并串行化本进程内的写入；
  字段集合与参考插件 `authStore.js` 的 `ACCOUNT_FIELDS` 对齐，新登录态会清掉失效标记。
- 本插件与参考插件 GloryOfKings-Plugin **只共用协议实现思路，不共享任何运行时文件**。
- `wzryuser.stoken` 是 gsuid_core `User` 基类自带字段，WzryUID 不读取，本插件写入时留空。

---

## 2. 扫码登录是怎么实现的

### 微信（纯 HTTP）

参考 Yunzai 的 `GloryOfKings-Plugin/utils/wechatLogin.js`，完整移植为 Python：

1. `POST https://ssl.kohsocialapp.qq.com:10001/a/getwxsdkticket` 获取 `sdkTicket`
2. 用 `appid + noncestr + timestamp + sdk_ticket` 做 SHA1 签名，
   `GET https://open.weixin.qq.com/connect/sdk/qrconnect` 拿到二维码和 `uuid`
3. 长轮询 `https://long.open.weixin.qq.com/connect/l/qrconnect?f=json&uuid=...`
   - `wx_errcode=408` 等待扫码
   - `wx_errcode=404/405` 已扫码，提示用户确认
   - `wx_errcode=405` 且带 `wx_code` 时成功
   - `402` 过期 / `403` 取消 / `500` 服务异常
4. 把 `code` 和 RSA 加密后的 `specialEncodeParam` 一起 POST 到
   `https://ssl.kohsocialapp.qq.com:10001/user/login`
5. 解析返回的 `userId` / `token` / `encodeRes`

### QQ（纯 HTTP 优先 + 浏览器兜底 + 协议换票）

参考 `GloryOfKings-Plugin` 的 `qqLoginHttp.js` / `qqLogin.js`。QQ 扫码现在**优先走纯 HTTP**，
不需要浏览器；只有出码失败时才自动回退到浏览器会话：

**优先路径（纯 HTTP，默认）**

1. 用独立的私有 CookieJar 请求授权入口，从 `var src` 里解出 xlogin 登录地址
2. 取登录页协议版本，再请求 `ssl.ptlogin2.qq.com/ptqrshow` 拿原始二维码 PNG
3. 校验 PNG 签名与 `qrsig` Cookie，用 Pillow 把 1-bit 灰度图铺到**白底再转 JPEG**，
   避免机器人中转后返回空图（不新增依赖，Pillow 随 gsuid_core 提供）
4. 轮询 `ptqrlogin`（`ptqrtoken` 由 `qrsig` 计算），从 `ptuiCB(...)` 里读状态；
   拿到 code 后跟随 `auth://tauth.qq.com/?code=...` 回调提取 `code`
5. 全程只请求 QQ 的 HTTPS 域名，防止回调把请求带到外部地址

**兜底路径（浏览器）**

若 HTTP 出码任一步失败（网络、风控、字段变化），自动回退 Playwright 启动 Chrome / Edge，
沿用旧流程：打开授权页 → 元素截图转白底 JPEG → 监听回调拿 `code`。

两条路径拿到 `code` 后完全共用同一套换票逻辑：

1. 用 YSDK 的 `QQCodeLogin` 接口换取 `accessToken` / `openId` / `payToken`
   （HMAC-SHA256，密钥和签名格式与参考插件一致）
2. 带上三件套 POST 营地 `/user/login`，拿到 `userId` / `token` / `encodeRes`

### 登录后

1. 可选：调用营地 `game/allrolelistv3` 校验登录态是否立即可用
2. **同步登录态到 WzryUID 账号池**（`auth_pool.py`，新版查询依赖它，默认开启）
3. 可选：写入 `wzryuser`（uid + cookie）
4. 可选：写入 `wzrybind`，把该营地 UID 绑定到发起人，并切换为当前 UID

账号池写入和数据库写入相互独立：任一失败都不影响另一路，回复里会分别说明结果。
写入数据库时优先复用已加载的 WzryUID SQLModel；找不到模型（例如 WzryUID 未加载）时
退化为直接 SQL，仍写同一张表，不与 WzryUID 的 import 路径强耦合。

> GsCore 对单条入站消息的处理预算是 30 秒（`handler._INBOUND_BUDGET_S`）。
> 扫码可能等几分钟，所以指令本身只负责登记会话并立即返回，
> “等扫码 → 校验 → 入库 → 回复”都在后台 asyncio 任务里执行，
> 不会被 30 秒预算打断。发送「王者取消扫码登录」会立刻打断微信长轮询并释放 QQ 浏览器。

---

## 3. 安装与启动

本插件依赖：

- `aiohttp`、`cryptography`（gsuid_core 已依赖）
- `Pillow`（QQ 扫码把二维码转白底 JPEG；gsuid_core 已依赖）
- `playwright` + 本机 Chrome/Edge（仅 QQ 扫码的**兜底路径**需要；HTTP 出码失败时才用）
- **Node.js**：WzryUID 的新版查询用 Node 做 XXTEA 加解密，`node` 需在 PATH 中

把整个 `WzryScanLogin` 文件夹放到：

```
<gsuid_core>/gsuid_core/plugins/WzryScanLogin
```

然后重启 GsCore（发送 `gs重启`，或在管理控制台点重启）。启动日志里应出现：

```
[王者扫码] 插件已加载，配置文件：...\data\WzryScanLogin\config.json
```

QQ 扫码默认纯 HTTP 出码，不需要浏览器；日志出现「QQ 接口出码失败，改用浏览器」说明走了兜底路径。
若兜底也报浏览器启动失败，可在控制台把「QQ登录浏览器」改成 `chrome` 或 `msedge`，
或先在本机确认浏览器能正常打开。Pillow 缺失时 HTTP 出码会失败并自动回退浏览器。

---

## 4. 指令

| 指令 | 说明 |
| --- | --- |
| `王者扫码登录` / `王者营地扫码登录` | 使用控制台里的默认方式 |
| `王者微信扫码登录` / `王者wx扫码登录` | 强制微信扫码 |
| `王者QQ扫码登录` / `王者qq扫码登录` | 强制 QQ 扫码 |
| `王者扫码登录 wx` / `王者扫码登录 qq` | 临时指定方式 |
| `王者扫码状态` | 查看进行中的会话和本账号已保存的 CK |
| `王者取消扫码登录` | 关闭当前二维码 / 浏览器 |
| `王者扫码帮助` | 指令帮助 |
| `王者检查营地CK` | 检查账号池中全部 CK 是否有效（只读） |
| `王者预览迁移Yunzai数据` | 预览能从 Yunzai 迁移多少用户，不写入（管理员） |
| `王者迁移Yunzai数据` | 从 Yunzai 迁移绑定到 WzryUID（管理员） |

默认只允许**私聊**发起（防止群里的二维码被别人扫走）。
管理员可以在控制台打开「允许群聊发起」。

发起扫码后，机器人会先提示：

> 此处扫码使用的账号为王者营地账号，在这里登录会使王者营地APP被顶号。
> 扫码后请勿在营地APP登陆此账号，否则会顶号失效。
> 建议使用不登营地APP的账号扫码。

这条提示会和二维码、其他提示语一起按「扫码消息撤回」配置自动撤回。

---

## 5. 管理控制台配置项

打开 `http://localhost:8765/app`，登录后进入「插件」→ `WzryScanLogin`。

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| 默认扫码方式 | `wx` | `王者扫码登录` 默认用微信还是 QQ |
| 启用微信扫码 | 开 | 关闭后微信指令不可用 |
| 启用QQ扫码 | 开 | 关闭后 QQ 指令不可用 |
| 允许群聊发起 | 关 | 关闭时只允许私聊 |
| 二维码有效期 | 180 秒 | 等待扫码 / 确认的最长时间 |
| 扫码消息撤回 | 90 秒 | 二维码及全部提示/结果消息按各自发送时间自动撤回；0 表示不撤回 |
| 轮询间隔 | 1.5 秒 | 查询扫码状态的间隔 |
| 同步到共享账号池 | 开 | 把新登录态写入 `data/WzryUID/AuthPool.json`，关掉后 WzryUID 新版查询无法使用本次扫码结果 |
| 登记为全局账号 | 开 | 账号池写入时标记全局默认（英雄榜等全局接口需要） |
| 自动保存CK | 开 | 写入 `wzryuser` |
| 自动绑定UID | 开 | 写入 `wzrybind` |
| 自动切换UID | 开 | 多 UID 时把新 UID 切为当前 |
| 保存前校验CK | 开 | 保存前调用一次营地接口 |
| QQ登录浏览器 | `auto` | `auto` 依次尝试 Chrome → Edge → Chromium |
| QQ无头模式 | 开 | 后台运行浏览器 |
| QQ页面加载超时 | 90 秒 | 打开授权页的最长等待 |
| 检查并发数 | 3 | 发送「王者检查营地CK」时同时请求数 |
| 启用账号保活 | 开 | 每小时检查到期表，对标记为全局账号的扫码登录态每天自动续期一次；失败后下一小时重试 |
| 保活异常提醒 | 开 | 登录态失效或维护失败时写入机器人日志 |
| **GloryOfKings-Plugin 文件夹路径** | 空 | 只需填插件文件夹，自动读取其 `data/UserData.yaml` 与 `data/AuthPool.json` |
| UserData.yaml 路径（兼容旧配置） | 空 | 仅当上方文件夹路径留空时才使用 |
| AuthPool.json 路径（兼容旧配置） | 空 | 仅当上方文件夹路径留空时才使用 |
| 迁移使用的 bot_id | `onebot` | gsuid_core 事件里的适配器标识，不是机器人 QQ 号；需与扫码登录/WzryUID 查询时一致 |
| 迁移写入CK | 开 | 有有效登录态时把 UID + token 写入 `wzryuser`；仅绑定用户只写绑定、走公共 CK |
| 迁移绑定UID | 开 | 把 QQ → 当前 UID 写入 `wzrybind` |
| 迁移切换当前UID | 开 | 迁移时把当前 UID 设为默认查询 UID |
| 迁移先预览 | 关 | 默认关闭，直接点按钮即全量迁移；仅需要核对范围时才临时开启 |
| **立即迁移用户数据** | 按钮 | 点击执行迁移，实时显示进度与统计（管理员） |

> 「同步到共享账号池」指 WzryUID 与 WzryScanLogin 共用的那份 `data/WzryUID/AuthPool.json`，
> 仅限本机本项目的这两个插件，不与其他机器人的项目共享文件。
>
> 配置页的「立即迁移用户数据」按钮由框架挂载到 `/api/wzry_scanlogin_migrate`，
> 点击后异步执行并回写进度；仅管理员可见、可调用。CK 检查也可用聊天指令
> 「王者检查营地CK」触发。

### 账号保活（自动续期）

移植自 `GloryOfKings-Plugin` 的 `campKeepAlive` 系列模块，解决扫码登录态过期后必须人工重扫的问题。

- 每小时整点检查一次维护状态；每个**全局扫码账号**每天最多维护一次，失败后下一小时自动重试。
- 维护流程：刷新平台票据（QQ 走 `/sso/qqrefreshtoken`，微信走老网关）→ 营地 `/sso/applogin` 自动续期 → 写回账号池。票据轮换会立即落盘，再执行续期。
- 只维护 `isGlobalDefault` 且来源为 QQ / 微信的账号；**App 共存账号和未知来源账号不会被改动**，避免挤掉其他设备。
- 维护状态保存在 `data/WzryScanLogin/CampKeepAlive.json`，**不含 token / accessToken / refreshToken 等任何凭据**；损坏时自动隔离留证。
- 若并发扫码改过凭据，旧续期结果会被丢弃，不会覆盖新登录态。
- 鉴权失效才标记 `authInvalid` 并提示重扫；限流、网络错误只记为稍后重试，不误伤可用账号。
- 部分旧 QQ 授权不返回新平台票据时，营地续期照样完成，状态记为 `partial`，保留原票据并提醒，不会冒充票据刷新成功。

### 限时撤回说明

扫码过程中发出的**所有消息**默认在各自发送后 **90 秒** 自动撤回（可在控制台调整，0 = 关闭）：

- 第一批：正在生成提示、顶号警告、二维码、扫描提示、有效期提示
- 「已扫码，请在手机上确认登录。」—— 在扫码后单独计时
- 「✅ QQ/微信扫码登录成功」结果消息 —— 在登录成功后单独计时

每批消息按自己的发送时间计时，先发的不会拖着后发的。取消或登录失败时会立即撤回全部消息，不再等 90 秒。

撤回依赖 GsCore 的 `wait_recall` 回执和 `excute_delete_message` 下发，
需要适配器支持：

- 支持回执的 OneBot / NoneBot2 适配器可直接使用。
- 本机的 HoshinoBot 桥接文件原本没有实现这两类协议，已在
  `hoshino/modules/GenshinUID/GenshinUID/client.py` 和 `models.py` 中补齐，
  并保留了 `*.wzry_scan_login.bak` 备份。若以后更新了这两个文件，需要重新应用补丁。
- 适配器不支持时消息仍会正常发送，只是无法撤回，插件不会因此卡住扫码流程。

---

## 6. 从 Yunzai 迁移用户数据（免重复绑定）

如果你同时在跑 Trss-Yunzai 的 `GloryOfKings-Plugin`，里面的用户已经绑定过营地 UID（有些还扫码登录过）。
这个功能可以把**全部绑定关系直接复用到 WzryUID**：有登录态的一并迁移 CK 和密钥，
只绑定、没登录过的用户走公共 Cookie 查询，不用让用户再扫码绑定一遍。

### 数据源与目标

| 角色 | 文件 | 内容 |
| --- | --- | --- |
| 源（只读） | `GloryOfKings-Plugin/data/UserData.yaml` | QQ 号 → 营地 UID 列表 + 当前选中的 UID |
| 源（只读） | `GloryOfKings-Plugin/data/AuthPool.json` | 营地 UID → token / userKey / encodeRes 等登录态 |
| 目标（写入） | gsuid_core 数据库 `wzryuser` / `wzrybind` | QQ→UID 绑定全量写入；CK 只写有有效登录态的用户 |
| 目标（写入） | `data/WzryUID/AuthPool.json` | 新版签名所需的登录态 |

### 使用步骤

1. 打开 `http://localhost:8765/app` → 插件 → `WzryScanLogin`。
2. 只填写 **GloryOfKings-Plugin 文件夹路径**（即 `.../plugins/GloryOfKings-Plugin`，
   支持 `~` 展开）。插件会自动读取其 `data/UserData.yaml` 和 `data/AuthPool.json`，
   不需要再分别填两个文件路径。旧版两个精确路径留空即可，仅当文件夹路径留空时才作为兼容回退。
3. **迁移先预览默认关闭**，直接点「立即迁移用户数据」按钮即可一次迁移全部账户，不需要分批处理。
   （如确实想先核对范围，可临时打开预览点一次按钮；此时统计会标注「预览完成（未写入）」，
   数据库不会有任何变化，看完记得关掉再点一次正式迁移。）

也可以用聊天指令（管理员）：`王者预览迁移Yunzai数据` → `王者迁移Yunzai数据`。

### 迁移规则

- **绑定全量迁移**：只要 `UserData.yaml` 里有 UID 就写入 `wzrybind`。原来只绑定、
  没登录过 Cookie 的用户也会迁移，不再跳过。
- **仅绑定用户走公共 CK**：这类用户不写个人 CK/登录态，查询时由 WzryUID 自动回退到
  账号池里的公共登录态（请求目标仍是他自己绑定的 UID）。统计里的「仅绑定」就是这类人数。
- **只收录有效登录态**：`authInvalid=true`、或 `token`/`userKey` 不完整的账号不会写进账号池，
  也不会把失效 token 写进 `wzryuser`；但其绑定关系照常迁移。
- **当前 UID 决定绑定**：以 `UserData.yaml` 的 `current` 指向的 UID 写入 `wzrybind`
  （这是 WzryUID 查询时实际使用的 UID）。
- **所有有效 UID 进账号池**：一个用户绑定了多个营地号时，全部有效登录态都会写入账号池，
  避免英雄榜等全局接口缺账号。
- **只读源文件**：不会修改、删除 Yunzai 侧的任何文件。
- **可重复执行**：已绑定的用户再次迁移会识别为成功（幂等），不会重复插入绑定。
- **单用户隔离**：某个用户写入失败不影响其它用户，失败原因会显示在按钮进度里。

### 常见问题

**点了「立即迁移用户数据」提示完成，但数据库没新增？**
先检查 **迁移先预览** 是否还开着。开启时按钮只统计不写入，提示会是
「预览完成（未写入）」，数据库不会有任何变化；关闭后再点一次才是正式迁移。
同时确认 **迁移使用的 bot_id** 与 WzryUID 查询时一致（onebot 适配器为 `onebot`，不是机器人 QQ）。

**迁移后为什么有些用户是「仅绑定」？**
源 `AuthPool.json` 里没有该 UID 的登录态，或登录态已失效（`authInvalid=true`）。
绑定关系已经迁过去了，查询时 WzryUID 会用账号池里的公共登录态去查该用户自己的 UID，
所以仍可正常查战绩；如果账号池里连一个有效登录态都没有，才会报 `-61`，
此时让任意用户在 HoshinoBot 上扫码登录一次即可恢复公共 CK。

**迁移进来的绑定查不到战绩？**
确认「迁移使用的 bot_id」与 WzryUID 查询时使用的 bot_id 一致（onebot 适配器通常是 `onebot`，不是机器人 QQ）；
GSUID 里 UID 绑定是按 `(user_id, bot_id)` 存储的，bot_id 不对就查不到。

---

## 7. 文件说明

```
WzryScanLogin/
├── __init__.py     插件入口：注册配置和指令
├── config.py       GsCore 控制台配置模板
├── login.py        微信 / QQ 扫码协议、二维码白底 JPEG 处理
├── auth_pool.py    把扫码登录态原子写入 WzryUID 的 data/WzryUID/AuthPool.json
├── store.py        写入 wzryuser / wzrybind，读取账号池，CK 校验
└── README.md
```

配置文件位置：

```
<gsuid_core>/data/WzryScanLogin/config.json
```

---

## 8. 常见问题

**扫码后提示“营地登录成功，但 CK 校验未通过”**
说明营地签发的 token 暂时不能用。可先关闭「保存前校验CK」再试，或重新扫码；
账号本身有风险时也可能出现。注意：即使校验未通过关闭，本插件仍会按配置尝试同步账号池。

**扫码成功但 WzryUID 查询提示“账号池中没有可用的登录态”**
检查控制台「同步到共享账号池」是否开启；回复消息里会明确说明账号池是否同步成功。
也可发送「王者扫码状态」查看已保存的登录态。

**QQ 扫码日志出现「QQ 接口出码失败，改用浏览器」**
纯 HTTP 出码被平台风控或页面字段变动挡住了，已自动回退浏览器，不影响使用。
若两条路径都失败，可改用「王者微信扫码登录」。

**QQ 扫码报 `BROWSER_UNAVAILABLE` / `PLAYWRIGHT_MISSING`**
HTTP 出码和浏览器兜底都失败：本机没有可用的 Chrome/Edge，或 Playwright 被拦截。
安装 Chrome/Edge 后在控制台切换「QQ登录浏览器」，仍不行就改用微信扫码。

**QQ 二维码显示为空白 / 图片不显示**
无论 HTTP 还是浏览器路径，二维码都会转成白底 JPEG 再发送，规避灰度 PNG 经机器人中转变空图的问题。
若仍异常，改用「王者微信扫码登录」。

**提示“你没有绑定过UID”**
本插件默认会自动绑定。若关闭了「自动绑定UID」，登录成功后发送
`王者绑定UID <营地UID>` 即可。

**会不会影响 WzryUID 更新？**
不会。本插件不在 WzryUID 目录内，也没有 import WzryUID 的内部模块路径；
它只读写 WzryUID 使用的数据库表和 `data/WzryUID/AuthPool.json`，
表结构来自 gsuid_core 的 `User` / `Bind` 基类，账号池字段与参考插件对齐。

**安全性**
扫码登录等价于把营地账号的登录态交给 bot。建议使用小号，并只在自己的私聊里扫码。
本插件不会在日志里记录完整 token，指令回复里的 CK 也会打码。
账号池 `data/WzryUID/AuthPool.json` 含凭据，已被 `.gitignore` 排除，请勿手动提交到仓库。
保活状态 `data/WzryScanLogin/CampKeepAlive.json` 只记录维护时间与结果，不含任何凭据。
