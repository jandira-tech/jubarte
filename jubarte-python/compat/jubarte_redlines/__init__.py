# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
#
# SPDX-License-Identifier: Apache-2.0

"""Former import name of ``jubarte`` (PyPI ``jubarte-docx``).

Every name is ``jubarte``'s own object: ``jubarte_redlines.compare_documents
is jubarte.compare_documents``. The submodules (``models``, ``document``,
``mcp_server``, ``_native``) are ``jubarte``'s modules under this name.
"""

import sys as _sys

from jubarte import *  # noqa: F403
from jubarte import __all__, __version__  # noqa: F401

# The star import has loaded jubarte; a name it does not export (a private
# helper, a submodule) is looked up on that one module object.
_jubarte = _sys.modules["jubarte"]


def __getattr__(name: str) -> object:
    return getattr(_jubarte, name)
