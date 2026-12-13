# Transit - 文件中转服务

一个安全、便捷的文件中转服务，解决多地域网络连通、内外网安全性等问题。

## 特性

- 🔒 **读写分离** - 支持读写端口分离，增强安全性
- 🐳 **一体化镜像** - Caddy 已集成到镜像中，简化部署
- 🔐 **Token 认证** - 支持读写分离的 token 认证，可配置多个 token
- 🎲 **UUID 文件名** - 使用 UUID 生成唯一文件名，保护隐私
- 🔗 **访问命名空间** - `/public` 与 `/pages` 公开可读；`/protect` 需资源级 token；上传默认 `/protect`
- 🤖 **Agent Skill** - 仓内 `.agents/skills/transit/SKILL.md`；运行中 `GET /skill.md`，根路径嵌入同一文件
- ⏳ **可设有效期** - 上传时可指定保留时长，过期后链接返回 `410 Gone`；默认永不过期
- 📄 **按类型展示** - 文本、图片、音视频与 PDF 在浏览器直接展示或播放，其余触发下载；音视频支持分段请求（Range）
- 🎙️ **语音分享** - `POST /voice` 生成 `/v/{token}` 网页播放链接，自定义播放器（进度拖动/倍速/倒计时）+ L2 短效票据防直链抓取，封堵下载绕过
- 📊 **元信息管理** - 记录文件上传时间、来源 IP、文件大小等元信息
- 🛠️ **管理工具** - 提供命令行管理工具，支持统计、清理等功能
- 🛡️ **安全防护** - 自动移除文件执行权限，防止恶意文件
- 📁 **灵活存储** - 支持自定义数据保存路径
- 🚀 **容器化部署** - 支持 Docker 和 Docker Compose
- ⚡ **高性能** - 基于 FastAPI 和 uvicorn，性能优异

## 技术栈

- **语言**: Python 3.10+
- **框架**: FastAPI
- **服务器**: Uvicorn
- **部署**: Docker

## 快速开始

### 使用 Makefile（最简单）

1. 克隆项目

```bash
git clone <repository-url>
cd transit
```

2. 构建并启动服务

```bash
make build
make up
```

3. 查看日志

```bash
make logs
```

4. 停止服务

```bash
make down
```

**其他常用命令**：

- `make help` - 查看所有可用命令
- `make test` - 启动测试服务（前台运行）
- `make restart` - 重启服务
- `make clean` - 清理未使用的 Docker 资源

### 使用 Docker Compose（推荐）

1. 克隆项目

```bash
git clone <repository-url>
cd transit
```

2. 启动服务

```bash
docker-compose up -d
```

3. 查看日志

```bash
docker-compose logs -f
```

4. 停止服务

```bash
docker-compose down
```

**端口说明**：

- `9200`: 服务端口（同时支持读写，推荐使用）
- `9201`: Caddy 读端口（仅允许 GET/HEAD 方法）
- `9202`: Caddy 写端口（仅允许 POST/PUT/DELETE 方法）

**常用操作**：

```bash
# 查看运行状态
docker-compose ps

# 重启服务
docker-compose restart

# 停止并删除容器
docker-compose down

# 停止并删除容器、网络、镜像
docker-compose down --rmi all

# 进入容器
docker exec -it transit bash

# 查看实时日志
docker-compose logs -f

# 查看最近 100 行日志
docker-compose logs --tail=100
```

### 使用 Docker

1. 构建镜像

```bash
docker build -t transit:latest .
```

2. 运行容器

```bash
docker run -d \
  --name transit \
  -p 9201:9201 \
  -p 9202:9202 \
  -p 9200:9200 \
  -v $(pwd)/data:/app/data \
  transit:latest
```

**端口说明**：

- `9200`: 服务端口（同时支持读写，推荐使用）
- `9201`: 读端口（仅允许 GET/HEAD 方法）
- `9202`: 写端口（仅允许 POST/PUT/DELETE 方法）

### 本地开发

1. 安装依赖

```bash
pip install -e ".[dev]"
```

2. 配置环境变量（可选）

```bash
cp .env.example .env
# 编辑 .env 文件配置参数
```

3. 运行开发服务器

```bash
fastapi dev src/transit/main.py
```

或使用 uvicorn：

```bash
uvicorn transit.main:app --reload --host 0.0.0.0 --port 8000
```

## 使用方法

### 上传文件

使用 curl 上传文件：

