from channels.generic.websocket import JsonWebsocketConsumer
from django.contrib.auth import get_user_model
from django.http import QueryDict

from tournaments.mixins import TournamentWebsocketMixin
from utils.mixins import LoginRequiredWebsocketMixin

from .visibility import filter_history, visible_actions


class ActionLogEntryConsumer(LoginRequiredWebsocketMixin, TournamentWebsocketMixin, JsonWebsocketConsumer):
    group_prefix = 'actionlogs'

    def action_created(self, event):
        # A long-lived connection can outlast a grant cached on the user instance.
        user = get_user_model().objects.filter(pk=self.scope['user'].pk, is_active=True).first()
        if not user:
            return
        data = event['data']
        params = QueryDict(self.scope.get('query_string', b''))
        if params.get('history') == '1':
            actions = visible_actions(user, self.tournament).filter(pk=data['id'])
            if filter_history(actions, params).exists():
                self.send_json({'type': 'history_update', 'id': data['id']})
            return
        if not user.is_superuser:
            entry = visible_actions(user, self.tournament).select_related('user').filter(pk=data['id']).first()
            if entry is None:
                return
            if getattr(entry, 'restricted', False):
                data = entry.serialize
        self.send_json({'type': 'send_json', 'data': data})
