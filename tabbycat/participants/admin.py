from itertools import groupby

from django import forms
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _, ngettext, ngettext_lazy

from actionlog.models import ActionLogEntry
from adjallocation.models import (AdjudicatorAdjudicatorConflict, AdjudicatorInstitutionConflict,
                                  AdjudicatorTeamConflict, TeamInstitutionConflict)
from adjfeedback.models import AdjudicatorBaseScoreHistory
from availability.admin import RoundAvailabilityInline
from breakqual.models import BreakCategory
from draw.models import TeamSideAllocation
from registration.admin import AnswerInline
from tournaments.models import Tournament
from utils.admin import ModelAdmin
from venues.admin import VenueConstraintInline

from .emoji import pick_unused_emoji, populate_code_names_from_emoji, set_emoji
from .models import (
    Adjudicator,
    Coach,
    Institution,
    Region,
    Speaker,
    SpeakerCategory,
    Team,
    TournamentInstitution,
)


# ==============================================================================
# Region
# ==============================================================================

@admin.register(Region)
class RegionAdmin(ModelAdmin):
    pass


# ==============================================================================
# Institution
# ==============================================================================

@admin.register(Institution)
class InstitutionAdmin(ModelAdmin):
    list_display = ('name', 'code', 'region')
    list_select_related = ('region',)
    ordering = ('name', )
    search_fields = ('name', )

# ==============================================================================
# Tournament institution
# ==============================================================================


@admin.register(TournamentInstitution)
class TournamentInstitutionAdmin(ModelAdmin):
    list_filter = ('institution', 'tournament')
    list_display = (
        'institution',
        'tournament',
        'teams_requested',
        'teams_allocated',
        'adjudicators_requested',
        'adjudicators_allocated',
    )
    search_fields = ('institution__name', 'tournament__name')
    list_select_related = ('institution', 'tournament')
    inlines = (AnswerInline,)

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('answers__question')

# ==============================================================================
# Coach
# ==============================================================================


@admin.register(Coach)
class CoachAdmin(ModelAdmin):
    list_display = (
        "name",
        "tournament_institution",
        "email",
        "region",
    )
    ordering = ("name",)
    search_fields = ('name', )
    inlines = (AnswerInline,)

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('answers__question')

# ==============================================================================
# Speaker
# ==============================================================================


class SpeakerAdminForm(forms.ModelForm):

    class Meta:
        model = Speaker
        fields = '__all__'

    def clean(self):
        cleaned_data = super().clean()
        team = cleaned_data.get('team')
        if team is not None:
            for category in cleaned_data.get('categories', ()):
                if category.tournament_id != team.tournament_id:
                    self.add_error('categories', ValidationError(
                        _("The speaker can't be in a category of a different tournament. Please remove: %(category)s"),
                        code='invalid_speaker_category', params={'category': str(category)},
                    ))
        return cleaned_data


@admin.register(Speaker)
class SpeakerAdmin(ModelAdmin):
    form = SpeakerAdminForm
    list_filter = ('team__tournament', 'team__institution')
    list_display = ('name', 'team', 'gender')
    search_fields = ('name', 'team__short_name', 'team__long_name',
                     'team__institution__name', 'team__institution__code')
    raw_id_fields = ('team', )
    inlines = (AnswerInline,)

    action_log_type_created = ActionLogEntry.ActionType.SPEAKER_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.SPEAKER_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.SPEAKER_DELETE

    tournament_field = 'team__tournament'

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('answers__question')


# ==============================================================================
# Speaker
# ==============================================================================

@admin.register(SpeakerCategory)
class SpeakerCategoryAdmin(ModelAdmin):
    list_display = ('name', 'slug', 'seq', 'tournament', 'limit', 'public')
    list_filter = ('tournament', )
    ordering = ('tournament', 'seq')

    action_log_type_created = ActionLogEntry.ActionType.SPEAKER_CATEGORIES_EDIT
    action_log_type_updated = ActionLogEntry.ActionType.SPEAKER_CATEGORIES_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.SPEAKER_CATEGORY_DELETE


# ==============================================================================
# Teams
# ==============================================================================

class SpeakerInline(admin.TabularInline):
    model = Speaker
    fields = ('name', 'email', 'gender')


class TeamSideAllocationInline(admin.TabularInline):
    model = TeamSideAllocation


