"""CI 导入冒烟测试：入口点导入与进程隔离守卫。

覆盖两类检查：

1. **入口点导入**：`alas` / `gui` / `module.mcp.server_sse` / `module.ocr.al_ocr`
   在独立子进程中必须可导入。入口点导入失败说明运行时代码损坏。

2. **进程隔离守卫**：WebUI 进程（挂载 module.mcp.server_sse 的进程）不得加载 OCR
   相关模块（`module.ocr.al_ocr` / `rapidocr`）。
   React API 与 OCR 分属不同进程，模型只在实际需要推理的工作进程中加载。
   旧的伪 PIL 注入已移除，本测试继续守护轻量服务进程的依赖边界。

所有检查都在子进程中执行，避免 import 副作用污染测试运行器本身。
"""

import os
import subprocess
import sys
import unittest
from pathlib import Path

from PIL import Image

from dev_tools.import_smoke_test import import_in_subprocess, platform_skip

REPO_ROOT = Path(__file__).resolve().parents[1]
PYTHON = sys.executable


def _run_py(code: str, timeout: int = 120) -> subprocess.CompletedProcess:
    """在独立子进程中执行代码，隔离 import 副作用。"""
    env = {**os.environ, "AZURPILOT_NTP_DISABLE": "1", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [PYTHON, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        cwd=REPO_ROOT,
    )


class TestEntryPointImports(unittest.TestCase):
    """各入口点必须在独立进程内可导入。"""

    def _assert_import_ok(self, module: str):
        proc = _run_py(f"import {module}")
        self.assertEqual(
            proc.returncode, 0,
            f"模块 {module} 导入失败：{proc.stderr[-500:]}",
        )

    def test_alas_imports(self):
        self._assert_import_ok("alas")

    def test_benchmark_imports_without_system_pkg_resources(self):
        """干净环境独立导入测速模块时，应先注册设备层的轻量兼容实现。"""
        code = (
            "import importlib.abc\n"
            "import sys\n"
            "class MissingPkgResources(importlib.abc.MetaPathFinder):\n"
            "    def find_spec(self, fullname, path=None, target=None):\n"
            "        if fullname == 'pkg_resources' or fullname.startswith('pkg_resources.'):\n"
            "            raise ModuleNotFoundError('测试环境不提供 pkg_resources', name=fullname)\n"
            "sys.modules.pop('pkg_resources', None)\n"
            "sys.meta_path.insert(0, MissingPkgResources())\n"
            "import module.daemon.benchmark\n"
            "assert sys.modules['pkg_resources'] is sys.modules['module.device.pkg_resources']\n"
        )
        proc = _run_py(code)
        self.assertEqual(proc.returncode, 0, f"测速模块独立导入失败：{proc.stderr[-1500:]}")

    def test_gui_imports(self):
        self._assert_import_ok("gui")

    def test_mcp_server_sse_imports(self):
        self._assert_import_ok("module.mcp.server_sse")

    def test_al_ocr_imports_alone(self):
        # 单独导入 al_ocr 必须成功（真实损坏时会在此暴露）。
        self._assert_import_ok("module.ocr.al_ocr")


class TestImportSmokeRunner(unittest.TestCase):
    """冒烟扫描器按平台筛选，并隔离并行子进程的日志文件。"""

    def test_windows_display_modules_are_skipped_only_off_windows(self):
        from unittest.mock import patch

        for name in ("display_guard", "windows_display", "windows_gl"):
            module = f"module.device.platform.{name}"
            for platform, skipped in (("linux", True), ("darwin", True), ("win32", False)):
                with self.subTest(module=module, platform=platform), patch("sys.platform", platform):
                    self.assertEqual(platform_skip(module), skipped)
                    self.assertFalse(platform_skip("module.device.platform.platform_base"))

    def test_awaken_assets_imports_without_log_collision(self):
        ok, error = import_in_subprocess("module.awaken.assets", timeout=30)
        self.assertTrue(ok, error)


class TestApiPILIsolation(unittest.TestCase):
    """WebUI 的轻量依赖不得破坏进程中已经加载的真实 Pillow。"""

    def test_api_import_preserves_loaded_pillow(self):
        asset = REPO_ROOT / "assets" / "map_detection" / "os_globe_map.png"
        code = (
            "import sys\n"
            "from pathlib import Path\n"
            "from PIL import Image\n"
            "real_pil = sys.modules['PIL']\n"
            "real_image = sys.modules['PIL.Image']\n"
            "import module.api.app\n"
            "assert sys.modules['PIL'] is real_pil\n"
            "assert sys.modules['PIL.Image'] is real_image\n"
            f"with Image.open(Path({str(asset)!r})) as image:\n"
            "    image.verify()\n"
        )

        proc = _run_py(code)

        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])