```bash
curl --upload-file /path/to/file http://localhost:9200
```

返回示例：

```json
{
  "download_url": "http://192.168.1.100:9200/protect/8Kd2mQx1vTb7nR4pZ0aLcA/file.txt"
}
```

**注意**：

- `download_url` 包含完整的 URL（包含自动检测的本机 IP 或配置的 host）
- 默认走 **`/protect/{token}/...`**：中间一段是该文件专属访问凭据，拿到链接即可取，不必再带全局认证头
- 需要公开文件时传 `path=/public` 或 `protected=false`，得到 `/public/{encoded}/...`
- 旧链接 `/f/{token}/...` 仍可用，语义同 `/protect`

### 设置有效期

上传时可选传 `expires_in`（秒，正整数），**不传则永不过期**。POST 用表单字段，PUT 用 query 参数（PUT 的请求体就是文件本身）：

```bash
# POST：保留 1 小时
curl -X POST http://localhost:9200/ -F file=@report.pdf -F expires_in=3600

# PUT：保留 7 天
curl -T report.pdf "http://localhost:9200/report.pdf?expires_in=604800"
```

设置成功时，上传响应会多一个 `expires_at`（ISO 时间）：

```json
{
  "download_url": "http://localhost:9200/protect/8Kd2mQx1vTb7nR4pZ0aLcA/report.pdf",
  "expires_at": "2026-10-19T20:35:09"
}
```

- 过期后，访问链接与按编码名下载 / 查元信息都返回 **`410 Gone`**（区分「过期」与「不存在」的 404）
- 进程内后台清盘任务会定期扫描过期文件，在超过 `EXPIRY_GRACE_SECONDS`（默认 300 秒）宽限期后自动删除磁盘上的文件内容释放空间，并保留 `.meta.{encoded}.json`（写回 `content_purged_at`）与内存索引作为 **410 墓碑**，使访问/播放/下载/元信息等 5 处读入口持续返回 `410 Gone`；如需手动立即清理，可调用 `DELETE` 接口或运行 `scripts/manage.py clean --expired --yes`
- `expires_in` 不是正整数时返回 `400`
- 升级前上传、元信息里没有 `expires_at` 的老文件视为永不过期

### 撤销 / 删除分享

上传方持有写凭据时（`AUTH_ENABLED=true` 须提供 `WRITE_TOKENS`，传 per-file token、读 token 或匿名均返回 `401`），可通过 `DELETE` 接口立即硬删分享内容与元信息（也可走 Caddy `9202` 写端口）：

```bash
# 撤销语音分享（仅允许删除 share_mode == "voice"）
curl -X DELETE http://localhost:9200/v/<voice-token> \
  -H "Authorization: Bearer <write-token>"

# 撤销普通文件（受保护/公开文件均可按凭据删除；支持 /protect/{token}[/{filename}] 与 /f/{token}[/{filename}]）
curl -X DELETE http://localhost:9200/protect/<file-token> \
  -H "Authorization: Bearer <write-token>"

# 撤销公开文件（按编码名删除；受保护文件或语音分享走此路径返回 404）
curl -X DELETE http://localhost:9200/public/<encoded_filename> \
  -H "Authorization: Bearer <write-token>"
```

返回 `200 OK` + `Cache-Control: no-store`：

```json
{
  "deleted": true,
  "share_mode": "voice",
  "title": "团队周会语音",
  "original_filename": "voice.m4a",
  "file_size": 1048576,
  "upload_time": "2026-12-13T16:10:00",
  "content_removed": true,
  "was_expired": false
}
```

- 响应体**绝不回显明文 `token`**。
- 不存在、跨命名空间调用或重复删除统一返回 `404`；语音分享删除后，已签发的 180 秒短效播放票据与 `/ticket` 续期会立即失效返回 `404`。
- 对已过期或已清盘保留的 410 墓碑执行 `DELETE` 会彻底移除残留内容（若有）与 `.meta` 墓碑，返回 `200 OK`（`was_expired: true`；对已清盘墓碑删除时 `content_removed: false`），之后再次访问变为 `404`。
- 本期不包含 `/pages` 页面删除。

### 访问文件

把返回的 `download_url` 直接交给浏览器、wget 或 curl 即可：

```bash
# wget
wget http://localhost:9200/protect/8Kd2mQx1vTb7nR4pZ0aLcA/file.txt

# curl
curl -O http://localhost:9200/protect/8Kd2mQx1vTb7nR4pZ0aLcA/file.txt
```

