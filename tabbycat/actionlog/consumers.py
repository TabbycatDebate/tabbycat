from channels.generic.websocket import JsonWebsocketConsumer
from django.contrib.auth import get_user_model

from tournaments.mixins import TournamentWebsocketMixin
from users.permissions import Permission
from utils.mixins import SuperuserRequiredWebsocketMixin

from .visibility import visible_actions


class ActionLogEntryConsumer(SuperuserRequiredWebsocketMixin, TournamentWebsocketMixin, JsonWebsocketConsumer):
    group_prefix = 'actionlogs'
    access_permission = Permission.VIEW_ACTIONLOGENTRIES

    def action_created(self, event):
        # A long-lived connection can outlast a grant cached on the user instance.
        user = get_user_model().objects.filter(pk=self.scope['user'].pk, is_active=True).first()
        if user and (user.is_superuser or visible_actions(user, self.tournament).filter(pk=event['data']['id']).exists()):
            self.send_json({'type': 'send_json', 'data': event['data']})
