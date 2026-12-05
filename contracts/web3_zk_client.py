"""
Week 3 - Web3.py client for TuniSovereignLedger.sol  (Track 2: PharmaSovereign-TN)

* Real deployment + real transactions (no more simulated tx hashes):
    - Foundry Anvil (docker compose service `anvil-blockchain`, ChainID 31337)
    - or a free public testnet (Polygon Amoy 80002 / Arbitrum Sepolia 421614) via WEB3_RPC_URL
    - or, when no node is reachable AND WEB3_ALLOW_EMBEDDED_EVM=1 (default), an in-process py-evm chain
      (eth-tester).  It runs the *same compiled bytecode*, so tests and offline demos exercise the real
      contract logic.  The network label says "Embedded-EVM" so it can never be mistaken for Anvil.
* Zero-knowledge flavoured privacy: only a salted SHA-256 commitment + public inputs (governorate,
  allocated units, quota) go on-chain.  The private witness and the per-receipt random salt stay off-chain
  (see ZKOpeningSecret in Django) and let an auditor open the commitment later: `verify_opening()`.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from web3 import Web3
from web3.exceptions import ContractLogicError

try:  # the embedded chain raises its own exception type for reverts
    from eth_tester.exceptions import TransactionFailed
    _REVERTS = (ContractLogicError, TransactionFailed)
except ImportError:  # pragma: no cover
    _REVERTS = (ContractLogicError,)

import sys as _sys
_sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
try:
    import env_loader  # noqa: F401  (loads .env / .env.local from the project root)
except ImportError:  # pragma: no cover
    pass

log = logging.getLogger("tunisovereign.ledger")

CONTRACTS_DIR = Path(__file__).resolve().parent
ARTIFACT_PATH = CONTRACTS_DIR / "artifacts" / "TuniSovereignLedger.json"
DEPLOYMENT_PATH = CONTRACTS_DIR / "deployment.json"

# Public, well-known Anvil dev account #0 (NEVER use it on a real network).
ANVIL_DEV_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"

KNOWN_NETWORKS = {
    31337: "Foundry-Anvil-31337",
    80002: "Polygon-Amoy-80002",
    421614: "Arbitrum-Sepolia-421614",
    1337: "Embedded-EVM-1337",
}


class ChainUnavailable(RuntimeError):
    """No blockchain node could be reached."""


class LedgerRejected(RuntimeError):
    """The smart contract reverted (e.g. 'Quota breach rejected by smart contract')."""


# ----------------------------------------------------------------------------- commitments (off-chain)
def build_zk_salted_commitment(node_code: str, approved_units: float, max_quota: float,
                               salt: str = "tunisovereign-zk-2026") -> str:
    """Week 1/2 helper kept for backward compatibility (range check + salted SHA-256)."""
    if approved_units > max_quota:
        raise ValueError(f"ZK Range Constraint Violated: approved_units ({approved_units}) > max_quota ({max_quota})")
    witness = f"{node_code}|{approved_units:.2f}|{max_quota:.2f}|{salt}"
    return "0x" + hashlib.sha256(witness.encode("utf-8")).hexdigest()


def new_salt() -> str:
    """Fresh 256-bit random salt (hex).  A constant salt would let anyone brute-force small unit counts."""
    return secrets.token_hex(32)


def commit(witness: str, salt: str) -> str:
    return "0x" + hashlib.sha256(f"{witness}|{salt}".encode("utf-8")).hexdigest()


def verify_opening(commitment: str, witness: str, salt: str) -> bool:
    """Auditor-side check: does (witness, salt) open the on-chain commitment?"""
    return secrets.compare_digest(commit(witness, salt).lower(), commitment.lower())


# ----------------------------------------------------------------------------- artifact helpers
def load_artifact() -> Dict[str, Any]:
    """ABI + bytecode. Produced by contracts/compile_contract.py (solc 0.8.24) and committed to the repo."""
    if not ARTIFACT_PATH.exists():
        from contracts.compile_contract import compile_contract  # lazy: needs py-solc-x + network
        compile_contract()
    return json.loads(ARTIFACT_PATH.read_text())


def _read_deployments() -> Dict[str, str]:
    try:
        return json.loads(DEPLOYMENT_PATH.read_text())
    except (OSError, ValueError):
        return {}


def _write_deployment(chain_id: int, address: str) -> None:
    data = _read_deployments()
    data[str(chain_id)] = address
    try:
        DEPLOYMENT_PATH.write_text(json.dumps(data, indent=2))
    except OSError:  # read-only filesystem: not fatal
        log.warning("Could not persist %s", DEPLOYMENT_PATH)


# ----------------------------------------------------------------------------- the client
class LedgerClient:
    """Deploys (once) and talks to TuniSovereignLedger through Web3.py."""

    def __init__(self, rpc_url: Optional[str] = None, private_key: Optional[str] = None,
                 contract_address: Optional[str] = None, allow_embedded: Optional[bool] = None,
                 connect_timeout: float = 3.0):
        self.rpc_url = rpc_url if rpc_url is not None else os.getenv("WEB3_RPC_URL", "http://localhost:8545")
        self.private_key = private_key or os.getenv("AGENT_PRIVATE_KEY") or ANVIL_DEV_KEY
        self.configured_address = contract_address or os.getenv("CONTRACT_ADDRESS") or ""
        if allow_embedded is None:
            allow_embedded = os.getenv("WEB3_ALLOW_EMBEDDED_EVM", "1").lower() in ("1", "true", "yes")
        self.is_embedded = False
        self.w3 = self._connect(allow_embedded, connect_timeout)
        self.account = self.w3.eth.account.from_key(self.private_key)
        if self.is_embedded:
            self._fund_embedded_account()
        self.chain_id = int(self.w3.eth.chain_id)
        self.network_name = KNOWN_NETWORKS.get(self.chain_id, f"EVM-{self.chain_id}")
        if self.is_embedded:
            self.network_name = "Embedded-EVM-1337"
        self._artifact = load_artifact()
        self.contract = None
        self._lock = threading.RLock()  # serialises nonce usage across gunicorn/gRPC threads

    # -- connection --------------------------------------------------------------------------
    def _connect(self, allow_embedded: bool, timeout: float) -> Web3:
        if self.rpc_url:
            try:
                w3 = Web3(Web3.HTTPProvider(self.rpc_url, request_kwargs={"timeout": timeout}))
                if w3.is_connected():
                    return w3
            except Exception as exc:  # pragma: no cover - defensive
                log.warning("RPC %s not usable: %s", self.rpc_url, exc)
        if not allow_embedded:
            raise ChainUnavailable(f"No EVM node reachable at {self.rpc_url!r} and embedded EVM disabled.")
        from web3 import EthereumTesterProvider
        self.is_embedded = True
        log.warning("Using the in-process Embedded-EVM (eth-tester): start Anvil for the real chain.")
        return Web3(EthereumTesterProvider())

    def _fund_embedded_account(self) -> None:
        if self.w3.eth.get_balance(self.account.address) == 0:
            self.w3.eth.send_transaction({"from": self.w3.eth.accounts[0], "to": self.account.address,
                                          "value": Web3.to_wei(1000, "ether")})

    # -- transactions ------------------------------------------------------------------------
    def _send(self, tx: Dict[str, Any]):
        tx = dict(tx)
        tx.setdefault("from", self.account.address)
        tx["nonce"] = self.w3.eth.get_transaction_count(self.account.address)
        tx["chainId"] = self.chain_id
        if "gas" not in tx:
            tx["gas"] = int(self.w3.eth.estimate_gas(tx) * 1.2) + 10_000
        latest = self.w3.eth.get_block("latest")
        base_fee = latest.get("baseFeePerGas")
        if base_fee is not None:
            prio = Web3.to_wei(1, "gwei")
            tx["maxPriorityFeePerGas"] = prio
            tx["maxFeePerGas"] = int(base_fee) * 2 + prio
        else:
            tx["gasPrice"] = self.w3.eth.gas_price
        signed = self.account.sign_transaction(tx)
        tx_hash = self.w3.eth.send_raw_transaction(signed.raw_transaction)
        return self.w3.eth.wait_for_transaction_receipt(tx_hash, timeout=60)

    # -- deployment --------------------------------------------------------------------------
    def _has_code(self, address: str) -> bool:
        try:
            return bool(address) and Web3.is_address(address) and \
                len(self.w3.eth.get_code(Web3.to_checksum_address(address))) > 0
        except Exception:
            return False

    def ensure_deployed(self) -> str:
        """Reuse CONTRACT_ADDRESS / deployment.json when code exists on this chain, else deploy."""
        if self.contract is not None:
            return self.contract.address
        candidates = [self.configured_address, _read_deployments().get(str(self.chain_id), "")]
        for addr in candidates:
            if self._has_code(addr):
                self.contract = self.w3.eth.contract(address=Web3.to_checksum_address(addr),
                                                     abi=self._artifact["abi"])
                return self.contract.address
        factory = self.w3.eth.contract(abi=self._artifact["abi"], bytecode=self._artifact["bytecode"])
        receipt = self._send(factory.constructor().build_transaction({"from": self.account.address}))
        if receipt["status"] != 1:
            raise RuntimeError("Contract deployment reverted")
        address = receipt["contractAddress"]
        self.contract = self.w3.eth.contract(address=address, abi=self._artifact["abi"])
        if not self.is_embedded:
            _write_deployment(self.chain_id, address)
        log.info("TuniSovereignLedger deployed at %s on %s", address, self.network_name)
        return address

    # -- anchoring ---------------------------------------------------------------------------
    @staticmethod
    def _b32(commitment_hash: str) -> bytes:
        raw = bytes.fromhex(commitment_hash[2:] if commitment_hash.startswith("0x") else commitment_hash)
        if len(raw) != 32:
            raise ValueError("Commitment must be 32 bytes (SHA-256).")
        return raw

    def is_anchored(self, commitment_hash: str) -> bool:
        self.ensure_deployed()
        return bool(self.contract.functions.isAnchored(self._b32(commitment_hash)).call())

    def find_anchor_tx(self, commitment_hash: str) -> Optional[Dict[str, Any]]:
        """Recover tx/block of an already anchored commitment from the SettlementAnchored event."""
        self.ensure_deployed()
        logs = self.contract.events.SettlementAnchored.get_logs(
            from_block=0, argument_filters={"zkCommitmentHash": self._b32(commitment_hash)})
        if not logs:
            return None
        ev = logs[-1]
        return {"tx_hash": ev["transactionHash"].to_0x_hex(), "block_number": int(ev["blockNumber"])}

    def anchor(self, commitment_hash: str, governorate: str, agent_thread_id: str,
               allocated_units: int, max_quota_units: int) -> Dict[str, Any]:
        """Send anchorZKSettlement(); returns the on-chain receipt data. Idempotent per commitment."""
        with self._lock:
            return self._anchor(commitment_hash, governorate, agent_thread_id, allocated_units, max_quota_units)

    def _anchor(self, commitment_hash, governorate, agent_thread_id, allocated_units, max_quota_units):
        self.ensure_deployed()
        key = self._b32(commitment_hash)
        if self.contract.functions.isAnchored(key).call():
            found = self.find_anchor_tx(commitment_hash) or {"tx_hash": "", "block_number": 0}
            return {**found, "already_anchored": True, **self._meta()}
        fn = self.contract.functions.anchorZKSettlement(key, governorate, agent_thread_id,
                                                        int(allocated_units), int(max_quota_units))
        try:
            fn.call({"from": self.account.address})  # surfaces the revert reason before spending gas
            receipt = self._send(fn.build_transaction({"from": self.account.address}))
        except _REVERTS as exc:
            raise LedgerRejected(str(exc)) from exc
        if receipt["status"] != 1:
            raise LedgerRejected("Transaction reverted on-chain")
        return {"tx_hash": receipt["transactionHash"].to_0x_hex(), "block_number": int(receipt["blockNumber"]),
                "gas_used": int(receipt["gasUsed"]), "already_anchored": False, **self._meta()}

    def verify(self, commitment_hash: str) -> Dict[str, Any]:
        """Read the settlement back from the chain (what the dashboard's ZK verifier panel shows)."""
        self.ensure_deployed()
        s = self.contract.functions.settlements(self._b32(commitment_hash)).call()
        anchored = s[5] != 0
        return {
            "anchored": anchored,
            "governorate": s[1] if anchored else None,
            "agent_thread_id": s[2] if anchored else None,
            "allocated_units": s[3] if anchored else None,
            "max_quota_units": s[4] if anchored else None,
            "timestamp": s[5] if anchored else None,
            "quota_respected": bool(anchored and s[3] <= s[4]),
            **self._meta(),
        }

    def settlement_count(self) -> int:
        self.ensure_deployed()
        return int(self.contract.functions.settlementCount().call())

    def _meta(self) -> Dict[str, Any]:
        return {"network": self.network_name, "chain_id": self.chain_id,
                "contract_address": self.contract.address if self.contract else "",
                "is_embedded_evm": self.is_embedded}


_client: Optional[LedgerClient] = None


def get_ledger_client(refresh: bool = False) -> LedgerClient:
    """Process-wide singleton (one Web3 connection / nonce manager per process)."""
    global _client
    if _client is None or refresh:
        _client = LedgerClient()
        _client.ensure_deployed()
    return _client


# ----------------------------------------------------------------------------- legacy entry point
def anchor_commitment_on_anvil(node_code: str, governorate: str, agent_thread_id: str,
                               approved_units: float, max_quota: float) -> dict:
    """Week 1/2 signature, now backed by a *real* transaction."""
    commitment = build_zk_salted_commitment(node_code, approved_units, max_quota)
    client = get_ledger_client()
    res = client.anchor(commitment, governorate, agent_thread_id, int(approved_units), int(max_quota))
    return {
        "zk_commitment_hash": commitment, "tx_hash": res["tx_hash"], "block_number": res["block_number"],
        "network": res["network"],
        "public_inputs": {"governorate": governorate, "approved_units": approved_units, "max_quota": max_quota,
                          "range_proof_valid": approved_units <= max_quota},
    }


if __name__ == "__main__":
    c = get_ledger_client()
    print(f"Network: {c.network_name} | contract: {c.contract.address}")
    print("Anchored:", anchor_commitment_on_anvil("CN-TUN-FRIDGE-01", "Tunis", "demo-thread", 500, 8000))
    print("Settlements on-chain:", c.settlement_count())
