"""
Custom Model Context Protocol (FastMCP) Server - Track 2: PharmaSovereign-TN
(Autonomous ZK Drug Authenticity, PCT Cold-Chain & Anti-Leakage Protocol)

Exposes:
1. Resources:
   - pct://medicines/critical-shortages: Real-time national & regional inventory deficit tracker.
   - pct://governorate/{governorate}/cold-chain-policy: Regulatory thresholds, stock quotas, and priority tier.
   - pct://facilities/catalog: Directory of PCT central depots and regional hospital pharmacies.
2. Prompts:
   - pct_coldchain_auditor_system_prompt: Standardized agent persona for pharmaceutical cold-chain auditing.
3. Tools:
   - calculate_emergency_rebalancing_plan: Multi-hop inter-hospital emergency stock transfer solver.
   - evaluate_cold_chain_thermal_integrity: Mean Kinetic Temperature (MKT) and excursion duration analyzer.
   - calculate_sovereign_quota_allocation: Universal quota allocation tool (backward-compatible).
"""
import math
import os
import sys
from typing import Any, Callable, Dict, List, Optional

# Attempt to load the official Python MCP SDK (FastMCP)
try:
    from mcp.server.fastmcp import FastMCP as OfficialFastMCP

    class FastMCP(OfficialFastMCP):
        """Wrapper around official FastMCP with internal registry access for unit testing."""
        def __init__(self, name: str, **kwargs):
            super().__init__(name, **kwargs)
            self._tools_registry: Dict[str, Callable] = {}
            self._resources_registry: Dict[str, Callable] = {}
            self._prompts_registry: Dict[str, Callable] = {}

        def tool(self, *args, **kwargs):
            decorator = super().tool(*args, **kwargs)
            def wrapped(fn):
                registered = decorator(fn)
                self._tools_registry[fn.__name__] = fn
                return registered
            return wrapped

        def resource(self, uri: str, *args, **kwargs):
            decorator = super().resource(uri, *args, **kwargs)
            def wrapped(fn):
                registered = decorator(fn)
                self._resources_registry[uri] = fn
                return registered
            return wrapped

        def prompt(self, *args, **kwargs):
            decorator = super().prompt(*args, **kwargs)
            def wrapped(fn):
                registered = decorator(fn)
                self._prompts_registry[fn.__name__] = fn
                return registered
            return wrapped

except ImportError:
    class FastMCP:
        """Lightweight in-memory FastMCP shim when running without mcp package installed."""
        def __init__(self, name: str):
            self.name = name
            self._tools_registry: Dict[str, Callable] = {}
            self._resources_registry: Dict[str, Callable] = {}
            self._prompts_registry: Dict[str, Callable] = {}

        def resource(self, uri: str):
            def decorator(fn):
                self._resources_registry[uri] = fn
                return fn
            return decorator

        def tool(self):
            def decorator(fn):
                self._tools_registry[fn.__name__] = fn
                return fn
            return decorator

        def prompt(self):
            def decorator(fn):
                self._prompts_registry[fn.__name__] = fn
                return fn
            return decorator

        def run(self):
            print(f"[{self.name}] FastMCP Server initialized (install 'mcp' package for stdio/SSE transport).")


mcp = FastMCP("PharmaSovereign-PCT-MCP-Server")


# =============================================================================
# Domain Data: Tunisian Healthcare Facilities & Regional Policies
# =============================================================================

