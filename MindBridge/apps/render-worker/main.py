"""render-worker 独立入口（v2.5：LiveTalking 渲染内核抽血后的无头服务）。

与旧 app.py 的差异（按 v2.5 §三.2）：
- 移除 Flask / llm 聊天分支：渲染进程只消费 brain-server 推送的合成音频；
- 形象选择走 AvatarManifest：`/offer?avatar=default_coach` → 清单驱动
  customopt 姿态底板与数据目录（v2.5 §五.4）；
- WS 音频路由为原生实现（server/ws_routes.py），支持语义行为指令；
- 启动即净化本机畸形代理环境变量（httpx `Invalid port` 崩溃）。
"""

from __future__ import annotations

import asyncio
import copy
import importlib
import os
import sys
from pathlib import Path

# 工作目录固定到本应用目录：./models ./data ./wav2lip 的相对路径引用依赖它
APP_DIR = Path(__file__).resolve().parent
os.chdir(APP_DIR)
sys.path.insert(0, str(APP_DIR))

# ── 代理环境净化（同 scripts/run_dev.py 逻辑，v2.5 §六.1）────────────
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_k, None)
os.environ["NO_PROXY"] = "*"

import torch.multiprocessing as mp  # noqa: E402
from aiohttp import web  # noqa: E402
import aiohttp_cors  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

from config import parse_args  # noqa: E402
from utils.logger import logger  # noqa: E402
from server.routes import setup_routes  # noqa: E402
from server.rtc_manager import RTCManager  # noqa: E402
from server.session_manager import session_manager  # noqa: E402

import registry  # noqa: E402
import avatar_registry  # noqa: E402  (形象清单注册表，本应用原生模块)


opt = None
model = None
global_avatars: dict = {}   # data_dir -> avatar payload（同旧 app.py 语义）
rtc_manager = None


def _load_avatar_module(model_name: str):
    _avatar_modules = {
        "musetalk": "avatars.musetalk_avatar",
        "wav2lip": "avatars.wav2lip_avatar",
        "ultralight": "avatars.ultralight_avatar",
    }
    if model_name not in _avatar_modules:
        raise ValueError(f"未注册的模型后端: {model_name}")
    return importlib.import_module(_avatar_modules[model_name])


def build_avatar_session(sessionid: str, params: dict):
    """按会话参数构建 avatar 会话（manifest 驱动，v2.5 §五.4）。

    params 支持：
    - ``avatar``：逻辑形象 id（对应 assets/avatars/<id>/avatar.yaml）
    - ``refaudio`` / ``reftext``：音色参数（与旧 LiveTalking 兼容）
    """
    opt_this = copy.deepcopy(opt)
    opt_this.sessionid = sessionid

    avatar_id = params.get("avatar", opt.avatar_id)
    manifest = avatar_registry.get_manifest(avatar_id)

    # 数据目录（idle 帧/face 帧）按清单解析；模型后端用清单声明的 backend
    opt_this.avatar_id = manifest.data_dir or manifest.avatar_id
    if manifest.backend and manifest.backend != opt_this.model:
        logger.info("[avatar] 清单指定后端 %s（当前配置 %s），会话级后端切换", manifest.backend, opt_this.model)
        opt_this.model = manifest.backend
    opt_this.customopt = avatar_registry.manifest_to_customopt(manifest)

    ref_audio = params.get("refaudio", "")
    ref_text = params.get("reftext", "")
    if ref_audio:
        opt_this.REF_FILE = ref_audio
        opt_this.REF_TEXT = ref_text

    if opt_this.avatar_id != opt.avatar_id:
        if opt_this.avatar_id not in global_avatars:
            global_avatars[opt_this.avatar_id] = _load_avatar_module(opt_this.model).load_avatar(opt_this.avatar_id)
        avatar_this = global_avatars[opt_this.avatar_id]
    else:
        avatar_this = global_avatars.get(opt.avatar_id)

    avatar_session = registry.create("avatar", opt_this.model, opt=opt_this, model=model, avatar=avatar_this)
    # 清单挂到会话上：WS 语义行为指令按它翻译 audiotype
    avatar_session.manifest = manifest
    return avatar_session


async def on_shutdown(app):
    await rtc_manager.shutdown()


def main():
    global rtc_manager, opt, model
    opt = parse_args()

    # 默认形象：逻辑 id（manifest）→ 数据目录名（load_avatar 的输入）
    default_avatar_id = opt.avatar_id
    default_manifest = avatar_registry.get_manifest(default_avatar_id)
    opt.avatar_id = default_manifest.data_dir or default_manifest.avatar_id
    logger.info("[avatar] 默认形象 %s → 数据目录 %s", default_avatar_id, opt.avatar_id)

    # 加载当前配置后端的模型与默认形象（同旧 app.py 加载逻辑）
    avatar_mod = _load_avatar_module(opt.model)
    if opt.model == "musetalk":
        model = avatar_mod.load_model()
        global_avatars[opt.avatar_id] = avatar_mod.load_avatar(opt.avatar_id)
        avatar_mod.warm_up(opt.batch_size, model)
    elif opt.model == "wav2lip":
        model = avatar_mod.load_model("./models/wav2lip.pth")
        global_avatars[opt.avatar_id] = avatar_mod.load_avatar(opt.avatar_id)
        avatar_mod.warm_up(opt.batch_size, model, 256)
    elif opt.model == "ultralight":
        model = avatar_mod.load_model(opt)
        global_avatars[opt.avatar_id] = avatar_mod.load_avatar(opt.avatar_id)
        avatar_mod.warm_up(opt.batch_size, global_avatars[opt.avatar_id], 160)
    logger.info(opt)

    session_manager.set_max_session(opt.max_session)
    session_manager.init_builder(build_avatar_session)
    rtc_manager = RTCManager(opt)

    appasync = web.Application(client_max_size=1024**2 * 100)
    appasync["opt"] = opt
    appasync["rtc_manager"] = rtc_manager

    appasync.on_shutdown.append(on_shutdown)
    appasync.router.add_post("/offer", rtc_manager.handle_offer)
    appasync.router.add_get("/record/{sessionid}", _download_record)

    setup_routes(appasync)

    cors = aiohttp_cors.setup(appasync, defaults={
        "*": aiohttp_cors.ResourceOptions(
            allow_credentials=True, expose_headers="*", allow_headers="*",
        )
    })
    for route in list(appasync.router.routes()):
        cors.add(route)

    whep_resource = appasync.router.add_resource("/whep")
    whep_resource.add_route("POST", rtc_manager.handle_whep)
    whep_resource.add_route("OPTIONS", lambda _: web.Response(status=200))

    logger.info("render-worker http server; port=" + str(opt.listenport))

    def run_server(runner):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(runner.setup())
        site = web.TCPSite(runner, "0.0.0.0", opt.listenport)
        loop.run_until_complete(site.start())
        if opt.transport == "rtcpush":
            for k in range(opt.max_session):
                push_url = opt.push_url if k == 0 else opt.push_url + str(k)
                loop.run_until_complete(rtc_manager.handle_rtcpush(push_url, str(k)))
        loop.run_forever()

    run_server(web.AppRunner(appasync))


async def _download_record(request):
    sessionid = request.match_info.get("sessionid")
    if not sessionid:
        return web.Response(status=400, text="sessionid is required")
    record_file = os.path.join("data", "record", f"{sessionid}.mp4")
    if os.path.exists(record_file):
        return web.FileResponse(record_file)
    return web.Response(status=404, text="Record not found")


if __name__ == "__main__":
    mp.set_start_method("spawn")
    load_dotenv()
    main()
