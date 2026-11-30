# 网页部署与桌面分发

网页部署目录 `/opt/safety-report-agent`，独立数据 `/var/lib/safety-report-agent`，服务账户 `safety-report`，本机监听 `127.0.0.1:18765`。不复制开发电脑的data、密钥或客户资料；网页实例第一次打开应为空。

1. 在Ubuntu安装Python 3.13及requirements.txt依赖，安装LibreOffice Writer与中文字体以支持总稿分页、PDF及图表中文。
2. 创建独立服务用户及数据目录，将 `safety-report-agent.service` 安装到 `/etc/systemd/system/`。
3. 管理员在权限600的 `/etc/safety-report-agent.env` 中设置 `APP_PASSWORD`。不要把真实密码提交Git。配置包含COOKIE_SECURE=1，仅用于HTTPS入口。
4. 先在服务器本机完成启动和HTTP检查；密码登录、文件上传及真实模型连接需分别验证。不要把启动成功当作报告质量验收通过。
5. 已有Caddy时，备份配置，在保留原站点的基础上加入report.Caddyfile。执行caddy validate后reload。不要重装或覆盖原反向代理。
6. 新增report子域名的A记录到部署服务器公网IP，保留rec原记录。HTTPS证书由Caddy管理，80/443需可达，18765保持仅本机访问。首次公开访问前确认只包含演示资料和已配置访问密码。
7. 现阶段是共享工作台，不具备完善的多租户项目隔离。演示可共用专门实例；正式对外多客户部署需补齐账户、项目授权和审计。

更新：备份数据，等待任务结束后更新代码和依赖，再重启本服务。回滚使用已记录的源码提交和匹配的数据备份。不要修改其他站点或重启整台服务器。

桌面构建：在对应操作系统安装requirements-desktop.txt，执行python tools/build_desktop.py；构建编号包含日期及源码短提交，交付包内附构建清单和操作手册。默认不含项目数据及模型密钥，首次启动需配置模型；首次语义模型/OCR模型下载仍可能需要网络。完整排版需要另行安装LibreOffice，桌面包没有内置其完整安装程序。

Mac/Linux使用随包Qt/PySide6，Windows使用WebView2。Mac原生WebKit在本机复测出现空白，Demo改用Qt；只打包所需WebEngine模块，不收集Qt开发工具。

Windows/macOS/Linux原生包通过GitHub Actions的Build desktop distributions手动流水线构建；在运行详情Artifacts下载。包校验值随包提供。未签名桌面包仅用于内部验证，目标电脑需实际验证启动及关键流程，CI打包成功不等于业务验收完成。
