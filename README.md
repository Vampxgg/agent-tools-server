# Agent 数据工具控制台

单容器服务，提供六个 Dify 知识库只读工具、联网检索和公网视频检索。运行仅需要 Docker Engine、Compose v2，以及甲方选用的上游 API。安装包适用于 Linux/amd64，Windows 可使用 Docker Desktop 的 Linux 容器模式。

## 离线安装

将发布的源码 ZIP、镜像 TAR 和 `SHA256SUMS` 放到同一目录。在 Linux 上执行以下命令。源码 ZIP 的根目录含 Compose 文件。Windows 可用 `Get-FileHash -Algorithm SHA256` 核对两个文件，使用 `Expand-Archive` 解压。

```sh
sha256sum -c SHA256SUMS
docker load -i agent-tool-console-1.0.0-linux-amd64.tar
unzip agent-tool-console-1.0.0-source.zip -d agent-tool-console
cd agent-tool-console
cp .env.example .env
```

编辑 `.env`，然后在该目录运行：

```sh
docker compose up -d
docker compose ps
curl -fsS http://localhost:18080/healthz
```

浏览器打开 `http://服务器地址:18080/agent-tools`。健康接口返回 `{"status":"ok"}` 表示进程已启动。部署 Compose 只启动 `console`，镜像从本机加载。宿主端口可用 `PORT` 修改。经 HTTPS 网关访问时，可用 `BIND_ADDRESS=127.0.0.1` 只向本机代理开放。若代理使用子路径，控制台与 `/api/agent-tools/` 建议映射在专用域名根路径。

## 甲方配置

| 环境变量 | 用途 |
|---|---|
| `SERVICE_API_KEY` | 服务访问密钥。部署方生成随机值，控制台试调、Dify 和直接 HTTP 调用使用同一个 Bearer 凭据。未设置时工具调用返回 503。 |
| `PUBLIC_BASE_URL` | Dify 执行端能访问的本服务地址。控制台据此生成导出物，可在页面临时覆盖。跨容器访问使用服务域名、宿主地址或网关域名。 |
| `KB_DIFY_BASE_URL`、`KB_DIFY_API_KEY` | **知识库** Service API 根地址（通常以 `/v1` 结束）及可读取目标知识库的 Dataset API Key。可见范围由这把密钥决定。一个实例对应同一套知识库访问权限。 |
| `KB_CURSOR_SECRET` | 游标签名随机密钥。跨重启保留此值，轮换后应从第一页重新读取。 |
| `KB_RERANK_URL`、`KB_RERANK_API_KEY`、`KB_RERANK_MODEL` | 可选，限定文档检索使用的重排端点。缺配时使用文档 BM25，响应元信息标记降级。 |
| `SEARCHAPI_IO_API_KEY` | SearchAPI 凭据，用于公网视频，也可单独支撑网页检索。 |
| `TAVILY_API_KEY`、`DEFAULT_PROVIDER` | 可选 Tavily 凭据。网页首选 `tavily` 或 `searchapi`，首选缺配、失败或无结果时尝试另一个已配置供应商。 |

服务密钥和游标密钥可分别用 `openssl rand -hex 32` 生成。妥善保管甲方的 `.env`，开放给远端调用方时使用 HTTPS。修改配置后运行 `docker compose up -d --force-recreate`。如需核对启动报错，运行 `docker compose logs --tail=100 console`。开放网络时允许工具服务访问配置的 Dify 地址、选用的供应商和需要抓取的公开页面；允许 Dify 执行端及其 HTTP 代理访问 `PUBLIC_BASE_URL`。

## 从控制台接入 Dify

