# token_proxy

一个轻量的 **OpenAI 兼容转发代理**。对外暴露 `/v1/*` 接口，把请求转发到真实的上游
provider，并在转发时注入真实 token。调用方（例如主系统）只持有代理自己签发的
**代理 key**，看不到真实 token。

- 基于 FastAPI + httpx。
- 支持流式（`"stream": true` / SSE）与非流式，响应体、状态码、响应头按原样透传。
- 每个代理 key 可单独限制：允许的目标、客户端 IP 白名单、模型名白名单。

## 目录结构

```
token_proxy/
├── proxy.py            # 程序主体，入口
├── proxy_config.yaml         # 配置 2：服务设置 + 每个代理 key 的策略
├── targets.yaml        # 配置 1：真实上游列表（名称 / url / key 文件名）
├── requirements.txt
├── .gitignore
├── keys/               # 真实 token（被 .gitignore 忽略，仅 .gitkeep 入库）
│   └── api_key_main.txt
└── proxy_keys/         # 对外代理 key（被 .gitignore 忽略，仅 .gitkeep 入库）
    └── proxy_key_1.txt
```

> 真实 token 和对外代理 key **都不写进 YAML**，各自以纯文本文件形式存在（一个文件一个值），
> 在配置里只写文件名。两个目录下的 `*.txt` 均被 `token_proxy/.gitignore` 忽略，做法与主项目
> `agent/utils/llm_access/*.txt` 一致。

## 安装与启动

```bash
cd token_proxy
pip install -r requirements.txt   # fastapi / uvicorn / httpx / PyYAML
python proxy.py
```

可选参数：

```bash
python proxy.py --host 127.0.0.1 --port 8088 \
                --config proxy_config.yaml --targets targets.yaml --log-level info
```

默认监听 `proxy_config.yaml` 里的 `server.host` / `server.port`。

## 配置 1：`targets.yaml`

定义真实上游列表，以及真实 token 文件所在目录。

```yaml
keys_dir: "keys"            # 真实 token 文件目录（相对本文件）

targets:
  - name: main                                  # 目标名，被 proxy_config.yaml 引用，也可用请求头选择
    url: "https://tokenhub.tencentmaas.com/v1"  # 真实上游 OpenAI 兼容 base url
    key_file: "api_key_main.txt"                # keys_dir 下存放真实 token 的文件名
  - name: backup
    url: "https://api.deepseek.com/v1"
    key_file: "api_key_backup.txt"
```

**url 拼接规则**：代理会剥掉调用方路径里开头的 `/v1`，再把剩余部分接到 `url` 上。
因此 `url` 通常要包含版本段（如 `/v1`）：

```
上游 url = https://api.openai.com/v1
调用方   = /v1/chat/completions
实际请求 = https://api.openai.com/v1/chat/completions
```

真实 token 文件内容就是一行 token：

```
keys/api_key_main.txt  ->  sk-真实token
```

## 配置 2：`proxy_config.yaml`

服务设置 + 每个对外代理 key 的策略。

```yaml
server:
  host: "0.0.0.0"
  port: 8088

proxy_keys_dir: "proxy_keys"   # 对外代理 key 文件目录（相对本文件）

timeout: 600                   # 上游读写超时（秒），流式建议调大
trust_proxy: false             # 是否信任 X-Forwarded-For 作为客户端 IP

keys:
  - key_file: "proxy_key_1.txt"          # proxy_keys_dir 下的代理 key 文件
    targets: ["main", "backup"]          # 该 key 可用的目标，按顺序；省略 = 全部
    ip_whitelist: ["127.0.0.1", "::1"]   # 允许的客户端 IP/CIDR；空 = 不限
    model_whitelist: ["deepseek-v4.1-flash", "glm-5.3-flash"]  # 空 = 不限
```

- `targets` 按列表顺序使用：**第一个为主，其余为备份**，主目标连接失败时自动切下一个；
  只想要单目标就在该 key 的 `targets` 里只写一个。
- `ip_whitelist` 支持单个 IP（`127.0.0.1`）与 CIDR（`192.168.0.0/16`），IPv4/IPv6 均可。
- `trust_proxy` 仅在代理前有可信反向代理时设为 `true`；否则 `X-Forwarded-For` 可被伪造。
- `keys` 列表为空 = 不鉴权（开放代理，不推荐）。
- 兼容内联 `key: "sk-xxx"`，但会记 warning，推荐用 `key_file`。