**返回处置按内容类型决定**：

| 内容类型 | 行为 |
| -------- | ---- |
| `text/*`（含 HTML）、`image/*`（矢量图除外）、`video/*`、`audio/*`、`application/pdf` | 内联展示（浏览器直接渲染 / 播放） |
| `image/svg+xml`、压缩包及其余二进制 | 触发下载 |

内容类型以**文件名扩展名**为准：上传方在请求里声明的类型不会覆盖它，避免用改扩展名的方式让任意内容变成可执行的 HTML。

音视频支持分段请求（HTTP Range），可在播放器里拖动进度。

### 查询文件元信息

获取文件的详细元信息：

```bash
curl http://localhost:9200/AbCdEf123456.txt/file.txt/meta
```

返回示例：

```json
{
  "message": "File metadata retrieved successfully",
  "meta": {
    "encoded_filename": "AbCdEf123456.txt",
    "original_filename": "file.txt",
    "upload_time": "2026-03-05T13:30:00.123456",
    "remote_address": "192.168.1.50",
    "file_size": 1024,
    "content_type": "text/plain"
  }
}
```

**注意**：该接口按编码文件名定位，而上传返回的链接只带访问凭据、不再暴露编码文件名。要查元信息需另行知道编码文件名（例如从服务日志里取）。响应中**不含访问凭据**，避免持有全局读 token 的人把每个文件的凭据读出来。

### API 端点

- `POST /` - 上传文件（multipart；可选 `expires_in` / `path` / `protected`）
- `PUT /` 和 `PUT /{upload_path}` - 上传文件（裸 body；可选 query `expires_in` / `path` / `protected`）
- `POST /voice` 和 `PUT /voice/{filename}` - 上传语音分享（音频格式校验；可选 `expires_in` / `title`；需写凭据）
- `DELETE /v/{token}` - 撤销删除语音分享（仅限 `share_mode == "voice"`；需写凭据）
- `GET /v/{token}` - 语音分享网页播放页（自定义播放器，种下 `HttpOnly` 会话 Cookie 与短效票据）
- `GET /v/{token}/ticket` - 纯 GET 续期短效播放票据（兼容 `9201` 读端口）
- `GET` / `HEAD /v/{token}/stream` - 语音播放流接口（校验短效票据、Cookie 与来源，支持 Range `206`）
- `GET /protect/{token}/{original_filename}` - 受保护文件（上传默认返回形态）
- `DELETE /protect/{token}` / `DELETE /protect/{token}/{original_filename}` - 按凭据撤销删除文件（仅限 `share_mode == "file"`；需写凭据）
- `GET /public/{encoded_filename}/{original_filename}` - 公开文件
- `DELETE /public/{encoded_filename}` / `DELETE /public/{encoded_filename}/{original_filename}` - 按编码名撤销删除公开文件（需写凭据）
- `GET /f/{token}/{original_filename}` - `/protect` 的兼容别名
- `DELETE /f/{token}` / `DELETE /f/{token}/{original_filename}` - `/protect` 删除的兼容别名（需写凭据）
- `GET /protect/{token}/{category}/{slug}/` - 受保护页面入口
- `GET /{encoded_filename}/{original_filename}` - 按编码文件名下载文件（旧链接，仍可用）
- `GET /{encoded_filename}/{original_filename}/meta` - 获取文件元信息
- `POST /pages/publish` - 发布页面，单文件传 HTML 字符串、带资源传 zip 包（需写凭据）
- `POST /pages/assets` - 发布共享资源（需写凭据）
- `GET /pages/` - 页面站索引页（公开，无需凭据）
- `GET /pages/{category}/` - 页面站分类页（公开）
- `GET /pages/{category}/{slug}/` - 页面入口（公开）
- `GET /pages/{category}/{slug}/{资源路径}` - 页面内的静态资源（公开）
- `GET /pages/assets/{资源路径}` - 共享资源（公开）
- `GET /` - 根路径产品说明页（中英文，`?lang=en` 切英文）
- `GET /health` - 健康检查
- `GET /skill.md`（别名 `/skill`）- Agent Skill 原文（与根路径嵌入、仓内 `.agents/skills/transit/SKILL.md` 同一文件）

### 语音分享（网页可播、不可下载）

上传音频文件生成仅限网页在线试听的分享页 `/v/{token}`，复用现有的 per-file token 与 `expires_in` / `410` 时效体系，并采用 L2 增强防直链抓取防护。