class InstitutionConflictFormMixin(forms.Form):
    """Adds and positions institution-conflict checkboxes on a participant form."""

    create_institution_conflict = forms.BooleanField(
        initial=True,
        required=False,
        label=_("Create institution conflict"),
        help_text=_("Automatically create a conflict between the selected institution and this participant."),
    )

    remove_previous_institution_conflict = forms.BooleanField(
        initial=True,
        required=False,
        label=_("Remove previous institution conflict"),
        help_text=_("When changing or clearing institution, remove the conflict with the previous institution. Uncheck to keep that conflict."),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        field_names = list(self.fields)
        for offset, name in enumerate(('create_institution_conflict', 'remove_previous_institution_conflict'), start=1):
            field_names.remove(name)
            field_names.insert(field_names.index('institution') + offset, name)
        self.order_fields(field_names)


class InstitutionConflictAdminMixin:
    institution_conflict_model = None
    institution_conflict_object_field = None

    def get_fields(self, request, obj=None):
        field_names = list(super().get_fields(request, obj))
        for offset, name in enumerate(('create_institution_conflict', 'remove_previous_institution_conflict'), start=1):
            field_names.remove(name)
            field_names.insert(field_names.index('institution') + offset, name)
        return field_names

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        instance = form.instance
        if 'institution' in form.changed_data and form.cleaned_data.get('remove_previous_institution_conflict'):
            self.institution_conflict_model.objects.filter(**{self.institution_conflict_object_field: instance}, institution_id=form.initial.get('institution')).delete()
        if ('institution' in form.changed_data and
                form.cleaned_data.get('create_institution_conflict') and instance.institution_id):
            self.institution_conflict_model.objects.bulk_create([
                self.institution_conflict_model(
                    institution=instance.institution,
                    **{self.institution_conflict_object_field: instance},
                ),
            ], ignore_conflicts=True)


class TeamForm(InstitutionConflictFormMixin, forms.ModelForm):

    class Meta:
        model = Team
        fields = '__all__'

    def clean_url_key(self):
        # So that the url key can be unique and be blank
        return self.cleaned_data['url_key'] or None

    def clean_break_categories(self):
        categories = self.cleaned_data['break_categories']
        tournament = self.cleaned_data.get('tournament')
        if tournament is None:
            return categories  # don't add more errors if there isn't even a tournament
        for bc in categories:
            if bc.tournament != tournament:
                self.add_error('break_categories', ValidationError(
                    _("The team can't be in a break category of a different tournament. Please remove: %(category)s"),
                    code='invalid_break_category', params={'category': str(bc)},
                ))
        return categories


class TeamInstitutionConflictInline(admin.TabularInline):
    model = TeamInstitutionConflict
    extra = 1


class AdjudicatorTeamConflictInline(admin.TabularInline):
    model = AdjudicatorTeamConflict
    extra = 1

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'team':
            kwargs["queryset"] = Team.objects.all_with_unconfirmed.select_related('tournament')
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(Team)
class TeamAdmin(InstitutionConflictAdminMixin, ModelAdmin):
    form = TeamForm
    institution_conflict_model = TeamInstitutionConflict
    institution_conflict_object_field = 'team'
    list_display = ('long_name', 'short_name', 'emoji_code', 'institution',
                    'tournament', 'registration_status')
    search_fields = ('reference', 'short_name', 'code_name', 'institution__name',
                     'institution__code', 'tournament__name')
    list_filter = ('tournament', 'institution', 'break_categories', 'registration_status')
    list_editable = ('registration_status',)
    inlines = (SpeakerInline, TeamSideAllocationInline, VenueConstraintInline,
               AdjudicatorTeamConflictInline, TeamInstitutionConflictInline,
               RoundAvailabilityInline, AnswerInline)
    actions = ['delete_url_key', 'assign_emoji', 'assign_code_names']

    action_log_type_created = ActionLogEntry.ActionType.TEAM_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.TEAM_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.TEAM_DELETE

    def get_queryset(self, request):
        # Show all teams including unconfirmed in admin
        return Team.objects.all_with_unconfirmed.select_related('tournament').prefetch_related('answers__question')

    @admin.display(description=_("Emoji & Code"))
    def emoji_code(self, obj):
        return "%s %s" % (obj.emoji or '-', obj.code_name)

    def formfield_for_choice_field(self, db_field, request, **kwargs):
        if db_field.name == 'emoji' and kwargs.get("initial") is None:
            kwargs["initial"] = pick_unused_emoji()[0]
        return super().formfield_for_choice_field(db_field, request, **kwargs)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if (db_field.name == 'break_categories' and kwargs.get("initial") is None and
                Tournament.objects.count() == 1):
            kwargs["initial"] = BreakCategory.objects.filter(is_general=True)
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    @admin.display(description=_("Delete URL Key"))
    def delete_url_key(self, request, queryset):
        num_speakers = Speaker.objects.filter(team__in=queryset).update(url_key=None)
        for obj in queryset:
            self.log_change(request, obj, [{"changed": {"fields": [{"speaker": ["url_key"]}]}}])
        message = ngettext_lazy(
            "%(count)d speaker had their URL key removed.",
            "%(count)d speakers had their URL keys removed.",
            num_speakers) % {'count': num_speakers}
        self.message_user(request, message)

    @admin.display(description=_("Reset emoji"))
    def assign_emoji(self, request, queryset):
        count = queryset.update(emoji=None)
        for tournament, teams in groupby(queryset.select_related('tournament').order_by('tournament_id'), lambda t: t.tournament):
            set_emoji(list(teams), tournament)
            for team in teams:
                self.log_change(request, team, [{"changed": {"fields": ["emoji"]}}])

        message = ngettext_lazy(
            "%(count)d team had their emoji reset.",
            "%(count)d teams had their emojis reset.",
            count) % {'count': count}
        self.message_user(request, message)

    @admin.display(description=_("Reset code name"))
    def assign_code_names(self, request, queryset):
        count = populate_code_names_from_emoji(queryset, overwrite=True)
        for obj in queryset:
            self.log_change(request, obj, [{"changed": {"fields": ["code_name"]}}])

        message = ngettext_lazy(
            "%(count)d team had their code name reset.",
            "%(count)d teams had their code names reset.",
            count) % {'count': count}
        self.message_user(request, message)


# ==============================================================================
# Adjudicator
# ==============================================================================

class AdjudicatorAdjudicatorConflictInline(admin.TabularInline):
    model = AdjudicatorAdjudicatorConflict
    fk_name = "adjudicator1"
    extra = 1
    raw_id_fields = ('adjudicator2',)


class AdjudicatorInstitutionConflictInline(admin.TabularInline):
    model = AdjudicatorInstitutionConflict
    extra = 1


class AdjudicatorBaseScoreHistoryInline(admin.TabularInline):
    model = AdjudicatorBaseScoreHistory
    extra = 1


class AdjudicatorForm(InstitutionConflictFormMixin, forms.ModelForm):

    class Meta:
        model = Adjudicator
        fields = '__all__'

    def clean_url_key(self):
        # So that the url key can be unique and be blank
        return self.cleaned_data['url_key'] or None


@admin.register(Adjudicator)
class AdjudicatorAdmin(InstitutionConflictAdminMixin, ModelAdmin):
    form = AdjudicatorForm
    institution_conflict_model = AdjudicatorInstitutionConflict
    institution_conflict_object_field = 'adjudicator'
    list_display = ('name', 'institution', 'tournament', 'trainee',
                    'independent', 'adj_core', 'gender', 'base_score', 'registration_status')
    search_fields = ('name', 'tournament__name', 'institution__name', 'institution__code')
    list_filter = ('tournament', 'institution', 'registration_status')
    list_editable = ('independent', 'adj_core', 'trainee', 'base_score', 'registration_status')
    inlines = (AdjudicatorTeamConflictInline, AdjudicatorInstitutionConflictInline,
               AdjudicatorAdjudicatorConflictInline, AdjudicatorBaseScoreHistoryInline,
               RoundAvailabilityInline, AnswerInline)
    actions = ['delete_url_key']

    action_log_type_created = ActionLogEntry.ActionType.ADJUDICATOR_CREATE
    action_log_type_updated = ActionLogEntry.ActionType.ADJUDICATOR_EDIT
    action_log_type_deleted = ActionLogEntry.ActionType.ADJUDICATOR_DELETE

    def get_queryset(self, request):
        # Show all adjudicators including unconfirmed in admin
        return Adjudicator.objects.all_with_unconfirmed.select_related('tournament').prefetch_related('answers__question')

    @admin.display(description=_("Delete URL Key"))
    def delete_url_key(self, request, queryset):
        updated = queryset.update(url_key=None)
        for obj in queryset:
            self.log_change(request, obj, [{"changed": {"fields": ["url_key"]}}])
        message = ngettext(
            "%(count)d adjudicator had their URL key removed.",
            "%(count)d adjudicators had their URL keys removed.",
            updated,
        ) % {'count': updated}
        self.message_user(request, message)
