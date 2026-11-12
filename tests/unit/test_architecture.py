import logging

from importlinter.cli import lint_imports


def test_import_contracts_kept() -> None:
    enabled = [
        logger
        for logger in logging.Logger.manager.loggerDict.values()
        if isinstance(logger, logging.Logger) and not logger.disabled
    ]
    try:
        # contracts live in pyproject.toml under [tool.importlinter]; failures print the import
        # chain
        assert lint_imports(no_logo=True, no_cache=True) == 0
    finally:
        # lint_imports configures logging with dictConfig, which disables every existing logger
        # it doesn't name; later tests read app logs through caplog
        for logger in enabled:
            logger.disabled = False
