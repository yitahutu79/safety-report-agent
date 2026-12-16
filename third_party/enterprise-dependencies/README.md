# 企业资料库第三方组件声明

版本为2026-12-11本机开发验收所用，完整安装约束在deploy/enterprise/constraints-20261211.txt。各子目录保留从已安装官方分发包取得的许可，不替代对应项目的完整许可与源码义务。installed-dependencies.json记录实际元数据与上游链接。部分许可文件可能同时包含多个许可证，应按原文理解，不能只看标签。

GNU LibreDWG通过独立dwg2dxf进程使用，源码https://ftp.gnu.org/gnu/libredwg/libredwg-0.15.tar.xz，GPLv3许可见libredwg/COPYING。提供的Docker构建会保留对应源码包。分发二进制镜像或修改版时，应满足完整对应源码等义务。

LibreOffice从Document Foundation官方发行文件安装，FFmpeg作为独立系统工具使用；本源码包不包含本机安装的App或FFmpeg二进制。部署/分发时保留这些工具及其依赖的完整许可。公开模型分别遵循其仓库许可，不能用代码许可替代模型许可。

界面品牌沿用本项目已有素材，Lucide、Phosphor、Noto Serif SC、霞鹜文楷等素材许可见third_party原有目录。GPT Researcher改造BM25的原始代码与许可见third_party/gpt_researcher。数据库隔离、权限、业务编排、台账、界面和测试是本项目集成与实现，未声称这些依赖和模型为原创。

视频中文同音检索使用 pypinyin 0.55.0，MIT 许可见 pypinyin/LICENSE.txt。