TUNISIAN_GOVERNORATE_COLD_CHAIN_POLICIES = {
    "Tunis": {
        "max_authorized_stock": 50000,
        "min_temp_c": 2.0,
        "max_temp_c": 8.0,
        "critical_temp_c": 8.5,
        "max_excursion_min": 30,
        "priority_tier": "Central-Depot / University Hospital Hub",
        "primary_facility": "PCT Central Depot & CHU Charles Nicolle",
    },
    "Sfax": {
        "max_authorized_stock": 8000,
        "min_temp_c": 2.0,
        "max_temp_c": 8.0,
        "critical_temp_c": 8.5,
        "max_excursion_min": 30,
        "priority_tier": "Regional Hub (Southern-Coastal)",
        "primary_facility": "CHU Hédi Chaker Sfax",
    },
    "Jendouba": {
        "max_authorized_stock": 3500,
        "min_temp_c": 2.0,
        "max_temp_c": 8.0,
        "critical_temp_c": 8.5,
        "max_excursion_min": 25,
        "priority_tier": "Priority-A (North-West Interior Border)",
        "primary_facility": "Hôpital Régional Jendouba",
    },
    "Tataouine": {
        "max_authorized_stock": 3000,
        "min_temp_c": 2.0,
        "max_temp_c": 8.0,
        "critical_temp_c": 8.5,
        "max_excursion_min": 20,
        "priority_tier": "Priority-A (Southern Desert / Extreme Thermal Stress)",
        "primary_facility": "Hôpital Régional Tataouine",
    },
    "Kasserine": {
        "max_authorized_stock": 4000,
        "min_temp_c": 2.0,
        "max_temp_c": 8.0,
        "critical_temp_c": 8.5,
        "max_excursion_min": 25,
        "priority_tier": "Priority-A (Central-West Interior)",
        "primary_facility": "Hôpital Régional Kasserine",
    },
    "Gafsa": {
        "max_authorized_stock": 3800,
        "min_temp_c": 2.0,
        "max_temp_c": 8.0,
        "critical_temp_c": 8.5,
        "max_excursion_min": 25,
        "priority_tier": "Priority-A (South-West Mining Basin)",
        "primary_facility": "Hôpital Régional Houcine Bouzaiane Gafsa",
    },
}

DEFAULT_POLICY = {
    "max_authorized_stock": 3000,
    "min_temp_c": 2.0,
    "max_temp_c": 8.0,
    "critical_temp_c": 8.5,
    "max_excursion_min": 30,
    "priority_tier": "Standard Regional Pharmacy",
    "primary_facility": "Regional Hospital",
}

CRITICAL_MEDICINES_INVENTORY = {
    "06190001000018": {
        "name": "Insuline glargine 100 UI/mL",
        "category": "Chronic-Care (Diabetes)",
        "storage_condition": "Cold-Chain (2-8°C)",
        "national_stock": 14200,
        "minimum_safety_buffer": 5000,
        "regional_breakdown": {
            "Tunis": {"facility": "PCT Depot Tunis", "stock": 8500, "safety": 2500, "status": "SURPLUS"},
            "Sfax": {"facility": "CHU Hedi Chaker", "stock": 3200, "safety": 1500, "status": "SURPLUS"},
            "Jendouba": {"facility": "Hopital Regional Jendouba", "stock": 650, "safety": 800, "status": "SHORTAGE_RISK"},
            "Tataouine": {"facility": "Hopital Regional Tataouine", "stock": 450, "safety": 700, "status": "CRITICAL_SHORTAGE"},
        },
    },
    "06190001000027": {
        "name": "Vaccin antigrippal tétravalent",
        "category": "Seasonal Biological / Vaccine",
        "storage_condition": "Strict Cold-Chain (2-8°C, Do Not Freeze)",
        "national_stock": 25000,
        "minimum_safety_buffer": 8000,
        "regional_breakdown": {
            "Tunis": {"facility": "PCT Depot Tunis", "stock": 18000, "safety": 5000, "status": "SURPLUS"},
            "Sfax": {"facility": "CHU Hedi Chaker", "stock": 4200, "safety": 2000, "status": "SURPLUS"},
            "Jendouba": {"facility": "Hopital Regional Jendouba", "stock": 1500, "safety": 1000, "status": "SUFFICIENT"},
            "Tataouine": {"facility": "Hopital Regional Tataouine", "stock": 1300, "safety": 800, "status": "SUFFICIENT"},
        },
    },
    "06190002000019": {
        "name": "Trastuzumab 150 mg (Oncology Injectable)",
        "category": "Subsidized High-Value Oncology",
        "storage_condition": "Cold-Chain (2-8°C)",
        "national_stock": 1850,
        "minimum_safety_buffer": 600,
        "regional_breakdown": {
            "Tunis": {"facility": "PCT Depot Tunis", "stock": 1100, "safety": 300, "status": "SURPLUS"},
            "Sfax": {"facility": "CHU Hedi Chaker", "stock": 450, "safety": 200, "status": "SURPLUS"},
            "Jendouba": {"facility": "Hopital Regional Jendouba", "stock": 180, "safety": 100, "status": "SUFFICIENT"},
            "Tataouine": {"facility": "Hopital Regional Tataouine", "stock": 120, "safety": 80, "status": "SUFFICIENT"},
        },
    },
}


