from django.contrib import admin
from django.utils.translation import gettext_lazy as _

from utils.admin import ModelAdmin

from .models import ActionLogEntry
from .privacy import display_changes, display_snapshot
from .visibility import visible_actions

# ==============================================================================
# Action log
# ==============================================================================


@admin.register(ActionLogEntry)
class ActionLogEntryAdmin(ModelAdmin):
    list_display = ('type', 'user', 'ip_address', 'timestamp', 'snapshot', 'tournament', 'round')
    list_filter = ('tournament', 'user', 'type', 'content_type', 'round')
    search_fields = ('type', 'user__username')
    exclude = ('object_repr', 'change_data')
    readonly_fields = ('snapshot', 'changes')

    @admin.display(description=_("object representation"))
    def snapshot(self, obj):
        return display_snapshot(obj)

    @admin.display(description=_("change data"))
    def changes(self, obj):
        return display_changes(obj)

    def get_queryset(self, request):
        entries = visible_actions(request.user)
        return entries.select_related(
            'tournament', 'round', 'round__tournament', 'user', 'content_type').prefetch_related('content_object')

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def delete_queryset(self, request, queryset):
        return False
