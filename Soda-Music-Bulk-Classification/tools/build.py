"""打包脚本：PyInstaller onefile，排除未用模块。用法：python tools/build.py"""
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = os.path.join(BASE, "dist", "QishuiMusicAssistant.exe")

ARGS = [
    sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
    "--onefile", "--windowed", "--name", "QishuiMusicAssistant",
    "--add-data", os.path.join(BASE, "config.yaml") + ";.",
    "--hidden-import", "pywinauto",
    "--hidden-import", "PySide6.QtCore",
    "--hidden-import", "PySide6.QtGui",
    "--hidden-import", "PySide6.QtWidgets",
]
for m in ("tkinter", "unittest", "pytest", "numpy", "pandas", "matplotlib", "PIL",
          "pyautogui", "requests",
          "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtQml",
          "PySide6.QtQuick", "PySide6.Qt3DCore", "PySide6.Qt3DRender",
          "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets", "PySide6.QtCharts",
          "PySide6.QtDataVisualization", "PySide6.QtPdf", "PySide6.QtBluetooth",
          "PySide6.QtNfc", "PySide6.QtPositioning", "PySide6.QtSerialPort",
          "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtUiTools",
          "PySide6.QtDesigner", "PySide6.QtSvg", "PySide6.QtOpenGL"):
    ARGS += ["--exclude-module", m]
ARGS.append(os.path.join(BASE, "main.py"))


def main():
    old = os.path.getsize(EXE) if os.path.exists(EXE) else 0
    r = subprocess.run(ARGS, capture_output=True, text=True, cwd=BASE)
    new = os.path.getsize(EXE) if os.path.exists(EXE) else 0
    out_path = os.path.join(BASE, "_build_out.txt")
    tail = "\n".join((r.stdout or "").splitlines()[-15:])
    err = "\n".join((r.stderr or "").splitlines()[-10:])
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(f"RC={r.returncode}\nOLD={old}\nNEW={new}\n---STDOUT TAIL---\n{tail}\n---STDERR---\n{err}\n")
    print("done rc=" + str(r.returncode))


if __name__ == "__main__":
    main()
