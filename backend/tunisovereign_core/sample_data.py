"""
Demo data shared by the seed command and the simulator (pure Python, no Django).
GTINs are SAMPLE codes (prefix 619 = GS1 Tunisia) with a valid GS1 check digit.
"""
from .rules import make_gtin14

FACILITIES = [
    {"name": "PCT Depot Tunis (Pharmacie Centrale)", "type": "PCT_DEPOT", "governorate": "Tunis", "stock_limit": 50000},
    {"name": "CHU Charles Nicolle", "type": "HOSPITAL_PHARMACY", "governorate": "Tunis", "stock_limit": 8000},
    {"name": "CHU Hedi Chaker Sfax", "type": "HOSPITAL_PHARMACY", "governorate": "Sfax", "stock_limit": 6000},
    {"name": "Hopital Regional Jendouba", "type": "HOSPITAL_PHARMACY", "governorate": "Jendouba", "stock_limit": 3000},
    {"name": "Hopital Regional Tataouine", "type": "HOSPITAL_PHARMACY", "governorate": "Tataouine", "stock_limit": 2500},
]

# node_code, facility name, node_type
NODES = [
    {"node_code": "PCT-TUN-COLD-01", "facility": "PCT Depot Tunis (Pharmacie Centrale)", "node_type": "COLD_ROOM", "governorate": "Tunis"},
    {"node_code": "CN-TUN-FRIDGE-01", "facility": "CHU Charles Nicolle", "node_type": "FRIDGE", "governorate": "Tunis"},
    {"node_code": "HC-SFX-FRIDGE-01", "facility": "CHU Hedi Chaker Sfax", "node_type": "FRIDGE", "governorate": "Sfax"},
    {"node_code": "JEN-FRIDGE-01", "facility": "Hopital Regional Jendouba", "node_type": "FRIDGE", "governorate": "Jendouba"},
    {"node_code": "TAT-FRIDGE-01", "facility": "Hopital Regional Tataouine", "node_type": "FRIDGE", "governorate": "Tataouine"},
]

BATCHES = [
    {"gtin": make_gtin14("0619000100001"), "lot": "INS-2026-A01", "name": "Insuline glargine 100 UI/mL", "assigned": "Tunis", "node": "CN-TUN-FRIDGE-01", "qty": 1200},
    {"gtin": make_gtin14("0619000100002"), "lot": "VAC-2026-B07", "name": "Vaccin antigrippal", "assigned": "Tunis", "node": "PCT-TUN-COLD-01", "qty": 5000},
    {"gtin": make_gtin14("0619000200001"), "lot": "ONC-2026-C03", "name": "Trastuzumab 150 mg", "assigned": "Sfax", "node": "HC-SFX-FRIDGE-01", "qty": 300},
    {"gtin": make_gtin14("0619000300001"), "lot": "INS-2026-A02", "name": "Insuline glargine 100 UI/mL", "assigned": "Jendouba", "node": "JEN-FRIDGE-01", "qty": 800},
    {"gtin": make_gtin14("0619000400001"), "lot": "INS-2026-A03", "name": "Insuline glargine 100 UI/mL", "assigned": "Tataouine", "node": "TAT-FRIDGE-01", "qty": 600},
]
