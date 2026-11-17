from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from . import models

admin.site.register(models.StakeholderUser, UserAdmin)
for _m in (models.HealthFacility, models.ColdChainNode, models.MedicineBatch, models.BatchCustodyEvent,
           models.ColdChainReading, models.AnomalyEvent, models.AgentLoopExecution, models.OnChainZKReceipt):
    admin.site.register(_m)
