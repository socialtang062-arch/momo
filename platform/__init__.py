"""绘本 AI 创作平台.

⚠️ 这个包的名字叫 `platform`，和 Python 标准库的 `platform` 模块**重名**。

Python 3.10 的标准库 `uuid.py` 里有一句：

    import platform
    _platform_system = platform.system()

只要当前工作目录里有 `platform/` 这个包，`import platform` 就会拿到我们的包
（当前目录优先于标准库），然后 `platform.system()` 报
`AttributeError: module 'platform' has no attribute 'system'`。

这个错误在 **Python 3.10 / 3.11** 上必然出现（3.9 只在 win32/darwin 上才
import platform，所以 macOS 本地开发碰不到；Linux + 3.10 就炸了）。

后果是 uvicorn 自己都启动不了 —— click → uuid → platform 崩掉，
服务反复重启，日志里是：

    AttributeError: module 'platform' has no attribute 'system'

解决办法：把标准库的 `platform` 模块**合并进来**。

不能直接覆盖标准库的名字，因为其它代码（uuid、subprocess、click…）
要用的正是标准库那个 `platform.system()`。

所以这里做的是**把标准库的内容接进来**：先按标准库的方式把真的 `platform`
加载进来，再把我们的东西挂上去。这样：

  * `platform.system()` → 标准库的实现 ✅
  * `platform.app` → 我们的 FastAPI 应用 ✅

实现要点：真正的标准库 `platform.py` 在标准库路径里，
名字也叫 `platform`。用 importlib 从标准库路径直接按文件加载它，
加载出的模块对象登记到 `sys.modules`，
这样任何 `import platform` 都拿到它。
"""

import importlib.util
import os
import sys
import sysconfig

__all__ = ["app"]

# ---------------------------------------------------------------------------
# 1) 先把标准库那个 platform 加载进来
# ---------------------------------------------------------------------------
# 它的路径是 <stdlib>/platform.py。用按路径加载的方式，
# 不会因为当前目录里有同名包而找错。
_stdlib_dir = sysconfig.get_paths()["stdlib"]
_stdlib_path = os.path.join(_stdlib_dir, "platform.py")

if os.path.exists(_stdlib_path):
    _spec = importlib.util.spec_from_file_location(
        "_huiben_stdlib_platform", _stdlib_path)
    _stdlib_platform = importlib.util.module_from_spec(_spec)
    # 先登记，再执行：标准库 platform.py 内部会 import 自己的一些东西，
    # 登记了才不会出问题。
    sys.modules["_huiben_stdlib_platform"] = _stdlib_platform
    _spec.loader.exec_module(_stdlib_platform)

    # 把标准库的内容接到本包里（system()、uname()、machine()…）。
    # 本包自己的东西（app）在下面定义，会覆盖同名项。
    for _name in dir(_stdlib_platform):
        if not _name.startswith("_"):
            globals().setdefault(_name, getattr(_stdlib_platform, _name))
    # platform.py 里有 __all__，也要跟着过来，
    # 否则 `from platform import *` 拿不到东西。
    if hasattr(_stdlib_platform, "__all__"):
        __all__ = list(_stdlib_platform.__all__) + ["app"]
else:  # pragma: no cover - 标准库路径找不到时的兜底
    # 至少保证 system() 存在，不然 uuid 还是崩。
    def system():
        return sys.platform

    __all__ = ["app", "system"]


# ---------------------------------------------------------------------------
# 2) 我们自己的东西
# ---------------------------------------------------------------------------
# app 是 FastAPI 实例，由 platform.app 模块提供。
# 这里不直接 import（会触发整个应用的加载），用 __getattr__ 懒加载。
def __getattr__(name):
    if name == "app":
        from . import app as _app_module
        return _app_module.app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
