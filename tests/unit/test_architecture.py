import logging

from importlinter.cli import lint_imports


def test_import_contracts_kept() -> None:
    enabled = [
        logger
        for logger in logging.Logger.manager.loggerDict.values()
        if isinstance(logger, logging.Logger) and not logger.disabled
    ]
    try:
        # the contracts are in pyproject.toml under [tool.importlinter]
        assert lint_imports(no_logo=True, no_cache=True) == 0
    finally:
        # lint_imports sets up logging in a way that disables the existing loggers. later tests need
        # them to read app logs with caplog
        for logger in enabled:
            logger.disabled = False
