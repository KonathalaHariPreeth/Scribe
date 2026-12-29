# Development Guide

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
ruff check src tests
ruff format --check src tests
mypy src tests
pytest tests/unit -v
python -m build --wheel
~~~
