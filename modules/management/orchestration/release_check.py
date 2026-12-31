"""只读查询 49号女仆的公开发行列表。无需账号，不保存查询结果或下载附件。"""
from dataclasses import dataclass
import http.client
import json
import re
import ssl
import time

from modules.management.orchestration import version_info


# 查询与浏览分别固定到同一仓库。返回的地址只用于比对，不能交给浏览器或请求库。
RELEASES = "https://github.com/HeyAndLu/Maid49/releases"
_API_PATH = "/repos/HeyAndLu/Maid49/releases?per_page=100"
_HEADERS = {
    "Accept": "application/vnd.github+json",
    "User-Agent": "Maid49-Release-Check",
    "X-GitHub-Api-Version": "2026-03-10",
}
# 一次启动只发一次请求。限制单次阻塞、整次检查等待和原始响应大小，避免影响游戏任务。
_SOCKET_SECONDS = 5
WAIT_SECONDS = 12
_MAX_BYTES = 4 * 1024 * 1024
_CHUNK = 64 * 1024
# 标签仅接受三段十进制版本和可选的正整数测试序号。限制位数便于在小窗内完整显示。
_NUMBER = r"(0|[1-9][0-9]{0,5})"
_TAG = re.compile(rf"v{_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:-beta\.([1-9][0-9]{{0,5}}))?")


@dataclass(frozen=True)
class Result:
    """一次检查的显示结果。标题、提示由本地生成，远端正文仅可作为纯文本。"""
    title: str
    hint: str
    notes: str = ""
    newer: bool = False


TIMEOUT = Result("检查超时", "稍后可以再试，当前版本仍可使用。")
FAILED = Result("未能检查更新", "无法确认最新版本，请稍后再试。")


def _version(tag):
    """将规范标签转为可排序的数字元组，同版本正式版高于所有测试版。无效时返回空值。"""
    match = _TAG.fullmatch(tag) if isinstance(tag, str) else None
    if not match:
        return None
    major, minor, patch, beta = match.groups()
    return int(major), int(minor), int(patch), beta is None, int(beta or 0)


def _portable(asset, tag):
    """核对附件的名称、上传状态、字节数和所属发布路径，返回是否为已上传的便携包。"""
    name = f"Maid49-{tag}-Windows-x64.zip"
    return (isinstance(asset, dict) and asset.get("name") == name
            and asset.get("state") == "uploaded"
            and type(asset.get("size")) is int and asset["size"] > 0
            and asset.get("browser_download_url") == f"{RELEASES}/download/{tag}/{name}")


def _plain(body):
    """将发布说明转为有限长度的纯文本，剔除控制符、孤立代理码和双向文字覆盖符。"""
    if not isinstance(body, str):
        return ""
    # 首屏只需摘要，限制长行与超长正文给 Tk 带来的排版开销。
    limit = 12000
    text = body[:limit].replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]", "", text)
    return text.strip() + ("\n\n篇幅较长，完整说明见发布页。" if len(body) > limit else "")


def _select(rows, more):
    """从一页公开记录中按本机渠道选出最高可用版本，more 表示还有未查的后续页。"""
    current = _version(version_info.TAG)
    if not current or not isinstance(rows, list) or len(rows) > 100:
        return FAILED
    if not rows:
        return Result("暂无公开版本", "项目还没有发布版本。")

    # 正式版只跟随正式渠道。测试版还可以升级到同版本或更高版本的正式版。
    matched = []
    ready = []
    for item in rows:
        if not isinstance(item, dict) or item.get("draft") is not False:
            continue
        tag = item.get("tag_name")
        number = _version(tag)
        if not number or item.get("html_url") != f"{RELEASES}/tag/{tag}":
            continue
        stable = number[3]
        prerelease = item.get("prerelease")
        if type(prerelease) is not bool or prerelease == stable or (current[3] and prerelease):
            continue
        assets = item.get("assets")
        if not isinstance(assets, list):
            continue
        matched.append((number, tag))
        if any(_portable(asset, tag) for asset in assets):
            ready.append((number, tag, item.get("body")))

    # 缺包的较高版本不能挡住仍可升级的较低版本，也不能拿源码包提示玩家更新。
    if not matched:
        return Result("暂无匹配版本", "本次没有找到符合当前渠道的公开版本。")
    best = max(ready, key=lambda row: row[0], default=None)
    if best and best[0] > current:
        return Result("发现新版", best[1] + "  ·  Windows 便携包已发布", _plain(best[2]), True)
    highest, tag = max(matched)
    if not best or highest > current:
        return Result("暂缺便携包", tag + " 尚未提供可用的 Windows 便携包。")
    if more:
        return Result("未发现新版", "仅核对了最近 100 条发布记录。")
    return Result("已是最新版本" if best[0] == current else "当前版本较新",
                  "可用的最新便携包为 " + best[1] + "。", _plain(best[2]))


def check(cancel, deadline):
    """在后台按取消信号和单调时钟截止值查询一次，返回结果。无重试、跳转、凭据或本机参数。"""
    if cancel.is_set() or time.monotonic() >= deadline:
        return TIMEOUT
    # 直接连接固定主机，使用系统信任链及主机名验证。不给远端指定下一跳的机会。
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    connection = http.client.HTTPSConnection("api.github.com", timeout=_SOCKET_SECONDS, context=context)
    try:
        if cancel.is_set() or time.monotonic() >= deadline:
            return TIMEOUT
        # 系统解析域名可能晚于界面超时才返回，连接完成后先复查，避免补发过期查询。
        connection.connect()
        if cancel.is_set() or time.monotonic() >= deadline:
            return TIMEOUT
        connection.request("GET", _API_PATH, headers=_HEADERS)
        with connection.getresponse() as response:
            if response.status in (403, 429):
                return Result("暂时无法检查", "GitHub 限制了本次请求，请稍后再试。")
            if response.status != 200 or response.headers.get_content_type() != "application/json":
                return FAILED
            if response.length is not None and response.length > _MAX_BYTES:
                return FAILED
            # 每次最多读一块，额外读取一字节判断是否超限。截断响应不能据此断定已是最新。
            raw = bytearray()
            while len(raw) <= _MAX_BYTES:
                if cancel.is_set() or time.monotonic() >= deadline:
                    return TIMEOUT
                part = response.read1(min(_CHUNK, _MAX_BYTES + 1 - len(raw)))
                if not part:
                    break
                raw.extend(part)
            if len(raw) > _MAX_BYTES or response.length not in (None, 0):
                return FAILED
            if cancel.is_set() or time.monotonic() >= deadline:
                return TIMEOUT
            return _select(json.loads(raw.decode("utf-8")), 'rel="next"' in response.getheader("Link", ""))
    except TimeoutError:
        return TIMEOUT
    finally:
        connection.close()
