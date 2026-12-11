"""Shared test setup for atlas/tests.

Two kinds of tests:
  - unit tests (the default): no .env, no database, no model. Always safe.
  - integration tests, marked @pytest.mark.integration: they read the
    layered settings (the root .env) and connect to LOCAL Docker SQL Server
    or the Neon dev branch. Run them yourself:

      atlas/.venv/bin/python -m pytest atlas/tests -m "not integration"   # unit only
      atlas/.venv/bin/python -m pytest atlas/tests -m integration -v      # integration only
"""


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "integration: reads the root .env and connects to local SQL Server or the Neon dev branch")
