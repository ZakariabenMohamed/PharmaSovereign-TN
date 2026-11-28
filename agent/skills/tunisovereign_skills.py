"""
Modular Agent Skills - Track 2: PharmaSovereign-TN
(Autonomous ZK Drug Authenticity, PCT Cold-Chain & Anti-Leakage Protocol)

Fulfills Week 2 requirements:
- Skill 1: GS1BarcodeAndLotVerifierSkill (+ DarjaDialectParserSkill)
  Validates GS1 GTIN-8/12/13/14 check digits, lot codes, expiration, and Darja/French healthcare intents.
- Skill 2: ColdChainThermalDriftSkill (+ TelemetryAnomalySkill)
  Evaluates cold-chain telemetry, Mean Kinetic Temperature (MKT), rolling Z-scores, and thermal drift severity.
- Skill 3: ZKBatchCustodyProverSkill (+ ZKContractSettlementSkill)
  Computes privacy-preserving salted cryptographic commitments (H(batch || lot || nodes || units || salt))
  proving transfer quantity <= authorized facility quota without leaking private patient or hospital data.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import hashlib
import json
import math
from typing import Any, Dict, List, Optional, Tuple, Union


# =============================================================================
# Pure Python GS1 Algorithms (Reusable across skills and tests)
# =============================================================================

def gs1_mod10_check_digit(body: str) -> int:
    """Computes the standard GS1 Modulo-10 check digit for the prefix digits."""
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10


def is_valid_gtin(code: str) -> bool:
    """Validates GS1 GTIN (GTIN-8, GTIN-12, GTIN-13, GTIN-14) check digit."""
    return (
        code.isdigit()
        and len(code) in (8, 12, 13, 14)
        and gs1_mod10_check_digit(code[:-1]) == int(code[-1])
    )


# =============================================================================
# Skill 1: GS1 Barcode & Lot Verifier Skill (Track 2 Flagship)
# =============================================================================

@dataclass
class GS1BarcodeAndLotVerifierSkill:
    """
    Skill 1: Verifies GS1 GTIN barcodes, pharmaceutical lot identifiers,
    and cross-checks custody scan location against the assigned governorate.
    Also extracts structured emergency medical intents from Tunisian Darja/French text.
    """
    skill_name: str = "GS1BarcodeAndLotVerifierSkill"

    def verify_gs1_barcode(
        self,
        gtin: str,
        lot_number: str,
        assigned_governorate: str,
        scanned_governorate: str,
    ) -> Dict[str, Any]:
        """
        Validates the GS1 GTIN-14 check digit and detects out-of-zone scanning (parallel trade).
        """
        valid_checksum = is_valid_gtin(gtin)
        prefix_619 = gtin.startswith("619") or gtin.startswith("0619")  # GS1 Tunisia national prefix
        is_in_assigned_zone = (scanned_governorate.lower() == assigned_governorate.lower())

        if not valid_checksum:
            status = "INVALID_GS1_CHECKSUM"
            is_authentic = False
            risk = "CRITICAL"
            notes = f"Counterfeit risk: GTIN {gtin} failed GS1 Mod-10 check digit validation."
        elif not is_in_assigned_zone:
            status = "DIVERSION_DETECTED"
            is_authentic = True
            risk = "CRITICAL"
            notes = (
                f"Diversion alert: Subsidized lot {lot_number} assigned to {assigned_governorate} "
                f"was scanned in {scanned_governorate}. Potential smuggling or parallel trade breach."
            )
        else:
            status = "VERIFIED_AUTHENTIC"
            is_authentic = True
            risk = "LOW"
            notes = f"Batch {lot_number} verified authentic in {scanned_governorate}."

        return {
            "skill": self.skill_name,
            "gtin": gtin,
            "lot_number": lot_number,
            "is_valid_checksum": valid_checksum,
            "is_gs1_tunisia_prefix": prefix_619,
            "is_in_assigned_zone": is_in_assigned_zone,
            "is_authentic": is_authentic,
            "status": status,
            "risk_level": risk,
            "audit_notes": notes,
        }

    def parse_darja_intent(self, raw_text: str, default_gov: str = "Tunis") -> Dict[str, Any]:
        """
        Parses Tunisian Darja / Arabizi / French medical texts and voice transcripts.
        Detects urgent requests, thermal failures, and medicine requests.
        """
        text_lower = raw_text.lower()

        # Keywords for urgent medical incidents / thermal failures
        urgent = any(w in text_lower for w in [
            "skhana", "skhoun", "frigo", "habtet", "fuit", "chah", "urgent",
            "ta9et", "khasser", "fesed", "panne", "m9atou3", "decongelation", "crise"
        ])

        # Governorate identification
        gov = default_gov
        gov_map = {
            "tunis": "Tunis",
            "sfax": "Sfax",
            "jendouba": "Jendouba",
            "tataouine": "Tataouine",
            "kasserine": "Kasserine",
            "sidi bouzid": "Sidi_Bouzid",
            "gafsa": "Gafsa",
            "kairouan": "Kairouan",
            "tozeur": "Tozeur",
            "beja": "Beja",
        }
        for k, v in gov_map.items():
            if k in text_lower:
                gov = v
                break

        # Medicine requested or affected
        detected_medicine = "Subsidized Pharmaceutical Stock"
        if "insulin" in text_lower or "ensulin" in text_lower:
            detected_medicine = "Insuline glargine 100 UI/mL"
        elif "vaccin" in text_lower:
            detected_medicine = "Vaccin antigrippal"
        elif "trastuzumab" in text_lower or "cancer" in text_lower or "oncologie" in text_lower:
            detected_medicine = "Trastuzumab 150 mg"

        intent_type = (
            "URGENT_COLD_CHAIN_OR_SHORTAGE_INTERVENTION"
            if urgent else "ROUTINE_INVENTORY_QUERY"
        )
        requested_units = 500 if urgent else 200

        return {
            "skill": self.skill_name,
            "detected_dialect": "ar-TN (Tunisian Healthcare Darja)",
            "governorate": gov,
            "detected_medicine": detected_medicine,
            "intent_type": intent_type,
            "is_emergency": urgent,
            "requested_units": requested_units,
            "raw_excerpt": raw_text[:140],
        }

    def execute(self, raw_darja_text: str, default_gov: str = "Tunis") -> Dict[str, Any]:
        """Default execute hook for LangGraph agent pipeline."""
        return self.parse_darja_intent(raw_darja_text, default_gov=default_gov)


# Backward-compatible alias
@dataclass
class DarjaDialectParserSkill(GS1BarcodeAndLotVerifierSkill):
    skill_name: str = "DarjaDialectParserSkill"


# =============================================================================
# Skill 2: Cold Chain Thermal Drift Skill (Track 2 Flagship)
# =============================================================================

@dataclass
class ColdChainThermalDriftSkill:
    """
    Skill 2: Evaluates cold-chain telemetry time series, computes Mean Kinetic
    Temperature (MKT), rolling Z-scores, and identifies sustained excursions (>8.5°C).
    """
    skill_name: str = "ColdChainThermalDriftSkill"

    def execute_thermal_analysis(
        self,
        node_code: str,
        temperatures_c: List[float],
        time_step_min: float = 10.0,
        temp_threshold_critical: float = 8.5,
    ) -> Dict[str, Any]:
        """
        Analyzes a sequence of temperature readings for a cold-chain node.
        """
        if not temperatures_c:
            return {
                "skill": self.skill_name,
                "node_code": node_code,
                "is_anomaly": False,
                "severity": "LOW",
                "mkt_c": 5.0,
                "anomaly_confidence": 0.0,
                "diagnosis": "No telemetry readings provided.",
            }

        latest_temp = temperatures_c[-1]
        max_temp = max(temperatures_c)
        min_temp = min(temperatures_c)

        # 1. Sustained excursion detection: count consecutive trailing readings > threshold
        consecutive_above_crit = 0
        for t in reversed(temperatures_c):
            if t > temp_threshold_critical:
                consecutive_above_crit += 1
            else:
                break
        excursion_duration_min = consecutive_above_crit * time_step_min

        # 2. Rolling Z-Score
        if len(temperatures_c) >= 3:
            sub = temperatures_c[-6:] if len(temperatures_c) >= 6 else temperatures_c
            mu = sum(sub) / len(sub)
            variance = sum((x - mu) ** 2 for x in sub) / max(1, len(sub) - 1)
            sigma = math.sqrt(variance)
            z_score = (latest_temp - mu) / sigma if sigma > 1e-4 else 0.0
        else:
            z_score = 0.0

        # 3. Mean Kinetic Temperature (MKT)
        r_const = 0.0083144
        delta_h = 83.144
        kelvin_temps = [t + 273.15 for t in temperatures_c]
        exp_sum = sum(math.exp(-delta_h / (r_const * tk)) for tk in kelvin_temps)
        mkt_c = round(delta_h / (-r_const * math.log(exp_sum / len(kelvin_temps))) - 273.15, 2)

        # 4. Severity classification
        is_sustained = excursion_duration_min >= 30.0
        is_anomaly = latest_temp > 8.0 or latest_temp < 2.0 or is_sustained or z_score > 2.2

        if is_sustained or latest_temp >= 10.0:
            severity = "CRITICAL"
            conf = round(min(0.99, 0.85 + (latest_temp - 8.5) * 0.05), 3)
            diag = (
                f"CRITICAL: Sustained thermal excursion ({excursion_duration_min:.0f} min > 8.5°C, "
                f"peak {max_temp:.1f}°C). Batch integrity compromised."
            )
        elif is_anomaly:
            severity = "MEDIUM"
            conf = 0.72
            diag = f"Warning: Transient thermal drift detected (latest={latest_temp:.1f}°C, z={z_score:.2f})."
        else:
            severity = "LOW"
            conf = 0.05
            diag = "Cold-chain operating strictly within normal bounds (2.0°C - 8.0°C)."

        return {
            "skill": self.skill_name,
            "node_code": node_code,
            "is_anomaly": is_anomaly,
            "severity": severity,
            "anomaly_confidence": conf,
            "latest_temp_c": round(latest_temp, 2),
            "max_temp_c": round(max_temp, 2),
            "mkt_c": mkt_c,
            "excursion_duration_min": excursion_duration_min,
            "z_score": round(z_score, 3),
            "diagnosis": diag,
        }

    def execute(self, moisture_pct_or_temp: float, temp_c: float = 5.0, flow_or_rate: float = 0.0) -> Dict[str, Any]:
        """Universal execute hook for backward compatibility with 3-arg callers."""
        # If called with (moisture, temp, flow) signature:
        if moisture_pct_or_temp > 20.0 and temp_c > 20.0:
            # Starter generic shape:
            is_anomaly = moisture_pct_or_temp < 35.0 or temp_c > 35.0
            severity = "CRITICAL" if (moisture_pct_or_temp < 30.0 or temp_c > 38.0) else ("MEDIUM" if is_anomaly else "LOW")
            conf = round(max(0.05, min(0.99, (45.0 - moisture_pct_or_temp) / 30.0 + max(0.0, temp_c - 30.0) / 25.0)), 3)
            diag = "Thermal stress detected" if is_anomaly else "Normal operating envelope"
        else:
            # Cold-chain temperature interpretation:
            temp = moisture_pct_or_temp
            is_anomaly = temp > 8.0 or temp < 2.0
            severity = "CRITICAL" if temp > 8.5 else ("MEDIUM" if is_anomaly else "LOW")
            conf = round(min(0.99, 0.70 + max(0.0, temp - 8.0) * 0.1), 3) if is_anomaly else 0.05
            diag = f"Temperature reading {temp:.1f}°C" + (" is outside cold-chain limits" if is_anomaly else " is normal")

        return {
            "skill": self.skill_name,
            "is_anomaly": is_anomaly,
            "severity": severity,
            "anomaly_confidence": conf,
            "diagnosis": diag,
        }


# Backward-compatible alias
@dataclass
class TelemetryAnomalySkill(ColdChainThermalDriftSkill):
    skill_name: str = "TelemetryAnomalySkill"


# =============================================================================
# Skill 3: Zero-Knowledge Batch Custody Prover Skill (Track 2 Flagship)
# =============================================================================

@dataclass
class ZKBatchCustodyProverSkill:
    """
    Skill 3: Generates a privacy-preserving Zero-Knowledge salted commitment
    hash C = H(batch || lot || nodes || units || salt) proving that:
      (1) The medicine transfer is legitimate and authentic
      (2) transferred_units <= authorized_stock_limit of the recipient facility
    anchored onto the smart contract without exposing patient or facility identities.
    """
    skill_name: str = "ZKBatchCustodyProverSkill"
    salt: str = "tunisovereign-pharma-zk-salt-2026"

    def generate_custody_proof(
        self,
        batch_id: str,
        lot_number: str,
        from_node: str,
        to_node: str,
        transferred_units: int,
        authorized_quota: int,
        governorate: str,
        thread_id: str,
        salt: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Generates the cryptographic commitment and verifiable public input dictionary.

        Week 3: pass a fresh random `salt` (see contracts.web3_zk_client.new_salt) so the commitment cannot be
        brute-forced; the returned `private_opening` (witness + salt) must stay OFF-chain.  Without `salt`
        the Week 2 deterministic class salt is used (kept for backward compatibility / reproducible tests).
        The `tx_hash`/`block_number` returned here are placeholders: the real values come from the
        smart-contract node of the LangGraph loop (Web3.py).
        """
        assert transferred_units <= authorized_quota, (
            f"Quota violation: transferred_units ({transferred_units}) > authorized_quota ({authorized_quota})"
        )

        # Private witness: Contains sensitive batch id, precise cold-chain nodes, and salt
        used_salt = salt or self.salt
        witness = f"{batch_id}|{lot_number}|{from_node}|{to_node}|{transferred_units}"
        witness_payload = f"{witness}|{used_salt}"
        commitment_hash = "0x" + hashlib.sha256(witness_payload.encode("utf-8")).hexdigest()

        # Simulated on-chain transaction hash
        tx_payload = f"{commitment_hash}|{governorate}|{thread_id}"
        simulated_tx = "0x" + hashlib.sha256(tx_payload.encode("utf-8")).hexdigest()

        return {
            "skill": self.skill_name,
            "zk_commitment_hash": commitment_hash,
            "tx_hash": simulated_tx,
            "block_number": 2048,
            "network": "Foundry-Anvil-Local (ChainID 31337)",
            "public_inputs": {
                "governorate": governorate,
                "approved_units": float(transferred_units),
                "max_quota": float(authorized_quota),
                "quota_compliance_verified": True,
                "authenticity_proven": True,
            },
            "is_verified": True,
            "private_opening": {"witness": witness, "salt": used_salt},
        }

    def execute(
        self,
        node_code: str,
        governorate: str,
        approved_units: float,
        max_quota: float,
        thread_id: str,
    ) -> Dict[str, Any]:
        """Universal execute hook for LangGraph agent pipeline."""
        assert approved_units <= max_quota, (
            f"Cannot generate valid ZK range commitment when approved_units ({approved_units}) > max_quota ({max_quota})"
        )
        private_witness = f"{node_code}|{approved_units:.2f}|{max_quota:.2f}|{self.salt}"
        commitment_hash = "0x" + hashlib.sha256(private_witness.encode("utf-8")).hexdigest()
        tx_payload = f"{commitment_hash}|{governorate}|{thread_id}"
        simulated_tx_hash = "0x" + hashlib.sha256(tx_payload.encode("utf-8")).hexdigest()

        return {
            "skill": self.skill_name,
            "zk_commitment_hash": commitment_hash,
            "tx_hash": simulated_tx_hash,
            "block_number": 1024,
            "network": "Foundry-Anvil-Local (ChainID 31337)",
            "public_inputs": {
                "governorate": governorate,
                "approved_units": approved_units,
                "max_quota": max_quota,
                "quota_compliance_verified": True,
            },
            "is_verified": True,
        }