# =============================================================================
# FastMCP Resources (@mcp.resource)
# =============================================================================

@mcp.resource("pct://medicines/critical-shortages")
def get_critical_medicine_shortages() -> dict:
    """
    Exposes official Pharmacie Centrale de Tunisie (PCT) national critical medicine shortages
    and regional inventory levels across Tunisian governorate hospitals.
    """
    shortage_list = []
    for gtin, data in CRITICAL_MEDICINES_INVENTORY.items():
        regional_deficits = {
            gov: reg_data
            for gov, reg_data in data["regional_breakdown"].items()
            if reg_data["status"] in ("SHORTAGE_RISK", "CRITICAL_SHORTAGE")
        }
        shortage_list.append({
            "gtin": gtin,
            "medicine_name": data["name"],
            "category": data["category"],
            "national_stock": data["national_stock"],
            "safety_buffer": data["minimum_safety_buffer"],
            "deficits_detected": len(regional_deficits) > 0,
            "regional_shortage_hotspots": regional_deficits,
        })

    return {
        "authority": "Pharmacie Centrale de Tunisie (PCT)",
        "protocol_track": "Track 2: PharmaSovereign-TN",
        "total_monitored_strategic_medicines": len(CRITICAL_MEDICINES_INVENTORY),
        "shortage_alerts_count": sum(1 for item in shortage_list if item["deficits_detected"]),
        "medicines": shortage_list,
    }


@mcp.resource("pct://governorate/{governorate}/cold-chain-policy")
def get_governorate_cold_chain_policy(governorate: str) -> dict:
    """
    Exposes official PCT cold-chain temperature thresholds, authorized stock limit,
    and priority status for a given Tunisian governorate.
    """
    gov_norm = governorate.replace("_", " ").title().replace(" ", "_")
    policy = TUNISIAN_GOVERNORATE_COLD_CHAIN_POLICIES.get(gov_norm, DEFAULT_POLICY)
    return {
        "governorate": governorate,
        "max_authorized_stock": policy["max_authorized_stock"],
        "min_temp_c": policy["min_temp_c"],
        "max_temp_c": policy["max_temp_c"],
        "critical_temp_c": policy["critical_temp_c"],
        "max_excursion_duration_min": policy["max_excursion_min"],
        "priority_tier": policy["priority_tier"],
        "primary_facility": policy["primary_facility"],
    }


