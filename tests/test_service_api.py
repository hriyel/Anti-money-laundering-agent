"""服务层契约测试（W-05 版本单源 + 浮点耗时；W-06 留痕可解释 + SSRF 防护）。

覆盖工单 W-06 验收要求的八类输入：multipart、JSON、URL、非法协议、私网地址、
重定向到私网、超大文件、引擎异常；并覆盖 W-05 的版本一致性与非整数 elapsed_seconds。

运行：python3 -m unittest discover -s tests
依赖 fastapi + httpx（TestClient 需要）；缺失时整体 skip，绝不伪装通过。
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

try:  # 服务依赖缺失时整组跳过，而不是把导入错误算成通过
    from fastapi.testclient import TestClient

    import aml_lib
    import service.app as svc

    _SERVICE_IMPORT_ERROR = None
except Exception as exc:  # noqa: BLE001
    _SERVICE_IMPORT_ERROR = exc


def _tiny_csv(rows: int = 300) -> str:
    """从基线流水取表头 + 前 N 行，构造可秒级跑完的合法请求体。"""
    path = os.path.join(ROOT, "data", "zh_retail.csv")
    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        body = []
        for row in reader:
            body.append(row)
            if len(body) >= rows:
                break
    out = [",".join(header)]
    out.extend(",".join(r) for r in body)
    return "\n".join(out) + "\n"


class _Handler(BaseHTTPRequestHandler):
    """测试用本地 HTTP 服务：正常 CSV / 超大声明 / 跳转到元数据 / 跳回到环回。"""

    def log_message(self, *args):  # noqa: D102 - 静默，避免污染测试输出
        pass

    def _send(self, code: int, body: bytes = b"", headers: dict | None = None):
        headers = dict(headers or {})
        self.send_response(code)
        for key, value in headers.items():
            self.send_header(key, value)
        if "Content-Length" not in headers:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/data.csv"):
            self._send(200, _tiny_csv().encode("utf-8"),
                       {"Content-Type": "text/csv; charset=utf-8"})
        elif self.path == "/big.csv":
            # 只声明 30MB，不真发 30MB：验证按 Content-Length 先行拦截
            self._send(200, b"x" * 16, {"Content-Type": "text/csv",
                                        "Content-Length": str(30 * 1024 * 1024)})
        elif self.path == "/redir-metadata":
            self._send(302, b"", {"Location": "http://169.254.169.254/latest/meta-data/"})
        elif self.path == "/redir-loopback":
            self._send(302, b"", {"Location": "http://127.0.0.1:1/secret.csv"})
        else:
            self._send(404, b"not found")


class ServiceContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if _SERVICE_IMPORT_ERROR is not None:
            raise unittest.SkipTest(f"service.app 无法导入：{_SERVICE_IMPORT_ERROR!r}")
        cls.client = TestClient(svc.app)
        cls.csv_text = _tiny_csv()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        server = getattr(cls, "server", None)
        if server is not None:
            server.shutdown()
            server.server_close()

    # -------------------------------------------------- W-05 版本单源 / 浮点耗时
    def test_version_comes_from_engine_single_source(self):
        """APP_VERSION 必须等于引擎版本，且源码里不得再出现第二处硬编码版本。"""
        self.assertEqual(svc.APP_VERSION, aml_lib.__version__)
        self.assertRegex(aml_lib.__version__, r"^\d+\.\d+\.\d+$")
        with open(os.path.join(ROOT, "service", "app.py"), encoding="utf-8") as fh:
            source = fh.read()
        self.assertNotIn('APP_VERSION = "1.', source,
                         "service/app.py 仍存在硬编码版本号，版本必须单源读取 aml_lib.__version__")

    def test_health_and_openapi_version_match_engine(self):
        health = self.client.get("/health").json()
        self.assertEqual(health["version"], aml_lib.__version__)
        openapi = self.client.get("/openapi.json").json()
        self.assertEqual(openapi["info"]["version"], aml_lib.__version__)

    def test_elapsed_seconds_is_non_integer_float(self):
        resp = self.client.post("/v1/aml/screen",
                                json={"data": self.csv_text, "want_report_markdown": False})
        self.assertEqual(resp.status_code, 200, resp.text[:400])
        elapsed = resp.json()["elapsed_seconds"]
        self.assertIsInstance(elapsed, float)
        self.assertGreater(elapsed, 0.0)
        self.assertLess(elapsed, 1.0, "小样本请求应在 1 秒内完成，秒级粒度不可测")
        self.assertNotEqual(elapsed, float(int(elapsed)),
                            "elapsed_seconds 仍被整数化，亚秒差异不可测")

    def test_explain_elapsed_seconds_float(self):
        account = self.csv_text.splitlines()[1].split(",")[3]
        resp = self.client.post("/v1/aml/explain",
                                json={"data": self.csv_text, "account": account, "max_rows": 5})
        self.assertEqual(resp.status_code, 200, resp.text[:400])
        self.assertIsInstance(resp.json()["elapsed_seconds"], float)

    # -------------------------------------------------- W-06 留痕（manifest）
    def test_inline_upload_manifest_has_no_deleted_temp_path(self):
        resp = self.client.post("/v1/aml/screen",
                                json={"data": self.csv_text, "want_report_markdown": False})
        self.assertEqual(resp.status_code, 200, resp.text[:400])
        source = resp.json()["input_source"]
        self.assertEqual(source["kind"], "upload")
        self.assertEqual(source["filename"], "inline.csv")
        self.assertEqual(source["sha256"],
                         hashlib.sha256(self.csv_text.encode("utf-8")).hexdigest())
        self.assertFalse(source["retained"], "临时文件请求结束后已删除，retained 必须为 false")
        dumped = json.dumps(source, ensure_ascii=False)
        self.assertNotIn("aml_svc_", dumped)
        for value in source.values():
            if isinstance(value, str):
                self.assertFalse(value.startswith("/tmp/") or value.startswith("/var/folders/"),
                                 f"manifest 记录了临时路径：{value}")

    def test_dataset_manifest_is_retained_and_points_to_existing_file(self):
        with svc._prepare_input(None, None, "demo") as (path, info):
            self.assertTrue(os.path.isfile(path))
            self.assertTrue(info["retained"])
            with open(path, "rb") as fh:
                self.assertEqual(info["sha256"], hashlib.sha256(fh.read()).hexdigest())
            self.assertEqual(info["bytes"], os.path.getsize(path))
            self.assertIn(info["filename"], os.listdir(os.path.join(ROOT, "data")))

    def test_url_download_records_original_name_and_sha256(self):
        with mock.patch.object(svc, "_assert_public_url", return_value=["127.0.0.1"]):
            resp = self.client.post("/v1/aml/screen", json={
                "url": f"http://127.0.0.1:{self.port}/data.csv?sig=abc",
                "want_report_markdown": False,
            })
        self.assertEqual(resp.status_code, 200, resp.text[:400])
        source = resp.json()["input_source"]
        self.assertEqual(source["kind"], "url")
        self.assertEqual(source["filename"], "data.csv", "文件名应取原始 URL 路径，不带签名参数")
        self.assertFalse(source["retained"])
        self.assertEqual(source["bytes"], len(_tiny_csv().encode("utf-8")))
        self.assertNotIn("aml_svc_", json.dumps(source, ensure_ascii=False))

    # -------------------------------------------------- W-06 SSRF 防护
    def test_url_rejects_non_http_scheme(self):
        resp = self.client.post("/v1/aml/screen", json={"url": "file:///etc/passwd"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("http/https", resp.json()["detail"])

    def test_url_blocks_private_loopback_and_metadata(self):
        cases = [
            "http://127.0.0.1:9/a.csv",
            "http://10.0.0.5/a.csv",
            "http://192.168.1.7/a.csv",
            "http://172.16.3.9/a.csv",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]/a.csv",
            "http://100.100.100.200/a.csv",
        ]
        for url in cases:
            with self.subTest(url=url):
                resp = self.client.post("/v1/aml/screen", json={"url": url})
                self.assertEqual(resp.status_code, 400, url)
                detail = resp.json()["detail"]
                self.assertIn("已阻断", detail)
                self.assertRegex(detail, "回环|私网|受限网段|云元数据",
                                 f"{url} 的拦截原因不明确：{detail}")

    def test_each_redirect_hop_is_revalidated(self):
        """首跳到本机放行、次跳指向元数据必须被第二道校验拦下（证明逐跳复检）。"""
        calls = []

        def fake_validate(url):
            calls.append(url)
            if "169.254.169.254" in url:
                raise ValueError(f"url 指向受限目标（云元数据地址），已阻断：{url}")
            return ["127.0.0.1"]

        with mock.patch.object(svc, "_assert_public_url", side_effect=fake_validate):
            resp = self.client.post("/v1/aml/screen", json={
                "url": f"http://127.0.0.1:{self.port}/redir-metadata",
            })
        self.assertEqual(resp.status_code, 400, resp.text[:400])
        self.assertIn("已阻断", resp.json()["detail"])
        self.assertEqual(len(calls), 2, f"重定向未复检，校验调用序列：{calls}")

    def test_redirect_to_loopback_blocked_without_patch(self):
        """不打补丁时，指向本机服务的第一跳就应被拒（回环不可达）。"""
        resp = self.client.post("/v1/aml/screen", json={
            "url": f"http://127.0.0.1:{self.port}/redir-loopback",
        })
        self.assertEqual(resp.status_code, 400)
        self.assertIn("已阻断", resp.json()["detail"])

    def test_url_download_rejects_oversized_body(self):
        with mock.patch.object(svc, "_assert_public_url", return_value=["127.0.0.1"]):
            resp = self.client.post("/v1/aml/screen", json={
                "url": f"http://127.0.0.1:{self.port}/big.csv",
            })
        self.assertEqual(resp.status_code, 400)
        self.assertIn("20MB", resp.json()["detail"])

    def test_blocked_reason_classification(self):
        self.assertIsNone(svc._blocked_reason("93.184.216.34"))
        self.assertIn("云元数据", svc._blocked_reason("169.254.169.254"))
        self.assertRegex(svc._blocked_reason("127.0.0.1"), "回环|受限网段")
        self.assertIsNotNone(svc._blocked_reason("10.1.2.3"))
        self.assertIsNotNone(svc._blocked_reason("::ffff:127.0.0.1"))

    # -------------------------------------------------- 八类输入：其余三类
    def test_multipart_is_rejected_cleanly(self):
        resp = self.client.post("/v1/aml/screen",
                                files={"file": ("x.csv", b"a,b\n1,2\n", "text/csv")})
        self.assertIn(resp.status_code, (400, 415),
                      "服务不提供 multipart 上传，必须干净拒绝而不是 500")
        self.assertFalse(resp.json()["ok"])

    def test_malformed_json_is_rejected_cleanly(self):
        resp = self.client.post("/v1/aml/screen", content=b"{not json",
                                headers={"Content-Type": "application/json"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("校验失败", resp.json()["detail"])

    def test_engine_exception_maps_to_400(self):
        def boom(**kwargs):
            raise RuntimeError("引擎内部错误（测试注入）")

        with mock.patch.object(svc, "aml_screen", side_effect=boom):
            resp = self.client.post("/v1/aml/screen", json={"data": self.csv_text})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("引擎内部错误（测试注入）", resp.json()["detail"])


if __name__ == "__main__":
    unittest.main()
