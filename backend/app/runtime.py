"""Process-level facts that configuration code needs, independent of how the process was started."""
import os
import sys


def is_test_process() -> bool:
    """True under pytest or with NEXORA_TEST_MODE=1.

    pytest imports itself before collecting any test module, so this holds during
    collection and even with `--noconftest`. The app itself never imports pytest.
    """
    return os.getenv("NEXORA_TEST_MODE") == "1" or "pytest" in sys.modules or "_pytest" in sys.modules


def live_llm_tests_allowed() -> bool:
    return os.getenv("RUN_LIVE_LLM_TESTS") == "1"