```bash
# POST 上传音频（可选 title 标题、expires_in 有效期秒）
curl -X POST http://localhost:9200/voice \
  -H "Authorization: Bearer <write-token>" \
  -F file=@voice.m4a \
  -F title="团队周会语音" \
  -F expires_in=3600

# PUT 裸流上传音频
curl -X PUT "http://localhost:9200/voice/voice.mp3?expires_in=3600" \
  -H "Authorization: Bearer <write-token>" \
  --data-binary @voice.mp3
```

返回示例：

```json
{
  "play_url": "http://localhost:9200/v/8Kd2mQx1vTb7nR4pZ0aLcA",
  "content_type": "audio/mp4",
  "expires_at": "2026-10-19T20:35:09"
}
```

- **音频格式与跨端兼容**：推荐 `.mp3`、`.m4a`、`.aac`、`.wav`（桌面与 iOS Safari 全版本原生支持）；`.ogg`、`.oga`、`.opus`、`.webm`、`.flac` 允许上传，响应会附带 `compatibility_warning` 提示较低版本 iOS 的兼容差异；`.amr`/`.silk` 及非音频文件返回 `400`。
- **防直链与绕过封堵**：播放页采用自定义播放器并禁用右键与原生下载控件；音频流通过短效 HMAC 票据（默认 180 秒，且截断不超过分享有效期）+ `HttpOnly; SameSite=Lax` Cookie + `Sec-Fetch-Dest: document`/跨站请求拦截 + `Cache-Control: no-store` 保护，且 `/protect`、`/f`、`/public` 访问语音凭据一律返回 `404`，旧编码名直链返回 `403`。
- **物理边界说明**：任何在浏览器中成功播放的音频都无法从根本上阻止系统内录或抓包，L2 方案用于消除下载入口、阻断直链抓取与浏览器持久化缓存。

### 页面托管

服务可以托管按分类组织的 HTML 页面：默认发布到 `/pages` 公开可浏览；也可 `protected=true` 或 `path=/protect` 发布到受保护命名空间。一个页面就是一个目录，可以带任意静态资源；多个页面共用集中存放的共享资源。

**发布单文件页面**（只有 HTML，没有别的资源）：

```bash
curl -X POST http://localhost:9200/pages/publish \
  -H "Authorization: Bearer <write-token>" \
  -F category=guide \
  -F slug=getting-started \
  -F title=上手指南 \
  -F desc=卡片上的一句话摘要 \
  -F category_name=指南 \
  --form-string html='<!DOCTYPE html><html lang="zh-CN"><body><h1>正文</h1></body></html>'
```

> HTML 字段用 `--form-string` 而不是 `-F`：`-F` 里以 `<` 开头的值会被 curl 当成「从文件读取」，会直接报错或读到别的内容。也可以写成 `-F 'html=<page.html'` 明确从文件读。

**发布带资源的页面（多文件一次上传）**：把页面目录打成 zip，入口固定 `index.html`。  
这是 **HTML + 静态资源作为一次上传** 的正路径——公开走 `/pages`，受保护加 `protected=true`（或 `path=/protect`），**一个 token 罩住整包**，不另做文件侧 bundle API。

```bash
# 目录结构：page/index.html、page/style.css、page/assets/logo.png
cd page && zip -r ../page.zip . && cd ..

# 公开多文件页
curl -X POST http://localhost:9200/pages/publish \
  -H "Authorization: Bearer <write-token>" \
  -F category=guide \
  -F slug=with-assets \
  -F title=带资源的页面 \
  -F desc=一句话摘要 \
  -F category_name=指南 \
  -F bundle=@page.zip

# 受保护多文件页（同一 zip，多一个 protected）
curl -X POST http://localhost:9200/pages/publish \
  -H "Authorization: Bearer <write-token>" \
  -F category=guide \
  -F slug=private-site \
  -F title=私享页 \
  -F desc=一句话摘要 \
  -F category_name=指南 \
  -F protected=true \
  -F bundle=@page.zip
```

相对路径引用资源即可：

- 公开：`./style.css` → `/pages/guide/with-assets/style.css`
- 受保护：`./style.css` → `/protect/{token}/guide/private-site/style.css`（与入口共用同一 token）

受保护响应示例：