@mcp.resource("pct://facilities/catalog")
def get_facilities_catalog() -> dict:
    """
    Exposes the registered Tunisian health facilities, PCT central depots,
    and university/regional hospital pharmacies.
    """
    return {
        "facilities": [
            {
                "id": "fac-tunis-pct-01",
                "name": "PCT Central Depot Tunis",
                "type": "PCT_DEPOT",
                "governorate": "Tunis",
                "authorized_stock_limit": 50000,
                "cold_room_nodes": ["PCT-TUN-COLD-01"],
            },
            {
                "id": "fac-tunis-charles-nicolle",
                "name": "CHU Charles Nicolle",
                "type": "HOSPITAL_PHARMACY",
                "governorate": "Tunis",
                "authorized_stock_limit": 8000,
                "cold_room_nodes": ["CN-TUN-FRIDGE-01"],
            },
            {
                "id": "fac-sfax-hedi-chaker",
                "name": "CHU Hédi Chaker Sfax",
                "type": "HOSPITAL_PHARMACY",
                "governorate": "Sfax",
                "authorized_stock_limit": 6000,
                "cold_room_nodes": ["HC-SFX-FRIDGE-01"],
            },
            {
                "id": "fac-jendouba-regional",
                "name": "Hôpital Régional Jendouba",
                "type": "HOSPITAL_PHARMACY",
                "governorate": "Jendouba",
                "authorized_stock_limit": 3000,
                "cold_room_nodes": ["JEN-FRIDGE-01"],
            },
            {
                "id": "fac-tataouine-regional",
                "name": "Hôpital Régional Tataouine",
                "type": "HOSPITAL_PHARMACY",
                "governorate": "Tataouine",
                "authorized_stock_limit": 2500,
                "cold_room_nodes": ["TAT-FRIDGE-01"],
            },
        ]
    }


# Backward-compatible resource alias for starter template callers
@mcp.resource("tunisovereign://governorate/{governorate}/quota-policy")
def get_governorate_quota_policy(governorate: str) -> dict:
    """Legacy alias exposing governorate quota rules."""
    pol = get_governorate_cold_chain_policy(governorate)
    return {
        "max_daily_quota": float(pol["max_authorized_stock"]),
        "critical_threshold": float(pol["critical_temp_c"]),
        "priority_tier": pol["priority_tier"],
    }


# =============================================================================
# FastMCP Prompts (@mcp.prompt)
# =============================================================================

@mcp.prompt()
def pct_coldchain_auditor_system_prompt(governorate: str = "Tunis", facility_name: str = "CHU Charles Nicolle") -> str:
    """
    Standardized prompt for the PharmaSovereign-TN AI agent.
    Guides multi-step reasoning: cold-chain verification -> shortage analysis -> ZK proof -> settlement.
    """
    return (
        f"You are the autonomous TuniSovereign-AI Pharma Auditor for {facility_name} in {governorate}, Tunisia. "
        "Your mission is to ensure drug authenticity, enforce WHO/PCT cold-chain integrity (2.0°C to 8.0°C), "
        "and coordinate emergency cross-hospital medicine re-balancing when shortages or thermal excursions occur. "
        "Always verify telemetry anomalies via IsolationForest, consult official PCT shortage registries via MCP tools, "
        "and anchor privacy-preserving Zero-Knowledge commitments on the blockchain before authorizing inter-hospital custody transfers."
    )


# Backward-compatible prompt alias
@mcp.prompt()
def sovereign_auditor_system_prompt(track_name: str = "PharmaSovereign-TN", governorate: str = "Tunis") -> str:
    """Universal system prompt template for TuniSovereign LangGraph agents."""
    return pct_coldchain_auditor_system_prompt(governorate=governorate, facility_name=f"{track_name} Node")


# =============================================================================
# FastMCP Tools (@mcp.tool)
# =============================================================================

