from django.contrib import admin

from actionlog.models import ActionLogEntry
from utils.admin import ModelAdmin

from .models import Round, ScheduleEvent, Tournament


# ==============================================================================
# Tournament
# ==============================================================================

@admin.register(Tournament)
class TournamentAdmin(ModelAdmin):
    list_display = ('name', 'slug', 'seq', 'short_name', 'current_round', 'active')
    ordering = ('seq', )

    action_log_type_created = ActionLogEntry.ActionType.TOURNAMENT_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.TOURNAMENT_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.TOURNAMENT_DELETE

    def get_tabbycat_action_context(self, obj):
        return obj, None


# ==============================================================================
# Round
# ==============================================================================

@admin.register(Round)
class RoundAdmin(ModelAdmin):
    list_display = ('name', 'tournament', 'seq', 'abbreviation', 'stage',
                    'draw_type', 'draw_status', 'feedback_weight', 'silent',
                    'motions_status', 'starts_at', 'completed')
    list_editable = ('feedback_weight', 'silent', 'motions_status', 'completed')
    list_filter = ('tournament', )
    search_fields = ('name', 'seq', 'abbreviation', 'stage', 'draw_type', 'draw_status')
    ordering = ('tournament__slug', 'seq')

    action_log_type_created = ActionLogEntry.ActionType.ROUND_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.ROUND_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.ROUND_DELETE

    def get_tabbycat_action_context(self, obj):
        return obj.tournament, obj


@admin.register(ScheduleEvent)
class ScheduleEventAdmin(ModelAdmin):
    list_display = ('tournament', 'display_title', 'type', 'start_time', 'end_time', 'round')
    list_filter = ('tournament', 'type')
    search_fields = ('title',)
    ordering = ('tournament', 'start_time')

    action_log_type_created = ActionLogEntry.ActionType.SCHEDULE_EVENT_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.SCHEDULE_EVENT_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.SCHEDULE_EVENT_DELETE

    def get_tabbycat_action_context(self, obj):
        return obj.tournament, obj.round