```json
{
  "url": "http://localhost:9200/protect/<token>/guide/private-site/",
  "category_url": "http://localhost:9200/pages/guide/",
  "token": "<token>"
}
```

公开响应则是 `/pages/guide/with-assets/`，无 `token` 字段。受保护页**不出现在** `/pages/` 索引，也不能从 `/pages/{cat}/{slug}/` 绕过。

**发布共享资源**（所有页面都能用绝对路径 `/pages/assets/<路径>` 引用）：

```bash
curl -X POST http://localhost:9200/pages/assets \
  -H "Authorization: Bearer <write-token>" \
  -F path=theme/main.css \
  -F file=@main.css
```

`category_name` 只在分类尚不存在时需要；分类已存在时忽略。

**浏览**：打开返回的 `url` 即页面；公开站还有 `/pages/` 索引与 `/pages/<category>/` 分类页。

**约定与行为**：

- `category` 与 `slug` 必须是 kebab-case（小写字母、数字与连字符）；`assets` 是共享资源的保留分类名
- 公开路径一律带尾斜杠；不带尾斜杠的 `/pages/<category>` 会重定向到带尾斜杠版本
- 发布时会校验分类结构与磁盘内容一致（登记了却没有文件、有文件却没登记，都会拒绝发布）；公开页还会用索引/分类渲染做自检
- 替换已有页面是原子的；若发布中途失败，原内容会被恢复，不会把已发布的页面弄丢
- 页面存在数据目录的 `pages/` 子目录下，与普通上传的文件分开
- **资源访问有边界**：每个资源请求解析出的真实路径必须落在该页面自己的目录（共享资源则限于共享资源目录）内。`..` 上跳、绝对路径、符号链接逃逸一律拒绝
- 写凭据持有者可直接发布；默认进公开 `/pages`，需要链接自足保密时用 `protected=true`

## 配置

### 环境变量

| 变量名                   | 说明                      | 默认值               |
| ------------------------ | ------------------------- | -------------------- |
| `APP_NAME`               | 应用名称                  | File Transit Service |
| `APP_VERSION`            | 应用版本                  | 0.1.0                |
| `DATA_DIR`               | 数据存储路径              | /app/transit/data    |
| `PORT`                   | 服务端口（内部）          | 8000                 |
| `DOWNLOAD_HOST`          | 下载 URL 的主机地址       | 自动检测本机 IP      |
| `MAX_FILE_SIZE`          | 最大文件大小（字节）      | 5368709120 (5GB)     |
| `REMOVE_EXEC_PERMISSION` | 移除执行权限              | true                 |
| `AUTH_ENABLED`           | 是否启用认证              | false                |
| `READ_TOKENS`            | 读 token 列表（逗号分隔） | -                    |
| `WRITE_TOKENS`           | 写 token 列表（逗号分隔） | -                    |
| `VOICE_SIGNING_SECRET`   | 语音播放票据 HMAC 密钥    | 空（进程内存随机）   |
| `VOICE_TICKET_TTL_SECONDS` | 语音短效票据有效期（秒） | 180                  |
| `VOICE_REQUIRE_COOKIE`   | 语音流是否强绑播放 Cookie | true                 |
| `EXPIRY_SWEEP_ENABLED`   | 是否启用到期自动清盘      | true                 |
| `EXPIRY_SWEEP_INTERVAL_SECONDS` | 到期清盘扫描间隔（秒，>=5） | 300               |
| `EXPIRY_GRACE_SECONDS`   | 到期后内容清盘宽限期（秒，>=0） | 300             |

**端口说明**：

- 镜像内部 transit 服务监听 `127.0.0.1:9000`
- Caddy 作为反向代理，暴露三个端口：
  - `9202`: 写端口（仅允许 POST/PUT/DELETE）
  - `9201`: 读端口（仅允许 GET/HEAD）
  - `9200`: 服务端口（同时支持所有方法）

**DOWNLOAD_HOST 配置说明**：

- 默认留空时，协议按 `request.url.scheme` / `X-Forwarded-Proto` 自动判断（HTTPS 返回 `https://`），主机优先取 `X-Forwarded-Host` 首段，其次回退请求 URL（仅非标准端口拼接 `:port`）
- 配置为裸主机名或 IP（如 `transit.example.com` 或 `192.168.1.100`）时，自动按是否经 HTTPS 访问（含 `X-Forwarded-Proto: https`）拼接 `https://` 或 `http://`
- 配置以 `http://` 或 `https://` 开头时，直接保留所指定的协议前缀（忽略大小写并去除末尾 `/`）

