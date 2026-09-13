"""统一日志配置 - 控制台输出 + 滚动文件持久化"""
import logging
from logging.handlers import RotatingFileHandler

from backend.paths import LOG_DIR

LOG_FILE = LOG_DIR / "app.log"

FMT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"


class _AccessLogFilter(logging.Filter):
    """过滤高频轮询接口的 uvicorn 访问日志，避免刷屏 CMD（如挑货状态轮询）"""

    _IGNORED_PATHS = ("/api/pick/status",)

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return not any(p in msg for p in self._IGNORED_PATHS)


def setup_logging() -> None:
    """配置根日志器（控制台 + 文件），每个模块用 logging.getLogger(__name__) 即可继承"""
    root = logging.getLogger()
    if root.handlers:
        return

    root.setLevel(logging.DEBUG)
    formatter = logging.Formatter(FMT, datefmt="%H:%M:%S")

    # 控制台输出
    console = logging.StreamHandler()
    console.setLevel(logging.DEBUG)
    console.setFormatter(formatter)
    root.addHandler(console)

    # 滚动文件输出（5MB x 5 个备份）
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
        root.info("日志系统初始化完成，文件: %s", LOG_FILE)
    except OSError as e:
        root.warning("日志文件初始化失败，仅控制台输出: %s", e)

    # 过滤高频轮询接口的访问日志（uvicorn.access logger 由 uvicorn 使用，
    # 提前创建并挂 Filter，uvicorn 启动后对其配置的 handler 同样生效）
    uvicorn_access = logging.getLogger("uvicorn.access")
    uvicorn_access.addFilter(_AccessLogFilter())


setup_logging()
