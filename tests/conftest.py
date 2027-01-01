import os

import docker_ops
import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--image",
        action="store",
        default=os.environ.get("HBD_TEST_IMAGE", "localhost/here-be-dragons:latest"),
        help="Docker image reference to verify in post-build tests.",
    )
    parser.addoption(
        "--variant",
        action="store",
        choices=docker_ops.PYTHON_VARIANTS,
        default=os.environ.get("HBD_TEST_VARIANT", "latest"),
        help="Image variant whose expected versions are loaded from versions.env.",
    )
