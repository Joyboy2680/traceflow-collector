"""ตัวจัดการ Mobile Server ในตัว (Embedded FastAPI + Uvicorn) สำหรับโปรแกรม Desktop

เมื่อเปิด TraceFlowCollector.exe ระบบจะเปิด Mobile Server ในพื้นหลังให้อัตโนมัติ
เพื่อให้แอปมือถือ (TraceFlow Mobile APK) หรือเว็บเบราว์เซอร์บนมือถือเชื่อมต่อผ่าน LAN ได้ทันที
โดยไม่ต้องเปิดหน้าต่างคำสั่งหรือติดตั้ง Python แยก
"""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path
from typing import Any

from core import config
import web_server


def _check_port_free(host: str, port: int) -> bool:
    """ตรวจสอบเบื้องต้นว่าพอร์ตยังว่างอยู่หรือไม่"""
    bind_host = "0.0.0.0" if host in ("", "0.0.0.0") else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((bind_host, port))
            return True
        except OSError:
            return False


class EmbeddedMobileServer:
    """รัน FastAPI Mobile Server บน Background Thread อย่างปลอดภัย (รองรับ PyInstaller --windowed)"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._server: Any = None
        self._state: web_server.ServerState | None = None

        self.host: str = "0.0.0.0"
        self.port: int = 8000
        self.use_https: bool = True
        self.scheme: str = "https"
        self.lan_ip: str = web_server.detect_lan_ip()
        self.data_dir: Path = config.APP_DIR / "mobile_data"

        self._starting: bool = False
        self._error: str = ""
        self._pending_creds: tuple[str, str] | None = None

    @property
    def is_running(self) -> bool:
        with self._lock:
            t = self._thread
            srv = self._server
            return bool(t and t.is_alive() and srv is not None and getattr(srv, "started", False))

    @property
    def is_starting(self) -> bool:
        with self._lock:
            return self._starting and bool(self._thread and self._thread.is_alive())

    def sync_creds(self, username: str | None, password: str | None) -> None:
        """ซิงก์บัญชีที่ล็อกอินบนหน้าจอ Desktop ให้มือถือใช้งานต่อได้ทันที"""
        with self._lock:
            self._pending_creds = (username, password) if (username and password) else None
            state = self._state
        if state is not None:
            state.sync_credentials(username, password)

    def start(
        self,
        *,
        host: str = "0.0.0.0",
        port: int = 8000,
        use_https: bool = True,
        data_dir: str | Path | None = None,
        creds: tuple[str, str] | None = None,
        wait: bool = False,
        wait_timeout: float = 5.0,
    ) -> bool:
        """เริ่มทำงาน Mobile Server ในพื้นหลัง"""
        self.stop()

        target_dir = Path(data_dir) if data_dir else (config.APP_DIR / "mobile_data")
        target_dir.mkdir(parents=True, exist_ok=True)
        lan_ip = web_server.detect_lan_ip()

        with self._lock:
            self.host = host
            self.port = int(port)
            self.use_https = bool(use_https)
            self.lan_ip = lan_ip
            self.data_dir = target_dir
            self._error = ""
            if creds is not None:
                self._pending_creds = creds if (creds[0] and creds[1]) else None

        if not _check_port_free(host, self.port):
            with self._lock:
                self._error = f"พอร์ต {self.port} ถูกใช้งานอยู่แล้ว (อาจมีเซิร์ฟเวอร์เปิดอยู่แล้ว)"
                self._starting = False
            return False

        ssl_kwargs: dict[str, Any] = {}
        actual_scheme = "http"
        https_fallback_note = ""
        if self.use_https:
            try:
                cert_path, key_path = web_server.ensure_self_signed_cert(target_dir / "ssl", lan_ip)
                ssl_kwargs["ssl_certfile"] = str(cert_path)
                ssl_kwargs["ssl_keyfile"] = str(key_path)
                actual_scheme = "https"
            except Exception as exc:
                https_fallback_note = f"ไม่สามารถเปิด HTTPS ({exc}) — สลับเป็น HTTP อัตโนมัติ"
                actual_scheme = "http"

        try:
            import uvicorn

            fastapi_app = web_server.create_app(data_dir=target_dir)
            state: web_server.ServerState = fastapi_app.state.tf
            if self._pending_creds:
                state.sync_credentials(*self._pending_creds)
            if https_fallback_note:
                state.add_log(https_fallback_note, "warn")
            state.add_log(
                f"เริ่ม Mobile Server ({actual_scheme.upper()}) ที่ {actual_scheme}://{lan_ip}:{self.port}",
                "ok",
            )

            # log_config=None และ access_log=False จำเป็นสำหรับ PyInstaller --windowed
            # (ซึ่ง sys.stdout / sys.stderr เป็น None) เพื่อไม่ให้ uvicorn ล่มตอนตั้งค่า logger
            uv_cfg = uvicorn.Config(
                fastapi_app,
                host=host,
                port=self.port,
                http="h11",
                loop="asyncio",
                lifespan="on",
                log_config=None,
                access_log=False,
                timeout_keep_alive=30,
                **ssl_kwargs,
            )
            server = uvicorn.Server(uv_cfg)
            server.install_signal_handlers = lambda: None  # ทำงานบน background thread
        except Exception as exc:
            with self._lock:
                self._error = f"เริ่มต้น Mobile Server ไม่สำเร็จ: {exc}"
                self._starting = False
            return False

        def _runner() -> None:
            try:
                server.run()
            except BaseException as exc:  # noqa: BLE001
                with self._lock:
                    self._error = f"เซิร์ฟเวอร์หยุดทำงาน: {exc}"
            finally:
                with self._lock:
                    self._starting = False

        thread = threading.Thread(target=_runner, name="TraceFlowMobileServer", daemon=True)
        with self._lock:
            self.scheme = actual_scheme
            self._state = state
            self._server = server
            self._thread = thread
            self._starting = True
        thread.start()

        if wait:
            deadline = time.monotonic() + wait_timeout
            while time.monotonic() < deadline:
                if self.is_running:
                    with self._lock:
                        self._starting = False
                    return True
                if not thread.is_alive():
                    with self._lock:
                        self._starting = False
                        if not self._error:
                            self._error = "เซิร์ฟเวอร์ปิดตัวลงระหว่างเริ่มต้น"
                    return False
                time.sleep(0.05)
            return self.is_running

        return True

    def stop(self, timeout: float = 3.0) -> None:
        """หยุด Mobile Server และคืนพอร์ตอย่างเรียบร้อย"""
        with self._lock:
            server = self._server
            thread = self._thread
            state = self._state
            self._starting = False

        if server is not None:
            server.should_exit = True
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        if state is not None:
            try:
                state.close()
            except Exception:
                pass

        with self._lock:
            self._server = None
            self._thread = None
            self._state = None

    def status(self) -> dict[str, Any]:
        """คืนสถานะปัจจุบันของ Mobile Server สำหรับแสดงบน UI"""
        with self._lock:
            running = self.is_running
            starting = self.is_starting and not running
            scheme = self.scheme
            lan_ip = self.lan_ip
            port = self.port
            data_dir = str(self.data_dir)
            error = self._error
            state = self._state

        url = f"{scheme}://{lan_ip}:{port}"
        local_url = f"{scheme}://127.0.0.1:{port}"
        logged_in_user = None
        batch_count = 0
        mode = "mock"
        logs: list[dict[str, Any]] = []
        auto_running = False
        search_running = False

        if state is not None:
            with state.lock:
                logged_in_user = state.logged_in_user
                batch_count = len(state.batch_numbers)
                mode = state.site_cfg.get("mode", "mock")
                search_running = bool(state.job.get("running"))
                auto_running = bool(state.auto_job.get("running"))
                # รวม Log ล่าสุดของทั้งฝั่ง Tracking และ Auto SIIX
                merged = list(state.job.get("logs", [])) + list(state.auto_job.get("logs", []))
                logs = merged[-60:]

        return {
            "running": running,
            "starting": starting,
            "url": url,
            "local_url": local_url,
            "lan_ip": lan_ip,
            "port": port,
            "scheme": scheme,
            "use_https": self.use_https,
            "data_dir": data_dir,
            "error": error,
            "logged_in_user": logged_in_user,
            "batch_count": batch_count,
            "mode": mode,
            "search_running": search_running,
            "auto_running": auto_running,
            "logs": logs,
        }
