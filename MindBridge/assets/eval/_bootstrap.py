"""评测脚本共用引导：代理净化 + 路径 + 知识库定位。

必须最先 import：本模块会往 sys.path 插入 brain-server，并把 httpx 的
环境代理表清空。任何 `from app...` 都只能出现在它之后。

为什么需要这段净化
------------------
本机（以及任何设了系统代理的 Windows）会踩这个坑：

1. 环境变量 ``NO_PROXY`` 里含 ``[::1]``；
2. httpx 在 ``Client.__init__`` 里把 no_proxy 的每一项拼成
   ``URLPattern("all://" + host)``，``[::1]`` 解析出非法端口，
   直接抛 ``InvalidURL: Invalid port: ':1]'``。

brain-server/main.py 与 conftest.py 的净化只删环境代理变量、置
``NO_PROXY="*"``；但环境变量清空后 ``urllib.request.getproxies()``
会回落到 **Windows 注册表** 的代理设置，注册表里的 bypass 列表同样带
``[::1]``，于是照样崩。本模块直接让 httpx 看不到代理表（等价
``trust_env=False``），不改生产代码，也不影响用户自己的代理客户端。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

EVAL_DIR: Path = Path(__file__).resolve().parent
#: assets/eval -> assets -> MindBridge
REPO_ROOT: Path = EVAL_DIR.parents[1]
BRAIN_SERVER: Path = REPO_ROOT / "apps" / "brain-server"

#: 卡片知识库（真实卡片在「AI心理教练」那棵树里，MindBridge 仓内没有）
KB_DIR_CANDIDATES: tuple[Path, ...] = (
    REPO_ROOT.parent / "AI心理教练" / "项目主体" / "心理教练知识库与对话" / "心理教练知识库-自建",
)

_PROXY_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)


def sanitize_proxy() -> None:
    """清掉代理环境变量，并让 httpx 不再读任何代理表。"""
    for key in _PROXY_KEYS:
        os.environ.pop(key, None)
    os.environ["NO_PROXY"] = "*"

    # httpx 0.27/0.28 在 _utils 里定义，_client 只在调用时取模块属性，
    # 但不同小版本可能被直接 import 进别的命名空间，逐个兜住。
    try:
        import httpx._utils as _utils
    except ImportError:  # pragma: no cover - httpx 未安装时交给上层报错
        return
    _empty = lambda: {}  # noqa: E731 - 只为覆盖模块级函数
    _utils.getproxies = _empty
    _utils.get_environment_proxies = _empty
    for module_name in ("httpx._client", "httpx._config", "httpx"):
        module = sys.modules.get(module_name)
        if module is not None and hasattr(module, "get_environment_proxies"):
            setattr(module, "get_environment_proxies", _empty)


def ensure_paths() -> None:
    """把 brain-server 放进 sys.path，供 `import app.*` 使用。"""
    text = str(BRAIN_SERVER)
    if text not in sys.path:
        sys.path.insert(0, text)


def resolve_kb_dir() -> Path:
    """定位卡片目录：环境变量优先，其次已知相对路径。"""
    override = os.environ.get("KB_CARDS_DIR", "").strip()
    if override:
        return Path(override)
    for candidate in KB_DIR_CANDIDATES:
        if candidate.is_dir():
            os.environ["KB_CARDS_DIR"] = str(candidate)
            return candidate
    raise SystemExit(
        "找不到卡片知识库。请设置 KB_CARDS_DIR 指向含 01-安全与边界/02-技法卡 的目录。"
        f"\n已尝试：{[str(p) for p in KB_DIR_CANDIDATES]}"
    )


def prepare_kb_index() -> Path:
    """把索引固定到 assets/eval/.cache，避免往仓库的 data/ 写文件。"""
    cache = EVAL_DIR / ".cache"
    cache.mkdir(exist_ok=True)
    index_path = cache / "kb_cards_index.pkl"
    os.environ.setdefault("KB_CARDS_INDEX", str(index_path))
    return index_path


sanitize_proxy()
ensure_paths()
