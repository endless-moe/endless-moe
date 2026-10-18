from importlinter.cli import lint_imports


def test_import_contracts_kept() -> None:
    # contracts live in pyproject.toml under [tool.importlinter]; failures print the import chain
    assert lint_imports(no_logo=True, no_cache=True) == 0
