# Qt / PySide6 Demo运行时说明

本次Mac Demo使用PySide6 6.12.0及Qt WebEngine动态库，由官方PyPI轮子和PyInstaller标准hook收集，仅包含所需运行模块，不修改Qt/PySide源代码。Windows使用系统WebView2，不捆绑本目录所述Qt运行时。

- Qt for Python许可说明：https://doc.qt.io/qtforpython-6/licenses.html
- PySide6对应版本源代码：https://code.qt.io/cgit/pyside/pyside-setup.git/tree/?h=v6.12.0
- 同版本上游镜像：https://github.com/pyside/pyside-setup/tree/v6.12.0
- Qt源代码及下载：https://download.qt.io/official_releases/qt/6.12/
- Qt WebEngine第三方组件声明：https://doc.qt.io/qt-6/qtwebengine-licensing.html

附LGPLv3和其引用的GPLv3文本。随包动态库未静态合入本项目业务程序；用户可按相应许可检查、调试、替换兼容库，替换后可能需重新签名。不得用本项目说明限制这些许可授予的权利。Qt WebEngine还包含Chromium等第三方组件，其许可并非全部统一为LGPL；完整组件清单和对应来源以随包运行时及上游相同版本许可页为准。正式商业发布须完成完整依赖清单与分发许可核验。
