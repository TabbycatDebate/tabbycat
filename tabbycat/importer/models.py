from typing import cast

from django.conf import settings
from django.db import models

from .csv.typing import CSVImportState


class CSVImportRun(models.Model):
    draft_id = models.UUIDField(unique=True, editable=False)
    tournament = models.ForeignKey('tournaments.Tournament', on_delete=models.CASCADE)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    expires_at = models.DateTimeField(db_index=True)
    state = cast(CSVImportState, models.JSONField())