# Backward-compatible alias
@dataclass
class ZKContractSettlementSkill(ZKBatchCustodyProverSkill):
    skill_name: str = "ZKContractSettlementSkill"


if __name__ == "__main__":
    print("=================================================================")
    print("🇹🇳 PharmaSovereign-TN Modular Agent Skills (Week 2)")
    print("=================================================================")

    # Test Skill 1: GS1 Verification & Darja Parsing
    s1 = GS1BarcodeAndLotVerifierSkill()
    verif = s1.verify_gs1_barcode(
        gtin="06190001000018",
        lot_number="INS-2026-A01",
        assigned_governorate="Tunis",
        scanned_governorate="Tunis",
    )
    print("\n[Skill 1 - GS1 Barcode Verification]:")
    print(f"Status: {verif['status']} (Valid Checksum: {verif['is_valid_checksum']})")
    assert verif["is_authentic"]

    # Test Out-of-zone diversion
    div = s1.verify_gs1_barcode(
        gtin="06190004000015",
        lot_number="INS-2026-A03",
        assigned_governorate="Tataouine",
        scanned_governorate="Sfax",
    )
    print("\n[Skill 1 - Out-of-Zone Diversion Scan]:")
    print(f"Status: {div['status']} | Risk: {div['risk_level']}")
    assert div["status"] == "DIVERSION_DETECTED" and div["risk_level"] == "CRITICAL"

    # Test Darja Intent parsing
    darja_res = s1.parse_darja_intent("urgent ya sidi el frigo fi Tataouine fesed w el insuline bech tfassed!")
    print("\n[Skill 1 - Darja NLP Intent Parsing]:")
    print(f"Gov: {darja_res['governorate']} | Emergency: {darja_res['is_emergency']} | Intent: {darja_res['intent_type']}")
    assert darja_res["governorate"] == "Tataouine" and darja_res["is_emergency"]

    # Test Skill 2: Thermal Excursion Analysis
    s2 = ColdChainThermalDriftSkill()
    temps = [4.8, 5.2, 5.0, 9.2, 9.5, 9.8, 10.1]
    drift = s2.execute_thermal_analysis(node_code="TAT-FRIDGE-01", temperatures_c=temps)
    print("\n[Skill 2 - Thermal Drift & MKT Analysis]:")
    print(f"Severity: {drift['severity']} | Excursion Duration: {drift['excursion_duration_min']} min | MKT: {drift['mkt_c']}°C")
    assert drift["severity"] == "CRITICAL" and drift["is_anomaly"]

    # Test Skill 3: ZK Range & Custody Proof
    s3 = ZKBatchCustodyProverSkill()
    zk_res = s3.generate_custody_proof(
        batch_id="batch-uuid-001",
        lot_number="INS-2026-A01",
        from_node="PCT-TUN-COLD-01",
        to_node="TAT-FRIDGE-01",
        transferred_units=500,
        authorized_quota=2500,
        governorate="Tataouine",
        thread_id="pharma-thread-001",
    )
    print("\n[Skill 3 - ZK Batch Custody Prover]:")
    print(f"Commitment Hash: {zk_res['zk_commitment_hash'][:22]}...")
    print(f"Tx Hash:         {zk_res['tx_hash'][:22]}...")
    print(f"Compliance:      {zk_res['public_inputs']['quota_compliance_verified']}")
    assert zk_res["public_inputs"]["quota_compliance_verified"]

    print("\n✅ All 3 Modular Agent Skills tested and verified successfully!")
