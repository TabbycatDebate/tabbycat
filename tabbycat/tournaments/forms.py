from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.forms import CharField, ChoiceField, DateTimeInput, Form, HiddenInput, ModelChoiceField, ModelForm, ValidationError as forms_validation_error
from django.forms.fields import IntegerField, NumberInput
from django.forms.models import ModelChoiceIterator
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _
from django_summernote.widgets import SummernoteWidget

from adjfeedback.models import AdjudicatorFeedbackQuestion
from breakqual.models import BreakCategory
from breakqual.utils import auto_make_break_rounds
from options.preferences import TournamentStaff
from options.presets import all_presets, data_entry_presets_for_form, presets_for_form, PrivateURLs, public_presets_for_form, PublicForms, PublicInformation
from users.groups import all_groups
from users.models import Group

from .models import Round, ScheduleEvent, Tournament
from .signals import update_tournament_cache
from .utils import auto_make_rounds, DRAW_FORMAT_POWER_PAIRED, DRAW_FORMAT_RANDOM, DRAW_FORMAT_ROUND_ROBIN


class TournamentStartForm(ModelForm):

    class Meta:
        model = Tournament
        fields = ('name', 'short_name', 'slug')

    num_prelim_rounds = IntegerField(
        min_value=1,
        label=_("Number of preliminary rounds"))

    break_size = IntegerField(
        min_value=2,
        required=False,
        label=_("Number of teams in the open break"),
        help_text=_("Leave blank if there are no break rounds."))

    def __init__(self, *args, tenant=None, **kwargs):
        self._tenant = tenant
        super().__init__(*args, **kwargs)

    def validate_name(self, value):
        """Block duplicate tournament names within the same tenant."""
        if self._tenant and value:
            if Tournament.objects.filter(tenant=self._tenant, name__iexact=value).exists():
                raise forms_validation_error(
                    _("A tournament named \"%(name)s\" already exists for this organisation. "
                      "Please choose a different name.") % {'name': value}
                )
        return value

    def validate_slug(self, value):
        """Block duplicate tournament slugs within the same tenant."""
        if self._tenant and value:
            if Tournament.objects.filter(tenant=self._tenant, slug=value).exists():
                raise forms_validation_error(
                    _("The URL slug \"%(slug)s\" is already in use by another tournament "
                      "in this organisation. Please choose a different slug.") % {'slug': value}
                )
        return value

    def clean_name(self):
        return self.validate_name(self.cleaned_data.get('name', ''))

    def clean_slug(self):
        return self.validate_slug(self.cleaned_data.get('slug', ''))

    @staticmethod
    def add_default_feedback_questions(tournament):
        content_type = ContentType.objects.get(app_label="adjfeedback", model="adjudicatorfeedback")
        agree = AdjudicatorFeedbackQuestion(
            tournament=tournament, seq=2, required=True,
            for_content_type=content_type,
            text=_("Did you agree with their decision?"), name=_("Agree?"),
            reference="agree", from_adj=True, from_team=True,
            answer_type=AdjudicatorFeedbackQuestion.AnswerType.BOOLEAN_SELECT)
        agree.save()
        comments = AdjudicatorFeedbackQuestion(
            tournament=tournament, seq=3, required=False,
            for_content_type=content_type,
            text=_("Comments"), name=_("Comments"),
            reference="comments", from_adj=True, from_team=True,
            answer_type=AdjudicatorFeedbackQuestion.AnswerType.LONGTEXT)
        comments.save()

    @staticmethod
    def add_default_permission_groups(tournament: Tournament):
        for group in all_groups():
            Group.objects.get_or_create(name=group.name, tournament=tournament, defaults={'permissions': group.permissions})

    def save(self, commit=True, skip_rounds=False):
        tournament = super(TournamentStartForm, self).save(commit=commit)
        if commit and not skip_rounds:
            auto_make_rounds(tournament, self.cleaned_data["num_prelim_rounds"])

        break_size = self.cleaned_data["break_size"]
        if break_size:
            open_break = BreakCategory(
                tournament=tournament,
                # Translators: This is the name given to the 'Open Break'.
                name=_("Open"),
                slug="open",
                seq=1,
                break_size=break_size,
                is_general=True,
                priority=100,
            )
            open_break.full_clean()
            open_break.save()

        self.add_default_permission_groups(tournament)
        self.add_default_feedback_questions(tournament)

        return tournament


