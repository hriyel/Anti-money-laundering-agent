"""零售客户反洗钱异常行为甄别 —— HTTP 服务（FastAPI）。

启动（工作目录必须是项目根 /Users/hriyel/Documents/deepseek/aml-comp）：

    uvicorn service.app:app --host 127.0.0.1 --port 8077

对外接口：
    GET  /health              健康检查（演示页用它判断本地服务是否可用）
    GET  /                    离线演示页 web/index.html
    POST /v1/aml/screen       交易流水 → 可疑账户清单（规则+图+无监督融合）
    POST /v1/aml/explain      单账户证据链 / 资金路径 Markdown

请求体三种数据来源（优先级 data > url > dataset）：
    data     交易流水 CSV 文本（UTF-8，含表头）
    url      可下载的 CSV 链接（urllib 拉取到临时文件；带 SSRF 防护，见 _assert_public_url）
    dataset  内置数据名 demo / stress / full（缺失时按 demo→zh_retail.csv 回退）

URL 能力默认开启但仅允许公网 http/https：地址解析后校验 IP，私网/回环/链路本地/
云元数据（169.254.169.254）一律阻断；每次重定向都复检；下载限 20MB 与 20 秒。

设计约束：不写任何报告文件（aml_screen(write_files=False)）；请求体上限 20MB；
所有业务异常统一 400，超限 413。接口字段描述会进入 OpenAPI，供 FastGPT HTTP 工具导入。
响应中的 input_source 只记文件留痕元信息（文件名/内容 SHA256/来源类型/是否保留），
不写已被清理的临时路径。
"""
from __future__ import annotations

import hashlib
import ipaddress
import os
import shutil
import socket
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request as UrlRequest, build_opener

# 保证从项目根作为 cwd 启动时 `import aml_lib` 可用（uvicorn 通常已插入 cwd，这里显式兜底）
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

import aml_lib
from aml_lib.explain import explain_account
from aml_lib.params import Params
from aml_lib.screen import BUILTIN_DEMO, aml_screen

# 版本单源：服务版本直接取引擎包版本（aml_lib/__init__.py），此处不再保留第二处硬编码
APP_VERSION = aml_lib.__version__
SERVICE_TITLE = "零售客户反洗钱异常行为甄别服务"
MAX_BODY_BYTES = 20 * 1024 * 1024  # 20MB
MAX_DOWNLOAD_BYTES = MAX_BODY_BYTES  # URL 拉取与内联文本共用同一上限
DOWNLOAD_TIMEOUT_SECONDS = 20.0  # URL 拉取总时限（单调时钟）
MAX_REDIRECTS = 3  # 跳数上限：每跳都要复检目标地址
DATA_DIR = os.path.join(ROOT_DIR, "data")
WEB_INDEX = os.path.join(ROOT_DIR, "web", "index.html")

# 内置数据集候选：按存在性依次回退（缺失时用全量 zh_retail.csv，绝不编造 summary）
_DATASET_CANDIDATES: Dict[str, Tuple[str, ...]] = {
    "demo": ("demo.csv", "zh_retail.csv"),
    "stress": ("stress.csv", "demo.csv", "zh_retail.csv"),
    "full": ("zh_retail.csv",),
}

