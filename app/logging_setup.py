"""Keep the application logger optional during desktop startup."""

try:
    from utils.logger import logger  # type: ignore
except Exception:
    class _Dummy:
        def info(self, *a, **k): print(*a)
        def debug(self, *a, **k): print(*a)
        def warning(self, *a, **k): print(*a)
        def error(self, *a, **k): print(*a)
        def exception(self, *a, **k): print(*a)
    logger = _Dummy()