class TestRequiredRuntimeAssets(unittest.TestCase):
    """运行时代码硬依赖的静态资源必须随仓库分发。"""

    def test_os_globe_map_is_packaged(self):
        asset = REPO_ROOT / "assets" / "map_detection" / "os_globe_map.png"
        self.assertTrue(asset.is_file(), f"缺少大世界全球地图资源：{asset}")

        with Image.open(asset) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.size, (2570, 1694))
            image.verify()

    def test_readme_webui_preview_is_packaged(self):
        relative = "docs/images/GUI.png"
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(f'src="{relative}"', readme)
        asset = REPO_ROOT / relative
        self.assertTrue(asset.is_file(), f"缺少 README 引用的 WebUI 预览图片：{asset}")

        with Image.open(asset) as image:
            self.assertEqual(image.format, "PNG")
            image.verify()


class TestProcessIsolation(unittest.TestCase):
    """WebUI/MCP 进程与 OCR 的进程隔离守卫。"""

    def test_mcp_server_sse_does_not_load_ocr(self):
        # 独立 MCP 只需要运行服务和认证，不应加载界面或 OCR 模型。
        code = (
            "import sys\n"
            "import module.mcp.server_sse\n"
            "assert 'pywebio' not in sys.modules, '不得加载已移除的界面依赖'\n"
            "assert 'module.ocr.al_ocr' not in sys.modules, 'OCR 不得加载进独立 MCP 进程'\n"
            "assert 'rapidocr' not in sys.modules, 'rapidocr 不得加载进独立 MCP 进程'\n"
        )
        proc = _run_py(code)
        self.assertEqual(
            proc.returncode, 0,
            f"独立 MCP 进程隔离被破坏：{proc.stderr[-500:]}",
        )

    def test_webui_app_loads_mcp_only_on_request_without_loading_ocr(self):
        # Use a rejected SSE request to exercise the actual MCP route without opening a stream.
        code = (
            "import sys\n"
            "from starlette.testclient import TestClient\n"
            "from module.api import app as webui_app\n"
            "application = webui_app.create_app(password='smoke-test', manage_runtime=False)\n"
            "client = TestClient(application)\n"
            "assert client.get('/healthz').status_code == 200\n"
            "assert 'module.mcp.server_sse' not in sys.modules, 'WebUI eagerly loaded MCP'\n"
            "assert 'module.ocr.al_ocr' not in sys.modules, 'WebUI eagerly loaded OCR'\n"
            "assert 'rapidocr' not in sys.modules, 'WebUI eagerly loaded rapidocr'\n"
            "assert client.get('/mcp/sse').status_code == 401, 'MCP SSE did not require credentials'\n"
            "assert 'module.mcp.server_sse' in sys.modules, 'First MCP request did not load the server'\n"
            "assert 'module.ocr.al_ocr' not in sys.modules, 'MCP request loaded OCR into WebUI'\n"
            "assert 'rapidocr' not in sys.modules, 'MCP request loaded rapidocr into WebUI'\n"
        )
        proc = _run_py(code)
        self.assertEqual(
            proc.returncode, 0,
            f"WebUI 进程隔离被破坏：{proc.stderr[-500:]}",
        )


if __name__ == "__main__":
    unittest.main()
