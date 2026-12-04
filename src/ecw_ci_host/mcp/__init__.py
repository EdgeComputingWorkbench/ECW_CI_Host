"""Optional MCP server (``ecw-mcp``): coding agents request hardware runs that a person approves in ECW.

Needs the ``mcp`` extra: ``python -m pip install ".[mcp]"`` in this repository. The rest of the package
does not use it.
"""

import argparse
import sys


def main(argv=None):
    argparse.ArgumentParser(
        prog="ecw-mcp",
        description="MCP server over stdio for coding agents. Configure it with ECW_API_KEY, ECW_BACKEND_URL, "
                    "ECW_MCP_BUILD_DIRS and, for Production only, ECW_MCP_ALLOW_PRODUCTION=1.",
        epilog="Setup and tools: docs/MCP.md.",
    ).parse_args(argv)
    try:
        from .server import serve
    except ModuleNotFoundError as error:
        if not error.name or error.name.split(".")[0] not in {"mcp", "pydantic"}:
            raise
        print('ecw-mcp: install the MCP extra first: python -m pip install ".[mcp]" in the ECW_CI_Host repository',
              file=sys.stderr)
        return 2
    return serve()
