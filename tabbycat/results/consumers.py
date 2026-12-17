from channels.generic.websocket import JsonWebsocketConsumer

from tournaments.mixins import TournamentWebsocketMixin
from users.permissions import Permission
from utils.mixins import SuperuserRequiredWebsocketMixin


class BallotResultConsumer(SuperuserRequiredWebsocketMixin, TournamentWebsocketMixin, JsonWebsocketConsumer):
    group_prefix = 'ballot_results'
    access_permission = Permission.VIEW_BALLOTSUBMISSIONS


class BallotStatusConsumer(SuperuserRequiredWebsocketMixin, TournamentWebsocketMixin, JsonWebsocketConsumer):
    group_prefix = 'ballot_statuses'
    access_permission = Permission.VIEW_BALLOTSUBMISSION_GRAPH
