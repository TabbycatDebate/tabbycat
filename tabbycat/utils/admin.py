from django.contrib import admin
from django.utils.translation import gettext_lazy as _

from .misc import get_ip_address

""" General utilities for extending filters/lists in the admin area """

# ==============================================================================
# Utilities
# ==============================================================================


class ModelAdmin(admin.ModelAdmin):
    """Base ModelAdmin that can bridge Edit DB events into Tabbycat's action log.

    Subclasses that should appear in the tournament activity feed should set:
        action_log_type_created
        action_log_type_updated
        action_log_type_deleted
    to ActionLogEntry.ActionType values. Models without these attributes (or
    without a resolvable tournament) stay in Django admin's own log only.
    """

    action_log_type_created = None
    action_log_type_updated = None
    action_log_type_deleted = None

    tournament_field = 'tournament'

    def add_ip_to_message(self, request, message):
        ip_address = get_ip_address(request)
        if type(message) is list:  # JSON
            message.append({'identity': {'ip': ip_address}})
        else:
            message += "\nIP: %s" % (ip_address,)
        return message

    def log_addition(self, request, object, message):
        result = super().log_addition(request, object, self.add_ip_to_message(request, message))
        self.log_tabbycat_action(request, object, self.action_log_type_created, message)
        return result

    def log_change(self, request, object, message):
        result = super().log_change(request, object, self.add_ip_to_message(request, message))
        self.log_tabbycat_action(request, object, self.action_log_type_updated, message)
        return result

    def log_deletions(self, request, queryset):
        from django.contrib.admin.models import DELETION, LogEntry

        # Log Tabbycat entries before objects are deleted so object_repr can be set.
        for obj in queryset:
            self.log_tabbycat_action(request, obj, self.action_log_type_deleted)

        return LogEntry.objects.log_actions(
            user_id=request.user.pk,
            queryset=queryset,
            action_flag=DELETION,
            change_message=self.add_ip_to_message(request, ''),
        )

    def get_tabbycat_action_context(self, obj):
        """Return (tournament, round) for obj, or (None, None) if unmapped."""
        tournament = getattr(obj, self.tournament_field, None)
        round = getattr(obj, 'round', None)
        if round is not None and tournament is None:
            tournament = round.tournament
        return tournament, round

    def get_change_data_from_admin_message(self, message):
        """Extract compact structured details from a Django admin change message."""
        if not isinstance(message, list):
            return None

        changed_fields = []
        added = 0
        deleted = 0
        for entry in message:
            if not isinstance(entry, dict):
                continue
            if 'identity' in entry:
                continue
            if 'changed' in entry:
                fields = entry['changed'].get('fields') or []
                for field_name in fields:
                    if field_name not in changed_fields:
                        changed_fields.append(field_name)
            elif 'added' in entry:
                added += 1
            elif 'deleted' in entry:
                deleted += 1

        change_data = {}
        if changed_fields:
            change_data['changed_fields'] = changed_fields
        if added:
            change_data['added'] = added
        if deleted:
            change_data['deleted'] = deleted
        return change_data or None

    def log_tabbycat_action(self, request, obj, action, message=None):
        """Bridge a Django admin event into Tabbycat's tournament action log."""
        from actionlog.models import ActionLogEntry

        # Unmapped models keep Django admin's own log only.
        if action is None:
            return None

        tournament, round = self.get_tabbycat_action_context(obj)
        # Models without a reliable tournament stay in Django admin's log only.
        if tournament is None:
            return None

        log_kwargs = {
            'type': action,
            'user': request.user,
            'ip_address': get_ip_address(request),
            'tournament': tournament,
            'round': round,
            'content_object': obj,
            'agent': ActionLogEntry.Agent.DB,
        }
        change_data = self.get_change_data_from_admin_message(message)
        if change_data is not None:
            log_kwargs['change_data'] = change_data

        return ActionLogEntry.objects.log(**log_kwargs)


class TabbycatModelAdminFieldsMixin:

    @admin.display(description=_("Round"))
    def get_round(self, obj):
        if hasattr(obj, 'debate'):
            return obj.debate.round.name
        else:
            return obj.debate_team.debate.round.name

    @admin.display(description=_("Team"))
    def get_team(self, obj):
        return obj.debate_team.team

    @admin.display(description=_("Speaker"))
    def get_speaker_name(self, obj):
        return obj.speaker.name

    @admin.display(description=_("Tournament"))
    def get_tournament(self, obj):
        if hasattr(obj, 'round'):
            return obj.round.tournament
        else:
            return obj.debate.round.tournament

    @admin.display(description=_("Side"))
    def get_team_side(self, obj):
        return obj.debate_team.side

    @admin.display(description=_("Motion"))
    def get_motion_ref(self, obj):
        return obj.motion.reference

    @admin.display(description=_("Confirmed"))
    def get_confirmed(self, obj):
        return obj.ballot_submission.confirmed

    @admin.display(description=_("Adjudicator"))
    def get_adj_name(self, obj):
        return obj.debate_adjudicator.adjudicator.name


def custom_titled_filter(title):
    class Wrapper(admin.RelatedFieldListFilter):
        def __new__(cls, *args, **kwargs):
            instance = admin.FieldListFilter.create(*args, **kwargs)
            instance.title = title
            return instance
    return Wrapper
