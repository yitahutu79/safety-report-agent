# 综合平台与独立企业资料库部署与API

更新于 2026-12-13。本文包括本机综合入口、独立资料库服务及目标环境的单域配置。

## 本机综合平台

在解压后的项目根目录准备两套 Python 环境。此处以 Python 3.13 为部署基准。企业库使用独立依赖，报告工作区由平台按账号从报告环境启动。

```bash
python3.13 -m venv .venv
python3.13 -m venv .venv-enterprise
.venv/bin/python -m pip install -r requirements.txt
.venv-enterprise/bin/python -m pip install -r requirements-enterprise.txt -c deploy/enterprise/constraints-20261211.txt
.venv-enterprise/bin/python tools/enterprise_check.py
./启动工作台.command
```

Windows 可将前两条改为 `py -3.13 -m venv .venv` 和 `py -3.13 -m venv .venv-enterprise`，安装命令对应替换为 `.\.venv\Scripts\python.exe` 与 `.\.venv-enterprise\Scripts\python.exe`，随后运行 `启动工作台-Windows.cmd`。Linux 开发机可直接运行 `.venv/bin/python tools/run_workbench.py`。浏览器访问 `http://127.0.0.1:8765/`。生产服务器按文末「综合平台按单域部署」配置独立实例。

## 本机独立资料库

不要使用旧Demo的`.venv`启动企业服务。新环境从`requirements-enterprise.txt`安装，避免带入云端编排/追踪SDK。原报告工作台继续使用原环境。

```bash
python3 -m venv .venv-enterprise
.venv-enterprise/bin/python -m pip install --upgrade pip
.venv-enterprise/bin/python -m pip install -r requirements-enterprise.txt -c deploy/enterprise/constraints-20261211.txt
.venv-enterprise/bin/python tools/enterprise_check.py
./启动独立企业资料库.command
```

选internal（8871）或commercial（8872）。当前开发资料在仓库忽略目录`.enterprise/<realm>/data`；启动器优先继续此实例。新机器默认在用户Application Support中创建新库，可用ENTERPRISE_HOME指定根目录，不自动搬迁旧项目。管理员凭据在对应keys/storage.admin.json，首次使用后建立登录名密码；设置密码会使初始化凭据失效。不要把凭据发到聊天、写进网址或推到GitHub。

Windows先在解压后的项目目录打开PowerShell，用`py -3.13 -m venv .venv-enterprise`及`.venv-enterprise\Scripts\python -m pip install -r requirements-enterprise.txt`，然后运行`启动独立企业资料库.ps1`。Windows额外安装tzdata支持北京时间；准备模型时将下文`.venv-enterprise/bin/python`替换为`.venv-enterprise\Scripts\python.exe`。PowerShell执行策略由公司管理员管理，不建议为此关闭系统安全策略。浏览器客户端本身不需要安装Python。

原件转换需要本机安装LibreOffice、FFmpeg、dwg2dxf，或使用附带Docker构建环境。SAFETY_OFFICE_PATH、ENTERPRISE_FFMPEG、ENTERPRISE_FFPROBE、ENTERPRISE_DWG2DXF可以指定程序路径。本机已安装并实测，其他机器不能假设跟开发电脑一样。

## 离线模型准备

在允许联网的准备机器只下载公开模型：

```bash
.venv-enterprise/bin/python tools/prepare_enterprise_models.py --output .enterprise/models
```

准备RapidOCR、BGE中文嵌入、Whisper-small；大语言模型由公司本地Ollama/vLLM另行部署。公开模型带到隔离服务器的只读models目录，通过ENTERPRISE_MODELS_DIR指定。程序运行期禁止语义模型回退联网下载；缺少嵌入模型时提示关键词检索，缺少OCR/ASR则该适配器明确报错。模型权重/许可证和校验应随离线部署清单保存。

管理员在账号设置配置`http://127.0.0.1:11434/v1`与已安装模型ID，例如qwen3.5:4b。只接受固定内网IP。配置按realm加密保存，不用API Key；禁止继承旧Demo的DeepSeek/OpenRouter配置。也可用ENTERPRISE_MODEL_URL和ENTERPRISE_MODEL_ID初始化。

## Linux与HTTPS

`deploy/enterprise/compose.yml`给出两个非root服务、独立卷与网络、各自HTTPS入口及只读模型挂载。先创建两套不同的32字节密钥、按UID10001配置目录权限，分别初始化账号，再启动服务。Compose中10.90.1.10和10.90.2.10是**需要实际部署的两套模型服务地址**，不是已存在容器，不能原样宣称已部署。

