#!/usr/bin/env python3
"""Menú interactivo en consola para iniciar y cerrar el Backend y Frontend de Cuna Inteligente."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import IO, Dict, List, Optional

from run import (
    BACKEND_CSPROJ,
    FRONTEND_DIR,
    REPO_ROOT,
    build_runtime_env,
    ensure_frontend_dependencies,
    is_port_in_use,
    resolve_executable,
    wait_for_http,
)


LOGS_DIR = REPO_ROOT / "logs"
REQUIRED_PORTS = (5080, 9000, 5173)


class ServiceManager:
    """Administra el ciclo de vida del backend (.NET) y frontend (Vite/React)."""

    def __init__(self) -> None:
        self.env: Dict[str, str] = build_runtime_env()
        self.backend_proc: Optional[subprocess.Popen[str]] = None
        self.frontend_proc: Optional[subprocess.Popen[str]] = None
        self.log_handles: List[IO[str]] = []

    def _resolve_dotnet_8(self) -> Optional[str]:
        """Busca un ejecutable `dotnet` que tenga instalado el runtime de .NET 8."""
        candidates: List[str] = []

        # 1. Priorizar el PATH original del sistema antes de los ajustes de build_runtime_env().
        sys_dotnet = shutil.which("dotnet", path=os.environ.get("PATH"))
        if sys_dotnet:
            candidates.append(sys_dotnet)

        env_dotnet = resolve_executable("dotnet", self.env)
        if env_dotnet:
            candidates.append(env_dotnet)

        if os.name == "nt":
            for env_var in ("ProgramFiles(x86)", "ProgramFiles"):
                base = os.environ.get(env_var)
                if base:
                    candidates.append(str(Path(base) / "dotnet" / "dotnet.exe"))
        else:
            candidates.append(str(Path.home() / ".dotnet" / "dotnet"))

        seen: set[str] = set()
        unique_candidates: List[str] = []
        for item in candidates:
            norm = os.path.normcase(os.path.abspath(item))
            if norm not in seen and Path(item).is_file():
                seen.add(norm)
                unique_candidates.append(item)

        for candidate in unique_candidates:
            try:
                res = subprocess.run(
                    [candidate, "--list-runtimes"],
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    check=False,
                )
                output = res.stdout or ""
                if "Microsoft.AspNetCore.App 8." in output or "Microsoft.NETCore.App 8." in output:
                    dotnet_dir = str(Path(candidate).parent)
                    path_sep = ";" if os.name == "nt" else ":"
                    current_path = self.env.get("PATH", "")
                    self.env["PATH"] = path_sep.join([dotnet_dir] + ([current_path] if current_path else []))
                    if os.name == "nt" and "(x86)" in dotnet_dir:
                        self.env["DOTNET_ROOT(x86)"] = dotnet_dir
                        self.env.pop("DOTNET_ROOT", None)
                    else:
                        self.env["DOTNET_ROOT"] = dotnet_dir
                    return candidate
            except Exception:
                continue

        return unique_candidates[0] if unique_candidates else None

    def is_running(self) -> bool:
        """Indica si alguno de los dos servicios sigue en ejecución."""
        backend_alive = self.backend_proc is not None and self.backend_proc.poll() is None
        frontend_alive = self.frontend_proc is not None and self.frontend_proc.poll() is None
        return backend_alive or frontend_alive

    def _spawn_with_log(
        self,
        cmd: List[str],
        cwd: Path,
        log_path: Path,
    ) -> subprocess.Popen[str]:
        """Inicia un proceso en su propio grupo de procesos guardando su salida en un archivo."""
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        log_file = log_path.open("w", encoding="utf-8", errors="replace")
        self.log_handles.append(log_file)

        kwargs: Dict[str, object] = {
            "cwd": str(cwd),
            "env": self.env,
            "stdout": log_file,
            "stderr": subprocess.STDOUT,
            "text": True,
        }
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True

        return subprocess.Popen(cmd, **kwargs)  # type: ignore[arg-type]

    def _print_log_tail(self, log_path: Path, lines: int = 15) -> None:
        """Muestra las últimas líneas de un log si ocurrió un error al arrancar."""
        if not log_path.is_file():
            return
        content = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        if not content:
            return
        print(f"\n--- Últimas líneas de {log_path.name} ---")
        for line in content[-lines:]:
            print(f"  {line}")
        print("-" * 40)

    def _close_log_handles(self) -> None:
        """Cierra los archivos de log abiertos."""
        for handle in self.log_handles:
            try:
                handle.flush()
                handle.close()
            except Exception:
                pass
        self.log_handles.clear()

    def _graceful_stop(self, proc: Optional[subprocess.Popen[str]], name: str) -> None:
        """Intenta cerrar un proceso de forma ordenada antes de forzar su cierre."""
        if proc is None or proc.poll() is not None:
            return

        print(f"  -> Cerrando {name}...")
        try:
            if os.name == "nt":
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                os.killpg(proc.pid, signal.SIGTERM)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass

        try:
            proc.wait(timeout=5.0)
            return
        except subprocess.TimeoutExpired:
            pass

        print(f"  -> {name} tardó en responder; finalizando árbol de procesos...")
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            else:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def start_services(self) -> None:
        """Enciende el backend (.NET) y el frontend (React/Vite)."""
        if self.is_running():
            print("\n[AVISO] Los servicios ya están encendidos.")
            return

        busy_ports = [port for port in REQUIRED_PORTS if is_port_in_use(port)]
        if busy_ports:
            print(
                f"\n[ERROR] Los puertos {busy_ports} ya están ocupados por otro proceso. "
                "Ciérralos antes de iniciar."
            )
            return

        dotnet_bin = self._resolve_dotnet_8()
        npm_bin = resolve_executable("npm", self.env)
        if not dotnet_bin:
            print("\n[ERROR] No se encontró el SDK de .NET 8 (`dotnet`).")
            return
        if not npm_bin:
            print("\n[ERROR] No se encontró `npm` / Node.js.")
            return

        if ensure_frontend_dependencies(npm_bin, self.env) != 0:
            print("\n[ERROR] Falló `npm install` en `frontend/`.")
            return

        backend_log = LOGS_DIR / "backend.log"
        frontend_log = LOGS_DIR / "frontend.log"

        print("\n==> Iniciando Backend (.NET)...")
        backend_cmd = [dotnet_bin, "run", "--project", str(BACKEND_CSPROJ)]
        if os.name == "nt" and "(x86)" in str(Path(dotnet_bin).parent):
            backend_cmd.append("-p:UseAppHost=false")

        self.backend_proc = self._spawn_with_log(
            backend_cmd,
            cwd=REPO_ROOT,
            log_path=backend_log,
        )

        if not wait_for_http(
            ["http://127.0.0.1:5080/health", "http://localhost:5080/health"],
            self.backend_proc,
            timeout_s=60.0,
        ):
            print("[ERROR] El backend no respondió en http://localhost:5080/health.")
            self._print_log_tail(backend_log)
            self._cleanup_failed_start()
            return

        print("==> Iniciando Frontend (React + Vite)...")
        self.frontend_proc = self._spawn_with_log(
            [npm_bin, "run", "dev"],
            cwd=FRONTEND_DIR,
            log_path=frontend_log,
        )

        if not wait_for_http(
            ["http://localhost:5173", "http://127.0.0.1:5173", "http://[::1]:5173"],
            self.frontend_proc,
            timeout_s=30.0,
        ):
            print("[ERROR] El frontend no respondió en http://localhost:5173.")
            self._print_log_tail(frontend_log)
            self._cleanup_failed_start()
            return

        print("\n[OK] Backend y Frontend encendidos correctamente:")
        print("     Web UI:     http://localhost:5173")
        print("     API Health: http://localhost:5080/health")
        print(f"     Logs:       {backend_log.relative_to(REPO_ROOT)} y {frontend_log.relative_to(REPO_ROOT)}")

    def _cleanup_failed_start(self) -> None:
        """Limpia procesos y archivos de log si falla el arranque de algún servicio."""
        self._graceful_stop(self.frontend_proc, "Frontend")
        self._graceful_stop(self.backend_proc, "Backend")
        self.frontend_proc = None
        self.backend_proc = None
        self._close_log_handles()

    def stop_services(self) -> None:
        """Cierra de manera segura el frontend y el backend."""
        if not self.is_running():
            self.backend_proc = None
            self.frontend_proc = None
            self._close_log_handles()
            print("\n[AVISO] No hay servicios activos iniciados desde este menú.")
            return

        print("\n==> Cerrando Backend y Frontend de manera segura...")
        self._graceful_stop(self.frontend_proc, "Frontend")
        self._graceful_stop(self.backend_proc, "Backend")
        self.frontend_proc = None
        self.backend_proc = None
        self._close_log_handles()
        print("[OK] Backend y Frontend cerrados correctamente.")


def print_menu(running: bool) -> None:
    """Muestra las opciones disponibles en consola."""
    status_label = "ACTIVOS" if running else "DETENIDOS"
    print("\n" + "=" * 46)
    print(f"  CUNA INTELIGENTE — CONTROL ({status_label})")
    print("=" * 46)
    print("  1) Encender backend y frontend")
    print("  2) Cerrar backend y frontend de manera segura")
    print("  3) Cerrar este programa")
    print("=" * 46)


def main() -> int:
    manager = ServiceManager()

    try:
        while True:
            print_menu(manager.is_running())
            try:
                choice = input("Elige una opción (1, 2 o 3): ").strip()
            except EOFError:
                choice = "3"

            if choice == "1":
                manager.start_services()
            elif choice == "2":
                manager.stop_services()
            elif choice == "3":
                if manager.is_running():
                    manager.stop_services()
                print("\nHasta luego.")
                return 0
            else:
                print("\n[AVISO] Opción no válida. Por favor escribe 1, 2 o 3.")
    except KeyboardInterrupt:
        print("\n\n[AVISO] Interrupción detectada (Ctrl+C).")
        if manager.is_running():
            manager.stop_services()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
