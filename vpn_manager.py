"""OpenVPN process runner and management interface client."""

import os
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Optional


RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR", f"/tmp/openvpn-gui-{os.getuid()}"))
LOG_FILE = RUNTIME_DIR / "openvpn.log"
PID_FILE = RUNTIME_DIR / "openvpn.pid"
MGMT_PORT_FILE = RUNTIME_DIR / "mgmt.port"
MGMT_PASS_FILE = RUNTIME_DIR / "mgmt.pass"
AUTH_FILE = RUNTIME_DIR / "auth.txt"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _ensure_runtime_dir() -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(RUNTIME_DIR, 0o700)


class OpenVPNManager:
    """Manages an OpenVPN connection without keeping a terminal open."""

    def __init__(
        self,
        on_status: Callable[[str, str], None],
        on_log: Callable[[str], None],
    ) -> None:
        self.on_status = on_status
        self.on_log = on_log
        self._stop_monitor = threading.Event()
        self._monitor_thread: Optional[threading.Thread] = None
        self._log_pos = 0
        self._connected_since: Optional[float] = None

    def is_running(self) -> bool:
        """Check if an OpenVPN process managed by this app is currently running."""
        if not PID_FILE.exists():
            return False
        try:
            pid = int(PID_FILE.read_text().strip())
            os.kill(pid, 0)
            return True
        except PermissionError:
            # Process exists and is owned by root
            return True
        except (ValueError, ProcessLookupError, OSError):
            return False

    def connect(self, ovpn_path: str, username: str, password: str) -> None:
        """Start OpenVPN in daemon mode via pkexec."""
        if self.is_running():
            self.on_log("[app] Já existe uma conexão OpenVPN em execução.\n")
            return

        _ensure_runtime_dir()

        # Write credentials to a 0600 temporary file
        AUTH_FILE.write_text(f"{username}\n{password}\n", encoding="utf-8")
        os.chmod(AUTH_FILE, 0o600)

        # Write management password and port
        mgmt_port = _find_free_port()
        mgmt_pass = os.urandom(16).hex()
        MGMT_PASS_FILE.write_text(f"{mgmt_pass}\n", encoding="utf-8")
        os.chmod(MGMT_PASS_FILE, 0o600)
        MGMT_PORT_FILE.write_text(str(mgmt_port), encoding="utf-8")
        os.chmod(MGMT_PORT_FILE, 0o600)

        # Reset log file
        LOG_FILE.write_text("", encoding="utf-8")
        os.chmod(LOG_FILE, 0o644)
        self._log_pos = 0
        self._connected_since = None

        ovpn_dir = str(Path(ovpn_path).resolve().parent)

        cmd = [
            "pkexec",
            "/usr/sbin/openvpn",
            "--config",
            ovpn_path,
            "--cd",
            ovpn_dir,
            "--auth-user-pass",
            str(AUTH_FILE),
            "--auth-nocache",
            "--writepid",
            str(PID_FILE),
            "--log",
            str(LOG_FILE),
            "--management",
            "127.0.0.1",
            str(mgmt_port),
            str(MGMT_PASS_FILE),
            "--daemon",
            "openvpn-gui",
        ]

        self.on_status("connecting", "Solicitando permissão e conectando...")
        self.on_log(f"[app] Iniciando OpenVPN com {Path(ovpn_path).name}...\n")

        def _launch() -> None:
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    check=False,
                )

                if proc.returncode != 0:
                    self._cleanup_auth_file()
                    err = proc.stderr.strip() or proc.stdout.strip() or f"Código {proc.returncode}"
                    if proc.returncode in (126, 127):
                        self.on_status("disconnected", "Autenticação de administrador cancelada.")
                    else:
                        self.on_status("error", f"Falha ao iniciar: {err}")
                    self.on_log(f"[app] Erro ao iniciar OpenVPN: {err}\n")
                    return

                self.start_monitoring()
            except Exception as exc:
                self._cleanup_auth_file()
                self.on_status("error", f"Erro inesperado: {exc}")
                self.on_log(f"[app] Exceção: {exc}\n")

        threading.Thread(target=_launch, daemon=True).start()

    def disconnect(self) -> None:
        """Disconnect the running OpenVPN daemon gracefully."""
        self.on_status("disconnecting", "Desconectando...")
        self.on_log("[app] Encerrando conexão OpenVPN...\n")

        def _stop() -> None:
            stopped = self._send_mgmt_sigterm()
            if not stopped and PID_FILE.exists():
                try:
                    pid = PID_FILE.read_text().strip()
                    subprocess.run(["pkexec", "kill", "-TERM", pid], check=False)
                except Exception as exc:
                    self.on_log(f"[app] Erro ao encerrar processo: {exc}\n")

            # Wait briefly for process exit
            for _ in range(20):
                if not self.is_running():
                    break
                time.sleep(0.25)

            self._cleanup_runtime_files()
            self._connected_since = None
            self.on_status("disconnected", "Desconectado")

        threading.Thread(target=_stop, daemon=True).start()

    def _send_mgmt_sigterm(self) -> bool:
        """Connect to OpenVPN management port and send SIGTERM."""
        if not MGMT_PORT_FILE.exists() or not MGMT_PASS_FILE.exists():
            return False
        try:
            port = int(MGMT_PORT_FILE.read_text().strip())
            password = MGMT_PASS_FILE.read_text().strip()
            with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
                sock.recv(1024)  # ENTER PASSWORD:
                sock.sendall(f"{password}\n".encode("utf-8"))
                time.sleep(0.1)
                sock.recv(1024)  # SUCCESS: password entered
                sock.sendall(b"signal SIGTERM\n")
                time.sleep(0.1)
                sock.sendall(b"quit\n")
            return True
        except OSError:
            return False

    def start_monitoring(self) -> None:
        """Start background thread tailing logs and checking process state."""
        if self._monitor_thread and self._monitor_thread.is_alive():
            return
        self._stop_monitor.clear()
        self._monitor_thread = threading.Thread(target=self._monitor_loop, daemon=True)
        self._monitor_thread.start()

    def stop_monitoring(self) -> None:
        self._stop_monitor.set()

    def _monitor_loop(self) -> None:
        last_state = None
        while not self._stop_monitor.is_set():
            self._read_new_logs()

            if not self.is_running():
                self._cleanup_auth_file()
                if last_state != "disconnected":
                    self._connected_since = None
                    self.on_status("disconnected", "Desconectado")
                    last_state = "disconnected"
                break

            state = self._infer_state_from_log()
            if state == "connected":
                self._cleanup_auth_file()
                if self._connected_since is None:
                    self._connected_since = time.time()
                if last_state != "connected":
                    self.on_status("connected", "Conectado")
                    last_state = "connected"
            elif state == "auth_failed":
                if last_state != "error":
                    self.on_status("error", "Falha de autenticação (usuário/senha inválidos)")
                    last_state = "error"
            elif last_state is None:
                self.on_status("connecting", "Conectando...")
                last_state = "connecting"

            time.sleep(0.6)

    def _read_new_logs(self) -> None:
        if not LOG_FILE.exists():
            return
        try:
            with LOG_FILE.open("r", encoding="utf-8", errors="replace") as f:
                f.seek(self._log_pos)
                chunk = f.read()
                self._log_pos = f.tell()
            if chunk:
                self.on_log(chunk)
        except OSError:
            pass

    def _infer_state_from_log(self) -> str:
        if not LOG_FILE.exists():
            return "connecting"
        try:
            text = LOG_FILE.read_text(encoding="utf-8", errors="replace")
            if "AUTH_FAILED" in text:
                return "auth_failed"
            if "Initialization Sequence Completed" in text:
                return "connected"
            return "connecting"
        except OSError:
            return "connecting"

    def get_uptime_str(self) -> str:
        if self._connected_since is None:
            return ""
        elapsed = int(time.time() - self._connected_since)
        hours, rem = divmod(elapsed, 3600)
        mins, secs = divmod(rem, 60)
        return f"{hours:02d}:{mins:02d}:{secs:02d}"

    @staticmethod
    def _cleanup_auth_file() -> None:
        try:
            if AUTH_FILE.exists():
                AUTH_FILE.unlink()
        except OSError:
            pass

    @staticmethod
    def _cleanup_runtime_files() -> None:
        for f in (AUTH_FILE, PID_FILE, MGMT_PORT_FILE, MGMT_PASS_FILE):
            try:
                if f.exists():
                    f.unlink()
            except OSError:
                pass