class TournamentConfigureForm(ModelForm):

    class Meta:
        model = Tournament
        fields = ('preset_rules', 'public_info', 'draw_format')

    draw_format = ChoiceField(
        choices=(
            (DRAW_FORMAT_POWER_PAIRED, _("Power-paired")),
            (DRAW_FORMAT_RANDOM, _("Random")),
            (DRAW_FORMAT_ROUND_ROBIN, _("Round robin")),
        ),
        label=_("Draw format"),
        help_text=_("How preliminary rounds are drawn. The first option matches Tabbycat’s usual default (random draw "
                    "in round 1, then power-pairing). Round robin opens an extra step to set parallel panels and how "
                    "many preliminary rounds to create."),
    )

    preset_rules = ChoiceField(
        choices=presets_for_form(), # Tuple with (Preset_Index, Preset_Name)
        label=_("Format Configuration"),
        help_text=_("Apply a standard set of settings to match a common debate format. "
            "These can be changed afterwards and should be checked for your needs."))

    public_info = ChoiceField(
        choices=public_presets_for_form,
        label=_("Public Configuration"),
        help_text=_("Show non-sensitive information on the public-facing side of this site, "
            "like draws (once released) and the motions of previous rounds"))

    data_entry = ChoiceField(
        choices=data_entry_presets_for_form,
        label=_("Participant Data Entry"),
        help_text=_("Whether participants can submit ballots and feedback themselves, and "
            "how they do so"))

    tournament_staff = CharField(
        label=TournamentStaff.verbose_name,
        required=False,
        help_text=TournamentStaff.help_text,
        initial=_("<strong>Tabulation:</strong> [list tabulation staff here]<br />"
            "<strong>Equity:</strong> [list equity members here]<br />"
            "<strong>Organisation:</strong> [list organising committee members here]<br />"
            "<strong>Adjudication:</strong> [list chief adjudicators here]"),
        widget=SummernoteWidget(attrs={'height': 150, 'class': 'form-summernote'}),
    )

    def __init__(self, *args, **kwargs):
        user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        self.can_edit_format = (
            not self.instance.pk
            or bool(user and (user.is_superuser or getattr(user, 'is_platform_admin', False)))
        )
        if not self.can_edit_format and 'preset_rules' in self.fields:
            self.fields['preset_rules'].disabled = True
            self.fields['preset_rules'].help_text = _(
                "Tournament format/type options are locked after creation. Contact platform administrator to change format."
            )

    def save(self, commit=True, skip_rounds=False):
        presets = list(all_presets())
        t = self.instance

        # Identify + apply selected preset only if user is authorized
        if getattr(self, 'can_edit_format', True) and "preset_rules" in self.cleaned_data:
            selected_index = self.cleaned_data["preset_rules"]
            selected_preset = next((p for p in presets if p.name == selected_index), None)
            if selected_preset:
                selected_preset.save(t)

        # Apply public info presets
        do_public = self.cleaned_data["public_info"]
        if do_public == "True":
            PublicInformation.save(t)

        # Apply data entry method preset
        data_entry_method = self.cleaned_data["data_entry"]
        if data_entry_method != "False":
            {"private-urls": PrivateURLs, "public": PublicForms}[data_entry_method].save(t)

        # Apply the credits
        if self.cleaned_data['tournament_staff'] != self.fields['tournament_staff'].initial:
            t.preferences["public_features__tournament_staff"] = self.cleaned_data["tournament_staff"]

        if commit and not skip_rounds:
            # Create break rounds (need to do so after we know teams-per-room)
            open_break = BreakCategory.objects.filter(tournament=t, is_general=True).first()
            # Check there aren't already break rounds (i.e. when importing demos)
            if open_break and not t.break_rounds().exists():
                auto_make_break_rounds(open_break, t, False)


class RoundRobinPrelimSetupForm(Form):
    """Second step after choosing round robin on the configure tournament form."""

    prelim_panels = IntegerField(
        min_value=1,
        initial=1,
        label=_("Parallel preliminary panels per schedule slot"),
        help_text=_("With 1, each schedule slot has one database round. With 2, Tabbycat creates two rounds per slot "
                    "(e.g. A and B) that share the same “current round” slot for navigation and feedback."),
    )


class RoundWithCompleteOptionChoiceIterator(ModelChoiceIterator):

    def __iter__(self):
        yield from super().__iter__()
        yield self.field.complete_value, self.field.complete_label

    def __len__(self):
        return super().__len__() + 1

    def __bool__(self):
        return True  # the "complete" option always exists


class RoundField(ModelChoiceField):
    def label_from_instance(self, obj):
        return obj.name


class RoundWithCompleteOptionField(RoundField):

    iterator = RoundWithCompleteOptionChoiceIterator
    complete_value = "all-completed"

    def __init__(self, *args, complete_label="", **kwargs):
        self.complete_label = complete_label
        return super().__init__(*args, **kwargs)

    def to_python(self, value):
        if value == self.complete_value:
            return self.complete_value
        return super().to_python(value)


def clear_all_round_caches(tournament):
    cache.delete_many(["%s_%s_%s" % (tournament.slug, r.seq, 'object') for r in tournament.round_set.all()])
    update_tournament_cache(Tournament, tournament)


