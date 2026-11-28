"""
Compile contracts/TuniSovereignLedger.sol with py-solc-x (solc 0.8.24) and write
contracts/artifacts/TuniSovereignLedger.json (ABI + bytecode).

The repo already ships the compiled artifact, so this is only needed after editing the .sol file:
    python contracts/compile_contract.py
(Needs internet access once, to download the solc binary from binaries.soliditylang.org.)
Alternative without py-solc-x:  forge build  (Foundry) and copy abi/bytecode into the artifact.
"""
import json
from pathlib import Path

SOLC_VERSION = "0.8.24"
HERE = Path(__file__).resolve().parent
SOURCE = HERE / "TuniSovereignLedger.sol"
ARTIFACT = HERE / "artifacts" / "TuniSovereignLedger.json"


def compile_contract() -> dict:
    import solcx
    solcx.install_solc(SOLC_VERSION)
    out = solcx.compile_standard({
        "language": "Solidity",
        "sources": {SOURCE.name: {"content": SOURCE.read_text()}},
        "settings": {"evmVersion": "paris", "optimizer": {"enabled": True, "runs": 200},
                     "outputSelection": {"*": {"*": ["abi", "evm.bytecode.object"]}}},
    }, solc_version=SOLC_VERSION)
    c = out["contracts"][SOURCE.name]["TuniSovereignLedger"]
    artifact = {"abi": c["abi"], "bytecode": "0x" + c["evm"]["bytecode"]["object"],
                "compiler": f"solc-{SOLC_VERSION}"}
    ARTIFACT.parent.mkdir(exist_ok=True)
    ARTIFACT.write_text(json.dumps(artifact, indent=2))
    return artifact


if __name__ == "__main__":
    a = compile_contract()
    print(f"Compiled {SOURCE.name}: {len(a['bytecode']) // 2 - 1} bytes -> {ARTIFACT}")
