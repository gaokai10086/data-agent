"""
================================================================================
脚本名称：问数平台全栈一键启动器 (带端口冲突自动清理) 🚀
脚本路径：start_all.py
================================================================================
"""
import atexit
import signal
import subprocess
import sys
import time
import webbrowser
from urllib.error import URLError
from urllib.request import urlopen

processes: list[subprocess.Popen] = []


def free_port(port: int):
    """如果端口被残留进程占用，自动强制杀掉释放"""
    try:
        # lsof -ti :port 可以直接拿到占用该端口的所有 PID
        res = subprocess.run(["lsof", "-ti", f":{port}"], capture_output=True, text=True)
        pids = res.stdout.strip().split()
        if pids:
            print(f"⚠️ 检测到端口 {port} 被旧进程占用 (PID: {pids})，正在自动释放...")
            for pid in pids:
                subprocess.run(["kill", "-9", pid], capture_output=True)
            time.sleep(1)
            print(f"✅ 端口 {port} 已成功清理！")
    except Exception as e:
        # 非 Unix 系统或命令未找到时跳过
        pass


def terminate_all_processes():
    """清理并安全杀死所有子进程"""
    for proc in processes:
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                proc.kill()


def signal_handler(sig, frame):
    terminate_all_processes()
    sys.exit(0)


def wait_for_service(
    proc: subprocess.Popen,
    health_url: str,
    service_name: str,
    timeout: float = 45.0,
) -> bool:
    """等待服务真正开始监听；子进程提前退出时给出可见错误。"""
    deadline = time.monotonic() + timeout
    last_error = "未知错误"

    while time.monotonic() < deadline:
        if proc.poll() is not None:
            print(
                f"❌ {service_name}进程已退出（退出码: {proc.returncode}），"
                "请检查上方日志。"
            )
            return False
        try:
            with urlopen(health_url, timeout=1) as response:
                if response.status < 500:
                    return True
        except (OSError, URLError) as exc:
            last_error = str(exc)
        time.sleep(1)

    print(f"❌ {service_name}在 {timeout:.0f} 秒内未就绪（{last_error}）。")
    return False


def run_metadata_sync(python_executable: str) -> bool:
    """启动前执行元数据巡检与索引同步；失败时禁止继续启动应用。"""
    print("🚀 开始元数据巡检与知识索引同步...")
    try:
        result = subprocess.run(
            [python_executable, "-m", "app.scripts.sync_metadata_and_indexes"],
            check=False,
        )
    except Exception as exc:
        print(f"❌ 元数据同步子进程启动失败：{exc}")
        return False
    if result.returncode != 0:
        print(f"❌ 元数据同步失败（退出码 {result.returncode}），禁止继续启动应用。")
        return False
    return True


def open_browser(url: str) -> None:
    """服务就绪后尝试用系统默认浏览器打开页面；无 GUI 环境时仅提示 URL。"""
    try:
        if webbrowser.open(url, new=2):
            print(f"🌐 已在浏览器打开: {url}")
        else:
            print(f"🌐 未能自动打开浏览器，请手动访问: {url}")
    except Exception as exc:
        print(f"🌐 自动打开浏览器失败（{exc}），请手动访问: {url}")


def main():
    atexit.register(terminate_all_processes)
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    # 1. 启动前主动扫描并清理 8000 和 8501 端口，防止端口冲突
    free_port(8000)
    free_port(8501)

    python_executable = sys.executable

    # 0. 元数据巡检与索引增量同步；同步失败不允许启动应用。
    if not run_metadata_sync(python_executable):
        sys.exit(1)

    # 1. 启动后端 FastAPI (Uvicorn)
    backend_cmd = [
        python_executable,
        "-m", "uvicorn",
        "main:app",
        "--host", "0.0.0.0",
        "--port", "8000",
        "--reload",
        "--log-level", "warning",
    ]
    backend_proc = subprocess.Popen(
        backend_cmd,
        stdout=sys.stdout,
        stderr=sys.stderr,
        shell=False
    )
    processes.append(backend_proc)
    print("后端进程已启动，正在等待依赖和 FastAPI 完成初始化...")

    if not wait_for_service(
        backend_proc,
        "http://127.0.0.1:8000/docs",
        "后端服务",
    ):
        terminate_all_processes()
        sys.exit(1)

    print("后端服务已启动，URL: http://localhost:8000")

    # 2. 启动前端 Web UI (Streamlit)
    frontend_cmd = [
        python_executable,
        "-m", "streamlit",
        "run",
        "web_ui.py",
        "--server.port", "8501",
        "--server.address", "0.0.0.0",
        # 一键启动时没有交互式输入，必须跳过 Streamlit 首次运行邮箱提示。
        "--server.headless", "true",
        "--browser.gatherUsageStats", "false",
        "--logger.level", "error",
    ]
    frontend_proc = subprocess.Popen(
        frontend_cmd,
        # 不要吞掉绑定失败、依赖导入失败等关键错误；同时避免子进程阻塞等待输入。
        stdin=subprocess.DEVNULL,
        stdout=sys.stdout,
        stderr=sys.stderr,
        shell=False
    )
    processes.append(frontend_proc)

    if not wait_for_service(
        frontend_proc,
        "http://127.0.0.1:8501/_stcore/health",
        "前端服务",
    ):
        terminate_all_processes()
        sys.exit(1)

    print("前端服务已启动，URL: http://localhost:8501")
    print("前端服务已启动，Network URL: http://172.16.104.27:8501")
    print("运行时环境已加载（MySQL、Elasticsearch、Qdrant、Embedding）")
    print("AI Agentic BI 智能问数平台已启动，访问地址: http://localhost:8501")
    open_browser("http://localhost:8501")

    while True:
        for proc in processes:
            return_code = proc.poll()
            if return_code is not None:
                print(f"⚠️ 检测到子进程意外退出，退出码: {return_code}")
                terminate_all_processes()
                sys.exit(return_code)
        time.sleep(1)


if __name__ == '__main__':
    main()