class SetCurrentRoundSingleBreakCategoryForm(Form):
    """Form to set completed rounds in a tournament with a single break category."""

    current_round = RoundField(queryset=Round.objects.none(), required=True, empty_label=None)

    def __init__(self, tournament, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament
        self.fields['current_round'].queryset = tournament.round_set.order_by('seq')
        self.fields['current_round'].initial = tournament.current_round

    def save(self):
        seq = self.cleaned_data['current_round'].seq
        self.tournament.round_set.filter(seq__lt=seq).update(completed=True)
        self.tournament.round_set.filter(seq__gte=seq).update(completed=False)
        clear_all_round_caches(self.tournament)


class SetCurrentRoundMultipleBreakCategoriesForm(Form):
    """Form to set completed rounds in a tournament with multiple break categories."""

    prelim = RoundWithCompleteOptionField(queryset=Round.objects.none(), required=True,
        label=_("Current preliminary round"),
        complete_label=_("All preliminary rounds have been completed"))

    def __init__(self, tournament, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament
        self.fields['prelim'].queryset = tournament.prelim_rounds()
        current_prelim_round = tournament.prelim_rounds().filter(completed=False).order_by('seq').first()
        self.fields['prelim'].initial = current_prelim_round or RoundWithCompleteOptionField.complete_value

        for category in tournament.breakcategory_set.all():
            self.fields['elim_' + category.slug] = RoundWithCompleteOptionField(
                queryset=category.round_set.all(),
                label=mark_safe(_("Current elimination round in <strong>%(category)s</strong> "
                    "<em>(only if all preliminary rounds have been completed)</em>") % {
                    'category': escape(category.name)}),
                required=False,
                initial=((category.round_set.filter(completed=False).order_by('seq').first() or
                    RoundWithCompleteOptionField.complete_value) if current_prelim_round is None else None),
                complete_label=_("All elimination rounds in %(category)s have been completed") % {
                    'category': category.name},
            )

    def clean(self):
        cleaned_data = super().clean()

        elim_fields = ['elim_' + category.slug for category in self.tournament.breakcategory_set.all()]

        if cleaned_data.get('prelim') != RoundWithCompleteOptionField.complete_value:
            for field in elim_fields:
                if cleaned_data.get(field) is not None:
                    self.add_error(field, _("If the current round is a preliminary round, "
                        "this field must be blank."))

        else:
            for field in elim_fields:
                if cleaned_data.get(field) is None:
                    self.add_error(field, _("If all preliminary rounds have been completed, "
                        "this field is required."))

    def save(self):
        if self.cleaned_data['prelim'] != RoundWithCompleteOptionField.complete_value:
            seq = self.cleaned_data['prelim'].seq
            self.tournament.prelim_rounds().filter(seq__lt=seq).update(completed=True)
            self.tournament.prelim_rounds().filter(seq__gte=seq).update(completed=False)
            self.tournament.break_rounds().update(completed=False)
        else:
            self.tournament.prelim_rounds().update(completed=True)
            for category in self.tournament.breakcategory_set.all():
                value = self.cleaned_data['elim_' + category.slug]
                if value == RoundWithCompleteOptionField.complete_value:
                    category.round_set.update(completed=True)
                else:
                    seq = self.cleaned_data['elim_' + category.slug].seq
                    category.round_set.filter(seq__lt=seq).update(completed=True)
                    category.round_set.filter(seq__gte=seq).update(completed=False)
        clear_all_round_caches(self.tournament)


class RoundWeightForm(Form):

    def __init__(self, tournament, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament
        self._create_fields()

    def _create_fields(self):
        """Dynamically generate one integer field for each preliminary round, for the
        user to indicate how many teams are from that institution."""
        for round in self.tournament.round_set.filter(stage=Round.Stage.PRELIMINARY):
            self.fields['round_weight_%d' % round.id] = IntegerField(
                    min_value=0,
                    label=_("%(name)s (%(abbreviation)s)") % {'name': round.name, 'abbreviation': round.abbreviation},
                    required=False, initial=round.weight,
                    widget=NumberInput(attrs={'placeholder': 1}))

    def save(self):
        rounds = self.tournament.round_set.filter(stage=Round.Stage.PRELIMINARY)
        for round in rounds:
            round.weight = self.cleaned_data['round_weight_%d' % round.id]
        Round.objects.bulk_update(rounds, ['weight'])

        return rounds


class ScheduleEventForm(ModelForm):

    round = RoundField(
        queryset=Round.objects.none(),
        required=False,
        label=_("Round"),
        help_text=_("If the event belongs to a specific round, which round"),
    )

    def __init__(self, tournament, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['round'].queryset = tournament.round_set.all()

    class Meta:
        model = ScheduleEvent
        fields = ('type', 'title', 'start_time', 'end_time', 'round')
        widgets = {
            'start_time': DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'type': 'datetime-local'}),
            'end_time':   DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'type': 'datetime-local'}),
        }
