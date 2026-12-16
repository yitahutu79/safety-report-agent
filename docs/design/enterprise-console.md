# 独立企业资料库后台

模式：Operate。沿用安设智编现有工作台的浅色阅读面板、深色导航、蓝色操作强调和本地图标。此改造扩展现有管理入口，不改变原报告工作台的七主题。

## Direction contract

THESIS：管理员以资料表格为工作对象，选中文件后执行审核、版本、权限操作；普通使用者先获得答案，再展开出处。

OWN-WORLD：继承既有工作台的深蓝导航和白色内容面，正文深色，状态采用可读文字与小面积色彩。Lucide 本地 SVG 延续已有素材与许可证。

STORY：先识别当前独立部署域，再入库、审核、授权、检索；商业账户在独立实例订阅。始终显示待审核、依赖缺失、任务失败和账单状态。

FIRST VIEWPORT：左侧固定任务导航；右侧标题与部署域标记；文件页提供筛选、批量操作与资料表。首次启动显示登录和初始化凭据说明。

FORM：延续当前管理入口的信息结构，以侧栏分组和主工作区替代开发用 JSON 操作框。seed: none (pinned)，延用既有工作台，用户已要求“后台所有功能可正常操作”。

FINISH：unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance


## Finish review · 2026-12-11

扩展现有Operate工作台，未重写DESIGN.md。检测器运行一次，起初路由CSS别名不能解析，已统一文件名；未运行第二次检测。桌面/390px真实界面与操作验证，无JS运行错误。独立复核提出三项：手机文件表过窄、刷新换行、原件中文缺字；批量修正后同一复核者评分三项均resolved，disposition: ship，仅适用于这三项本机UI修复。截图为本机实际工作台及政府原件，不使用生成商业数据。原有七主题边界保留；既有skill上下文漂移未顺带修改。