代理 key 文件内容同样是一行：

```
proxy_keys/proxy_key_1.txt  ->  sk-proxy-xxx
```

## 配置校验

启动时的配置处理与主项目保持一致：

- **结构性配置（无安全默认值）→ 中止启动**：两个 YAML 文件缺失/无法读取/语法错误、顶层不是
  mapping、`server` 不是 mapping、`server.host`/`server.port` 非法（端口须为 1–65535 的整数）、
  `keys` / `targets` 不是 list、`keys_dir` / `proxy_keys_dir` 不是非空字符串，都会打印一条明确的
  `[FATAL]` 并抛出 `ConfigError`。
- **可选项（有默认值）→ 警告并用默认值**：`timeout`（默认 `600`）、`trust_proxy`（默认 `false`）。
  缺失时用默认值；类型/格式错误时打印 `[WARNING]` 并回退到默认值，**不会**中止启动。其中
  `trust_proxy` 采用**严格布尔**判定：写成带引号的 `"false"` 会被判为格式错误并回退为 `false`
  （修复了此前 `bool("false") == True` 的静默错误）。
- **列表条目 → 警告并跳过**：非法 `targets` 条目、无法读取/为空的 key 文件、非法 `ip_whitelist`
  条目均记 warning/error 后跳过。启动后若没有任何可用 target、或没有任何代理 key，会分别打印
  warning（无 key = 开放代理、不鉴权）。

## 调用方式

鉴权用 `Authorization: Bearer <代理key>`，也支持 `api-key` / `x-api-key` 头。

```bash
# 非流式
curl http://127.0.0.1:8088/v1/chat/completions \
  -H "Authorization: Bearer sk-proxy-xxx" \
  -H "Content-Type: application/json" \
  -d '{"model":"deepseek-v4.1-flash","messages":[{"role":"user","content":"hi"}]}'

# 流式
curl -N http://127.0.0.1:8088/v1/chat/completions \
  -H "Authorization: Bearer sk-proxy-xxx" \
  -H "Content-Type: application/json" \
  -d '{"model":"deepseek-v4.1-flash","messages":[{"role":"user","content":"hi"}],"stream":true}'

# 指定目标（须在该 key 的 targets 内）
curl http://127.0.0.1:8088/v1/models \
  -H "Authorization: Bearer sk-proxy-xxx" \
  -H "X-Proxy-Target: backup"
```

除 `/v1/*` 外还提供：

| 路径      | 说明                          |
| --------- | ----------------------------- |
| `/health` | 健康检查，无需鉴权            |
| `/`       | 返回目标名列表与 key 数量     |

## 请求流程与行为

1. **鉴权**：取 `Authorization: Bearer` / `api-key` / `x-api-key`，按 `keys` 匹配代理 key。
   未知 key → `401`。
2. **IP 白名单**：按该 key 的 `ip_whitelist` 校验客户端 IP，不符 → `403 ip_not_allowed`。
3. **模型白名单**：若请求体为 JSON 且含 `model`，按该 key 的 `model_whitelist` 校验，
   不符 → `403 model_not_allowed`。
4. **选目标**：在该 key 的 `targets` 子集内按顺序选择。
   - `X-Proxy-Target` 指定目标时，须在该子集内，越权 → `400 target_not_allowed`。
   - 否则用第一个作为主目标，连接失败自动切到子集里的下一个（备份）。
   - 子集为空 → `403 no_target`。
5. **转发**：注入真实 token（默认 `Authorization: Bearer <真实token>`），去掉逐跳头、
   客户端鉴权头、`Host`/`Content-Length` 后发往上游；响应流式回传。

其他错误：所有上游都连不上 → `502 upstream_unavailable`。
错误响应体为 OpenAI 风格：`{"error": {"message", "type", "code", "param"}}`。

## 安全说明

- `keys/*.txt` 与 `proxy_keys/*.txt` 已被 `token_proxy/.gitignore` 忽略，**不要**提交真实密钥。
- `proxy_config.yaml` / `targets.yaml` 只放非敏感信息（url、白名单、策略、文件名）。
- 生产部署建议：把 `ip_whitelist` 收窄到调用方网段；仅在可信反向代理后开启 `trust_proxy`；
  为不同调用方分配不同代理 key 以隔离权限。
