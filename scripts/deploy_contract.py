"""
Deploy TuniSovereignLedger.sol with Web3.py (Foundry Anvil / Polygon Amoy / Arbitrum Sepolia) and print the address.

    python scripts/deploy_contract.py            # waits for the node, deploys once, writes contracts/deployment.json
    python scripts/deploy_contract.py --verify 0x<commitment>   # read a settlement back from the chain

On a fresh Anvil the first deployment of dev account #0 always lands at
0x5FbDB2315678afecb367f032d93F642f64180aa3 (= CONTRACT_ADDRESS in .env.example).
For a public testnet set WEB3_RPC_URL + AGENT_PRIVATE_KEY (a funded *test* wallet - never a real one).
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from contracts.web3_zk_client import ChainUnavailable, LedgerClient  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wait", type=int, default=60, help="seconds to wait for the RPC node")
    ap.add_argument("--verify", metavar="COMMITMENT", help="print the on-chain settlement of a commitment hash")
    args = ap.parse_args()

    deadline, client = time.time() + args.wait, None
    while client is None:
        try:
            client = LedgerClient()
        except ChainUnavailable as exc:
            if time.time() > deadline:
                print(f"[deploy] {exc}", file=sys.stderr)
                return 1
            print("[deploy] waiting for the blockchain node...", flush=True)
            time.sleep(2)

    address = client.ensure_deployed()
    print(f"[deploy] network={client.network_name} chain_id={client.chain_id} contract={address} "
          f"settlements={client.settlement_count()}")
    if client.is_embedded:
        print("[deploy] WARNING: no RPC node reachable - this used the in-process embedded EVM (nothing persists).")
    if args.verify:
        print(client.verify(args.verify))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