app = FastAPI(
    title=SERVICE_TITLE,
    version=APP_VERSION,
    description="零售客户反洗钱异常行为甄别：规则引擎 + 资金图 + 无监督异常融合，"
                "输出风险分级、可回溯证据链与 Markdown 报告。",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------- 请求体模型
class ScreenRequest(BaseModel):
    data: Optional[str] = Field(
        default=None,
        description="交易流水 CSV 文本（UTF-8，首行表头）。与 url、dataset 三选一，优先级最高。"
                    "必需列：交易编号/交易时间/客户编号/账号/交易方向/交易金额/对手账号。",
    )
    url: Optional[str] = Field(
        default=None,
        description="可直接下载的 CSV 文件链接（http/https）。服务端拉取到临时文件后筛查，适合把文件先放到对象存储。",
    )
    dataset: Optional[str] = Field(
        default=None,
        description="内置演示数据集：demo（异常富集，现场演示）、stress（低信噪比压力集）、full（全量）。缺省视为 demo。",
    )
    params: Optional[Dict[str, Any]] = Field(
        default=None,
        description='高级参数覆盖（JSON 对象），如 {"window_hours":48,"amount_threshold":100000,'
                    '"fast_out_hours":24,"min_counterparties":5}。未知字段只产生 warnings，不报错。',
    )
    sensitivity: Optional[str] = Field(
        default=None,
        description="灵敏度：low（严格，少报）/ medium（默认）/ high（宽松，多报）。等价于切换一组阈值预设。",
    )
    max_alerts: Optional[int] = Field(
        default=None,
        description="最多返回的高风险账户条数，1–200，默认 20。演示建议 10。",
    )
    want_report_markdown: bool = Field(
        default=True,
        description="是否在响应中返回完整 Markdown 报告全文（report_markdown），默认 true；只要结构化结果时置 false。",
    )
    want_transactions: bool = Field(
        default=False,
        description="是否在每条告警中附带代表性交易明细（transactions，最多 12 笔），默认 false 以缩小响应。",
    )


class ExplainRequest(BaseModel):
    data: Optional[str] = Field(
        default=None,
        description="交易流水 CSV 文本（UTF-8，首行表头）。与 url、dataset 三选一，优先级最高。需与筛查时使用同一份数据。",
    )
    url: Optional[str] = Field(
        default=None,
        description="可下载的 CSV 文件链接（http/https），适合传入与筛查相同的外部文件。",
    )
    dataset: Optional[str] = Field(
        default=None,
        description="内置数据集名：demo / stress / full。与筛查时保持一致，否则证据链可能对不上。",
    )
    account: str = Field(
        ...,
        description="要展开的账号，例如 AC000038（取自筛查返回的 alerts[].account）。",
        examples=["AC000038"],
    )
    window_hours: Optional[int] = Field(
        default=None,
        description="观察窗口（小时），建议与筛查时一致（24 或 48），用于复算命中规则与证据。",
    )
    max_rows: Optional[int] = Field(
        default=None,
        description="交易明细最多展示的笔数，默认 40；现场演示建议 20–60。",
    )


# ---------------------------------------------------------------- 输入解析
def _dataset_path(name: str) -> Tuple[str, dict]:
    """返回（实际路径, 来源说明）。按候选文件存在性回退，不伪造数据。"""
    for filename in _DATASET_CANDIDATES.get(name, ("zh_retail.csv",)):
        path = os.path.join(DATA_DIR, filename)
        if os.path.isfile(path):
            return path, {"kind": "dataset", "requested": name, "resolved": filename,
                          "fallback": filename != f"{name}.csv"}
    if os.path.isfile(BUILTIN_DEMO):
        return BUILTIN_DEMO, {"kind": "dataset", "requested": name,
                              "resolved": "demo.csv", "fallback": True}
    raise FileNotFoundError(f"未找到内置数据集 {name}（data/ 下无可用 CSV）")


# ---------------------------------------------------------------- URL 安全（SSRF 防护）
# 云元数据地址虽落在链路本地网段，仍单独列出，便于审计时直接看到「已阻断」
_BLOCKED_EXACT_IPS = frozenset({"169.254.169.254", "100.100.100.200", "fd00:ec2::254"})
_BLOCKED_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24", "192.168.0.0/16", "198.18.0.0/15",
    "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
    "::/128", "::1/128", "fc00::/7", "fe80::/10", "ff00::/8",
))


def _blocked_reason(ip: str) -> Optional[str]:
    """该地址被禁止访问的原因；公网地址返回 None。"""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return "无法解析的地址"
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if str(addr) in _BLOCKED_EXACT_IPS:
        return "云元数据地址（禁止访问）"
    for net in _BLOCKED_NETWORKS:
        if addr.version == net.version and addr in net:
            return f"受限网段 {net}"
    if addr.is_loopback:
        return "回环地址"
    if addr.is_link_local:
        return "链路本地地址"
    if addr.is_private:
        return "私网地址"
    if addr.is_multicast or addr.is_reserved or addr.is_unspecified:
        return "保留/组播地址"
    if not addr.is_global:
        return "非公网地址"
    return None