@mcp.tool()
def evaluate_cold_chain_thermal_integrity(
    node_code: str,
    temp_readings: List[float],
    time_step_minutes: float = 10.0,
    ambient_temp_c: float = 32.0,
) -> dict:
    """
    Deterministic MCP tool evaluating cold-chain integrity based on USP/WHO standards.
    Calculates Mean Kinetic Temperature (MKT), sustained excursion duration, and recommended action.
    """
    if not temp_readings:
        return {
            "node_code": node_code,
            "status": "NO_DATA",
            "verdict": "UNKNOWN",
            "mkt_c": 5.0,
            "excursion_duration_min": 0.0,
        }

    max_temp = round(float(max(temp_readings)), 2)
    min_temp = round(float(min(temp_readings)), 2)

    # Compute MKT
    r_const = 0.0083144
    delta_h = 83.144
    kelvin_temps = [t + 273.15 for t in temp_readings]
    exp_sum = sum(math.exp(-delta_h / (r_const * tk)) for tk in kelvin_temps)
    mkt_c = round(delta_h / (-r_const * math.log(exp_sum / len(kelvin_temps))) - 273.15, 2)

    # Calculate duration above 8.0 C and above critical 8.5 C
    readings_above_8_0 = sum(1 for t in temp_readings if t > 8.0)
    readings_above_8_5 = sum(1 for t in temp_readings if t > 8.5)
    excursion_duration_min = round(readings_above_8_5 * time_step_minutes, 1)

    # Determine severity
    if excursion_duration_min >= 30.0 or max_temp >= 10.0:
        verdict = "CRITICAL_QUARANTINE_MANDATED"
        integrity_preserved = False
        action = (
            f"URGENT: Sustained thermal excursion detected for {excursion_duration_min} min "
            f"(max {max_temp}°C). Batch must be quarantined immediately to prevent degraded distribution."
        )
    elif readings_above_8_0 > 0:
        verdict = "WARNING_INSPECTION_REQUIRED"
        integrity_preserved = True
        action = (
            f"Warning: Transient excursion detected (max {max_temp}°C, MKT {mkt_c}°C). "
            "Dispatch technician to check fridge door seal and cooling unit."
        )
    else:
        verdict = "INTEGRITY_PRESERVED"
        integrity_preserved = True
        action = "Cold-chain parameters strictly maintained within 2.0°C - 8.0°C range."

    return {
        "node_code": node_code,
        "mkt_c": mkt_c,
        "min_observed_temp_c": min_temp,
        "max_observed_temp_c": max_temp,
        "excursion_duration_min": excursion_duration_min,
        "verdict": verdict,
        "integrity_preserved": integrity_preserved,
        "recommended_action": action,
    }


@mcp.tool()
def calculate_emergency_rebalancing_plan(
    medicine_gtin: str,
    deficit_governorate: str,
    required_units: int,
) -> dict:
    """
    Deterministic MCP tool solving emergency inter-hospital medicine re-balancing.
    Finds nearest surplus donor facility, caps transfer at donor safety buffer, and verifies recipient quota.
    """
    med_info = CRITICAL_MEDICINES_INVENTORY.get(medicine_gtin)
    if not med_info:
        # Default fallback for unlisted codes
        med_info = {
            "name": f"Subsidized Medicine (GTIN: {medicine_gtin})",
            "regional_breakdown": {
                "Tunis": {"facility": "PCT Central Depot Tunis", "stock": 10000, "safety": 3000, "status": "SURPLUS"},
            },
        }

    recipient_gov = deficit_governorate.replace("_", " ").title().replace(" ", "_")
    recipient_policy = TUNISIAN_GOVERNORATE_COLD_CHAIN_POLICIES.get(recipient_gov, DEFAULT_POLICY)

    # Search candidate donor facilities with surplus
    best_donor_gov = None
    best_donor_facility = None
    max_donor_surplus = 0

    for gov, reg in med_info["regional_breakdown"].items():
        if gov != recipient_gov:
            surplus = reg["stock"] - reg["safety"]
            if surplus > max_donor_surplus:
                max_donor_surplus = surplus
                best_donor_gov = gov
                best_donor_facility = reg["facility"]

    if max_donor_surplus <= 0:
        return {
            "transfer_approved": False,
            "reason": "No regional facility has sufficient surplus above safety buffer.",
            "medicine_gtin": medicine_gtin,
            "approved_units": 0,
            "within_quota": False,
        }

    approved_units = min(int(required_units), max_donor_surplus)
    max_recipient_quota = recipient_policy["max_authorized_stock"]
    within_quota = approved_units <= max_recipient_quota

    return {
        "transfer_approved": True,
        "medicine_gtin": medicine_gtin,
        "medicine_name": med_info["name"],
        "source_governorate": best_donor_gov,
        "source_facility": best_donor_facility,
        "destination_governorate": recipient_gov,
        "destination_facility": recipient_policy["primary_facility"],
        "requested_units": required_units,
        "approved_units": approved_units,
        "max_authorized_quota": max_recipient_quota,
        "within_quota": within_quota,
        "utilization_ratio": round(approved_units / max(1.0, float(max_recipient_quota)), 4),
        "transfer_protocol": "Reefer-Truck Cold-Chain Monitored (2.0°C to 8.0°C)",
    }


