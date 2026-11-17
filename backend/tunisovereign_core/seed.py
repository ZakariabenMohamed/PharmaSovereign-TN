"""Idempotent demo-data seeding for Track 2 (used by `manage.py seed_track2` and by the tests)."""
from datetime import date, timedelta

from . import sample_data as sd
from .models import (
    ColdChainNode, HealthFacility, MedicineBatch, StakeholderUser,
)

R = StakeholderUser.Role


def seed_demo_data(password: str = "ChangeMe123!"):
    users = {}
    for username, role, gov in [
        ("admin_pct", R.NATIONAL_ADMIN, "Tunis"),
        ("auditor_sfax", R.REGIONAL_AUDITOR, "Sfax"),
        ("pharma_tunis", R.PHARMACIST, "Tunis"),
        ("pharma_sfax", R.PHARMACIST, "Sfax"),
        ("agent_langgraph", R.AGENT_SERVICE, "Tunis"),
    ]:
        user, created = StakeholderUser.objects.get_or_create(
            username=username, defaults={"role": role, "governorate": gov, "email": f"{username}@pct.tn"})
        if created:
            user.set_password(password)
            user.save()
        users[username] = user

    facilities = {}
    for f in sd.FACILITIES:
        facilities[f["name"]], _ = HealthFacility.objects.get_or_create(
            name=f["name"], defaults={"facility_type": f["type"], "governorate": f["governorate"],
                                      "authorized_stock_limit": f["stock_limit"]})

    nodes = {}
    for n in sd.NODES:
        nodes[n["node_code"]], _ = ColdChainNode.objects.get_or_create(
            node_code=n["node_code"],
            defaults={"facility": facilities[n["facility"]], "owner": users["pharma_tunis"],
                      "node_type": n["node_type"]})

    for b in sd.BATCHES:
        MedicineBatch.objects.get_or_create(
            gs1_gtin=b["gtin"], lot_number=b["lot"],
            defaults={"medicine_name": b["name"], "expiry_date": date.today() + timedelta(days=365),
                      "quantity": b["qty"], "assigned_governorate": b["assigned"],
                      "current_node": nodes[b["node"]]})
    return users