def _assert_public_url(url: str) -> List[str]:
    """校验协议与解析后的 IP：只允许指向公网地址的 http/https。

    每次跳转都要重新调用（见 _open_validated）：Location 由对端控制，首跳合法不代表次跳合法。
    残余风险（已登记）：解析与建立连接之间仍存在 DNS 重绑定窗口，本服务按
    「解析结果含私网即拒绝」的保守口径处理，不做 IP 固定连接。
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("url 仅支持 http/https 链接")
    if parsed.username or parsed.password:
        raise ValueError("url 不允许携带用户名/密码")
    host = parsed.hostname
    if not host:
        raise ValueError("url 缺少主机名")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"url 域名无法解析：{host}") from exc
    addresses = sorted({info[4][0] for info in infos})
    if not addresses:
        raise ValueError(f"url 域名未解析出任何地址：{host}")
    for ip in addresses:
        reason = _blocked_reason(ip)
        if reason:
            raise ValueError(f"url 指向受限目标（{host} → {ip}，{reason}），已阻断："
                             f"只允许公网 http/https 地址")
    return addresses


class _NoRedirectHandler(HTTPRedirectHandler):
    """把 3xx 变成 HTTPError，从而在每一跳之间插入地址复检。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


def _open_validated(url: str):
    """按跳数上限打开 URL：每跳先校验地址，并用单调时钟约束总时长。"""
    opener = build_opener(_NoRedirectHandler())
    current = url
    t_start = time.perf_counter()
    for _hop in range(MAX_REDIRECTS + 1):
        _assert_public_url(current)
        remaining = DOWNLOAD_TIMEOUT_SECONDS - (time.perf_counter() - t_start)
        if remaining <= 0:
            raise ValueError(f"url 拉取超过 {DOWNLOAD_TIMEOUT_SECONDS:.0f} 秒时限")
        req = UrlRequest(current, headers={"User-Agent": f"aml-screening-service/{APP_VERSION}"})
        try:
            return opener.open(req, timeout=min(remaining, 10.0))
        except HTTPError as exc:
            location = exc.headers.get("Location") if exc.headers else None
            if exc.code in (301, 302, 303, 307, 308) and location:
                exc.close()
                current = urljoin(current, location)
                continue
            raise
    raise ValueError(f"url 跳转超过 {MAX_REDIRECTS} 次上限，疑似重定向环")


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path: str) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _download_csv(url: str, target_dir: str) -> Tuple[str, dict]:
    """下载 CSV 并返回（本地路径, 留痕信息）。

    留痕只记原始文件名、内容 SHA256、大小与「是否保留」，不写临时路径：
    临时目录在请求结束即被删除，记录一个已不存在的路径会让事后排障误判。
    """
    t_start = time.perf_counter()
    path = os.path.join(target_dir, "downloaded.csv")
    chunks: List[bytes] = []
    size = 0
    try:
        with _open_validated(url) as resp:
            declared = resp.headers.get("Content-Length")
            if declared and declared.isdigit() and int(declared) > MAX_DOWNLOAD_BYTES:
                raise ValueError(f"下载文件超过 20MB 上限（对端声明 {declared} 字节），"
                                 f"请先抽样或使用 dataset 参数")
            while True:
                if time.perf_counter() - t_start > DOWNLOAD_TIMEOUT_SECONDS:
                    raise ValueError(f"url 下载超过 {DOWNLOAD_TIMEOUT_SECONDS:.0f} 秒时限，"
                                     f"请先抽样或使用 dataset 参数")
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_DOWNLOAD_BYTES:
                    raise ValueError("下载文件超过 20MB 上限，请先抽样或使用 dataset 参数")
                chunks.append(chunk)
    except URLError as exc:
        raise ValueError(f"url 拉取失败：{exc.reason}") from exc
    raw = b"".join(chunks)
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    filename = os.path.basename(urlparse(url).path) or "downloaded.csv"
    return path, {
        "kind": "url",
        "detail": f"外部链接（{size:,} 字节）",
        "filename": filename,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": size,
        "retained": False,
    }


