from channels.generic.websocket import JsonWebsocketConsumer

from tournaments.mixins import TournamentWebsocketMixin
from users.permissions import Permission
from utils.mixins import SuperuserRequiredWebsocketMixin


class ActionLogEntryConsumer(SuperuserRequiredWebsocketMixin, TournamentWebsocketMixin, JsonWebsocketConsumer):
    group_prefix = 'actionlogs'
    access_permission = Permission.VIEW_ACTIONLOGENTRIES