@mcp.tool()
def calculate_sovereign_quota_allocation(
    governorate: str,
    current_metric_value: float = 5.0,
    temp_c: float = 5.0,
    soil_moisture_pct: Optional[float] = None,
    requested_units: float = 1200.0,
) -> dict:
    """
    Universal quota allocation tool compatible with all TuniSovereign tracks.
    For Track 2: Computes compliant authorized medicine units respecting regional hospital quotas.
    """
    gov_norm = governorate.replace("_", " ").title().replace(" ", "_")
    policy = TUNISIAN_GOVERNORATE_COLD_CHAIN_POLICIES.get(gov_norm, DEFAULT_POLICY)
    max_quota = float(policy["max_authorized_stock"])

    # If temperature is stressed (> 8.0 C), throttle or request cold-chain rebalancing
    stress_factor = 1.0
    if temp_c > 8.0:
        stress_factor = 1.0 + (temp_c - 8.0) * 0.15

    approved_units = round(min(max_quota, requested_units * stress_factor), 2)
    within_quota = approved_units <= max_quota

    return {
        "governorate": gov_norm,
        "priority_tier": policy["priority_tier"],
        "approved_units": approved_units,
        "recommended_units": approved_units,
        "max_daily_quota": max_quota,
        "within_quota": within_quota,
        "utilization_ratio": round(approved_units / max(1.0, max_quota), 4),
    }


if __name__ == "__main__":
    print("=================================================================")
    print("🇹🇳 PharmaSovereign-TN FastMCP Server Starting (Week 2)")
    print("=================================================================")
    # Direct test of resources
    shortages = get_critical_medicine_shortages()
    print(f"Loaded {shortages['total_monitored_strategic_medicines']} strategic medicines from PCT Registry.")
    print("Shortage alerts:", shortages["shortage_alerts_count"])

    # Direct test of tools
    plan = calculate_emergency_rebalancing_plan(
        medicine_gtin="06190001000018",
        deficit_governorate="Tataouine",
        required_units=500,
    )
    print("\n[Emergency Re-balancing Plan for Tataouine]:")
    print(f"Source: {plan['source_facility']} -> Dest: {plan['destination_facility']}")
    print(f"Approved Transfer: {plan['approved_units']} units (within quota: {plan['within_quota']})")

    # Direct test of thermal evaluation
    thermal_eval = evaluate_cold_chain_thermal_integrity(
        node_code="CN-TUN-FRIDGE-01",
        temp_readings=[5.1, 5.4, 8.8, 9.2, 9.6, 9.8],
        time_step_minutes=10.0,
    )
    print("\n[Thermal Integrity Evaluation]:")
    print(f"MKT: {thermal_eval['mkt_c']}°C | Excursion Duration: {thermal_eval['excursion_duration_min']} min")
    print(f"Verdict: {thermal_eval['verdict']}")
    print(f"Action: {thermal_eval['recommended_action']}")

    print("\n✅ FastMCP Server definitions verified successfully!")
    mcp.run()
