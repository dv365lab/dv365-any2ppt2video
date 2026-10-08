"""Python command-line workers must keep usable standard streams under a GUI."""
from pathlib import Path
import sys


def console_python() -> str:
    executable = Path(sys.executable)
    if executable.name.lower() == 'pythonw.exe':
        console = executable.with_name('python.exe')
        if not console.is_file():
            raise RuntimeError(f'找不到同一环境的 Python 命令行解释器：{console}')
        return str(console)
    return str(executable)