@contextmanager
def _prepare_input(data: Optional[str], url: Optional[str],
                   dataset: Optional[str]) -> Iterator[Tuple[str, dict]]:
    """把 data/url/dataset 统一成可被 aml_lib 读取的文件路径，并保证临时文件被清理。

    返回的留痕信息（响应里的 input_source）不使用临时路径：kind / filename / sha256 /
    bytes / retained / detail 六项足以解释「这份数据是什么、从哪来、请求结束后还在不在」。
    """
    tmpdir = None
    try:
        if data and data.strip():
            text = data.lstrip("\ufeff")
            raw_len = len(text.encode("utf-8"))
            if raw_len > MAX_BODY_BYTES:
                raise HTTPException(status_code=413,
                                    detail="data 字段超过 20MB 上限，请改用 url 或 dataset 参数，或先抽样")
            tmpdir = tempfile.mkdtemp(prefix="aml_svc_")
            path = os.path.join(tmpdir, "upload.csv")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            yield path, {"kind": "upload", "detail": f"内联 CSV 文本（{len(text):,} 字符）",
                         "filename": "inline.csv", "sha256": _sha256_text(text),
                         "bytes": raw_len, "retained": False}
        elif url:
            tmpdir = tempfile.mkdtemp(prefix="aml_svc_")
            yield _download_csv(url, tmpdir)
        else:
            path, info = _dataset_path((dataset or "demo").strip().lower())
            info.update({"filename": os.path.basename(path),
                         "sha256": _sha256_file(path),
                         "bytes": os.path.getsize(path),
                         "retained": True})
            info.setdefault("detail", f"内置数据集 {info.get('resolved', '')}")
            yield path, info
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)


def _build_params(req: ScreenRequest) -> Tuple[Params, Dict[str, Any]]:
    """组装 Params 与 overrides：sensitivity 走预设，其余字段原样覆盖。"""
    overrides: Dict[str, Any] = dict(req.params or {})
    sensitivity = (req.sensitivity or overrides.pop("sensitivity", None) or "").strip().lower()
    if sensitivity:
        overrides["sensitivity"] = sensitivity
    p = Params()
    if req.max_alerts is not None:
        p = Params(max_alerts=max(1, min(int(req.max_alerts), 200)))
    return p, overrides


def _trim_result(result: Dict[str, Any], want_report_markdown: bool,
                 want_transactions: bool) -> Dict[str, Any]:
    """按需裁剪响应体，避免把几 MB 的明细塞进大模型上下文。"""
    trimmed = dict(result)
    alerts = []
    for alert in result.get("alerts", []):
        item = dict(alert)
        if not want_transactions:
            item.pop("transactions", None)
        alerts.append(item)
    trimmed["alerts"] = alerts
    if not want_report_markdown:
        trimmed.pop("report_markdown", None)
    return trimmed


def _elapsed_seconds(t_start: float) -> float:
    """服务端端到端耗时（单调时钟、浮点秒）。

    wall clock（time.time）会被校时/夏令时打断，不能用于计时；perf_counter 单调递增，
    且保留亚秒精度，避免「0.3 秒 / 0.75 秒」这类对比因整数截断而失真。
    """
    return round(time.perf_counter() - t_start, 6)


# ---------------------------------------------------------------- 通用守卫
@app.middleware("http")
async def _limit_request_body(request: Request, call_next):
    raw_length = request.headers.get("content-length")
    if raw_length and raw_length.isdigit() and int(raw_length) > MAX_BODY_BYTES:
        return JSONResponse(
            status_code=413,
            content={"ok": False,
                     "detail": f"请求体 {int(raw_length):,} 字节，超过 20MB 上限；"
                               f"请改用 url / dataset 参数，或先对 CSV 抽样"},
        )
    return await call_next(request)