- **批量 OpenAPI。** 在控制台复制 OpenAPI，在 Dify 的自定义工具页面导入，核对八个操作。凭据类型选 API Key，请求头 `Authorization`，前缀 Bearer，值填服务访问密钥。每个操作的描述包含选库、续读或联网许可约定。
- **Workflow DSL。** 单独下载、复制 YAML 或批量下载 ZIP。将对应 YAML 逐个导入 Dify，核对环境变量 `BACKEND_BASE_URL`，在秘密变量 `SERVICE_API_KEY` 填入服务访问密钥，运行一次后发布为工具。每个工作流的输出变量均为对象 `result`。ZIP 内含 8 份 DSL 0.6.0 文件。
- **页面试调。** 输入访问密钥，展开工具、填写参数并执行。试调请求发往当前页面所在的独立服务。密钥只保留在本页内存。修改导出地址只影响随后生成的 YAML 和 OpenAPI。

## HTTP 接口

公共前缀为 `/api/agent-tools`。下列八个接口均使用 GET 和 `Authorization: Bearer <SERVICE_API_KEY>`。控制台和导出端点可直接打开，导出物中服务密钥留空。

| 工具 | 相对路径 | 主要参数 |
|---|---|---|
| kb_list | `/kb/list` | keyword、cursor |
| kb_documents | `/kb/documents` | dataset_id、keyword、cursor |
| kb_search | `/kb/search` | dataset_id、query、document_id、top_k、resource_type |
| kb_read_document | `/kb/read-document` | dataset_id、document_id、cursor |
| kb_read_chunk | `/kb/read-chunk` | dataset_id、document_id、chunk_id、cursor |
| kb_download_document | `/kb/download-document` | dataset_id、document_id |
| web_search | `/web/search` | query、top_k、time_range、include_domains |
| video_search | `/video/search` | query、top_k、platform、enabled |

导出端点为 `/export/list`、`/export/openapi`、`/export/dify/{tool_name}`、`/export/dify-all.zip`。导出地址覆盖参数为 `backend_base_url`。

知识库结果读取 `ok`、`data`、`meta`、`error`，结合 `meta.next_cursor` 和覆盖状态判断是否读完。公网工具结果读取 `status`、`error_code`、`data.results`。网页的 `content_status=snippet_only` 表示该条只有摘要。公网视频 `enabled=0` 时直接返回 `DISABLED`，结果的 `playback_verified=false` 表示只取得搜索元数据。知识库内的视频使用 `kb_search(resource_type=video)`。

## 现场验收

1. 在只有本交付包的测试主机上启动，确认 Compose 仅有一个健康服务，控制台按 6、1、1 显示工具。空运行环境下可先验收页面、授权、导出和视频关闭联网。
2. 使用甲方知识库依次列库、列文档、搜索证据、按真实切片 ID 读取、用长文档游标续页。用原始上传文件测试下载，再从最终用户网络打开临时链接。需要 Dify 支持 `GET /datasets/{dataset_id}/documents/{document_id}/download`；`DOWNLOAD_UNAVAILABLE` 时检查 Dify 版本、原始文件和对外文件地址。
3. 输入相同的教学主题，分别调网页和公网视频接口。核对网页来源、摘要和正文状态，核对视频平台、去重后的详情链接和播放验证标记。试调关闭联网、无结果、凭据错误与限流分支。
4. 从 Dify 的执行环境分别验证 OpenAPI 工具和已发布的工作流。检查八个名称，以及 Agent 能直接使用工作流的对象型 `result`。如浏览器可试调而 Dify 连不上，检查导出地址、网络路由及 Dify 的出站代理策略。
5. 重新创建容器后，用仍有效的阅读游标续读。检查旧采集页面及岗位、统计接口均返回 404。升级时保留甲方 `.env`，加载新镜像，并使用配套版本的 Compose 文件。

## 源码构建与测试

构建上下文为当前独立源码根目录。Docker 构建按 `requirements.txt` 校验依赖哈希。开发测试使用 Python 3.12 和 `uv.lock`。

```sh
docker build --platform linux/amd64 -t agent-tool-console:1.0.0 .
docker save -o agent-tool-console-1.0.0-linux-amd64.tar agent-tool-console:1.0.0
uv sync --frozen
uv run --frozen python -m pytest -q
```

自动化测试使用模拟上游，覆盖知识库、搜索、访问控制与导出契约。甲方的知识库权限、临时文件地址、搜索额度与 Dify 发布链路按现场验收步骤核实。

