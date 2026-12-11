import os
import psutil
import logging
from typing import Dict, Any

logger = logging.getLogger(__name__)

# Cache process objects by PID để cpu_percent(interval=None) đo chính xác delta giữa các lần gọi
_proc_cache: Dict[int, psutil.Process] = {}

# Khởi tạo baseline cho system CPU & process tree ngay khi import
try:
    psutil.cpu_percent(interval=None)
    _root = psutil.Process(os.getpid())
    _root.cpu_percent(interval=None)
    _proc_cache[_root.pid] = _root
except Exception:
    pass


def _collect_app_process_metrics() -> Dict[str, float]:
    """Đo CPU (%) và RAM (MB/GB) của toàn bộ cây tiến trình thuộc dự án (gồm process chính + worker con)."""
    num_cores = psutil.cpu_count() or 1
    root_pid = os.getpid()

    try:
        root_proc = _proc_cache.get(root_pid)
        if root_proc is None:
            root_proc = psutil.Process(root_pid)
            root_proc.cpu_percent(interval=None)
            _proc_cache[root_pid] = root_proc

        active_pids = {root_pid}
        procs = [root_proc]
        for child in root_proc.children(recursive=True):
            active_pids.add(child.pid)
            cached = _proc_cache.get(child.pid)
            if cached is None:
                try:
                    child.cpu_percent(interval=None)
                    _proc_cache[child.pid] = child
                    cached = child
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            procs.append(cached)

        # Dọn cache các PID đã thoát
        for stale_pid in list(_proc_cache.keys()):
            if stale_pid not in active_pids:
                _proc_cache.pop(stale_pid, None)

        total_cpu_raw = 0.0
        total_rss = 0
        for p in procs:
            try:
                total_cpu_raw += p.cpu_percent(interval=None)
                total_rss += p.memory_info().rss
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        cpu_pct = round(min(100.0, total_cpu_raw / num_cores), 1)
        ram_mb = round(total_rss / (1024 * 1024), 1)
        ram_gb = round(total_rss / (1024 * 1024 * 1024), 2)
        return {
            "cpu_percent": cpu_pct,
            "ram_mb": ram_mb,
            "ram_gb": ram_gb,
        }
    except Exception as e:
        logger.error(f"DiskMonitor: Failed to collect app metrics: {e}")
        return {"cpu_percent": 0.0, "ram_mb": 0.0, "ram_gb": 0.0}


class DiskMonitor:
    """
    Utility to monitor both App-level and Server-wide resources (CPU, RAM, Disk).
    """
    @staticmethod
    def get_system_stats() -> Dict[str, Any]:
        """
        Returns unified metrics split into:
        - app: CPU (% tổng cores) & RAM (MB/GB) của riêng dự án (gồm các worker con)
        - server: CPU (%), RAM (used/total GB, %), Disk free (GB) của toàn server
        """
        try:
            app_stats = _collect_app_process_metrics()

            server_cpu = round(psutil.cpu_percent(interval=None), 1)
            vm = psutil.virtual_memory()
            server_ram_used_gb = round((vm.total - vm.available) / (1024 ** 3), 1)
            server_ram_total_gb = round(vm.total / (1024 ** 3), 1)
            server_ram_percent = round(vm.percent, 1)

            disk = psutil.disk_usage('/')
            disk_free_gb = round(disk.free / (1024 ** 3), 1)

            return {
                "status": "ok",
                # Backward-compatible top-level keys (server-wide CPU & disk, app RAM)
                "cpu_usage_percent": server_cpu,
                "ram_used_mb": round(app_stats["ram_mb"]),
                "disk_free_gb": disk_free_gb,
                # Structured unified metrics
                "app": app_stats,
                "server": {
                    "cpu_percent": server_cpu,
                    "ram_used_gb": server_ram_used_gb,
                    "ram_total_gb": server_ram_total_gb,
                    "ram_percent": server_ram_percent,
                    "disk_free_gb": disk_free_gb,
                },
            }
        except Exception as e:
            logger.error(f"DiskMonitor: Failed to get system stats: {e}")
            return {
                "status": "error",
                "cpu_usage_percent": 0.0,
                "ram_used_mb": 0,
                "disk_free_gb": 0.0,
                "app": {"cpu_percent": 0.0, "ram_mb": 0.0, "ram_gb": 0.0},
                "server": {
                    "cpu_percent": 0.0,
                    "ram_used_gb": 0.0,
                    "ram_total_gb": 0.0,
                    "ram_percent": 0.0,
                    "disk_free_gb": 0.0,
                },
            }
