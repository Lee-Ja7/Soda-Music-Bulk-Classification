"""运行时路径解析：兼容源码运行与 PyInstaller onefile。

onefile 模式下：
  - 只读资源（config.yaml 模板）来自 sys._MEIPASS
  - 可写数据（config.yaml 实例 / data / logs / reports）落在 exe 同级目录
  这样程序关闭后任务库不会丢失。
"""
from __future__ import annotations

import os
import shutil
import sys


def app_dir() -> str:
    """程序数据目录：源码=项目根；打包=exe 所在目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def resource_dir() -> str:
    """只读资源目录：打包后为 PyInstaller 临时解压目录。"""
    return getattr(sys, "_MEIPASS", app_dir())


def config_path() -> str:
    """config.yaml 路径：首次运行从内嵌模板复制到 exe 同级目录。"""
    target = os.path.join(app_dir(), "config.yaml")
    if not os.path.exists(target):
        src = os.path.join(resource_dir(), "config.yaml")
        if os.path.exists(src):
            shutil.copy2(src, target)
    return target


def data_dir() -> str:
    return os.path.join(app_dir(), "data")