@app.exception_handler(RequestValidationError)
async def _validation_error_handler(request: Request, exc: RequestValidationError):
    """参数校验失败也返回 400（而不是 FastAPI 默认的 422），便于 FastGPT 统一处理。"""
    messages = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", []) if part != "body")
        messages.append(f"{loc or 'body'}: {err.get('msg')}")
    return JSONResponse(status_code=400,
                        content={"ok": False, "detail": "请求参数校验失败：" + "；".join(messages)})


# ---------------------------------------------------------------- 路由
@app.get("/health", summary="健康检查", description="演示页与运维探活用：返回服务版本与服务器本地时间。")
def health() -> Dict[str, Any]:
    return {"ok": True, "version": APP_VERSION,
            "time": datetime.now().isoformat(sep=" ", timespec="seconds")}


@app.get("/", include_in_schema=False)
def index():
    """返回离线演示页（单文件、无外网依赖）。"""
    if os.path.isfile(WEB_INDEX):
        return FileResponse(WEB_INDEX, media_type="text/html; charset=utf-8")
    return JSONResponse(status_code=404,
                        content={"ok": False, "detail": "演示页缺失：web/index.html 不存在"})


@app.post(
    "/v1/aml/screen",
    operation_id="amlScreen",
    summary="反洗钱异常行为筛查：交易流水 → 可疑账户清单",
    description="对一份零售客户交易流水执行规则+资金图+无监督融合筛查，返回风险分级、规则命中统计、"
                "证据链（每条结论可回溯到具体交易）与 Markdown 报告。数据来源三选一：data（CSV 文本）、"
                "url（CSV 链接）、dataset（内置 demo/stress/full）。单次建议 10 万笔以内，"
                "演示数据约 1 秒返回。",
)
def aml_screen_api(req: ScreenRequest) -> Dict[str, Any]:
    t_request = time.perf_counter()
    try:
        with _prepare_input(req.data, req.url, req.dataset) as (source, source_info):
            params, overrides = _build_params(req)
            result = aml_screen(data=source, overrides=overrides, params=params, write_files=False)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - 对外统一 400，细节原样带出便于排障
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    payload = _trim_result(result, req.want_report_markdown, req.want_transactions)
    payload["input_source"] = source_info
    payload["elapsed_seconds"] = _elapsed_seconds(t_request)
    return payload


@app.post(
    "/v1/aml/explain",
    operation_id="amlExplain",
    summary="单账户证据链展开：为什么会报警、钱从哪来到哪去",
    description="给定筛查结果中的账号，返回该账户的 Markdown 证据链：风险分与命中规则、逐条证据（含金额/时间/对手）、"
                "资金往来路径表、交易明细与核查建议。数据来源需与筛查时一致（data/url/dataset 三选一）。",
)
def aml_explain_api(req: ExplainRequest) -> Dict[str, Any]:
    t_request = time.perf_counter()
    account = (req.account or "").strip()
    if not account:
        raise HTTPException(status_code=400, detail="account 不能为空，请传入筛查返回的 alerts[].account")
    try:
        with _prepare_input(req.data, req.url, req.dataset) as (source, source_info):
            overrides: Dict[str, Any] = {}
            if req.window_hours is not None:
                overrides["window_hours"] = int(req.window_hours)
            max_rows = max(1, min(int(req.max_rows or 40), 500))
            markdown = explain_account(source, account, overrides=overrides,
                                       p=Params(), max_rows=max_rows)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "account": account, "markdown": markdown,
            "max_rows": max_rows, "input_source": source_info,
            "elapsed_seconds": _elapsed_seconds(t_request)}


if __name__ == "__main__":  # 便于 `python3 service/app.py` 直接起服务
    import uvicorn

    uvicorn.run("service.app:app", host="127.0.0.1", port=8077, reload=False)
