"""Test configuration shared by all tests."""
import logging

import pytest


@pytest.fixture(autouse=True)
def _reset_jcufar_logger():
    """setup_logging() reconfigures a global logger; do not let one test leak into the next."""
    yield
    logger = logging.getLogger("jcufar")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass
    logger.propagate = True
    logger.setLevel(logging.NOTSET)
