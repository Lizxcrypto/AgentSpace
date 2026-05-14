"""Recompile tests/MintToggle.sol → tests/MintToggle.json.

Only needed if you modify the mock contract. The committed JSON already has
the bytecode + ABI for the version of MintToggle.sol in this directory.
"""

from __future__ import annotations

import json
from pathlib import Path

import solcx

HERE = Path(__file__).resolve().parent
SOL_VERSION = "0.8.24"


def main() -> None:
    solcx.install_solc(SOL_VERSION)
    solcx.set_solc_version(SOL_VERSION)
    src = (HERE / "MintToggle.sol").read_text(encoding="utf-8")
    out = solcx.compile_source(
        src, output_values=["abi", "bin"], solc_version=SOL_VERSION
    )
    key = next(k for k in out if k.endswith(":MintToggle"))
    artifact = {"abi": out[key]["abi"], "bytecode": "0x" + out[key]["bin"]}
    (HERE / "MintToggle.json").write_text(json.dumps(artifact, indent=2) + "\n")
    print(f"Wrote {HERE / 'MintToggle.json'} ({len(out[key]['bin'])//2} bytes)")


if __name__ == "__main__":
    main()