### 认证配置

默认不开启认证（`AUTH_ENABLED=false`），任何人都能上传。开启后，**上传、发布页面、按旧路径下载与查询元信息**都需要携带预设 token。

```bash
# 启用认证
export AUTH_ENABLED=true
export READ_TOKENS=read123,read456
export WRITE_TOKENS=write123,write456
```

token 可从四个位置传入，按以下顺序命中第一个非空值，四种传法完全等价：

| 顺序 | 位置 | 示例 |
| --- | --- | --- |
| 1 | `Authorization` 头 | `-H "Authorization: Bearer write123"` |
| 2 | `X-Auth-Token` 头 | `-H "X-Auth-Token: write123"` |
| 3 | 表单字段 `token` | `-F token=write123`（multipart / urlencoded） |
| 4 | 查询参数 `token` | `?token=write123` |

```bash
# 上传文件（写 token，任选一种传法）
curl -H "Authorization: Bearer write123" --upload-file file.txt http://localhost:9200/
curl -H "X-Auth-Token: write123" --upload-file file.txt http://localhost:9200/
curl --upload-file file.txt "http://localhost:9200/?token=write123"
curl -F token=write123 -F file=@file.txt http://localhost:9200/

# 下载文件（读 token，旧路径）
curl -H "Authorization: Bearer read123" http://localhost:9200/AbCdEf123456.txt/filename
```

**认证说明**：

- `READ_TOKENS`：按编码文件名下载（旧路径）与查询 `/meta` 时使用（**meta 受保护状态不变**）
- `WRITE_TOKENS`：上传文件、发布页面 / 共享资源及调用 `DELETE` 撤销分享时使用
- 多个 token 用逗号分隔；命中第一个非空来源即用它校验，不叠加
- 缺凭据返回 `401 Missing authentication token`，凭据不在白名单返回 `401 Invalid <read|write> token`
- 裸 body 的 `PUT /{upload_path}` 上传请求体就是文件本身，鉴权不会去读它，因此只能走请求头或 query，不能用表单 `token`
- `/protect/{token}/...`（及旧 `/f/...`）**不需要**全局读 token：路径里的凭据就是访问方式
- `/public/...` 与 `/pages/...` 公开可读；受保护页面不得从 `/pages/{cat}/{slug}/` 绕过
- ⚠️ query 传写 token 会进入访问日志、浏览器历史与 `Referer`，仅在确实不便设头 / 表单时使用

### 多文件（HTML + 静态资源）怎么传

| 场景 | 做法 |
| --- | --- |
| 单文件（任意类型） | `POST /` / `PUT /`，默认 `/protect/{token}/文件名` |
| HTML + 若干静态资源，一次上传 | `POST /pages/publish` + `bundle=@site.zip`；要保密则再加 `protected=true` |
| 不要做 | 对每个资源各传一次 `POST /` 再手拼链接（token 对不齐，相对路径也断） |

### 访问路径与 `protected` 参数

上传文件（POST 表单 / PUT query）与发布页面（表单）均可选传：

| 参数 | 含义 |
| --- | --- |
| `path` | 访问命名空间：文件用 `/public` 或 `/protect`；页面用 `/pages` 或 `/protect` |
| `protected` | 是否受保护（`true` / `false`） |

规则（二者皆可选）：

| path | protected | 结果 |
| --- | --- | --- |
| 省略 | 省略 | 文件 → `/protect`；页面 → `/pages` |
| 有 | 省略 | 由前缀推算是否保护 |
| 省略 | 有 | `true`→`/protect`；`false`→文件 `/public` / 页面 `/pages` |
| 有 | 有 | 必须一致，否则 `400` |

```bash
# 默认受保护
curl -F file=@a.txt http://localhost:9200/

# 公开文件
curl -F file=@a.txt -F path=/public http://localhost:9200/
curl -F file=@a.txt -F protected=false http://localhost:9200/

# 受保护页面
curl -F category=guide -F slug=private -F title=密 -F desc=摘要 \
  -F html='<h1>hi</h1>' -F category_name=指南 -F protected=true \
  http://localhost:9200/pages/publish
```

### 读写分离架构

服务默认启用读写分离，通过 Caddy 反向代理实现：

**端口说明**：

