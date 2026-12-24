from django.contrib import admin

from actionlog.models import ActionLogEntry
from utils.admin import ModelAdmin

from .models import BreakCategory, BreakingTeam


# ==============================================================================
# Break Catergories
# ==============================================================================

@admin.register(BreakCategory)
class BreakCategoryAdmin(ModelAdmin):
    list_display = ('name', 'slug', 'seq', 'tournament', 'break_size',
                    'priority', 'is_general', 'rule')
    list_filter = ('tournament', )
    ordering = ('tournament', 'seq')

    action_log_type_created = ActionLogEntry.ActionType.BREAK_CATEGORIES_EDIT
    action_log_type_updated = ActionLogEntry.ActionType.BREAK_CATEGORIES_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.BREAK_CATEGORY_DELETE


# ==============================================================================
# Breaking Teams
# ==============================================================================

@admin.register(BreakingTeam)
class BreakingTeamAdmin(ModelAdmin):
    list_display = ('break_category', 'team', 'rank', 'break_rank', 'remark')
    list_filter = ('break_category__tournament', 'break_category')
    search_fields = ('team__short_name', 'team__long_name',
                     'team__institution__name', 'team__institution__code')
    ordering = ('break_category', )