内部HTTPS入口只映射127.0.0.1:8443，可经VPN/内网代理接入；商用入口才映射公网80/443。Caddyfile的正式域名、证书、备案、流量策略和支付回调由部署人员确认。当前未改DNS、未开放企业库公网。内部本机HTTP仅用于回环开发。也可直接启用Python服务TLS：先用`tools/create_enterprise_tls.py --output .enterprise/tls-test`生成本机测试CA与localhost证书，在启动参数同时给出`--tls-cert .enterprise/tls-test/localhost.pem --tls-key .enterprise/tls-test/localhost.key`。客户端必须明确加载ca.pem验证；程序不会将测试CA加入系统信任库，不应关闭证书检查。正式环境使用公司可信证书或各自Caddy入口。

ENTERPRISE_TRUSTED_PROXY只填写自己控制的代理固定IP。仅信任该IP转来的单值X-Forwarded-For，其他请求记录直连IP。UA是客户端自报的浏览器信息。不同公司主机不可共享目录、账号、密钥、索引或携带检索能力的模型代理。

## 支付与期限

仅commercial实例可启用支付宝。配置ALIPAY_APP_ID、SELLER_ID、PRIVATE_KEY_FILE、PUBLIC_KEY_FILE、NOTIFY_URL，ALIPAY_SANDBOX默认1；密钥只通过本机受控文件/容器只读secret注入，不在管理网页或日志显示。商户应用和平台在线沙箱尚未提供，目前只验证了本地RSA2通知和官方SDK生成沙箱收银台URL。

综合平台和独立商用资料库默认允许客户自助注册。只接受管理员开户的部署应把服务环境变量 `ANSHE_CUSTOMER_REGISTRATION` 设为 0，重启后验证登录页不显示注册入口。内部服务始终不接受自助注册。

客户建订单时服务器复制套餐价格、权益和期限；通知须验证签名、app_id、seller_id、交易成功和金额。相同流水回调幂等。续费延长订阅但不会清除管理员禁用标志。客户主账号正常订阅到期后回到免费版，可继续编写、预览、检索和续费。管理员单独限制期限或禁用的账号继续受限。月付默认30天，年付365天。

## API 对接

综合平台浏览器接口及独立资料库接口见[接口 API 文档](接口API文档.md)。环境变量见[环境配置手册](环境配置手册.md)。

## 备份与恢复

停服或进入维护窗口后进行一致性备份；密钥单独离线保管：

```bash
.venv-enterprise/bin/python -m safety_report.enterprise_maintenance backup --realm internal --data .enterprise/internal/data --key-file .enterprise/internal/keys/storage.key --archive /安全备份目录/internal-backup.aesgcm
.venv-enterprise/bin/python -m safety_report.enterprise_maintenance restore --realm internal --data /新的空恢复目录 --key-file /离线密钥/storage.key --archive /安全备份目录/internal-backup.aesgcm
```

不能覆盖已有目录，不能跨realm恢复。原文件与SQLite加密打包，向量按授权重建。日志不自动清理；生产配置容量告警、异机备份、恢复演练及至少90天留存。Docker配置是部署起点，尚未在最终公司服务器构建/压测。

未登录与已登录API请求均受IP限流，默认240次/分钟，可通过ENTERPRISE_IP_REQUESTS_PER_MINUTE配置1—10000；成功登录不计入失败次数。账号请求另受60次/分钟限制。

## 综合平台按单域部署

正式部署分别在公司内网和对外服务器准备专用系统账号、运行目录、密钥、模型及 HTTPS 反代。应用监听回环地址。示例命令分别在各自服务器执行。

```bash
COOKIE_SECURE=1 .venv-enterprise/bin/python tools/run_platform.py \
  --realm internal --port 8871 --enterprise-home /srv/anshe-internal/kb \
  --report-data /srv/anshe-internal/reports
COOKIE_SECURE=1 .venv-enterprise/bin/python tools/run_platform.py \
  --realm commercial --port 8872 --enterprise-home /srv/anshe-commercial/kb
```

内外服务器只部署各自域的数据和密钥。本机 `--realm local` 联合调试入口限于直接回环访问。商用机器使用自己单独的存储、报告目录和模型。两侧从政府来源各自采集。独立资料库服务部署商用 API 时，使用该实例自己的数据库与商业 API 密钥。使用同一目录时，只让一个资料库进程负责写入和任务调度，避免综合入口拉起的库进程与独立入口同时操作。

综合平台的单域入口可以配置 `ANSHE_PLATFORM_TRUSTED_PROXY` 为受控反向代理的固定 IP。代理应覆盖用户提交的 `X-Forwarded-For` 并写入单个经过网关核验的客户端 IP。配置缺省、IP 未受信或标头出现多值时，平台使用直连 IP 计入登录频率和审计。联合调试入口会拒绝常见代理请求标头。