- **9202 端口（写端口）**：仅允许 POST/PUT/DELETE 方法
  - 用于上传文件、发布页面与撤销分享
  - 自动拒绝 GET/HEAD 请求（除了 /health 和 / 路径）
- **9201 端口（读端口）**：仅允许 GET/HEAD 方法
  - 用于下载文件和查询元信息
  - 自动拒绝 POST/PUT 请求
- **9200 端口（服务端口）**：同时支持所有方法
  - 适用于需要完整功能的场景
  - 不限制请求方法
  - 推荐使用此端口

**使用示例**：

```bash
# 使用写端口上传文件
curl --upload-file file.txt http://localhost:9202/user

# 使用读端口下载文件
curl http://localhost:9201/user/filename

# 使用服务端口（完整功能，推荐）
curl --upload-file file.txt http://localhost:9200/user
curl http://localhost:9200/user/filename
```

## 项目结构

```
transit/
├── src/
│   └── transit/
│       ├── __init__.py
│       ├── auth.py             # 认证模块
│       ├── config.py          # 配置管理
│       ├── main.py            # FastAPI 应用入口
│       ├── models/            # 数据模型
│       │   ├── __init__.py
│       │   └── meta.py        # 文件元信息模型
│       ├── routers/
│       │   ├── __init__.py
│       │   └── files.py       # 文件路由
│       └── services/
│           ├── __init__.py
│           └── file_service.py # 文件处理服务
├── config/                     # 配置文件目录
│   ├── Caddyfile              # Caddy 配置文件
│   └── supervisord.conf       # Supervisor 配置文件
├── scripts/                    # 脚本目录
│   ├── manage.py              # 管理工具
│   └── run_dev.py             # 开发运行脚本
├── tests/                      # 测试文件
├── docs/                       # 文档目录
├── data/                       # 数据存储目录
├── Dockerfile
├── docker-compose.yml
├── Makefile                    # Make 命令集合
├── pyproject.toml
└── README.md
```

## 管理工具

项目提供命令行管理工具 `scripts/manage.py`，用于统计和清理文件。

### 统计文件信息

```bash
# 统计所有文件信息（含已清盘墓碑数，总大小按磁盘现存内容文件统计）
python scripts/manage.py stats

# 统计指定用户的文件信息
python scripts/manage.py stats -u username

# 统计所有用户的详细信息
python scripts/manage.py stats --detail
```

### 列出文件

```bash
# 列出所有文件（含 token、title、protected 及待清盘/已清盘墓碑状态）
python scripts/manage.py list

# 以 JSON 数组输出
python scripts/manage.py list --json

# 列出指定用户的文件
python scripts/manage.py list -u username
```

### 删除单个文件或语音分享

```bash
# 按访问凭据删除（交互确认）
python scripts/manage.py delete --token <token>

# 跳过交互确认并输出 JSON 回执（不含明文 token）
python scripts/manage.py delete --token <token> --yes --json

# 按编码文件名删除
python scripts/manage.py delete --encoded <encoded_filename> --yes
```

### 清理文件

```bash
# 清理所有文件（需要确认）
python scripts/manage.py clean

# 清理指定用户的文件
python scripts/manage.py clean -u username

# 清理 7 天前的所有文件
python manage.py clean --days 7

# 清理指定用户 30 天前的文件
python manage.py clean -u username --days 30

# 强制清理（不需要确认；支持 --force 与 --yes）
python scripts/manage.py clean --force

# 仅清理已过期的文件与已清盘墓碑（分别统计删除内容文件数与清理元信息/墓碑数）
python scripts/manage.py clean --expired --yes
```

### 在 Docker 容器中使用

```bash
# 进入容器
docker exec -it transit-write bash

# 运行管理工具
python manage.py stats
python manage.py clean --days 30 --force
```

## 安全特性

1. **UUID 文件名** - 上传的文件使用 UUID 重命名，防止文件名泄露
2. **Token 认证** - 支持读写分离的 token 认证，保护接口安全
3. **移除执行权限** - 自动移除上传文件的执行权限，防止恶意脚本执行
4. **文件大小限制** - 限制上传文件大小，防止 DoS 攻击
5. **读写分离** - 通过 Caddy 实现读写端口分离，增强访问控制
6. **一体化部署** - Caddy 集成到镜像中，减少攻击面，简化安全配置

## 开发

### 运行测试

```bash
pytest
```

### 代码格式化

```bash
black src/ tests/
```

### 代码检查

```bash
ruff check src/ tests/
```

## License

MIT License
